"""Unsent text in an agent's input box, across a restart: read it, save it, clear the box, type it back (never Enter).

Measured (claude 2.1.358, opencode 1.19.6 and 2.6.4, agy 1.6.6): one Ctrl+C empties claude's and opencode's box (on an
empty box it quits, so it is pressed only while text is there). agy's box cannot be emptied safely (Ctrl+C leaves the
text and a second one quits; Ctrl+U takes one line at a time and fails on long text), so agy's is only read and typed
back. A line feed makes a new line in all of them and sends nothing. Long pastes are folded."""
from __future__ import annotations

import itertools
import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .herdr import HerdrError
from .progress import BORDER_RE

CLEARABLE = ("claude", "opencode")
FOLDED_RE = re.compile(r"\[(?:Pasted text|Pasted ~|Image\b|\.\.\.Truncated|File\b|PDF\b)")
CLEAR_WAIT_S = 3.0
BOX_WAIT_S = 20.0  # after a restart: how long the new box may take to be there and empty
STEP_S = 0.25
CHUNK = 300
OC_PASTE_CHUNK = 100  # opencode folds a paste over 150 characters and drops long unbracketed text
SENT_KEEP = 50


def _sleep(s: float) -> None:
    time.sleep(s)


@dataclass
class Draft:
    kind: str
    text: str
    why: str = ""  # not empty: not the whole text can be read (`text` is what is visible)
    shell: bool = False  # the box is in `!` shell mode (claude: text starts with "!")
    path: Path | None = None
    restored: bool = False
    screen: str = ""  # the rows as shown, when a space at a wrap had to be guessed: saved too, and nothing is deleted


def _width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _oc_wraps_anywhere() -> bool:
    """opencode 2.x breaks Korean inside a word, 1.x at a space (measured)."""
    from .ocadapter import is_v2
    return is_v2()


def _join(rows: list[str], width: int, kind: str, guessed: list | None = None) -> str:
    """Screen rows to text. A row break is taken for a wrap of the TUI only when the next word (opencode/agy: the next
    wide character) would not have fitted; otherwise it is a line break of the text. A line break exactly where the TUI
    would have wrapped anyway looks the same on screen and is read as a wrap."""
    out = rows[0] if rows else ""
    for prev, cur in itertools.pairwise(rows):
        word = cur.split(" ", 1)[0]
        wide = bool(cur) and _width(cur[0]) == 2
        unit = cur[0] if wide and kind != "claude" else word
        if not prev or not unit or _width(prev) + (0 if wide and kind != "claude" else 1) + _width(unit) <= width:
            out += "\n" + cur
            continue
        if wide and kind != "claude":
            sep = "" if _width(prev) >= width else " "
            if sep and (kind != "opencode" or _oc_wraps_anywhere()):  # one column left: mid-word or a space
                sep = "" if kind == "opencode" else sep
                if guessed is not None:
                    guessed.append(True)
        else:
            sep = "" if _width(prev.rsplit(" ", 1)[-1]) + _width(word) > width else " "
        out += sep + cur.lstrip()
    return out.strip("\n").rstrip()


def _claude(screen: str) -> tuple[bool, list[str], int, str, bool]:
    """(box found, rows, text width, why unreadable, shell mode)"""
    from .orchresume import without_dim
    lines = [ln.replace("\r", "") for ln in without_dim(screen).splitlines()]
    borders = [i for i, ln in enumerate(lines) if BORDER_RE.match(ln) and not ln[0].isspace()]  # a rule typed into the text is indented
    if len(borders) == 1:  # a box taller than the screen: only its lower border is left
        below = " ".join(lines[borders[0] + 1:])
        if re.search(r"shift\+tab|for shortcuts|for shell mode|ctrl\+g", below) and borders[0] \
                and lines[borders[0] - 1].startswith("  "):
            return False, lines[:borders[0]], 0, "글이 길어 입력창의 윗부분이 화면 밖에 있습니다", False
    if len(borders) < 2:
        return False, [], 0, "", False
    top, bottom = borders[-2], borders[-1]
    body = lines[top + 1:bottom]
    width = len(lines[bottom].strip()) - 4
    if not body or body[0][:1] not in ("❯", "!", ">") or body[0][1:2] not in ("", " ", "\xa0"):
        return False, [], 0, "", False  # not the input box: e.g. a dialog, whose dashed rules look like borders
    shell = body[0][0] == "!"
    rows = [body[0][2:].rstrip()] + [ln[2:].rstrip() for ln in body[1:]]
    if rows[0].lstrip().startswith('Try "') and len(rows) == 1:
        rows = [""]
    if shell:
        rows[0] = rows[0].lstrip()
    return True, rows, width, "", shell


def _opencode(screen: str, viewport: int) -> tuple[bool, list[str], int, str, bool]:
    from . import orchresume as o
    raw = screen.splitlines()
    plain = [o.ESCAPE_RE.sub("", ln).replace("\r", "") for ln in raw]
    bottoms = [i for i, ln in enumerate(plain) if o._OC_BOTTOM_RE.match(ln)]
    if not bottoms:
        return o.opencode_box_shown(screen), [], 0, "입력창의 아래 테두리를 찾지 못했습니다", False
    b = bottoms[-1]
    top = b
    while top and re.match(r"^\s*┃", plain[top - 1]) and not re.match(r"^\s*┃.*┃\s*$", plain[top - 1]):  # ┃…┃ is the `/` menu
        top -= 1

    def cell(i: int) -> str:
        return re.sub(r"^\s*┃", "", plain[i])

    j = b - 1
    while j >= top and not cell(j).strip():
        j -= 1
    status = []
    while j >= top and cell(j).strip():
        status.append(j)
        j -= 1
    if not status or j <= top:
        return False, [], 0, "", False
    shell = cell(status[0]).strip() == "Shell"
    muted = {o._OC_DEFAULT_MUTED_RGB} | o._oc_dot_rgb([raw[k] for k in status])
    rows = []
    for i in range(top + 1, j):  # the first and the last row of the block are padding
        if "\x1b" in screen:
            bar = raw[i].find("┃")
            t = o._oc_strip_muted(raw[i][bar + 1:], muted)
        else:
            t = cell(i)
        rows.append(t[2:].rstrip())
    while rows and not rows[-1]:
        rows.pop()
    if len(rows) == 1 and o._oc_is_placeholder(rows[0].strip()):
        rows = []
    limit = max(6, (viewport or 24) // 3)
    why = "글이 입력창 높이를 넘어 일부만 보일 수 있습니다" if len(rows) >= limit - 1 else ""
    return True, rows, len(plain[b].strip()) - 5, why, shell


def _agy(screen: str) -> tuple[bool, list[str], int, str, bool]:
    from . import agy
    plain = [agy._ANSI_RE.sub("", ln).replace("\r", "") for ln in screen.splitlines()]
    borders = [i for i, ln in enumerate(plain) if BORDER_RE.match(ln)]
    pair = agy._input_box(plain, borders)
    while pair and any("↑/↓" in ln for ln in plain[pair[0] + 1:pair[1]]):  # the `@` menu below the box, not the box
        borders = [i for i in borders if i < pair[1]]
        pair = agy._input_box(plain, borders)
    if pair is None:
        return False, [], 0, "", False
    rows = [ln[2:].rstrip() for ln in plain[pair[0] + 1:pair[1]]]
    if not agy.input_has_text("\n".join(screen.splitlines()[:pair[1] + 1])):
        rows = []
    return True, rows, len(plain[pair[1]].strip()) - 3, "", False


def inspect(h, pane: str | None, kind: str | None) -> tuple[bool, Draft | None]:
    """(is there an input box on the screen, what is unsent in it)."""
    kind = kind or "claude"
    if not pane:
        return False, None
    try:
        screen = h.pane_read(pane, lines=80, source="visible", ansi=True)
    except HerdrError:
        return False, None
    if kind == "opencode":
        try:
            viewport = int(((h.pane_get(pane) or {}).get("scroll") or {}).get("viewport_rows") or 0)
        except (HerdrError, ValueError, TypeError):
            viewport = 0
        found, rows, width, why, shell = _opencode(screen, viewport)
    elif kind == "agy":
        found, rows, width, why, shell = _agy(screen)
    else:
        found, rows, width, why, shell = _claude(screen)
    guessed: list = []
    text = _join(rows, width, kind, guessed) if any(r.strip() for r in rows) else ""
    if shell and text:
        text = "!" + text
    elif shell:
        text = ""
    if not why and FOLDED_RE.search(text):
        why = "접힌 붙여넣기나 첨부가 있어 전체 글을 읽을 수 없습니다"
    if not text and not shell and not (why and rows):
        return found, None
    return found, Draft(kind, text, why, shell, screen="\n".join(rows) if guessed else "")


def visible(h, pane: str, kind: str | None) -> Draft | None:
    """What shows where the box should be, when inspect() cannot make it out: kept as a part, never typed back."""
    from . import orchresume as o
    kind = kind or "claude"
    try:
        screen = h.pane_read(pane, lines=80, source="visible", ansi=True)
    except HerdrError:
        return None
    if kind == "opencode":
        text = o.opencode_box(screen)
    else:
        if kind == "agy":
            from . import agy
            lines = [agy.without_placeholder(ln) for ln in screen.splitlines()]
        else:
            lines = o.without_dim(screen).splitlines()
        # solid rules only: a dialog is drawn between dashed ones
        borders = [i for i, ln in enumerate(lines) if BORDER_RE.match(ln) and ln.lstrip()[0] in "─━"]
        text = "\n".join(ln.rstrip() for ln in lines[borders[-2] + 1:borders[-1]]).strip("\n") if len(borders) > 1 else ""
    return Draft(kind, text, "입력창을 알아보지 못해 보이는 부분만 저장") if text.strip() else None


def compact(text: str) -> str:
    return "".join(text.split())


def only_marks(d: Draft) -> bool:
    """Nothing but hctrl's input check mark (`~~`)."""
    return not d.why and bool(d.text) and not compact(d.text).strip("~")


# ---------------------------------------------------------------- hctrl's own text
def _sent_path(session: str) -> Path:
    from . import project as project_mod
    base = project_mod.STATE_HOME_OVERRIDE or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return Path(base) / "hctrl-sent" / f"{session or 'default'}.jsonl"


def remember_sent(session: str | None, text: str) -> None:
    """Keep what hctrl typed as a prompt, to tell its own text left in a box from a person's."""
    if not text.lstrip().startswith("[hctrl]"):
        return
    try:
        p = _sent_path(session or "")
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lines = p.read_text().splitlines()[-SENT_KEEP + 1:] if p.exists() else []
        p.write_text("\n".join([*lines, json.dumps(compact(text))]) + "\n")
        p.chmod(0o600)
    except OSError:
        pass


def is_hctrls(session: str | None, d: Draft) -> bool:
    """Is all of it (a part of) something hctrl sent? Anything added by a person makes it theirs."""
    box = compact(d.text)
    if d.why or not box.startswith("[hctrl]"):
        return False
    try:
        return any(box in json.loads(ln) for ln in _sent_path(session or "").read_text().splitlines())
    except (OSError, ValueError, TypeError):
        return False


# ---------------------------------------------------------------- save, clear, type back
def save(project, name: str, d: Draft) -> Path:
    """Write the text to .herdr-flow/drafts/ (0600, its own .gitignore keeps it out of git). Raises OSError."""
    folder = project.flow_dir / "drafts"
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n")
    stamp, n = time.strftime("%Y%m%d-%H%M%S"), 0
    while True:
        path = folder / f"{name}-{stamp}{f'-{n}' if n else ''}.txt"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            n += 1
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(d.text)
    if d.screen:
        fd = os.open(path.with_suffix(".screen.txt"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(d.screen)
    d.path = path
    return path


def _wait(h, pane: str, kind: str, ok, timeout_s: float) -> bool:
    for i in range(max(1, int(timeout_s / STEP_S))):
        if ok(*inspect(h, pane, kind)):
            return True
        _sleep(STEP_S)
    return False


def clear(h, pane: str, kind: str) -> bool:
    """Empty the box. Ctrl+C is pressed only while text is there (on an empty box it quits), a second time when the
    first one only closed a menu (opencode's `@`)."""
    found, d = inspect(h, pane, kind)
    if kind not in CLEARABLE or not found:
        return False
    try:
        for _ in range(2):
            if d is None or not d.text:
                break
            h.pane_send_keys(pane, "ctrl+c")
            _wait(h, pane, kind, lambda f, x: f and (x is None or not x.text), CLEAR_WAIT_S)
            found, d = inspect(h, pane, kind)
            if not found:
                return False
        if d is not None and d.text:
            return False
        found, d = inspect(h, pane, kind)
        if d is not None and d.shell and not d.text:  # leave shell mode: what is typed next would be a command
            h.pane_send_keys(pane, "backspace")
    except HerdrError:
        return False
    return _wait(h, pane, kind, lambda f, x: f and x is None, CLEAR_WAIT_S)


def _type(h, pane: str, kind: str, text: str) -> bool:
    text = "".join(c for c in text if c == "\n" or c >= " ")
    if kind == "opencode":
        return _type_opencode(h, pane, text)
    else:
        steps = [text[k:k + CHUNK] for k in range(0, len(text), CHUNK)]
    for i, step in enumerate(steps):
        if i:
            _sleep(0.2)
            if not inspect(h, pane, kind)[0]:  # the box is gone (a dialog, a shell): a line feed there would act
                return False
        h.pane_send_text(pane, step)
    return True


def _type_opencode(h, pane: str, text: str) -> bool:
    """opencode takes a paste in later than the keys after it: each piece must show before the next is sent."""
    if text.startswith("!"):
        h.pane_send_text(pane, "!")  # typed alone it opens shell mode; inside a paste it is only a character
        _sleep(0.5)
        text = text[1:]
    for i, line in enumerate(text.split("\n")):
        if i:
            if not inspect(h, pane, "opencode")[0]:
                return False
            h.pane_send_keys(pane, "ctrl+j")
            _sleep(0.3)
        for k in range(0, len(line), OC_PASTE_CHUNK):
            piece = line[k:k + OC_PASTE_CHUNK]
            if not inspect(h, pane, "opencode")[0]:
                return False
            h.pane_send_text(pane, f"\x1b[200~{piece}\x1b[201~")
            end = compact(piece)
            if end and not _wait(h, pane, "opencode", lambda f, x, end=end: x is not None and compact(x.text).endswith(end), CLEAR_WAIT_S):
                return False
    return True


def restore(h, name: str, pane: str | None, d: Draft, wait_s: float | None = None) -> bool:
    """Type the text back into `name`'s empty box, without Enter. Only when the box is there, empty and nothing asks for
    a person; at most once. True when the screen then shows the same text."""
    from .herdr import agent_status
    if d.restored or not pane or not d.text or (d.kind == "agy" and d.text.startswith("!")):  # agy `!`: not verifiable
        return False

    if d.kind == "opencode" and re.match(r"/\S*\n", d.text):
        return False  # 1.x: ctrl+j goes to the open `/` menu and the first line is gone

    def ready(found, x):
        return found and x is None and agent_status(h, name) not in (None, "blocked")

    try:
        if not _wait(h, pane, d.kind, ready, BOX_WAIT_S if wait_s is None else wait_s):
            return False
        d.restored = True
        if not _type(h, pane, d.kind, d.text):
            return False
    except HerdrError:
        return False
    shown: list[str] = []

    def same(found, x):
        shown[:] = [x.text] if x is not None else []
        return x is not None and compact(x.text) == compact(d.text)

    if not _wait(h, pane, d.kind, same, CLEAR_WAIT_S):
        return False
    if d.path and shown == [d.text] and not d.screen:  # exactly what was saved is in the box: the copy is not needed
        d.path.unlink(missing_ok=True)
        d.path = None
    return True


def _reads_keys(ctx, name: str, pane: str | None, d: Draft) -> bool:
    """A young opencode drops what is typed although its box is drawn: a mark is typed and taken back first
    (up.wait_oc_input). One that is at work reads already."""
    from .herdr import agent_status
    from .up import wait_oc_input
    if d.kind != "opencode" or not pane or agent_status(ctx.h, name) == "working":
        return True
    seen: list = []
    return not wait_oc_input(ctx, ctx.cfg.member(name), pane, seen) and bool(seen)


def put_back(ctx, name: str, pane: str | None, d: Draft, wait_s: float | None = None) -> str:
    """restore() and say what happened. hctrl's own text is not typed back."""
    if is_hctrls(ctx.h.session, d):
        return f"입력창에 남아 있던 hctrl의 글은 다시 넣지 않았습니다: {d.path}"
    if not d.why and _reads_keys(ctx, name, pane, d) and restore(ctx.h, name, pane, d, wait_s):
        kept = f" · 줄바꿈이 다르게 보일 수 있어 원문을 남겼습니다: {d.path}" if d.path else ""
        if d.path and d.screen:
            kept = f" · 긴 한글의 줄 넘김 자리 공백은 추정이니 확인하세요. 화면에 보이던 줄: {d.path.with_suffix('.screen.txt')}"
        return "입력창의 글을 다시 넣었습니다 (보내지 않음)" + kept
    head = f"입력창의 글은 일부만 저장됨({d.why})" if d.why else "입력창의 글을 다시 넣지 못했습니다"
    return f"{head}: {d.path}"
