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


def permission_args(permission: str | None, mtype: str) -> list[str]:
    """Start flags for a permission. An orchestrator's default (readonly) is the allow-hctrl / deny-write set."""
    perm = permission or ("readonly" if mtype == "orch" else "edit")
    if perm == "readonly" and mtype == "orch":
        return ["--mode", "accept-edits", "--settings", json.dumps(ORCH_READONLY_SETTINGS, separators=(",", ":"))]
    return list(MODE_FLAGS.get(perm, []))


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


# ------------------------------------------------------------------ screen
BORDER_RE = re.compile(r"^\s*[─━╌╍┄]{10,}\s*$")
MODE_HINT_RE = re.compile(r"^(auto|plan|accept-edits) mode:.*\(shift\+tab to cycle\)\s*$", re.I)
TRUST_TEXT = "do you trust the contents of this project?"


def trust_prompt(screen: str) -> bool:
    """agy asks whether it may work in this folder (the first start there). It sits until a person answers."""
    low = screen.lower()
    return TRUST_TEXT in low and "yes, i trust this folder" in low


def input_has_text(screen: str) -> bool:
    """True when the input box holds text typed and not sent. The box is the `> ` block above the last `─` border (the footer
    is the last line). An empty box is `>` alone, or the dim mode hint right after shift+tab / a start (`> Auto mode: …
    (shift+tab to cycle)`); a footer that begins `? for shortcuts` also means an empty box. False when the box cannot be found."""
    lines = screen.splitlines()
    borders = [i for i, ln in enumerate(lines) if BORDER_RE.match(ln)]
    if len(borders) < 2:
        return False
    box = lines[borders[-2] + 1:borders[-1]]
    first = next((ln for ln in box if ln.strip()), None)
    if first is None or not first.lstrip().startswith(">"):
        return False
    text = first.lstrip()[1:].strip()
    if not text:
        return False
    if MODE_HINT_RE.match(text):
        return False
    footer = next((ln.strip() for ln in lines[borders[-1] + 1:] if ln.strip()), "")
    if footer.startswith("? for shortcuts"):
        return False
    return True


# the answers an LLM gives that no retry fixes (j0050 7: changelog texts, not provoked): shown for the user to act on
LIMIT_RE = re.compile(r"exhausted your quota|prepaid balance is insufficient|5-hour usage limit reached", re.I)


def screen_limit(screen: str, tail_lines: int = 20) -> str | None:
    """The line when the end of an agy screen says the quota / usage limit is used up, else None."""
    tail = [ln.strip() for ln in screen.splitlines() if ln.strip()][-tail_lines:]
    for ln in reversed(tail):
        if LIMIT_RE.search(ln):
            return ln
    return None


# ------------------------------------------------------------------ models (UI)
def list_models(run: Callable[..., Any] = subprocess.run, timeout: float = 30.0) -> list[tuple[str, str]]:
    """`agy models` -> [(id, label), ...] (empty when agy is missing or fails). Lines are `<id>\\t<label>`."""
    try:
        out = run(["agy", "models"], capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    got = []
    for line in (out or "").splitlines():
        if "\t" not in line:
            continue
        mid, label = line.split("\t", 1)
        mid = mid.strip()
        if re.fullmatch(r"[\w.-]+", mid):
            got.append((mid, label.strip()))
    return got
