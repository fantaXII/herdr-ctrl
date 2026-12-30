"""agy (Google Antigravity CLI): what hctrl needs to know about it. Measured on agy 1.5.25 (.herdr-flow/runs/j0050, j0051).

- start flags: --mode accept-edits|auto|plan, --dangerously-skip-permissions, --model <id>, --effort low..max,
  --conversation=<id>, --settings <json or file> (session only). No system-prompt flag: the role goes in as a first prompt.
- an orchestrator's `readonly`: --mode accept-edits plus permissions allow command(hctrl) / deny write_file(*): hctrl
  commands run without a dialog, file writes are refused, any other shell command shows the approval dialog.
- the conversation: <home>/brain/<id>/.system_generated/logs/transcript.jsonl (one JSON object per line); the id is
  herdr's agent_session.value, known only after the first prompt.
- the screen: an input box between two `─` borders (`> text`), the last line is the footer (`? for shortcuts …` when the
  box is empty)."""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

# permission -> start flags. ask / readonly (work agent) have no agy mode: config.py refuses them.
MODE_FLAGS = {"edit": ["--mode", "accept-edits"], "auto": ["--mode", "auto"], "bypass": ["--dangerously-skip-permissions"]}
WORK_PERMISSIONS = ("edit", "auto", "bypass")
ORCH_PERMISSIONS = ("readonly", "edit", "auto", "bypass")
ORCH_READONLY_SETTINGS = {"permissions": {"allow": ["command(hctrl)"], "deny": ["write_file(*)"]}}
LAUNCH_FLAGS = ("--mode", "--settings", "--dangerously-skip-permissions")  # at least one of them is on every hctrl-started agy
TAIL_BYTES = 4 << 20
ID_RE = re.compile(r"[0-9A-Za-z-]{8,80}")


def home() -> Path:
    """agy's data folder (env HC_AGY_HOME for tests)."""
    return Path(os.environ.get("HC_AGY_HOME") or Path.home() / ".gemini" / "antigravity-cli")


def permission_args(permission: str | None, mtype: str, statusline: dict | None = None) -> list[str]:
    """Start flags for a permission. An orchestrator's default (readonly) is the allow-hctrl / deny-write set. `statusline`
    (statusline.statusline_for) joins the same one `--settings` object."""
    perm = permission or ("readonly" if mtype == "orch" else "edit")
    settings: dict = json.loads(json.dumps(ORCH_READONLY_SETTINGS)) if perm == "readonly" and mtype == "orch" else {}
    if statusline:
        settings["statusLine"] = statusline
    args = ["--mode", "accept-edits"] if perm == "readonly" and mtype == "orch" else list(MODE_FLAGS.get(perm, []))
    if settings:
        args += ["--settings", json.dumps(settings, separators=(",", ":"))]
    return args


NO_HANDOFF_NOTICE = ("agy orchestrator(readonly)는 인수인계 파일을 쓸 수 없어 인수인계 없이 시작합니다 "
                     "(파일 쓰기가 막혀 있고, 허용 규칙으로 한 파일만 열 수 없음: deny가 allow보다 앞섭니다). "
                     "같은 대화 이어가기(hc 탭 [c], 또는 옵션 없는 hctrl restart)를 쓰세요")


def handoff_blocked(member) -> bool:
    """An agy orchestrator started with the readonly set (deny write_file(*)) cannot write the handoff file hctrl asks
    for on a restart. Measured (j0050/j0051 and r0009): an allow rule for that one path loses against the deny, and an
    ask rule would stop the restart at an approval screen."""
    return (getattr(member, "kind", None) == "agy" and getattr(member, "type", None) == "orch"
            and (getattr(member, "permission", None) or "readonly") == "readonly")


def resume_arg(conversation_id: str) -> str:
    return f"--conversation={conversation_id}"


# ------------------------------------------------------------------ conversation
def transcript_path(conversation_id: str) -> Path | None:
    if not ID_RE.fullmatch(conversation_id or ""):
        return None
    return home() / "brain" / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"


def conversation_exists(conversation_id: str) -> bool:
    if not ID_RE.fullmatch(conversation_id or ""):
        return False
    h = home()
    return (h / "conversations" / f"{conversation_id}.db").exists() or (h / "brain" / conversation_id).is_dir()


USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.S)


def user_text(row: Any) -> str | None:
    """What a USER_INPUT step says (the text between <USER_REQUEST> tags), else None."""
    if not isinstance(row, dict) or row.get("source") != "USER_EXPLICIT" or row.get("type") != "USER_INPUT":
        return None
    c = row.get("content")
    if not isinstance(c, str):
        return None
    m = USER_REQUEST_RE.search(c)
    text = m.group(1) if m else c
    return text if text.strip() else None


def last_user_prompt(conversation_id: str) -> float | None:
    """When a person last typed into conversation `conversation_id` (epoch). hctrl's own prompts start with "[hctrl]" and do
    not count (agy's transcript marks typed and sent-by-program input the same way). None: no file / nothing typed."""
    path = transcript_path(conversation_id)
    if path is None:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        text = user_text(row)
        if text is None or text.lstrip().startswith("[hctrl]"):
            continue
        try:
            return datetime.fromisoformat(str(row.get("created_at")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def transcript_canceled(conversation_id: str, since: float) -> bool:
    """The newest transcript row is a step the user cancelled (`status: CANCELED`, measured: Esc at a tool dialog) created at or
    after `since`. Esc while the model only thinks leaves no row: the screen (`interrupted`) is the main signal."""
    path = transcript_path(conversation_id)
    if path is None:
        return False
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().splitlines()
    except OSError:
        return False
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("status") != "CANCELED":
            return False
        try:
            return datetime.fromisoformat(str(row.get("created_at")).replace("Z", "+00:00")).timestamp() >= since
        except ValueError:
            return False
    return False


# ------------------------------------------------------------------ screen
BORDER_RE = re.compile(r"^\s*[─━╌╍┄]{10,}\s*$")
MODE_HINT_RE = re.compile(r"^(auto|plan|accept-edits) mode:.*\(shift\+tab to cycle\)\s*$", re.I)
MODE_HINTS = (
    "auto mode: edits & safe commands auto-approved (shift+tab to cycle)",
    "plan mode: research & plan only (shift+tab to cycle)",
    "accept-edits mode: file edits auto-approved (shift+tab to cycle)",
)
TRUST_TEXT = "do you trust the contents of this project?"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SGR_RE = re.compile(r"\x1b\[([0-9;]*)m|\x1b\[[0-9;?]*[ -/]*[@-~]")
# focused pane: inverted cursor over the first letter of a muted placeholder (`\x1b[7mA\x1b[0m\x1b[38;5;8muto...`)
_CURSOR_ON_MUTED_RE = re.compile(r"\x1b\[(?:0;)?7m.\x1b\[(?:0|27)?m(?=\x1b\[(?:0;)?(?:2|90|38;5;8)m)")


def _muted_after(params: str, muted: bool) -> bool:
    codes = [int(c) if c else 0 for c in params.split(";")]
    i = 0
    while i < len(codes):
        c = codes[i]
        if c == 0:
            muted = False
            i += 1
        elif c in (2, 90):
            muted = True
            i += 1
        elif c in (22, 39) or 30 <= c <= 37 or 91 <= c <= 97:
            muted = False
            i += 1
        elif c == 38:
            if i + 2 < len(codes) and codes[i + 1] == 5:
                muted = codes[i + 2] == 8
                i += 3
            elif i + 4 < len(codes) and codes[i + 1] == 2:
                muted = False
                i += 5
            else:
                i += 1
        elif c == 48:
            if i + 2 < len(codes) and codes[i + 1] == 5:
                i += 3
            elif i + 4 < len(codes) and codes[i + 1] == 2:
                i += 5
            else:
                i += 1
        else:
            i += 1
    return muted


def without_placeholder(line: str) -> str:
    """Strip muted (dim / gray) placeholder spans and all ANSI escapes from one input-box line."""
    line = _CURSOR_ON_MUTED_RE.sub("", line)
    out: list[str] = []
    muted = False
    pos = 0
    for m in _SGR_RE.finditer(line):
        if not muted:
            out.append(line[pos:m.start()])
        pos = m.end()
        if m.group(1) is not None:
            muted = _muted_after(m.group(1), muted)
    if not muted:
        out.append(line[pos:])
    return "".join(out)


def _is_mode_hint(text: str) -> bool:
    if MODE_HINT_RE.match(text):
        return True
    if text.endswith("...") or text.endswith("…"):
        head = text[:-3] if text.endswith("...") else text[:-1]
        low = head.lower()
        if (len(low) >= 8 and any(h.startswith(low) for h in MODE_HINTS)) or re.match(r"^(auto|plan|accept-edits) mode:", low):
            return True
    return False


def trust_prompt(screen: str) -> bool:
    """agy asks whether it may work in this folder (the first start there). It sits until a person answers."""
    low = screen.lower()
    return TRUST_TEXT in low and "yes, i trust this folder" in low


def dismissable_notice(screen: str) -> bool:
    """A notice box over the first screen that goes away with Esc (measured on 1.5.30: `┃ Auto is now the default agent mode`
    / `┃ Press Shift+Tab …` / `┃ esc to dismiss` above the input box). Looked for in the last lines only."""
    tail = [ln.strip().lower() for ln in screen.splitlines() if ln.strip()][-14:]
    return any(ln.lstrip("┃│| ").startswith("esc to dismiss") for ln in tail)


def _input_box(plain_lines: list[str], borders: list[int]) -> tuple[int, int] | None:
    """The lines of the two borders around the input box: the lowest pair whose text starts with `>`. A status line may draw
    rules of its own below the box."""
    for top, bottom in zip(reversed(borders[:-1]), reversed(borders[1:])):
        first = next((ln for ln in plain_lines[top + 1:bottom] if ln.strip()), "")
        if first.lstrip().startswith(">"):
            return top, bottom
    return None


def input_ready(screen: str) -> bool:
    """Has agy drawn its input box? Before that, what is sent to the terminal is lost in part."""
    lines = [_ANSI_RE.sub("", ln) for ln in screen.splitlines()]
    return _input_box(lines, [i for i, ln in enumerate(lines) if BORDER_RE.match(ln)]) is not None


def input_holds(screen: str, sent: str) -> bool:
    """Is what sits in the input box (a part of) `sent`: hctrl's own text, not something a person is writing?"""
    box, sent = box_text(screen), "".join(sent.split())
    if box is None or (sent.startswith("[hctrl]") and not box.startswith("[hctrl]")):
        return False  # a cut piece without the mark would count as the user's own words
    return len(box) >= 12 and box in sent


def box_text(screen: str) -> str | None:
    """What the input box shows, without whitespace and the `>`; None when there is no box."""
    lines = [_ANSI_RE.sub("", ln) for ln in screen.splitlines()]
    pair = _input_box(lines, [i for i, ln in enumerate(lines) if BORDER_RE.match(ln)])
    if pair is None:
        return None
    return "".join("".join(lines[pair[0] + 1:pair[1]]).split()).lstrip(">")


SURVEY_QUESTION = "How's the CLI experience so far?"
SURVEY_CHOICES_RE = re.compile(r"^\s*\[1\] Good\s+\[2\] Fine\s+\[3\] Bad\s+\[0\] Skip\s*$")


def survey_popup(screen: str) -> bool:
    """agy's feedback question stands where the input box was (`0` skips it). Only the box itself counts: its two lines
    next to each other with nothing after them that starts with `>` (the input box) and no dialog on the screen."""
    lines = [_ANSI_RE.sub("", ln) for ln in screen.splitlines()]
    at = next((i for i in range(len(lines) - 1, 0, -1) if SURVEY_CHOICES_RE.match(lines[i])), None)
    if at is None or SURVEY_QUESTION not in lines[at - 1]:
        return False
    return not any(ln.startswith(">") for ln in lines[at + 1:]) and parse_dialog(screen) is None and not trust_prompt(screen)


def input_has_text(screen: str) -> bool:
    """True when the input box holds text typed and not sent. The box is the `> ` block above the last `─` border (the footer
    is the last line). When ANSI escapes are present, muted (dim / gray) placeholder spans inside the box are stripped; in
    plain text, an empty box is `>` alone, a (possibly truncated) mode hint, or a `? for shortcuts` footer. False when the
    box cannot be found."""
    raw_lines = screen.splitlines()
    has_ansi = "\x1b" in screen
    plain_lines = [_ANSI_RE.sub("", ln) for ln in raw_lines] if has_ansi else raw_lines
    borders = [i for i, ln in enumerate(plain_lines) if BORDER_RE.match(ln)]
    pair = _input_box(plain_lines, borders)
    if pair is None:
        return False
    top, bottom = pair
    box = [without_placeholder(ln) for ln in raw_lines[top + 1:bottom]] if has_ansi else plain_lines[top + 1:bottom]
    nonempty = [ln for ln in box if ln.strip()]
    first = nonempty[0] if nonempty else None
    if first is None or not first.lstrip().startswith(">"):
        return False
    text = first.lstrip()[1:].strip()
    if not text and len(nonempty) == 1:
        return False
    if len(nonempty) == 1 and _is_mode_hint(text):
        return False
    footer = next((ln.strip() for ln in plain_lines[bottom + 1:] if ln.strip()), "")
    if footer.startswith("? for shortcuts"):
        return False
    return True


INTERRUPTED_PREFIX = "Interrupted · What should Antigravity CLI do instead?"


def interrupted(screen: str) -> bool:
    """The last turn was stopped by the user: the block above the input box ends with `⎿  Interrupted · What should
    Antigravity CLI do instead?` (measured on 1.5.27, Esc at a tool dialog and while the model thought)."""
    lines = screen.splitlines()
    borders = [i for i, ln in enumerate(lines) if BORDER_RE.match(ln)]
    if not borders:
        return False
    above = lines[:borders[-2] if len(borders) >= 2 else borders[-1]]
    last = next((ln.strip() for ln in reversed(above) if ln.strip()), "")
    return last.startswith("⎿") and last.lstrip("⎿ \t").startswith(INTERRUPTED_PREFIX)


# the answers an LLM gives that no retry fixes (j0050 7: changelog texts, not provoked): shown for the user to act on
LIMIT_RE = re.compile(r"exhausted your quota|prepaid balance is insufficient|5-hour usage limit reached|5-hour third-party usage limit reached", re.I)


def screen_limit(screen: str, tail_lines: int = 20) -> str | None:
    """The line when the end of an agy screen says the quota / usage limit is used up, else None."""
    tail = [ln.strip() for ln in screen.splitlines() if ln.strip()][-tail_lines:]
    for ln in reversed(tail):
        if LIMIT_RE.search(ln):
            return ln
    return None


# ------------------------------------------------------------------ models (UI)
class ModelsError(Exception):
    """`agy models` could not be run: missing, timed out, or a non-zero exit with no list."""


def load_models(run: Callable[..., Any] = subprocess.run, timeout: float = 30.0) -> list[tuple[str, str]]:
    """`agy models` -> [(id, label), ...]; [] when it ran but listed nothing. Lines are `<id>\\t<label>`."""
    try:
        res = run(["agy", "models"], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ModelsError(str(e)) from e
    got = []
    for line in (res.stdout or "").splitlines():
        if "\t" not in line:
            continue
        mid, label = line.split("\t", 1)
        mid = mid.strip()
        if re.fullmatch(r"[\w.-]+", mid):
            got.append((mid, label.strip()))
    if not got and getattr(res, "returncode", 0):
        raise ModelsError(f"agy models: exit {res.returncode}")
    return got


def list_models(run: Callable[..., Any] = subprocess.run, timeout: float = 30.0) -> list[tuple[str, str]]:
    """load_models, with every failure as an empty list."""
    try:
        return load_models(run, timeout)
    except ModelsError:
        return []


# ------------------------------------------------------------------ dialogs on the screen (measured on agy 1.5.25, r0010)
# An approval or question dialog replaces the input box: the last two lines are the key-hint row (`↑/↓ Navigate · …`) and the
# `esc to cancel …` footer, the numbered options stand right above the hint, and the question line above them:
#   shell:      Requesting permission for: / <command> / Run this command? / 1. Yes, run command / 2. … always allow … / 3. … Persist … / 4. No, cancel
#   new file:   Create file / <path>  +N / Allow creation of this file? / 1. Yes, allow creation / 2. No, deny creation
#   edit:       Pending edit / <path>  +N -M / Accept this file edit? / 1. Yes, accept this change / 2. No, reject this change
#   question:   Question i/n: <text> / 1. <label> … / N. Write-in...   (a number key selects and moves on; the last one submits)
# herdr sees only the shell dialog as `blocked` (it looks for "tab amend"); the file dialogs show as idle.
OPTION_RE = re.compile(r"^\s*(?:>\s*)?(\d+)\.\s+(\S.*?)\s*$")
QUESTION_RE = re.compile(r"^\s*Question\s+(\d+)/(\d+):\s*(.+?)\s*$")
FILE_STATS_RE = re.compile(r"\s+\+\d+(?:\s+-\d+)?\s*$")  # the `+N -M` after a path
CHECKBOX_RE = re.compile(r"^\[[ x]\]\s*")
# an option that stores a permanent rule or covers more than this one request: never pressed
FORBIDDEN_OPTION_RE = re.compile(r"always|persist|settings\.json|in this conversation", re.I)


def _lines_of(screen: str) -> list[str]:
    return [ln.rstrip() for ln in screen.splitlines() if ln.strip()]


def parse_dialog(screen: str) -> dict | None:
    """The approval / question dialog at the end of an agy screen, else None. Returns
    {"kind": "permission"|"choice"|"unknown", "key": <digest of what it asks>, "text": <what it asks>, ...}:
    permission: tool_name ("Bash" | "Write" | "Edit"), tool_input, allow / deny (the keys to press);
    choice: question, options (labels, without the write-in), keys (number per label), step ("i/n");
    unknown: some other dialog (a person answers).
    A narrow pane wraps long lines (an option, a path, a command): lines that start no option belong to the one before."""
    lines = _lines_of(screen)
    if len(lines) < 4:
        return None
    nav_idx = None
    for i in range(len(lines) - 1, max(len(lines) - 25, 0) - 1, -1):
        # the status line below a dialog may draw rules of its own; an input box below means no dialog is up
        if i and lines[i].startswith(">") and BORDER_RE.match(lines[i - 1]):
            break
        # the footer may be the very last line: a status line whose command was killed draws nothing below it
        if "↑/↓ Navigate" in lines[i] or (
                i < len(lines) - 1 and "Navigate" in lines[i] and lines[i + 1].lstrip().startswith("esc to cancel")):
            nav_idx = i
            break
    if nav_idx is None or nav_idx < 2:
        return None
    first = None  # the line of option `1.`
    for i in range(nav_idx - 1, -1, -1):
        m = OPTION_RE.match(lines[i])
        if m and m.group(1) == "1":
            first = i
            break
        if nav_idx - i > 40:
            return None
    if first is None:
        return None
    opts: list[tuple[str, str]] = []
    for ln in lines[first:nav_idx]:
        m = OPTION_RE.match(ln)
        if m and int(m.group(1)) == len(opts) + 1:
            opts.append((m.group(1), m.group(2)))
        elif opts:
            opts[-1] = (opts[-1][0], opts[-1][1] + " " + ln.strip())
    if len(opts) < 2:
        return None
    above = lines[:first]
    qi = next((j for j in range(len(above) - 1, max(len(above) - 7, -1), -1) if QUESTION_RE.match(above[j])), None)
    if qi is not None:
        qm = QUESTION_RE.match(above[qi])
        qtext = (qm.group(3) + " " + " ".join(ln.strip() for ln in above[qi + 1:])).strip()
        # a multi-select question draws boxes; the write-in's typed text joins its line
        touched = any(t.startswith("[x]") for _, t in opts) or any("Your answer:" in t for _, t in opts)
        opts = [(n, CHECKBOX_RE.sub("", t)) for n, t in opts]
        labels = [(n, t) for n, t in opts if not t.lower().startswith("write-in")]
        d = {"kind": "choice", "step": f"{qm.group(1)}/{qm.group(2)}", "question": qtext,
             "options": [t for _, t in labels], "keys": {t: n for n, t in labels}, "touched": touched}
        d["text"] = f"Question {d['step']}: {qtext} " + " / ".join(d["options"])
        d["key"] = digest_of(d["text"])
        return d
    allow = next((n for n, t in opts if t.lower().startswith("yes") and not FORBIDDEN_OPTION_RE.search(t)), None)
    deny = next((n for n, t in opts if t.lower().startswith("no")), None)
    d = {"kind": "unknown", "text": "\n".join(above[-6:] + [f"{n}. {t}" for n, t in opts]), "allow": allow, "deny": deny}
    tool, ti = None, {}
    ask = next((j for j in range(len(above) - 1, max(len(above) - 6, -1), -1)
                if above[j].rstrip().endswith("?") and not OPTION_RE.match(above[j])), None)
    qline = " ".join(ln.strip() for ln in above[ask:]) if ask is not None else ""
    start = max((j for j, ln in enumerate(above) if ln.strip() == "Requesting permission for:"), default=None)
    if start is not None and ask is not None and ask > start:
        cmd = " ".join(ln.strip() for ln in above[start + 1:ask]).strip()  # the lines between the heading and `Run this command?`
        if cmd:
            tool, ti = "Bash", {"command": cmd}
    elif "creation of this file" in qline or "this file edit" in qline:
        head = max((j for j, ln in enumerate(above) if ln.strip() in ("Create file", "Pending edit")), default=None)
        if head is not None:
            seg, found = [], False
            for ln in above[head + 1:ask]:
                if BORDER_RE.match(ln):
                    continue
                seg.append(ln.strip())
                if FILE_STATS_RE.search(ln):
                    found = True
                    break
            # a narrow pane clips (not wraps) a long path and then the `+N -M` after it is gone too: no path, no decision
            path = FILE_STATS_RE.sub("", "".join(seg)).strip() if found else ""
            if path.startswith("/"):
                tool, ti = ("Write" if "creation" in qline else "Edit"), {"file_path": path}
    if tool and allow and deny:
        d.update(kind="permission", tool_name=tool, tool_input=ti)
        d["text"] = f"{tool}: " + (ti.get("command") or ti.get("file_path"))
    d["key"] = digest_of(d["text"])
    return d


def digest_of(text: str) -> str:
    import hashlib
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]
