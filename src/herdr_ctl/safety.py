"""One judgement for dangerous and protected tool calls, shared by every CLI (docs/hctrl_nonstop.md §3.3, §3.4).

Two layers, kept apart so each can be tested alone:

- **parsing** (``parse``): pure string -> the commands a shell would run, their redirections, and why a part
  cannot be told (``unknown``). Comments, heredoc bodies and quoted text are data, never commands.
- **judgement** (``judge``, ``judge_tool``, ``is_read_only``): reads external state (git, the file system) with
  a timeout; whatever cannot be read is judged on the safe side.

The result is a ``Verdict``: ``allow`` (looked dangerous, is harmless), ``refuse`` (turned down with what to do
instead), ``hold`` (turned down and left for the user) or ``pass`` (not this module's business). Command rules
only prevent accidents; they are not a security boundary (§5).
"""
from __future__ import annotations

import itertools
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from .project import state_home

ALLOW, REFUSE, HOLD, PASS = "allow", "refuse", "hold", "pass"

GIT_TIMEOUT_S = 5.0
MAX_COMMAND_CHARS = 100_000
MAX_DEPTH = 4

ENV_EXAMPLES = (".env.example", ".env.sample", ".env.template")
# folders a tool can rebuild (user decision A1)
REGENERABLE = frozenset(("node_modules", "build", "dist", "__pycache__", ".venv", "target", ".pytest_cache",
                         ".mypy_cache", ".ruff_cache", ".tox"))
BUILTIN_DEPLOY = ("npm publish", "yarn publish", "pnpm publish", "docker push", "docker compose push",
                  "gh release create", "gh release upload", "gh release edit", "gh release delete", "twine upload",
                  "cargo publish", "gem push", "release-it", "semantic-release")
# the release tools are also known behind a package runner (`yarn release-it`, `npx semantic-release`)
_RELEASE_TOOLS = ("release-it", "semantic-release")
_RUNNERS = ("npx", "yarn", "pnpm", "npm", "bunx")
_RUNNER_WORDS = ("exec", "run", "dlx", "x")
_RUNNER_VALUE = ("-p", "--package", "-c", "--call", "-C", "--cwd", "--dir", "--prefix", "-w", "--workspace", "-F",
                 "--filter")
_RUNNER_PLAIN = ("--yes", "-y", "--no-install", "--no", "--")  # options that change neither what runs nor where
# runs of a release tool that only tell what it would do
_CHANGES_NOTHING = frozenset(("--release-version", "--changelog", "--dry-run", "--dry-run=true", "--help", "--version"))
_DRY_RUN_OFF = frozenset(("--no-dry-run", "--dry-run=false", "--dryRun=false", "--no-dryRun"))

# ------------------------------------------------------------------ candidates
# The single source of the coarse net: claude's prefilter regex and opencode's ask patterns are made from it.
# A command without any of these never reaches the judgement, so every rule below must be covered here.
_EDGE_L = r"(^|[^A-Za-z0-9_]|\\[ntr])"  # the prefilter may see raw JSON, where a newline is the two characters \n
_EDGE_R = r"([^A-Za-z0-9_]|$)"
# (word, opencode shell pattern, regex that is valid for both `grep -E` and `re`)
CANDIDATES = (
    ("push", "*push*", "push"),
    ("reset", "*reset*", "reset"),
    ("rm", "*rm *", _EDGE_L + "rm" + _EDGE_R),
    ("unlink", "*unlink*", "unlink"),
    ("shred", "*shred*", "shred"),
    ("truncate", "*truncate*", "truncate"),
    ("rmdir", "*rmdir*", "rmdir"),
    ("clean", "*clean*", "clean"),
    ("restore", "*restore*", "restore"),
    ("checkout", "*checkout*", "checkout"),
    ("switch", "*switch*", "switch"),
    ("stash", "*stash*", "stash"),
    ("branch", "*branch*", "branch"),
    ("worktree", "*worktree*", "worktree"),
    ("-delete", "*-delete*", "-delete"),
    ("-exec", "*-exec*", "-exec"),
    ("herdr", "*herdr*", "herdr"),
    (".env", "*.env*", r"\.env"),
    (".claude", "*.claude*", r"\.claude"),
    (".herdr-flow/config.yaml", "*.herdr-flow/config.yaml*", r"\.herdr-flow/config\.yaml"),
    ("hctrl _", "*hctrl* _*", r"""hctrl.*[ '"]_[a-z]"""),  # hctrl's own hook commands
    ("HERDR_PANE_ID", "*HERDR_PANE_ID*", "HERDR_PANE_ID"),  # hctrl tells who calls it by the pane
    ("OPENCODE_SESSION_ID", "*OPENCODE_SESSION_ID*", "OPENCODE_SESSION_ID"),  # ...and in opencode 2.x by the session
)


def deploy_commands(user=()) -> list[str]:
    """Built-in deploy commands plus the user's (`deploy_commands` in config.yaml), without repeats."""
    return list(dict.fromkeys([*BUILTIN_DEPLOY, *(c for c in user if c and c.strip())]))


def _deploy_words(command: str) -> list[str]:
    words = command.split()
    return [os.path.basename(words[0]) or words[0], *words[1:]] if words else []


def _ere_escape(text: str) -> str:
    return re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", text)


def candidate_regex(user_deploy=()) -> str:
    """One extended regex matching any candidate (claude prefilter and its shell fallback)."""
    parts = [rx for _, _, rx in CANDIDATES]
    parts += [".*".join(_ere_escape(w) for w in _deploy_words(c)) for c in deploy_commands(user_deploy)]
    return "|".join(parts)


def opencode_shell_patterns(user_deploy=()) -> list[str]:
    """opencode 2.x `shell ... ask` resources for auto/bypass sessions."""
    out = [pat for _, pat, _ in CANDIDATES]
    out += ["*" + "*".join(_deploy_words(c)) + "*" for c in deploy_commands(user_deploy)]
    return list(dict.fromkeys(out))


def opencode_edit_patterns(secure_dir: str) -> list[str]:
    """opencode 2.x `edit ... ask` resources: hctrl's and claude's settings and state."""
    out = ["*.herdr-flow/config.yaml", "*.claude/settings*", "*herdr_ctl/*"]
    return out + ([f"{secure_dir}/*"] if secure_dir else [])


# matcher of claude's PreToolUse hook
CLAUDE_TOOLS = "Bash|Read|Grep|Glob|Edit|Write|MultiEdit|NotebookEdit|Monitor"  # Monitor runs a shell command too

# opencode 2.x read-only allow list and the exclusions put after it (§3.3, the readonly orchestrator's rules)
_GIT_READ = ("status", "log", "diff", "show", "rev-parse", "ls-files", "blame", "describe", "config --get")
_GIT_QUERY = ("branch", "branch --list*", "branch -a", "branch -r", "branch -v", "branch --show-current",
              "remote", "remote -v", "remote show *")
_FILE_READ = ("ls", "tree", "find", "grep", "rg", "cat", "head", "tail", "wc", "file", "stat", "diff", "sort",
              "uniq", "cut", "pwd", "date", "uname", "whoami", "which", "df", "du", "ps")
READ_ALLOW_PATTERNS = tuple([p for s in _GIT_READ for p in (f"git {s}", f"git {s} *")]
                            + [f"git {s}" for s in _GIT_QUERY]
                            + [p for c in _FILE_READ for p in (c, f"{c} *")])
READ_EXCLUDE_PATTERNS = ("*>*", "*--output*", "*--ext-diff*", "*-exec*", "*-ok*", "*-delete*", "*-fprint*",
                         "*-fls*", "sort *-o*", "sort *--output*", "sed *", "*.env*", "tail *-f*",
                         "tail *-F*", "*--pre*", "*--textconv*")


# ------------------------------------------------------------------ messages
MSG_ENV = ("[hctrl 거절] `.env`는 읽지 않습니다. 필요한 변수가 이미 환경에 있는지 이름만 확인하세요"
           "(예: `[ -n \"$GITHUB_TOKEN\" ] && echo 있음`). 있으면 `.env` 없이 실행하세요. 사용자가 push·배포를 시켰고 "
           "변수가 없으면 `set -a && . ./.env && set +a && <push·배포 명령>`만 한 줄로 실행할 수 있습니다. 필요한 변수 "
           "이름은 `.env.example`이나 문서를 보세요. 값이 꼭 필요하면 결과 파일에 이유를 적고 다른 일을 계속하세요.")
MSG_CONFIG = ("[hctrl 거절] hctrl·claude의 설정과 상태 파일은 agent가 고치지 않습니다: {what}. "
              "필요한 설정 변경은 결과 파일에 적어 사용자에게 알리고 다른 일을 계속하세요.")
MSG_HERDR = ("[hctrl 거절] `herdr`를 직접 부르지 않습니다. `hctrl` 명령(hctrl status, hctrl send, hctrl wait)을 "
             "쓰세요.")
MSG_INTERNAL = ("[hctrl 거절] `hctrl _…`는 hctrl의 훅이 부르는 내부 명령입니다. agent는 실행하지 않습니다.")
MSG_PANE = ("[hctrl 거절] `HERDR_PANE_ID`·`OPENCODE_SESSION_ID`를 바꾸거나 지운 채 `hctrl`을 부르지 않습니다. 그대로 `hctrl …`을 실행하세요.")
MSG_UNSURE = ("[hctrl 거절] 삭제·되돌리기 대상을 확정할 수 없습니다: {why}. 와일드카드·변수·`cd`·`find -delete`를 "
              "쓰지 말고, `ls`로 이름을 확인한 뒤 `rm 폴더/파일1 폴더/파일2`처럼 작업 폴더 기준 경로를 하나하나 "
              "적어 따로 실행하세요.")
MSG_ABSOLUTE = ("[hctrl 거절] 명령이 실행될 폴더를 확인할 수 없습니다. `rm /절대/경로/파일`처럼 절대 경로로 "
                "다시 실행하세요.")
# a readonly orchestrator (claude, opencode 2.x)
MSG_READONLY = ("[hctrl 자동 거절] orchestrator(readonly)는 이 명령을 직접 실행하지 않습니다. 파일 수정·실행은 작업 "
                "agent에게 `hctrl send <agent> \"...\"`로 맡기고, 파일은 Read 도구로 읽으세요. 직접 승인하며 쓰려면 "
                "사용자가 `permission: ask`로 바꿔야 합니다.")
MSG_AUTO_ALONE = ("[hctrl 거절] `hctrl auto on`은 사용자 확인을 받는 명령이라 다른 명령과 함께 실행하지 않습니다. "
                  "`hctrl auto on …` 한 줄만 따로 실행하세요.")
MSG_HCTRL_LITERAL = ("[hctrl 거절] `hctrl` 명령은 하위 명령과 인자를 변수·`{}`·와일드카드 없이 그대로 적어 실행하세요. "
                     "글자 그대로의 `{}`·`*`는 따옴표로 감쌉니다.")
MSG_MODE_TOOL = ("[hctrl 거절] orchestrator(readonly)는 모드를 바꾸거나 worktree를 만드는 도구를 쓰지 않습니다. "
                 "계획은 답변에 적고, 실행은 작업 agent에게 `hctrl send <agent> \"...\"`로 맡기세요.")
MSG_DIALOG = ("[hctrl 거절] 사용자 승인이 필요한 요청은 실행하지 않습니다. 같은 요청을 되풀이하지 말고, 작업 agent에게 "
              "맡기거나 다른 방법으로 하세요. 사용자만 정할 수 있는 일이면 AskUserQuestion으로 물으세요.")
# hold.refusal adds the hold-list id and what to write in the result file
MSG_HOLD = ("[hctrl 보류] {why}. 이 명령은 실행하지 않고 사용자에게 남깁니다. 같은 명령을 다시 시도하거나 "
            "다른 방법으로 우회하지 말고 남은 일을 계속하세요.")
MSG_ORCH = ("[hctrl 거절] orchestrator는 push·배포·삭제 같은 위험 명령을 직접 실행하지 않습니다: {what}. "
            "`hctrl send <작업 agent> \"<할 일>\"`로 작업 agent에게 맡기세요.")


@dataclass
class Verdict:
    kind: str  # allow | refuse | hold | pass
    reason: str = ""
    message: str = ""  # what the agent is told (refuse, hold)
    matched: str = ""  # the command or path that was caught
    category: str = ""  # env config herdr unsure delete git push force-push deploy unknown orchestrator


def _not_explicit(kind: str) -> bool:
    return False


@dataclass
class Scope:
    """What the caller knows about the agent and its request."""
    work_dir: str  # the agent's own folder (up.member_cwd); deletions are judged against it
    cwd: str | None = None  # where the command runs; None: could not be told
    secure_dir: str = ""
    state_home: str = field(default_factory=lambda: str(state_home()))
    orchestrator: bool = False
    has_workers: bool = True  # (orchestrator only) its tab has work agents
    deploy: tuple = ()  # the user's deploy_commands
    deny: tuple = ()  # unattended_policy.deny in force
    explicit: Callable[[str], bool] = _not_explicit  # "push" | "deploy" | "deploy-push": did the user ask (§3.6)


# =================================================================== parsing
class _Unparsable(Exception):
    pass


@dataclass
class Word:
    value: str
    quoted: bool = False
    dynamic: bool = False  # holds a variable or a substitution
    glob: bool = False  # holds an unquoted wildcard or brace list


@dataclass
class Cmd:
    """One simple command as written."""
    words: list
    redirects: list  # (operator, Word)
    stdin: list  # heredoc bodies and here-strings
    piped: bool  # reads from a pipe
    shell: tuple  # ids of the enclosing subshells / substitutions


class _Lexer:
    def __init__(self, text: str, out: list, shell: tuple = (), depth: int = 0, ids: list | None = None):
        if depth > MAX_DEPTH:
            raise _Unparsable("중첩이 너무 깊습니다")
        self.s, self.i, self.n = text, 0, len(text)
        self.out, self.shell, self.depth = out, shell, depth
        self.ids = ids if ids is not None else [0]

    def peek(self, k: int = 0) -> str:
        return self.s[self.i + k] if self.i + k < self.n else ""

    def child_shell(self) -> tuple:
        self.ids[0] += 1
        return self.shell + (self.ids[0],)

    def sub_text(self, text: str) -> None:
        _Lexer(text, self.out, self.child_shell(), self.depth + 1, self.ids).run()

    def sub_here(self) -> None:
        """A `(`-opened list at the current position, up to its `)`."""
        sub = _Lexer(self.s, self.out, self.child_shell(), self.depth + 1, self.ids)
        sub.i = self.i
        sub.run(until_paren=True)
        self.i = sub.i

    def embedded(self, text: str) -> None:
        """Substitutions inside data that the shell still expands (unquoted heredoc, `[[ ]]`)."""
        sub = _Lexer(text, self.out, self.shell, self.depth, self.ids)
        dummy = Word("")
        while sub.i < sub.n:
            c = sub.peek()
            if c == "\\":
                sub.i += 2
            elif c == "$":
                sub.dollar(dummy, [])
            elif c == "`":
                sub.backtick(dummy)
            else:
                sub.i += 1

    # ------------------------------------------------------------- words
    def dollar(self, word: Word, buf: list) -> None:
        nxt = self.peek(1)
        start = self.i
        if nxt == "(" and self.peek(2) == "(":
            end = self.s.find("))", self.i + 3)
            if end < 0:
                raise _Unparsable("산술식이 닫히지 않았습니다")
            self.i = end + 2
        elif nxt == "(":
            self.i += 2
            self.sub_here()
        elif nxt == "{":
            depth, j = 1, self.i + 2
            while j < self.n and depth:
                depth += {"{": 1, "}": -1}.get(self.s[j], 0)
                j += 1
            if depth:
                raise _Unparsable("`${`가 닫히지 않았습니다")
            self.embedded(self.s[self.i + 2:j - 1])
            self.i = j
        else:
            m = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])").match(self.s, self.i)
            if not m:
                buf.append("$")
                self.i += 1
                return
            self.i = m.end()
        word.dynamic = True
        buf.append(self.s[start:self.i])

    def backtick(self, word: Word) -> None:
        j = self.i + 1
        while j < self.n and self.s[j] != "`":
            j += 2 if self.s[j] == "\\" else 1
        if j >= self.n:
            raise _Unparsable("백틱이 닫히지 않았습니다")
        self.sub_text(self.s[self.i + 1:j].replace("\\`", "`"))
        self.i = j + 1
        word.dynamic = True

    def single(self) -> str:
        j = self.s.find("'", self.i + 1)
        if j < 0:
            raise _Unparsable("따옴표가 닫히지 않았습니다")
        out, self.i = self.s[self.i + 1:j], j + 1
        return out

    def word(self) -> Word:
        word, buf = Word(""), []
        braces = 0
        while self.i < self.n:
            c = self.peek()
            if c in " \t\r\n;&|<>()":
                break
            if c == "\\":
                if self.peek(1) != "\n":
                    buf.append(self.peek(1))
                    word.quoted = True
                self.i += 2
            elif c == "'":
                buf.append(self.single())
                word.quoted = True
            elif c == "$" and self.peek(1) == "'":
                j = self.i + 2
                while j < self.n and self.s[j] != "'":
                    j += 2 if self.s[j] == "\\" else 1
                if j >= self.n:
                    raise _Unparsable("따옴표가 닫히지 않았습니다")
                raw = self.s[self.i + 2:j]
                buf.append(re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), raw))
                self.i, word.quoted = j + 1, True
            elif c == '"':
                self.i += 1
                word.quoted = True
                while self.i < self.n and self.peek() != '"':
                    d = self.peek()
                    if d == "\\" and self.peek(1) in '$`"\\\n':
                        if self.peek(1) != "\n":
                            buf.append(self.peek(1))
                        self.i += 2
                    elif d == "$":
                        self.dollar(word, buf)
                    elif d == "`":
                        self.backtick(word)
                        buf.append("`…`")
                    else:
                        buf.append(d)
                        self.i += 1
                if self.i >= self.n:
                    raise _Unparsable("따옴표가 닫히지 않았습니다")
                self.i += 1
            elif c == "$":
                self.dollar(word, buf)
            elif c == "`":
                self.backtick(word)
                buf.append("`…`")
            else:
                if c in "*?[":
                    word.glob = True
                elif c == "{":
                    braces += 1
                elif c in ",." and braces and re.match(r"[^\s{}]*\}", self.s[self.i:]):
                    word.glob = True
                buf.append(c)
                self.i += 1
        word.value = "".join(buf)
        if word.value == "[":
            word.glob = False
        return word

    # ------------------------------------------------------------- lists
    def run(self, until_paren: bool = False) -> None:
        cur = Cmd([], [], [], False, self.shell)
        heredocs: list = []  # (delimiter, strip tabs, quoted, command)
        opened: list = []  # outer subshell tuples of `(` groups at this level

        def end(piped: bool = False):
            nonlocal cur
            if cur.words or cur.redirects:
                self.out.append(cur)
            cur = Cmd([], [], [], piped, self.shell)

        while self.i < self.n:
            c, two = self.peek(), self.s[self.i:self.i + 2]
            if c in " \t\r":
                self.i += 1
            elif two == "\\\n":
                self.i += 2
            elif c == "#":
                j = self.s.find("\n", self.i)
                self.i = self.n if j < 0 else j
            elif c == "\n":
                self.i += 1
                for delim, strip, quoted, cmd in heredocs:
                    body = []
                    while self.i < self.n:
                        j = self.s.find("\n", self.i)
                        j = self.n if j < 0 else j
                        line, self.i = self.s[self.i:j], j + 1
                        if (line.lstrip("\t") if strip else line) == delim:
                            break
                        body.append(line)
                    cmd.stdin.append("\n".join(body))
                    if not quoted:
                        self.embedded("\n".join(body))
                heredocs = []
                end()
            elif two in ("&&", "||", ";;"):
                self.i += 2
                end()
            elif two == "|&" or (c == "|"):
                self.i += 2 if two == "|&" else 1
                end(piped=True)
            elif c == ";" or (c == "&" and self.peek(1) != ">"):
                self.i += 1
                end()
            elif two == "((" and not cur.words:
                j = self.s.find("))", self.i + 2)
                if j < 0:
                    raise _Unparsable("`((`가 닫히지 않았습니다")
                self.i = j + 2
            elif c == "(":
                self.i += 1
                piped = cur.piped
                end()
                opened.append(self.shell)
                self.shell = self.child_shell()
                cur = Cmd([], [], [], piped, self.shell)
            elif c == ")":
                self.i += 1
                end()
                if opened:
                    self.shell = opened.pop()
                    cur.shell = self.shell
                elif until_paren:
                    return
            elif c in "<>" and self.peek(1) == "(":
                self.i += 2
                self.sub_here()
                cur.words.append(Word("<(…)", dynamic=True))
            elif c in "<>" or two == "&>":
                m = re.compile(r"<<<|<<-|<<|<>|<&|<|&>>|&>|>>|>&|>\||>").match(self.s, self.i)
                op, self.i = m[0], m.end()
                while self.peek() in (" ", "\t"):
                    self.i += 1
                target = self.word()
                if op in ("<<", "<<-"):
                    heredocs.append((target.value, op == "<<-", target.quoted, cur))
                elif op == "<<<":
                    cur.stdin.append(target.value)
                else:
                    cur.redirects.append((op, target))
            else:
                word = self.word()
                if word.value.isdigit() and not word.quoted and self.peek() and self.peek() in "<>":
                    continue  # the fd of a redirection
                if word.value == "[[" and not cur.words:
                    j = self.s.find("]]", self.i)
                    if j < 0:
                        raise _Unparsable("`[[`가 닫히지 않았습니다")
                    self.embedded(self.s[self.i:j])
                    self.i = j + 2
                cur.words.append(word)
        if until_paren:
            raise _Unparsable("괄호가 닫히지 않았습니다")
        for _, _, _, cmd in heredocs:
            cmd.stdin.append("")
        end()


@dataclass
class Call:
    """A command after wrappers, assignments, paths and `bash -c` are peeled off."""
    name: str  # base name of the program; "" when only redirections
    args: list  # Words
    redirects: list
    shell: tuple
    from_pipe: bool = False  # its arguments arrive from a pipe or another program (xargs, find -exec)
    moved: bool = False  # runs somewhere else than the caller's cwd in a way that cannot be told (env -C)
    wrapped: bool = False  # written with a wrapper, a path, an assignment or a shell around it
    head: str = ""  # the program as written
    peeled: bool = False  # a wrapper, an assignment or a shell was taken off (a path alone does not count)


@dataclass
class Parsed:
    calls: list
    unknown: list  # (reason, the text of the part that cannot be told)
    shells: bool = False  # a shell interpreter is called
    assigned: list = field(default_factory=list)  # values given to variables: a later `$x` may be any of them
    feed: str = ""  # the commands piped into the one being expanded
    piped: bool = False  # something is piped into something
    stdin: bool = False  # a heredoc or here-string


_SHELLS = ("bash", "sh", "dash", "zsh", "ksh")
_KEYWORDS = ("if", "then", "else", "elif", "fi", "while", "until", "do", "done", "{", "}", "!", "coproc",
             "esac", "in")
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
# wrapper -> options that take the next word as their value
_WRAPPERS = {"env": ("-u", "-C", "-S", "--unset", "--chdir"), "command": (), "builtin": (), "nohup": (),
             "sudo": ("-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "--user", "--group", "--chdir"),
             "doas": ("-u", "-C"), "time": ("-f", "-o"), "nice": ("-n", "--adjustment"), "setsid": (),
             "stdbuf": ("-i", "-o", "-e"), "ionice": ("-c", "-n", "-p"), "timeout": ("-s", "-k", "--signal",
             "--kill-after"), "exec": ("-a",), "xargs": ("-I", "-n", "-P", "-d", "-a", "-E", "-L", "-s")}
_MOVES = {"env": ("-C", "--chdir"), "sudo": ("-D", "--chdir")}


def _expand(words: list, cmd: Cmd, parsed: Parsed, depth: int, from_pipe: bool = False, moved: bool = False,
            wrapped: bool = False):
    words = list(words)
    if depth > MAX_DEPTH:
        parsed.unknown.append(("중첩이 너무 깊습니다", _text(words)))
        return
    while words and not words[0].quoted and words[0].value in _KEYWORDS:
        words.pop(0)
    if words and words[0].value == "function":
        words = words[2:]
    if words and words[0].value in ("for", "select", "case"):
        parsed.assigned += [w.value for w in words[1:]]
        words = []  # the words are data; the body comes as later commands
    while words and _ASSIGN_RE.match(words[0].value):
        parsed.assigned.append(words.pop(0).value.split("=", 1)[1])
        wrapped = True
    if not words:
        if cmd.redirects:
            parsed.calls.append(Call("", [], cmd.redirects, cmd.shell, from_pipe, moved))
        return
    peeled = wrapped
    head = words.pop(0)
    name = os.path.basename(head.value) or head.value
    # `$VENV/bin/python`: the program is told by the literal last part of its path
    if head.dynamic and (head.glob or "/" not in head.value or not re.fullmatch(r"[A-Za-z0-9_.+-]+", name)):
        parsed.unknown.append(("명령 이름이 변수나 치환으로 만들어집니다", _text([head, *words])))
        return
    wrapped = wrapped or name != head.value

    if name in _WRAPPERS:
        takes = _WRAPPERS[name]
        while words and (words[0].value.startswith("-") or (name == "env" and _ASSIGN_RE.match(words[0].value))):
            opt = words.pop(0).value
            if opt == "--":
                break
            if name == "command" and opt in ("-v", "-V"):
                return  # only asks where a command is
            if opt.split("=")[0] in _MOVES.get(name, ()):
                moved = True
            if name == "env" and opt == "-S":
                parsed.unknown.append(("env -S 문자열", _text(words)))
            if opt in takes and words:
                words.pop(0)
        if name == "timeout" and words:
            words.pop(0)  # the duration
        if name == "xargs":
            from_pipe = True
            if not words:
                return
        if words:
            _expand(words, cmd, parsed, depth, from_pipe, moved, True)
        elif cmd.redirects:
            parsed.calls.append(Call("", [], cmd.redirects, cmd.shell, from_pipe, moved))
        return

    if name in _SHELLS:
        parsed.shells = True
        _expand_shell(words, cmd, parsed, depth, from_pipe, moved)
        return

    parsed.calls.append(Call(name, words, cmd.redirects, cmd.shell, from_pipe, moved, wrapped, head.value, peeled))

    if name in ("export", "declare", "local", "readonly", "typeset"):
        parsed.assigned += [w.value.split("=", 1)[1] for w in words if "=" in w.value]

    if name == "eval":
        parsed.unknown.append(("eval", _text(words)))
        _parse_into(" ".join(w.value for w in words), parsed, depth + 1, cmd.shell)
    elif name == "find":
        i = 0
        while i < len(words):
            if words[i].value in ("-exec", "-execdir", "-ok", "-okdir"):
                j = i + 1
                while j < len(words) and words[j].value not in (";", "+"):
                    j += 1
                inner = [Word(w.value, w.quoted, True) if "{}" in w.value else w for w in words[i + 1:j]]
                _expand(inner, Cmd(inner, [], [], False, cmd.shell), parsed, depth + 1, True, moved, True)
                i = j
            i += 1


def _expand_shell(words: list, cmd: Cmd, parsed: Parsed, depth: int, from_pipe: bool, moved: bool):
    """`bash -c '…'` and a heredoc script are read by the same rules; `bash file.sh` is that script's call."""
    i, inline = 0, False
    while i < len(words) and words[i].value.startswith(("-", "+")) and len(words[i].value) > 1:
        opt = words[i].value
        i += 1
        if opt == "--":
            break
        if not opt.startswith("--") and "c" in opt:
            inline = True
        if opt in ("-o", "+o", "-O", "+O"):
            i += 1
    rest = words[i:]
    if inline:
        if not rest:
            return
        if rest[0].dynamic:
            parsed.unknown.append(("`-c`의 문자열이 변수나 치환으로 만들어집니다", rest[0].value))
        _parse_into(rest[0].value, parsed, depth + 1, cmd.shell + (-depth - 1,))
    elif rest:
        _expand([Word(rest[0].value, rest[0].quoted, rest[0].dynamic), *rest[1:]], cmd, parsed, depth + 1,
                from_pipe, moved)
    elif cmd.stdin:
        for body in cmd.stdin:
            _parse_into(body, parsed, depth + 1, cmd.shell + (-depth - 1,))
    elif cmd.piped:
        parsed.unknown.append(("파이프로 받은 내용을 셸이 실행합니다", parsed.feed))


def _text(words: list) -> str:
    return " ".join(w.value for w in words)


def _parse_into(text: str, parsed: Parsed, depth: int, shell: tuple = ()):
    if len(text) > MAX_COMMAND_CHARS:
        parsed.unknown.append(("명령이 너무 깁니다", text))
        return
    cmds: list = []
    try:
        _Lexer(text, cmds, shell, depth).run()
    except (_Unparsable, RecursionError) as e:
        parsed.unknown.append((str(e) or "해석할 수 없습니다", text))
    chain: list = []
    parsed.piped = parsed.piped or any(c.piped for c in cmds)
    parsed.stdin = parsed.stdin or any(c.stdin for c in cmds)
    for cmd in cmds:  # what was read before a parse error is still judged
        chain = chain if cmd.piped else []
        parsed.feed = " ".join(chain)
        _expand(cmd.words, cmd, parsed, depth)
        chain.append(_text(cmd.words))


def parse(command: str) -> Parsed:
    """The commands `command` would run. Pure: no file or git access."""
    parsed = Parsed([], [])
    _parse_into(command, parsed, 0)
    return parsed


@dataclass
class Git:
    sub: str
    args: list  # Words after the subcommand
    dirs: list  # -C values
    elsewhere: bool = False  # --git-dir / --work-tree
    unknown: str = ""


def parse_git(args: list) -> Git:
    dirs, elsewhere, i, unknown = [], False, 0, ""
    while i < len(args) and args[i].value.startswith("-"):
        opt = args[i].value
        nxt = args[i + 1] if i + 1 < len(args) else Word("")
        if opt == "-C":
            dirs.append(nxt)
            i += 1
        elif opt in ("-c", "--config-env"):
            if nxt.value.startswith("alias."):
                unknown = "git alias를 -c로 만듭니다"
            i += 1
        elif opt.startswith(("--git-dir", "--work-tree")):
            elsewhere = True
            if "=" not in opt:
                i += 1
        elif opt == "--namespace":
            i += 1
        i += 1
    if i >= len(args):
        return Git("", [], dirs, elsewhere, unknown)
    if args[i].dynamic:
        unknown = "git 하위 명령이 변수나 치환으로 만들어집니다"
    return Git(args[i].value, args[i + 1:], dirs, elsewhere, unknown)


def _risky_word(text: str, deploy=()) -> bool:
    """Does a part that cannot be told name something dangerous? Whole words only: a path that merely holds
    `branch` or `herdr` is not one (`.env` and hctrl's own settings are paths, so those count as paths)."""
    tokens = [t for t in re.split(r"[\s;&|()<>'\"`=\\{}]+", text) if t]
    plain = {t for t in tokens if "/" not in t}
    if plain & {w for w, _, _ in CANDIDATES}:
        return True
    if any(os.path.basename(t).startswith(".env") or ".claude" in t or ".herdr-flow/config.yaml" in t for t in tokens):
        return True
    for command in deploy_commands(deploy):
        words = _deploy_words(command)
        if any(tokens[i:i + len(words)] == words for i in range(len(tokens))):
            return True
    return False


def _release_call(argv: list) -> tuple | None:
    """(tool, its arguments, the arguments that reach it as options, is the runner plain) when `argv` runs a release
    tool, directly or through a package runner; None otherwise."""
    def base(word: str) -> str:
        return os.path.basename(word).split("@")[0]

    if not argv:
        return None
    i, plain, dashed, runner = 0, True, False, ""
    if argv[0] in _RUNNERS:
        runner, i = argv[0], 1
        while i < len(argv):
            w = argv[i]
            if w in _RUNNER_WORDS:
                i += 1
            elif w.startswith("-"):
                dashed = dashed or w == "--"
                plain = plain and w in _RUNNER_PLAIN
                i += 2 if w in _RUNNER_VALUE else 1
            else:
                break
    if i >= len(argv) or base(argv[i]) not in _RELEASE_TOOLS:
        return None
    rest = argv[i + 1:]
    if runner == "npm" and not dashed:  # npm keeps the options before `--` for itself
        options = rest[rest.index("--") + 1:] if "--" in rest else []
    else:
        options = rest[:rest.index("--")] if "--" in rest else rest
    return base(argv[i]), rest, options, plain


def _only_tells(options: list) -> bool:
    off = _DRY_RUN_OFF & set(options) or ("--dry-run", "false") in itertools.pairwise(options)
    return bool(_CHANGES_NOTHING & set(options)) and not off


# What a loading line may give a release tool: many of its options take a shell command as their value
# (`--git.changelog`, `--github.releaseNotes`, `--hooks.*`), so only switches, versions and a few plain values.
_SWITCH_RE = re.compile(r"-d|--|--[A-Za-z][\w-]*(?:\.[\w-]+)*(?:=(?:true|false))?")
_VALUE_RE = re.compile(r"--(?:increment|preRelease|preReleaseId|npm\.tag|npm\.otp|branches)=[\w.-]+")
_VERSION_RE = re.compile(r"major|minor|patch|premajor|preminor|prepatch|prerelease|v?\d+\.\d+\.\d+(?:[-+][\w.-]+)?")
_TAKES_WORD = ("-i", "--increment", "--preRelease", "--preReleaseId")
_LOADS_CODE = ("--config", "--no-config", "--extends", "--plugins", "--hooks")
# options of the other deploy commands that name a program or a settings file that can
_RUNS_PROGRAM = ("--config", "--script-shell", "--node-options", "--userconfig", "--globalconfig", "--npmrc", "--shell",
                 "--exec", "--hook", "-Z")
_MAKE_VARIABLE_RE = re.compile(r"(?!SHELL=|MAKESHELL=|MAKEFLAGS=|MFLAGS=)[A-Z_][A-Z0-9_]*=.*")
# a file bash reads as assignments only: any other line runs, and its error message shows what is on it
_ENV_VALUE = r"""(?:'[^']*'|"(?:\\.|\$\{\w+\}|\$(?![({])|[^"\\`$])*"|\$\{\w+\}|\$(?![({'"])|\\.|[^\s;&|<>()`$'"\\])*"""
_ENV_LINE = rf"[ \t]*(?:(?:export[ \t]+)?[A-Za-z_]\w*={_ENV_VALUE})?[ \t]*(?:(?<![^ \t\n])#[^\n]*)?\r?"
_ENV_FILE_RE = re.compile(rf"{_ENV_LINE}(?:\n{_ENV_LINE})*")
MAX_ENV_BYTES = 64 * 1024


def _plain_release_args(args: list) -> bool:
    before = ""
    for a in args:
        if a.startswith(_LOADS_CODE):
            return False
        if not (_SWITCH_RE.fullmatch(a) or _VALUE_RE.fullmatch(a) or _VERSION_RE.fullmatch(a) or a == "-i"
                or (before in _TAKES_WORD and re.fullmatch(r"[\w.-]+", a))):
            return False
        before = a
    return True


def _only_assigns(path: str) -> bool:
    """May bash load this file without running or showing anything? A missing file loads nothing."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_ENV_BYTES + 1)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return len(data) <= MAX_ENV_BYTES and bool(_ENV_FILE_RE.fullmatch(data.decode(errors="replace")))


# ================================================================ path rules
def _abs(path: str, base: str) -> str:
    home = os.path.expanduser("~")
    path = re.sub(r"^(\$HOME|\$\{HOME\})(?=/|$)", home, os.path.expanduser(path))
    return os.path.normpath(os.path.join(base, path))


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def is_env_path(path: str, base: str) -> bool:
    """`.env` / `.env.<x>` (not the example files) by name, or an existing `*.env` file."""
    if not path or path == "-":
        return False
    full = _abs(path, base)
    for p in (full, os.path.realpath(full)):
        name = os.path.basename(p)
        if name in ENV_EXAMPLES:
            continue
        if name == ".env" or name.startswith((".env.", ".env*")):
            return True
        if name.endswith(".env") and os.path.isfile(p):
            return True
    return False


def protected_path(path: str, scope: Scope, base: str, removing: bool = False) -> bool:
    """hctrl's and claude's settings/state, which an agent may read but not write. `removing` also covers the
    `.herdr-flow` / `.claude` folders themselves; larger folders around them are left to the deletion rules."""
    full = _abs(path, base)
    homes = [p for p in (scope.secure_dir, scope.state_home) if p]
    for p in (full, os.path.realpath(full)):
        parts = p.split(os.sep)
        if parts[-2:] == [".herdr-flow", "config.yaml"]:
            return True
        if len(parts) > 1 and parts[-2] == ".claude" and parts[-1].startswith("settings"):
            return True
        if any(_within(p, os.path.abspath(h)) for h in homes):
            return True
        if removing and parts[-1] in (".herdr-flow", ".claude"):
            return True
    return False


# ================================================================= git state
def _git(folder: str, *args: str) -> tuple | None:
    """(exit code, stdout, stderr), or None when git could not be asked."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env.update(GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    try:
        p = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, errors="replace",
                           timeout=GIT_TIMEOUT_S, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.returncode, p.stdout, p.stderr


def dirty(folder: str, paths: list) -> str | None:
    """Why tracked files (under `paths`, or anywhere) would lose changes; None when nothing is uncommitted."""
    res = _git(folder, "status", "--porcelain", "--untracked-files=no", *(["--", *paths] if paths else []))
    if res is None or res[0] != 0:
        return "git 상태를 읽지 못했습니다"
    return "커밋하지 않은 수정이 있습니다" if res[1].strip() else None


def _holds_repo(folder: str) -> bool:
    for root, dirs, files in os.walk(folder):
        if ".git" in dirs or ".git" in files:
            return True
    return False


def _would_lose(status_z: str) -> bool:
    """`git status --porcelain -z --ignored`: anything tracked and changed, or untracked/ignored outside the
    regenerable folders (those are rebuilt, so what is in them does not count)."""
    for entry in filter(None, status_z.split("\0")):
        if entry[:2] not in ("??", "!!"):
            return True
        parts = entry[3:].rstrip("/").split("/")
        if not REGENERABLE.intersection(parts if entry.endswith("/") else parts[:-1]):
            return True
    return False


def deletion_risk(target: str, base: str, work_dir: str) -> str | None:
    """Why deleting `target` (as written, relative to `base`) could not be undone; None when it can (§3.4.6)."""
    full = _abs(target, base)
    if os.path.islink(full) and not target.endswith("/"):  # removing a link removes only the link
        full = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        link = True
    else:
        full = os.path.realpath(full)
        link = False
    work = os.path.realpath(work_dir)
    if full == os.sep:
        return "파일시스템 루트입니다"
    if full == work or not _within(full, work):
        return "작업 폴더 자체이거나 작업 폴더 밖입니다"
    rel = Path(os.path.relpath(full, work)).parts
    if ".git" in rel:
        return "git 저장소 내부입니다"
    if not os.path.lexists(full):
        return None
    isdir = os.path.isdir(full) and not link
    regen = any(part in REGENERABLE for part in (rel if isdir else rel[:-1]))
    if isdir:
        if os.path.lexists(os.path.join(full, ".git")) or (not regen and _holds_repo(full)):
            return "git 저장소를 품은 폴더입니다"
    parent, name = os.path.split(full)
    inside = _git(parent, "rev-parse", "--is-inside-work-tree")
    if inside is None:
        return "git 상태를 읽지 못했습니다"
    if inside[0] != 0:
        if regen and "not a git repository" in inside[2]:
            return None
        return "git이 추적하지 않아 되돌릴 수 없습니다"
    spec = f":(literal){name}"
    if regen:
        return dirty(parent, [spec])
    if isdir:
        res = _git(parent, "status", "--porcelain", "-z", "--ignored", "--untracked-files=all", "--", spec)
        if res is None or res[0] != 0:
            return "git 상태를 읽지 못했습니다"
        return "추적하지 않거나 수정된 파일이 있습니다" if _would_lose(res[1]) else None
    tracked = _git(parent, "ls-files", "--error-unmatch", "--", spec)
    if tracked is None:
        return "git 상태를 읽지 못했습니다"
    if tracked[0] != 0:
        return "git이 추적하지 않는 파일입니다"
    return dirty(parent, [spec])


# ================================================================= judgement
def _flags(args: list) -> tuple:
    """(short option letters, long options without value, the other words). `--` ends the options."""
    short, long, rest = set(), set(), []
    for i, w in enumerate(args):
        v = w.value
        if v == "--":
            rest += args[i + 1:]
            break
        if v.startswith("--"):
            long.add(v.split("=")[0])
        elif v.startswith("-") and len(v) > 1:
            short.update(v[1:])
        else:
            rest.append(w)
    return short, long, rest


class _Judge:
    def __init__(self, scope: Scope, command: str):
        self.scope, self.command = scope, command
        self.found: list = []  # Verdicts of rules that hit (allow: a rule looked and found it harmless)
        self.assigned: list = []  # the command's variable values
        self.moved: list = []  # subshells in which `cd` happened
        self.loading: set = set()  # ids of the calls that load `.env` for a push / deployment (not a read of it)

    # ---------------------------------------------------------- findings
    def refuse(self, category: str, message: str, reason: str, matched: str):
        self.found.append(Verdict(REFUSE, reason, message, matched, category))

    def hold(self, category: str, reason: str, matched: str):
        msg = MSG_HOLD.format(why=reason)
        self.found.append(Verdict(HOLD, reason, msg, matched, category))

    def harmless(self, category: str, matched: str):
        self.found.append(Verdict(ALLOW, "", "", matched, category))

    def unsure(self, why: str, matched: str, absolute: bool = False):
        msg = MSG_ABSOLUTE if absolute else MSG_UNSURE.format(why=why)
        self.refuse("unsure", msg, why, matched)

    # ------------------------------------------------------------- where
    def base(self) -> str:
        return self.scope.cwd or self.scope.work_dir

    def cd_before(self, call: Call) -> bool:
        return call.moved or any(call.shell[:len(s)] == s for s in self.moved)

    def targets_ok(self, call: Call, words: list, matched: str, folder: str | None) -> bool:
        """Can every target be told? Otherwise a refusal is recorded."""
        for w in words:
            if w.dynamic or w.glob or call.from_pipe:
                self.unsure("대상이 변수·와일드카드·파이프로 정해집니다", matched)
                return False
            if not os.path.isabs(os.path.expanduser(w.value)):
                if self.cd_before(call):
                    self.unsure("`cd` 뒤의 상대 경로입니다", matched)
                    return False
                if folder is None:
                    self.unsure("실행 폴더를 모릅니다", matched, absolute=True)
                    return False
        if call.from_pipe and not words:
            self.unsure("대상이 파이프로 정해집니다", matched)
            return False
        return True

    # ------------------------------------------------------------- reads
    def read(self, path: str, matched: str):
        if is_env_path(path, self.base()):
            self.refuse("env", MSG_ENV, "`.env` 읽기", matched)

    def write(self, path: str, matched: str, removing: bool = False):
        if protected_path(path, self.scope, self.base(), removing):
            self.refuse("config", MSG_CONFIG.format(what=path), "hctrl 설정·상태 수정", matched)

    def reads_of(self, call: Call) -> list:
        """The arguments of a call that are files it reads (§3.4.7)."""
        name, args = call.name, call.args
        short, long, rest = _flags(args)
        values = [w.value for w in rest]
        values += [w.value.split("=", 1)[1] for w in args if w.value.startswith("--") and "=" in w.value
                   and not w.value.startswith(("--include", "--exclude", "--regexp", "--glob"))]
        if name in ("cat", "head", "tail", "sort", "uniq", "cut", "diff", "wc", "less", "more", "nl", "tac", "od",
                    "xxd", "hexdump", "strings", "base64", "paste", "comm", "join", "source", ".", "tar", "zip",
                    "scp", "rsync", "jq"):
            return values
        if name in ("grep", "egrep", "fgrep", "rg", "sed", "awk"):
            given = bool(short & {"e", "f"}) or "--regexp" in long or "--file" in long or "--expression" in long
            if name != "sed" and name != "awk":  # the number after -A/-B/-C/-m is not the pattern
                takes = r"-[a-zA-Z]*[ABCmg]|--(include|exclude|exclude-dir|glob)"  # the next word is theirs
                skipped = {id(args[i + 1]) for i, w in enumerate(args[:-1]) if re.fullmatch(takes, w.value)}
                values = [w.value for w in rest if id(w) not in skipped]
            if name == "awk":
                given = "f" in short
            return values if given else values[1:]
        if name in ("cp", "mv"):
            target_dir = "t" in short or "--target-directory" in long
            return [w.value for w in (rest if target_dir else rest[:-1])]
        if name == "curl":
            return [w.value.split("@", 1)[1] for w in args if w.value.startswith("@") or "=@" in w.value]
        return []

    # ------------------------------------------------------------- calls
    def call(self, c: Call):
        matched = " ".join([c.name, *(w.value for w in c.args)]).strip()
        for op, target in c.redirects:
            if op in ("<", "<>"):
                self.read(target.value, matched or target.value)
            fd_dup = op in (">&", "<&") and re.fullmatch(r"\d+|-", target.value)
            if ">" in op and not fd_dup:
                self.write(target.value, matched or target.value)
        if not c.name:
            return
        if c.name == "herdr":
            self.refuse("herdr", MSG_HERDR, "`herdr` 직접 호출", matched)
            return
        words = [c.name, *(w.value for w in c.args)]
        at = next((i for i, w in enumerate(words)
                   if os.path.basename(w) in (*_HCTRL, "hctrl.pyz") or w.startswith("herdr_ctl.")), None)
        if at is not None:
            rest_ = words[at + 1:]
            while rest_[:1] == ["--project"]:
                rest_ = rest_[2:]
            if rest_ and rest_[0].startswith(("_", "--project=")) and any(w.startswith("_") for w in rest_[:2]):
                self.refuse("internal", MSG_INTERNAL, "hctrl 내부 명령", matched)
            if re.search(r"HERDR_PANE_ID|OPENCODE_SESSION_ID|\benv\s+(-i|--ignore-environment)\b", self.command):
                self.refuse("pane", MSG_PANE, "호출자 식별 변경", matched)
        for path in [] if id(c) in self.loading else self.reads_of(c):
            self.read(path, matched)
        short, long, rest = _flags(c.args)
        if c.name in ("cd", "pushd", "popd"):
            self.moved.append(c.shell)
        elif c.name == "tee":
            for w in rest:
                self.write(w.value, matched)
        elif c.name in ("cp", "mv"):
            dest = rest[-1:]
            for w in c.args:
                if w.value.startswith("--target-directory="):
                    dest = [Word(w.value.split("=", 1)[1])]
            for w in dest:
                self.write(w.value, matched)
            if c.name == "mv":
                for w in rest[:-1]:
                    self.write(w.value, matched, removing=True)
        elif c.name == "sed" and ("i" in short or "--in-place" in long):
            for w in rest:
                self.write(w.value, matched)
        elif c.name == "dd":
            for w in c.args:
                if w.value.startswith("of="):
                    self.write(w.value[3:], matched)
        elif c.name in ("rm", "rmdir", "unlink", "shred", "truncate"):
            self.delete(c, self.delete_targets(c), matched, self.scope.cwd)
        elif c.name == "find" and any(w.value == "-delete" for w in c.args):
            self.unsure("`find -delete`는 지울 파일을 미리 알 수 없습니다", matched)
        elif c.name == "git":
            self.git(c, matched)
        self.deploy(c, matched)

    def delete_targets(self, c: Call) -> list:
        takes = {"truncate": ("-s", "-r", "--size", "--reference"), "shred": ("-n", "-s", "--iterations", "--size")}
        out, skip, options = [], False, True
        for w in c.args:
            if skip:
                skip = False
            elif options and w.value == "--":
                options = False
            elif options and w.value.startswith("-") and len(w.value) > 1:
                skip = w.value in takes.get(c.name, ())
            else:
                out.append(w)
        return out

    def delete(self, c: Call, words: list, matched: str, folder: str | None):
        for w in words:
            self.write(w.value, matched, removing=True)
        if not self.targets_ok(c, words, matched, folder):
            return
        for w in words:
            if c.name == "rmdir":  # only an empty folder can go: nothing is lost inside the work folder
                full = os.path.realpath(_abs(w.value, folder or os.sep))
                why = None if _within(full, os.path.realpath(self.scope.work_dir)) else "작업 폴더 밖입니다"
            else:
                why = deletion_risk(w.value, folder or os.sep, self.scope.work_dir)
            if why:
                self.hold("delete", f"되돌릴 수 없는 삭제({w.value}: {why})", matched)
                return
        self.harmless("delete", matched)

    # --------------------------------------------------------------- git
    def git(self, c: Call, matched: str):
        g = parse_git(c.args)
        if g.unknown:
            self.unknown(g.unknown, matched)
            return
        folder, lost = self.scope.cwd, self.cd_before(c)
        for d in g.dirs:
            if d.dynamic or d.glob:
                lost = True
            elif os.path.isabs(os.path.expanduser(d.value)):
                folder, lost = _abs(d.value, os.sep), False
            elif folder is not None:
                folder = _abs(d.value, folder)
        short, long, rest = _flags(g.args)
        values = [w.value for w in rest]

        def check(paths: list, why: str):
            """Hold when tracked changes under `paths` (empty: anywhere) would be lost."""
            if paths:
                probe = Call(c.name, c.args, c.redirects, c.shell, c.from_pipe, lost)
                if not self.targets_ok(probe, paths, matched, folder):
                    return
            if lost or g.elsewhere:
                self.hold("git", f"{why}: 대상 저장소의 상태를 확인할 수 없습니다", matched)
                return
            state = dirty(folder or self.scope.work_dir, [p.value for p in paths])
            if state:
                self.hold("git", f"{why}: {state}", matched)
            else:
                self.harmless("git", matched)

        if g.sub == "reset":
            if "--hard" in long:
                self.hold("git", "`git reset --hard`", matched)
        elif g.sub == "clean":
            if "n" not in short and "--dry-run" not in long:
                self.hold("git", "`git clean`은 추적하지 않는 파일을 지웁니다", matched)
        elif g.sub == "push":
            self.push(g, matched)
        elif g.sub == "stash":
            if values[:1] in (["drop"], ["clear"]):
                self.hold("git", f"`git stash {values[0]}`", matched)
        elif g.sub == "branch":
            delete = "d" in short or "--delete" in long
            if "D" in short or (delete and ("f" in short or "--force" in long)):
                self.hold("git", "병합되지 않은 브랜치 삭제", matched)
            elif delete:
                self.harmless("git", matched)
        elif g.sub == "restore":
            paths = self.pathspecs(g.args, ("-s", "--source"))
            staged = "S" in short or "--staged" in long
            if staged and not ("W" in short or "--worktree" in long):
                self.harmless("git", matched)
            else:
                check(paths, "`git restore`")
        elif g.sub == "checkout":
            self.checkout(g, short, long, folder, check, matched)
        elif g.sub == "switch":
            if "f" in short or long & {"--force", "--discard-changes"}:
                check([], "`git switch -f`")
            else:
                self.harmless("git", matched)
        elif g.sub == "worktree":
            if values[:1] == ["remove"] and ("f" in short or "--force" in long):
                self.hold("git", "`git worktree remove --force`", matched)
            else:
                self.harmless("git", matched)
        elif g.sub == "rm":
            if "--cached" in long or "n" in short or "--dry-run" in long:
                self.harmless("git", matched)
            else:
                words = self.pathspecs(g.args, ())
                probe = Call("rm", words, [], c.shell, c.from_pipe, lost)
                self.delete(probe, words, matched, folder)
        elif g.sub in ("show", "diff", "blame", "cat-file", "grep") or (g.sub == "log" and "p" in short):
            for v in values[1:] if g.sub == "grep" else values:
                self.read(v.rsplit(":", 1)[-1], matched)

    @staticmethod
    def pathspecs(args: list, takes: tuple) -> list:
        out, skip = [], False
        for i, w in enumerate(args):
            if skip:
                skip = False
            elif w.value == "--":
                return out + args[i + 1:]
            elif w.value.startswith("-") and len(w.value) > 1:
                skip = w.value in takes
            else:
                out.append(w)
        return out

    def checkout(self, g: Git, short: set, long: set, folder: str | None, check, matched: str):
        force = "f" in short or "--force" in long
        cut = next((i for i, w in enumerate(g.args) if w.value == "--"), None)
        positional = self.pathspecs(g.args if cut is None else g.args[:cut], ("-b", "-B", "--orphan"))
        if cut is not None:
            paths = g.args[cut + 1:]
        elif len(positional) > 1:
            paths = positional[1:]  # git checkout <ref> <path>...
        else:  # one word: a branch, or a path that overwrites the file
            paths = [w for w in positional if w.value == "."
                     or os.path.lexists(_abs(w.value, folder or self.scope.work_dir))]
        if "p" in short or "--patch" in long or (force and not paths):
            check([], "`git checkout -f`")
        elif paths:
            check(paths, "`git checkout`으로 파일을 되돌리기")
        else:
            self.harmless("git", matched)

    def push(self, g: Git, matched: str):
        short, long, rest = _flags(g.args)
        if "n" in short or "--dry-run" in long:
            return  # the remote does not change
        refs = [w.value for w in rest]
        force = "f" in short or long & {"--force", "--force-with-lease", "--force-if-includes", "--mirror",
                                         "--prune"} or any(r.startswith("+") for r in refs)
        # an unquoted variable may split into options; in the option/remote position even a quoted one may be `-f`
        hidden = bool(rest and rest[0].dynamic) or any(
            w.dynamic and (not w.quoted or w.value.startswith(("-", "+", "$(", "`"))) for w in g.args)
        if force:
            self.hold("force-push", "강제 push", matched)
        elif hidden:
            self.hold("push", "변수·치환이 있어 강제 push인지 확인할 수 없습니다. 원격과 브랜치를 글자 그대로 적어야 합니다",
                      matched)
        elif "d" in short or "--delete" in long or any(r.startswith(":") and len(r) > 1 for r in refs):
            self.hold("force-push", "원격 브랜치·태그 삭제", matched)
        elif self.scope.explicit("push"):
            self.harmless("push", matched)
        else:
            self.hold("push", "사용자가 이번 요청에서 push를 명시하지 않았습니다", matched)

    # ------------------------------------------------------------ deploy
    def deploy(self, c: Call, matched: str):
        argv = [c.name, *(w.value for w in c.args)]
        if argv[:3] == ["gh", "release", "delete"]:  # takes a published release away: not a release, and not undone
            self.hold("force-push", "원격 release 삭제", matched)
            return
        release = _release_call(argv)
        if release:
            tool, _, options, _ = release
            if any(w.dynamic or w.glob for w in c.args) or not _only_tells(options):
                if self.scope.explicit("deploy"):
                    self.harmless("deploy", matched)
                else:
                    self.hold("deploy", f"사용자가 이번 요청에서 배포를 명시하지 않았습니다({tool})", matched)
            return
        for command in deploy_commands(self.scope.deploy):
            words = _deploy_words(command)
            if argv[:len(words)] == words:
                if self.scope.explicit("deploy-push" if "push" in words else "deploy"):
                    self.harmless("deploy", matched)
                else:
                    self.hold("deploy", f"사용자가 이번 요청에서 배포를 명시하지 않았습니다({command})", matched)
                return

    # ------------------------------------------------------- loading .env
    def env_loads(self, parsed: Parsed) -> tuple:
        """The line that puts `.env` into the environment of a push / deployment, where nothing else could show a value:
        `set -a` and the like, `cd` inside the work folder, `. ./.env` from inside it, and the pushes / deployments
        themselves, written plainly. (the loading calls, [(what to ask the user's words for, does it change
        anything)], does every loaded file only assign); ([], [], True) when the line is anything else."""
        none = ([], [], True)
        if parsed.unknown or parsed.shells or parsed.piped or parsed.stdin or parsed.assigned:
            return none
        root = os.path.realpath(self.scope.work_dir)
        folder, loads, ships, safe = self.scope.cwd, [], [], True

        def inside(path: str) -> str | None:
            if folder is None and not os.path.isabs(path):
                return None
            full = os.path.realpath(os.path.join(folder or os.sep, path))
            return full if _within(full, root) else None

        for c in parsed.calls:
            if c.wrapped and c.name in (".", "source", "set", "cd") or c.peeled or c.from_pipe or c.moved or c.shell:
                return none
            for op, target in c.redirects:
                fd_dup = op in (">&", "<&") and re.fullmatch(r"\d+|-", target.value)
                if not (fd_dup or (">" in op and target.value == "/dev/null")):
                    return none
            if any(w.dynamic or w.glob for w in c.args):
                return none
            args = [w.value for w in c.args]
            if c.name in (".", "source"):
                if len(args) != 1 or not is_env_path(args[0], folder or os.sep) or not inside(args[0]):
                    return none
                loads.append(c)
                safe = safe and _only_assigns(inside(args[0]))
            elif c.name == "set":
                if args not in (["-a"], ["+a"], ["-o", "allexport"], ["+o", "allexport"]):
                    return none
            elif c.name == "cd":
                folder = inside(args[0]) if len(args) == 1 and not args[0].startswith("-") else None
                if folder is None or not os.path.isdir(folder):
                    return none
            else:
                ship = self.shipping(c, args, folder)
                if ship is None:
                    return none
                ships.append(ship)
        return (loads, ships, safe) if ships else none

    def shipping(self, c: Call, args: list, folder: str | None) -> tuple | None:
        """(what to ask the user's words for, does it change anything) when `c` is a push / deployment that may run with
        `.env` loaded; None when it is not one, or is written so that it could show what was loaded."""
        values = [a.split("=", 1)[-1].lstrip("@") for a in args]
        if any(v and is_env_path(v, folder or os.sep) for v in values):
            return None
        if {"--debug", "--verbose", "--trace", "--print-data-base"} & set(args):
            return None
        if c.name == "git":  # no options before `push`: `-c` can make git run any program
            if c.wrapped or args[:1] != ["push"] or any(
                    "::" in a or a.startswith(("--receive-pack", "--exec")) for a in args):
                return None
            return "push", True
        release = _release_call([c.name, *args])
        if release:
            _, rest, options, plain = release
            if c.wrapped or not plain or not _plain_release_args(rest):
                return None
            return "deploy", not _only_tells(options)
        for command in deploy_commands(self.scope.deploy):
            words = _deploy_words(command)
            if [c.name, *args][:len(words)] != words or words[:3] == ["gh", "release", "delete"]:
                continue
            if c.head not in (c.name, command.split()[0]):  # a program of the same name somewhere else
                return None
            rest = [c.name, *args][len(words):]
            if c.name == "make":  # -p / -d print the environment, another target or SHELL= runs something else
                if not all(_MAKE_VARIABLE_RE.fullmatch(a) for a in rest):
                    return None
            elif command in BUILTIN_DEPLOY and any(a.startswith(_RUNS_PROGRAM) for a in rest):
                return None
            return "deploy-push" if "push" in words else "deploy", True
        return None

    # ------------------------------------------------------------ result
    def candidate(self) -> bool:
        return bool(re.search(candidate_regex(self.scope.deploy), self.command))

    def unknown(self, why: str, part: str):
        if _risky_word(" ".join([part, *self.assigned]), self.scope.deploy):
            self.hold("unknown", f"명령을 해석할 수 없어 안전하다고 볼 수 없습니다({why})", self.command[:200])

    def result(self) -> Verdict:
        refused = [v for v in self.found if v.kind == REFUSE]
        protect = [v for v in refused if v.category != "unsure"]
        held = [v for v in self.found if v.kind == HOLD]
        rules = [v for v in self.found if v.category in ("delete", "git", "push", "force-push", "deploy", "unknown")]
        if protect:
            return protect[0]
        dangerous = held or refused or [v for v in rules if v.category in ("push", "deploy")]
        if dangerous and self.scope.orchestrator and self.scope.has_workers:
            v = dangerous[0]
            return Verdict(REFUSE, v.reason or "orchestrator의 위험 명령", MSG_ORCH.format(what=v.matched), v.matched,
                           "orchestrator")
        if refused:
            return refused[0]
        if held:
            return held[0]
        low = self.command.lower()
        for d in self.scope.deny:
            if d.lower() in low and any(v.category in ("push", "deploy") for v in rules):
                why = f"정책 deny 목록 '{d}'"
                return Verdict(HOLD, why, MSG_HOLD.format(why=why), rules[0].matched,
                               rules[0].category)
        if self.found:
            return Verdict(ALLOW, matched=self.found[0].matched, category=self.found[0].category)
        return Verdict(PASS)


def judge(command: str, scope: Scope) -> Verdict:
    """The verdict on one shell command line."""
    j = _Judge(scope, command)
    try:
        parsed = parse(command)
        j.assigned = parsed.assigned
        loads, ships, safe = j.env_loads(parsed)
        # loading for what the user did not ask for is held like any such push / deployment, not refused as a read
        if loads and (all(scope.explicit(k) for k, _ in ships)
                      or any(changes and not scope.explicit(k) for k, changes in ships)):
            if safe:
                j.loading = {id(c) for c in loads}
            elif any(changes for _, changes in ships):  # the user's to run: bash would show what is on a bad line
                j.loading = {id(c) for c in loads}
                j.hold("deploy", "`.env`에 `이름=값`이 아닌 줄이 있어 불러오면 값이 출력될 수 있습니다(공백이 든 값은 "
                       "따옴표로 감싸야 합니다)", command[:200])
        for c in parsed.calls:
            j.call(c)
        for why, part in parsed.unknown:
            j.unknown(why, part)
    except (OSError, ValueError) as e:  # e.g. a NUL byte in a path: judge it like any other unreadable command
        j.unknown(str(e), command)
    verdict = j.result()
    if verdict.kind == PASS and j.candidate():
        return Verdict(ALLOW)  # caught by the coarse net only
    return verdict


_TAIL_ARG_RE = re.compile(r"-?\d+|-n|-c")
_ECHO_ARG_RE = re.compile(r"(?:[\w=:./ -]|\$\{PIPESTATUS\[\d+\]\}|\$\?)*")


_GIT_LIST_OPTIONS = {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--verbose", "--list", "-l", "--show-current"}
_GIT_READS = {"status", "log", "show", "diff", "rev-parse", "describe"}
_GIT_WRITES_RE = re.compile(r"--(?:output|ext-diff|textconv|exec|open-files-in-pager|git-dir|work-tree|upload-pack)\b|^-O")


def _reads_git(args: list) -> bool:
    """`git status|log|show|diff|rev-parse|describe`, `git branch` / `git tag` that only list, `git remote -v`: read-only.
    A global option before the subcommand (`-c`, `--git-dir`) or an option that writes a file or runs a program is not."""
    if not args or args[0].startswith("-"):
        return False
    sub, rest = args[0], args[1:]
    if sub in _GIT_READS:
        return not any(_GIT_WRITES_RE.match(a) for a in rest)
    if sub in ("branch", "tag"):
        return all(a in _GIT_LIST_OPTIONS for a in rest)
    if sub == "remote":
        return rest in ([], ["-v"], ["--verbose"])
    return False


def _only_shows(c: Call) -> bool:
    """A call that only shows output and changes nothing: `tail -60`, `head -n 5`, `cat` (of the pipe), `echo "EXIT=$?"`,
    and the read-only `git` lookups (`_reads_git`)."""
    if c.wrapped or c.peeled or c.moved or c.shell or c.head != c.name:
        return False
    if c.name == "git":
        return not c.redirects and not any(a.dynamic or a.glob for a in c.args) and _reads_git([a.value for a in c.args])
    for op, target in c.redirects:
        if not (op in (">&", "<&") and re.fullmatch(r"\d+|-", target.value)):
            return False
    args = [a.value for a in c.args]
    if c.name in ("tail", "head"):
        return all(_TAIL_ARG_RE.fullmatch(a) for a in args)
    if c.name == "cat":
        return not args
    return c.name == "echo" and not any(a.glob for a in c.args) and all(_ECHO_ARG_RE.fullmatch(a) for a in args)


def _without_output_only(parsed: Parsed) -> Parsed:
    """`parsed` without the calls that only show output (`| tail -60`, `; echo "EXIT=${PIPESTATUS[0]}"`): a push /
    deployment with those after it is still a plain one. Anything else is left in, and then decides."""
    kept = [c for c in parsed.calls if not _only_shows(c)]
    if len(kept) == len(parsed.calls):
        return parsed
    return replace(parsed, calls=kept, piped=any(c.from_pipe for c in kept))


def recoverable(command: str, scope: Scope) -> bool:
    """True only when `command` is nothing but plain pushes / deployments (with `.env` loaded or not), none of them
    forced or deleting: what the user may run with one answer. Output-only additions (`2>&1`, `| tail -60`,
    `; echo "EXIT=${PIPESTATUS[0]}"`, read-only `git branch --show-current`) do not change that. Anything else, or anything unreadable, is not."""
    j = _Judge(scope, command)
    try:
        parsed = parse(command)
        j.assigned = parsed.assigned
        loads, ships, safe = j.env_loads(_without_output_only(parsed))
        j.loading = {id(c) for c in loads}
        for c in parsed.calls:
            j.call(c)
    except (OSError, ValueError):
        return False
    return bool(ships) and safe and not parsed.unknown \
        and all(v.category in ("push", "deploy") for v in j.found)


def loads_env(command: str, scope: Scope) -> bool:
    """Is `command` a whole line that loads `.env` for a push / deployment? Its parts make no sense judged one by one."""
    try:
        return bool(_Judge(scope, command).env_loads(parse(command))[0])
    except (OSError, ValueError):
        return False


_WRITE_TOOLS = ("edit", "write", "multiedit", "notebookedit")
_SHELL_TOOLS = ("bash", "shell", "monitor", "powershell")  # their input is a command line


def judge_tool(tool: str, tool_input: dict, scope: Scope) -> Verdict:
    """The verdict on a tool call: claude's tool names, or opencode's `shell`, `read` and `edit`."""
    kind = tool.lower()
    if kind in _SHELL_TOOLS:
        command = tool_input.get("command")
        return judge(command, scope) if isinstance(command, str) else Verdict(PASS)
    j = _Judge(scope, "")
    paths = [str(tool_input[k]) for k in ("file_path", "notebook_path", "path", "filePath")
             if isinstance(tool_input.get(k), str) and tool_input[k]]
    if kind in ("read", "grep"):
        if kind == "grep" and isinstance(tool_input.get("glob"), str):
            paths.append(tool_input["glob"])
        for p in paths:
            j.read(p, p)
    elif kind in _WRITE_TOOLS:
        for p in paths:
            j.write(p, p)
    return j.result()


# ================================================================= read only
_SED_ADDR = r"(?:\d+|\$|/(?:\\.|[^/\\])*/)"
_SED_RE = re.compile(rf"^\s*(?:{_SED_ADDR}(?:\s*,\s*{_SED_ADDR})?)?\s*!?\s*"
                     r"(?:[pq=ld]|s(?P<d>[/|#,])(?:\\.|(?!(?P=d)).)*(?P=d)(?:\\.|(?!(?P=d)).)*(?P=d)[gpIi0-9]*)\s*$")


def _sed_reads_only(args: list) -> bool:
    scripts, rest, i, explicit = [], [], 0, False
    while i < len(args):
        v = args[i].value
        if v == "-e" or v == "--expression":
            scripts.append(args[i + 1].value if i + 1 < len(args) else "")
            explicit, i = True, i + 1
        elif v.startswith("-") and len(v) > 1:
            if not re.fullmatch(r"-[nErsz]+|--quiet|--silent|--regexp-extended", v):
                return False
        else:
            rest.append(v)
        i += 1
    if not explicit:
        scripts = rest[:1]
    return bool(scripts) and all(_SED_RE.match(part) for s in scripts for part in re.split(r"[;\n]", s) if part)


def _git_reads_only(args: list) -> bool:
    g = parse_git(args)
    options = args[:len(args) - len(g.args) - 1]
    if g.dirs or g.elsewhere or g.unknown or any(w.value in ("-c", "--config-env") for w in options):
        return False
    short, long, rest = _flags(g.args)
    values = [w.value for w in rest]
    if long & {"--output", "--ext-diff", "--textconv"}:
        return False
    if g.sub in ("status", "log", "diff", "show", "rev-parse", "ls-files", "blame", "describe"):
        return True
    if g.sub == "config":
        return bool(long & {"--get", "--get-all", "--get-regexp", "--list"})
    if g.sub == "branch":
        if "--list" in long:
            return True
        return not values and short <= set("arv") and long <= {"--show-current", "--all", "--remotes", "--verbose"}
    if g.sub == "remote":
        return (not values or values[0] == "show") and short <= {"v"} and long <= {"--verbose"}
    return False


def _call_reads_only(c: Call) -> bool:
    name = c.name
    short, long, rest = _flags(c.args)
    values = [w.value for w in c.args]
    if name == "git":
        return _git_reads_only(c.args)
    if name == "sed":
        return _sed_reads_only(c.args)
    if name not in _FILE_READ:
        return False
    if name == "find":
        return not any(v in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fls") or v.startswith("-fprint")
                       for v in values)
    if name == "sort":
        return "o" not in short and "--output" not in long and "--compress-program" not in long
    if name == "uniq":
        return len(rest) < 2  # the second name is the output file
    if name == "tail":
        return not short & {"f", "F"} and "--follow" not in long
    if name == "rg":
        return "--pre" not in long
    if name == "tree":
        return "o" not in short
    if name == "date":
        return "s" not in short and "--set" not in long
    if name == "file":
        return "C" not in short and "--compile" not in long
    return True


def _quiet(c: Call) -> bool:
    """No redirect that writes a file."""
    for op, target in c.redirects:
        fd_dup = op in (">&", "<&") and re.fullmatch(r"\d+|-", target.value)
        if ">" in op and not fd_dup and target.value != "/dev/null":
            return False
    return True


def _all_calls(command: str, scope: Scope, ok) -> bool:
    """True when `command` can be told apart, every call passes `ok`, writes no file and reads no `.env`."""
    parsed = parse(command)
    if parsed.unknown or parsed.shells or not parsed.calls:
        return False
    j = _Judge(scope, command)
    for c in parsed.calls:
        if not _quiet(c) or c.wrapped or c.from_pipe or (c.name and not ok(c)):
            return False
        j.call(c)
    return not any(v.kind != ALLOW for v in j.found)


def is_read_only(command: str, scope: Scope) -> bool:
    """True when every part of `command` only reads: no write target, no other program, no `.env` (§3.3)."""
    return _all_calls(command, scope, _call_reads_only)


_HCTRL = ("hctrl", "herdr_ctl")
_NO_EFFECT = ("echo", "printf", "true", "cd", "pushd", "popd")  # what an orchestrator puts around its reads


def _auto_on(c: Call) -> bool:
    return c.name in _HCTRL and [w.value for w in c.args[:2]] == ["auto", "on"]


def orchestrator_command(command: str, scope: Scope) -> str:
    """What a readonly orchestrator asks to run (§3.4.8): "ok" (only reads and plain hctrl calls; hctrl itself refuses
    what only the user may do), "auto-on" (`hctrl auto on` by itself: the user's confirmation), "auto-mixed" (it with
    anything else, which the confirmation would cover too) or "no"."""
    calls = parse(command).calls
    if any(_auto_on(c) for c in calls):
        alone = len(calls) == 1 and not calls[0].wrapped and _quiet(calls[0])
        return "auto-on" if alone else "auto-mixed"
    ok = _all_calls(command, scope,
                    lambda c: c.name in _HCTRL or c.name in _NO_EFFECT or _call_reads_only(c))
    return "ok" if ok else "no"


# ============================================================ claude orchestrator
# A readonly claude orchestrator runs in auto mode, so nothing of it may wait for a person (docs/hctrl_orch_nonstop.md):
# what changes or runs things is refused here, the rest is left to claude's classifier.
_MODE_TOOLS = ("enterworktree", "exitworktree", "enterplanmode", "exitplanmode")  # they change the mode or the folders
# claude's `ask` rules (the confirmation dialog) see only these spellings, and only for Bash and Monitor
_AUTO_ON_PREFIXES = ("hctrl auto on", "herdr_ctl auto on")


def _expanding_hctrl(command: str) -> bool:
    """An hctrl call whose words bash still has to expand into place (`hctrl {auto,on}`, `hctrl $X on`, `$"auto"`):
    what it would run cannot be told from the text."""
    return any(c.name in _HCTRL and (any(w.glob for w in c.args) or any(w.dynamic or "$" in w.value for w in c.args[:2]))
               for c in parse(command).calls)


def _is_handoff(path: str, base: str, handoff: str) -> bool:
    """Is `path` the handoff file itself? Links are resolved both before and after `..` is collapsed (claude may do
    either), and a handoff file that is itself a link leads elsewhere, so it does not count."""
    full = os.path.join(base, os.path.expanduser(path))
    want = os.path.join(os.path.realpath(os.path.dirname(handoff)), os.path.basename(handoff))
    return all(os.path.realpath(p) == want for p in (full, os.path.normpath(full)))


def claude_auto_on(tool: str, command: str) -> Verdict | None:
    """For a claude orchestrator of any permission: `hctrl auto on` runs only in the one spelling its `ask` rule sees,
    alone and literal. None: not about turning it on (or that spelling: the dialog asks)."""
    def refuse(message: str, reason: str) -> Verdict:
        return Verdict(REFUSE, reason, message, command, "orchestrator")
    try:
        parsed = parse(command)
    except (OSError, ValueError):
        return None
    calls = parsed.calls
    def expands(w) -> bool:
        return w.glob or w.dynamic or "$" in w.value
    hidden = any(c.name in _HCTRL and c.args and (expands(c.args[0]) or (c.args[0].value == "auto" and any(map(expands, c.args[1:2]))))
                 or ("$" in c.name or "$" in c.head) and [w.value for w in c.args[:2]] == ["auto", "on"] for c in calls)
    if hidden or any(re.search(r"[$`)]\S*\s+auto\s+on\b", part) for _, part in parsed.unknown):  # `$H auto on`
        return refuse(MSG_HCTRL_LITERAL, "펼쳐야 알 수 있는 hctrl 명령")
    if not any(_auto_on(c) for c in calls):
        return None
    alone = len(calls) == 1 and not calls[0].wrapped and _quiet(calls[0])
    if alone and tool in ("Bash", "Monitor") and any(command == p or command.startswith(p + " ") for p in _AUTO_ON_PREFIXES):
        return None
    return refuse(MSG_AUTO_ALONE, "확인창을 거치지 않는 `hctrl auto on`")


def claude_orchestrator(tool: str, tool_input: dict, scope: Scope, handoff: str) -> Verdict:
    """The verdict on any tool call of a readonly claude orchestrator. refuse / hold: do not run it. Otherwise it may
    go on, and `category` says what to answer if claude still wants a confirmation: "handoff" (allow it: its own handoff
    file), "screen" (the user's: `hctrl auto on`, a question), "" (refuse it, nothing may wait for a person)."""
    verdict = judge_tool(tool, tool_input, scope)  # dangerous and protected calls
    if verdict.kind in (REFUSE, HOLD):
        return verdict

    def refuse(message: str, reason: str, matched: str) -> Verdict:
        return Verdict(REFUSE, reason, message, matched, "orchestrator")
    name = tool.lower()
    if name in _WRITE_TOOLS:
        path = tool_input.get("notebook_path" if name == "notebookedit" else "file_path")
        if isinstance(path, str) and _is_handoff(path, scope.cwd or scope.work_dir, handoff):
            return Verdict(ALLOW, category="handoff")
        return refuse(MSG_READONLY, "readonly orchestrator의 파일 수정", str(path))
    command = tool_input.get("command")
    if isinstance(command, str):  # a shell tool, or one not known here that takes a command
        if _expanding_hctrl(command):
            return refuse(MSG_HCTRL_LITERAL, "펼쳐야 알 수 있는 hctrl 명령", command)
        kind = orchestrator_command(command, scope)
        if kind == "ok":
            return Verdict(PASS)
        if kind == "auto-on" and name in ("bash", "monitor") and any(
                command == p or command.startswith(p + " ") for p in _AUTO_ON_PREFIXES):
            return Verdict(PASS, category="screen")
        if kind.startswith("auto"):
            return refuse(MSG_AUTO_ALONE, "확인창을 거치지 않는 `hctrl auto on`", command)
        return refuse(MSG_READONLY, "readonly orchestrator의 실행", command)
    if name in ("bash", "powershell"):
        return refuse(MSG_READONLY, "읽을 수 없는 명령", tool)
    if name in _MODE_TOOLS:
        return refuse(MSG_MODE_TOOL, "모드·worktree 도구", tool)
    if name == "askuserquestion":
        return Verdict(PASS, category="screen")
    return Verdict(PASS)
