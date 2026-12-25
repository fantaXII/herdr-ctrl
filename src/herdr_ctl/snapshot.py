"""What a loop changed, for the orchestrator's review: the work folder as a git tree, the changed files between the
tree at the loop's start and the current one, their diffs in pages, and which pages were read. The user's index, objects
and refs are never written: index and new objects go to the run's own store."""
from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

# files that are read even with a NUL byte in them (with `#!` scripts). Everything else with a NUL is binary: its name
# in the list counts as seen. Lock files are excluded before this (review_ignore).
_EXTS = """
    py pyi pyw ipynb js mjs cjs jsx ts mts cts tsx vue svelte astro java kt kts scala groovy go rs zig
    c h cc cpp cxx hpp hh hxx inl cs fs fsx swift m mm rb rake php pl pm lua r jl dart ex exs erl hrl hs
    clj cljs cljc ml mli nim sh bash zsh fish ksh ps1 psm1 psd1 bat cmd sql prisma proto graphql gql
    html htm xhtml css scss sass less styl svg xml xsd xsl json json5 jsonc jsonl yaml yml toml ini cfg conf
    properties env plist gradle cmake mk make nix tf tfvars hcl asm s wat sol tex bib
    md mdx markdown rst adoc txt
"""
SOURCE_EXTS = frozenset(_EXTS.split())
_NAMES = """
    dockerfile containerfile makefile gnumakefile bsdmakefile jenkinsfile vagrantfile rakefile gemfile procfile
    brewfile justfile cakefile podfile fastfile build workspace codeowners readme license
    .env .envrc .gitignore .gitattributes .gitmodules .dockerignore .npmrc .yarnrc .editorconfig
    .bashrc .bash_profile .profile .zshrc .zprofile .vimrc .babelrc .eslintrc .prettierrc
"""
SOURCE_NAMES = frozenset(_NAMES.split())
PAGE_LINES, PAGE_BYTES = 300, 12_000
TIMEOUT_S = 300
# hctrl's own run products (config.yaml and roles/ stay: a worker changing them is out of scope and must show)
HCTRL_EXCLUDE = [f":(exclude,top,glob)**/.herdr-flow/{p}" for p in
                 ("work/**", "runs/**", "handoff/**", "var/**", "state.json")]
DEFAULT_IGNORE = ["package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "uv.lock", "poetry.lock",
                  "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock",
                  # state that tools write by themselves (it changes while being reviewed): at the top or below, by the
                  # exact folder name
                  ".omc/*", "*/.omc/*", ".omo/*", "*/.omo/*"]
_GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR")
_DIFF = ["diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "--submodule=short", "-M"]


class SnapshotError(RuntimeError):
    pass


def git(cwd, *args, env=None) -> bytes:
    base = {k: v for k, v in os.environ.items() if k not in _GIT_ENV}
    name = next((a for a in args if not a.startswith("-")), "")
    try:
        r = subprocess.run(["git", "-C", str(cwd), "-c", "core.quotepath=false", "-c", "core.splitIndex=false", *args],
                           capture_output=True, env={**base, "LC_ALL": "C", **(env or {})}, timeout=TIMEOUT_S,
                           check=False)
    except subprocess.TimeoutExpired as e:
        raise SnapshotError(f"git {name}: {TIMEOUT_S}초 안에 끝나지 않았습니다") from e
    except OSError as e:
        raise SnapshotError(f"git을 실행할 수 없습니다: {e}") from e
    if r.returncode:
        raise SnapshotError(f"git {name}: {r.stderr.decode(errors='replace').strip()[:300]}")
    return r.stdout


def toplevel(folder) -> str | None:
    """The git working tree `folder` is in; None when it is in none. SnapshotError when that cannot be told."""
    try:
        return os.path.realpath(os.fsdecode(git(folder, "rev-parse", "--show-toplevel").rstrip(b"\r\n")))
    except SnapshotError as e:
        folder = Path(folder).resolve()
        no_git = isinstance(e.__cause__, FileNotFoundError) and not any(
            (p / ".git").exists() for p in (folder, *folder.parents))
        if no_git or "not a git repository" in str(e):
            return None
        raise


def _git_path(root, name) -> Path:
    p = Path(os.fsdecode(git(root, "rev-parse", "--git-path", name).rstrip(b"\r\n")))
    return p if p.is_absolute() else Path(root) / p


def snapshot_env(root, store: Path) -> dict:
    """A git environment that leaves the user's index, objects and refs alone. store = secure_dir/reviews/<run-id>."""
    objects = _git_path(root, "objects").resolve()
    alts = [str(objects)]
    info = objects / "info" / "alternates"
    if info.is_file():
        for line in info.read_text(errors="surrogateescape").splitlines():
            if line and not line.startswith("#"):
                alts.append(str((objects / line).resolve()))
    if os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        alts.append(os.environ["GIT_ALTERNATE_OBJECT_DIRECTORIES"])
    return {"GIT_INDEX_FILE": str(store / "index"), "GIT_OBJECT_DIRECTORY": str(store / "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": os.pathsep.join(alts)}


def snapshot(root, store: Path) -> str:
    """The tree id of the work folder now (staged, unstaged and untracked; gitignored files left out)."""
    (store / "objects").mkdir(parents=True, exist_ok=True)
    index = store / "index"
    if not index.exists():
        real = _git_path(root, "index")
        if real.is_file():
            shutil.copyfile(real, index)
            shutil.copystat(real, index)  # keeps git's racy check: files newer than the index are read again
    env = snapshot_env(root, store)
    git(root, "add", "-A", "--", ".", *HCTRL_EXCLUDE, env=env)
    # run products already in the real index are in both trees, so they stay
    return git(root, "write-tree", env=env).decode().strip()


def change_key(c: dict) -> str:
    raw = "\0".join([c["status"][0], c["old_mode"], c["new_mode"], c["old_blob"], c["new_blob"],
                     c.get("old_path") or "", c["path"]])
    return hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _path(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


def is_source(path: str) -> bool:
    """A source, config or document file by its name: its text is read even with a NUL in it."""
    name = path.rsplit("/", 1)[-1].lower()
    stem, dot, ext = name.rpartition(".")
    return name in SOURCE_NAMES or name.startswith(("dockerfile.", "containerfile.", ".env.")) or bool(
        dot and stem and ext in SOURCE_EXTS)


def _scan(root, blobs: list[str], env: dict) -> tuple[set[str], set[str]]:
    """(blobs with a NUL byte anywhere, blobs starting with `#!`): one git process, read in pieces (a blob may be
    huge)."""
    if not blobs:
        return set(), set()
    base = {k: v for k, v in os.environ.items() if k not in _GIT_ENV}
    found: set[str] = set()
    scripts: set[str] = set()
    try:
        proc = subprocess.Popen(["git", "-C", str(root), "cat-file", "--batch"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**base, "LC_ALL": "C", **env})
    except OSError as e:
        raise SnapshotError(f"git을 실행할 수 없습니다: {e}") from e
    timer = threading.Timer(TIMEOUT_S, proc.kill)
    timer.start()
    try:
        for blob in blobs:
            proc.stdin.write(f"{blob}\n".encode())
            proc.stdin.flush()
            head = proc.stdout.readline().split()
            if len(head) != 3:
                raise SnapshotError(f"git cat-file: blob {blob[:12]}을 읽을 수 없습니다")
            left = size = int(head[2])
            while left:
                chunk = proc.stdout.read(min(left, 1 << 16))
                if not chunk:
                    raise SnapshotError(f"git cat-file: blob {blob[:12]}을 다 읽지 못했습니다")
                if left == size and chunk.startswith(b"#!"):  # a buffered read: the first one is whole
                    scripts.add(blob)
                left -= len(chunk)
                if b"\0" in chunk:
                    found.add(blob)
            proc.stdout.read(1)  # the newline after each object
    except OSError as e:
        raise SnapshotError(f"git cat-file: {e}") from e
    finally:
        timer.cancel()
        proc.kill()
        proc.wait()
        for pipe in (proc.stdin, proc.stdout):
            with contextlib.suppress(OSError):
                pipe.close()
    return found, scripts


def _count_lines(patch: bytes) -> tuple[int, int]:
    """(added, deleted) of a `--text` patch: numstat says `-` for what an attribute calls binary."""
    added = deleted = 0
    hunk = False
    for line in patch.split(b"\n"):
        if line.startswith(b"@@"):
            hunk = True
        elif line.startswith(b"diff --git "):
            hunk = False
        elif hunk:
            added += line.startswith(b"+")
            deleted += line.startswith(b"-")
    return added, deleted


def changes(root, store: Path, base: str, tree: str) -> list[dict]:
    env = snapshot_env(root, store)
    opts = [*_DIFF, "-z", "--no-abbrev"]
    raw = git(root, *opts, "--raw", base, tree, env=env).split(b"\0")
    num = git(root, *opts, "--numstat", base, tree, env=env).split(b"\0")
    stats, i = {}, 0
    while i < len(num) and num[i]:
        added, deleted, path = num[i].split(b"\t", 2)
        i += 1
        if not path:  # rename: the old and the new path follow
            path = num[i + 1]
            i += 2
        stats[_path(path)] = (added.decode(), deleted.decode())
    out, i = [], 0
    while i < len(raw) and raw[i]:
        old_mode, new_mode, old_blob, new_blob, status = raw[i].decode()[1:].split(" ")
        i += 1
        first = _path(raw[i])
        i += 1
        old_path = None
        if status[0] in "RC":
            old_path, first = first, _path(raw[i])
            i += 1
        c = {"status": status, "old_mode": old_mode, "new_mode": new_mode, "old_blob": old_blob,
             "new_blob": new_blob, "path": first, "old_path": old_path}
        c["key"] = change_key(c)
        out.append(c)
    # binary is what hctrl itself finds, not what git's attributes (`-diff`, `binary`) say: those must not let a
    # change pass unread
    def blobs_of(c):  # a gitlink (160000) is a commit of another repository, not a blob here
        return [b for b, mode in ((c["old_blob"], c["old_mode"]), (c["new_blob"], c["new_mode"]))
                if mode != "160000" and b.strip("0")]
    nul, scripts = _scan(root, sorted({b for c in out for b in blobs_of(c)}), env)
    for c in out:
        # a NUL makes a file binary (images, data), but not a source file: one NUL in a comment must not hide it
        source = any(is_source(p) for p in (c["old_path"], c["path"]) if p) or any(b in scripts for b in blobs_of(c))
        c["binary"] = not source and any(b in nul for b in blobs_of(c))
        added, deleted = stats.get(c["path"], ("0", "0"))
        if c["binary"]:
            c["added"], c["deleted"] = 0, 0
        elif added == "-":
            c["added"], c["deleted"] = _count_lines(diff_bytes(root, store, base, tree, c))
        else:
            c["added"], c["deleted"] = int(added), int(deleted)
    return out


def ignored(path: str, patterns) -> bool:
    name = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(path if "/" in p else name, p) for p in patterns)


def needs_reading(c: dict, patterns) -> str | None:
    """None: the text must be read. Otherwise why being in the list counts as having seen it."""
    if ignored(c["path"], patterns) and (not c["old_path"] or ignored(c["old_path"], patterns)):
        return "제외"
    if c["binary"]:
        return "바이너리"
    if c["old_blob"] == c["new_blob"]:
        return "rename만" if c["old_path"] else "mode만"
    return None


def diff_bytes(root, store: Path, base: str, tree: str, c: dict) -> bytes:
    paths = [p for p in (c["old_path"], c["path"]) if p]
    return git(root, "--literal-pathspecs", *_DIFF, "--no-color", "--text", base, tree, "--", *paths,
               env=snapshot_env(root, store))


def paginate(text: str, max_lines: int = PAGE_LINES, max_bytes: int = PAGE_BYTES) -> list[str]:
    """Whole lines per page; a line over max_bytes is cut by bytes (not inside a character)."""
    pieces = []
    for line in re.findall(r"[^\n]*\n|[^\n]+\Z", text):
        b = line.encode()
        while len(b) > max_bytes:
            cut = max_bytes
            while cut and (b[cut] & 0xC0) == 0x80:
                cut -= 1
            pieces.append(b[:cut].decode())
            b = b[cut:]
        pieces.append(b.decode())
    pages, buf, size = [], [], 0
    for p in pieces:
        n = len(p.encode())
        if buf and (len(buf) >= max_lines or size + n > max_bytes):
            pages.append("".join(buf))
            buf, size = [], 0
        buf.append(p)
        size += n
    if buf:
        pages.append("".join(buf))
    return pages or [""]


def mark_seen(seen: dict, key: str, page: int, pages: int) -> bool:
    """True: the page is read for the first time."""
    rec = seen.setdefault(key, {"pages": [], "total": pages})
    if rec["total"] != pages:
        rec.update(pages=[], total=pages)
    if page in rec["pages"]:
        return False
    rec["pages"] = sorted([*rec["pages"], page])
    return True


def is_seen(seen: dict, key: str) -> bool:
    rec = seen.get(key)
    return bool(rec) and len(rec["pages"]) >= rec["total"]


def unseen(changes_: list[dict], seen: dict, patterns) -> list[dict]:
    return [c for c in changes_ if needs_reading(c, patterns) is None and not is_seen(seen, c["key"])]
