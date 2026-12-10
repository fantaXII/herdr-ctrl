"""statusLine wrapper: how hctrl learns an agent's 5-hour / weekly usage limit (docs/cli-gap-probe.md §7).

claude and agy hand their statusLine command a JSON on stdin that carries the plan's windows (claude `rate_limits`, agy
`quota`). hctrl puts a tiny POSIX sh wrapper in that slot: it saves the input as it is (`<secure_dir>/statusline/<agent>.json`,
tmp + mv) and then runs the user's own statusLine command on the same input, so the user's status line looks and exits as before.
The readers below normalise the saved JSON; `limit()` is the verdict the runner / orchestrator watch use, `display()` the
`hctrl status` note. No user settings file is ever written."""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from datetime import datetime
from pathlib import Path

from .state import read_json, write_json

VERSION = 1  # part of claude's / agy's fingerprint: bump when the wrapper or the settings it is put in change
MAX_AGE_S = 600.0  # a saved input older than this says nothing about now
USED_FULL = 0.999  # a window this used (agy: remaining_fraction <= 0.001) is used up
USED_SHOWN = 0.90  # `hctrl status` shows a window from here on
THIRD_PARTY_RE = re.compile(r"claude|opus|sonnet|haiku|gpt|openai", re.I)  # agy models billed on the `3p-*` windows (the user's script)

WRAPPER = f"""#!/bin/sh
# hctrl statusLine wrapper v{VERSION}: $1 = file that keeps the input, $2 = file with the user's own statusLine command (may be absent)
out=$1
cmdf=$2
t="$out.$$.tmp"
cat > "$t" 2>/dev/null || {{ rm -f "$t"; exit 0; }}
if mv -f "$t" "$out" 2>/dev/null; then src=$out; else src=$t; fi
rc=0
if [ -n "$cmdf" ] && [ -s "$cmdf" ]; then
  orig=$(cat "$cmdf" 2>/dev/null)
  sh -c "$orig" < "$src"
  rc=$?
fi
[ "$src" = "$t" ] && rm -f "$t"
exit $rc
"""


# ------------------------------------------------------------------ files
def dir_of(project) -> Path:
    return project.secure_dir / "statusline"


def data_path(project, name: str) -> Path:
    return dir_of(project) / f"{name}.json"


def cmd_path(project, name: str) -> Path:
    return dir_of(project) / f"{name}.cmd"


def wrapper_path(project) -> Path:
    return dir_of(project) / "wrap.sh"


def install_wrapper(project) -> Path:
    p = wrapper_path(project)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not p.exists() or p.read_text() != WRAPPER:
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(WRAPPER)
        tmp.chmod(0o755)
        os.replace(tmp, p)
    return p


# ------------------------------------------------------------------ the user's own statusLine
def _command_of(obj) -> dict | None:
    if isinstance(obj, dict) and obj.get("type") == "command" and isinstance(obj.get("command"), str) and obj["command"].strip():
        return obj
    return None


def user_statusline(kind: str, cwd: str | None = None) -> dict | None:
    """The user's statusLine object (type command) the wrapper must keep running, or None. claude: the first of
    `<cwd>/.claude/settings.local.json`, `<cwd>/.claude/settings.json`, `~/.claude/settings.json` (what `--settings` hides; managed
    policy settings are not looked at). agy: its settings.json. Read only."""
    if kind == "claude":
        files = []
        if cwd:
            files += [Path(cwd) / ".claude" / "settings.local.json", Path(cwd) / ".claude" / "settings.json"]
        files.append(Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json")
    elif kind == "agy":
        from . import agy
        files = [agy.home() / "settings.json"]
    else:
        return None
    for f in files:
        cur = read_json(f)
        hit = _command_of(cur.get("statusLine")) if isinstance(cur, dict) else None
        if hit is not None:
            return hit
    return None


def statusline_for(project, kind: str, name: str, cwd: str | None = None) -> dict:
    """The statusLine settings object for agent `name` (writes the wrapper and the agent's command file).
    claude: always the wrapper (no user command: no output). agy: with no user command `stack_with_default` keeps its own bottom
    line (measured: a wrapper with no output and no stack removes it); with one, the user's `stack_with_default` is kept."""
    user = user_statusline(kind, cwd)
    wrap = install_wrapper(project)
    cmdf = cmd_path(project, name)
    if user is not None:
        tmp = cmdf.with_name(cmdf.name + ".tmp")
        tmp.write_text(user["command"])
        os.replace(tmp, cmdf)
    else:
        cmdf.unlink(missing_ok=True)
    cmd = " ".join(shlex.quote(str(x)) for x in ("sh", wrap, data_path(project, name), cmdf))
    out: dict = {"type": "command", "command": cmd}
    for k in ("padding", "refreshInterval"):
        if user is not None and kind == "claude" and k in user:
            out[k] = user[k]
    if kind == "agy":
        if user is None:
            out["stack_with_default"] = True
        elif "stack_with_default" in user:
            out["stack_with_default"] = user["stack_with_default"]
    return out


def claude_settings(ctx, m, settings: Path | None, cwd: str | None) -> Path:
    """The `--settings` file of claude agent `m`: the hook / ask settings hctrl already wrote (`settings`), or a new file, plus the
    statusLine wrapper."""
    path = settings or (ctx.project.secure_dir / "hooks" / f"{m.name}.json")
    cur = read_json(path) if settings is not None else {}
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur["statusLine"] = statusline_for(ctx.project, "claude", m.name, cwd)
    if m.fallback_model and m.fallback_model != m.model:  # claude's own fallback for an overloaded model (529/500)
        cur["fallbackModel"] = [m.fallback_model]
    else:
        cur.pop("fallbackModel", None)  # a start on the fallback model itself must not name it again (claude refuses)
    write_json(path, cur)
    return path


# ------------------------------------------------------------------ reading
def _epoch(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _fraction(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def windows(project, name: str, kind: str, now: float | None = None, max_age: float = MAX_AGE_S) -> list[dict]:
    """The usage windows from the agent's last saved statusLine input: [{"key": "5h"|"weekly", "used": 0..1, "reset": epoch|None}].
    Empty when there is no input, it is older than `max_age`, or it carries no window (claude in API-key mode, agy before login). A
    window whose reset time has passed is dropped: it is a new window now."""
    now = time.time() if now is None else now
    p = data_path(project, name)
    try:
        at = p.stat().st_mtime
    except OSError:
        return []
    if now - at > max_age:
        return []
    data = read_json(p)
    if not isinstance(data, dict):
        return []
    found: list[tuple[str, float, float | None]] = []
    if kind == "claude":
        rl = data.get("rate_limits") if isinstance(data.get("rate_limits"), dict) else {}
        for key, field in (("5h", "five_hour"), ("weekly", "seven_day")):
            w = rl.get(field)
            used = _fraction(w.get("used_percentage")) if isinstance(w, dict) else None
            if used is not None:
                found.append((key, used / 100.0, _fraction(w.get("resets_at"))))
    elif kind == "agy":
        q = data.get("quota") if isinstance(data.get("quota"), dict) else {}
        model = data.get("model") if isinstance(data.get("model"), dict) else {}
        prefix = "3p" if THIRD_PARTY_RE.search(str(model.get("id") or "")) else "gemini"
        for key, suffix in (("5h", "5h"), ("weekly", "weekly")):
            w = q.get(f"{prefix}-{suffix}")
            left = _fraction(w.get("remaining_fraction")) if isinstance(w, dict) else None
            if left is None:
                continue
            reset = _epoch(w.get("reset_time")) if w.get("reset_time") else None
            if reset is None and _fraction(w.get("reset_in_seconds")) is not None:
                reset = at + float(w["reset_in_seconds"])
            found.append((key, 1.0 - left, reset))
    out = []
    for key, used, reset in found:
        if reset is not None and reset <= now:
            continue
        out.append({"key": key, "used": min(1.0, max(0.0, used)), "reset": reset})
    return out


def _when(reset: float | None, now: float) -> str:
    if reset is None:
        return ""
    t = datetime.fromtimestamp(reset)
    return t.strftime("%H:%M" if reset - now < 20 * 3600 else "%m-%d %H:%M")


def _label(key: str) -> str:
    return "5h" if key == "5h" else "주간"


def limit(project, name: str, kind: str, now: float | None = None) -> str | None:
    """Why this agent cannot work now by its statusLine record ('5h 한도 소진 · 15:01 리셋'), or None. Only claude / agy."""
    if kind not in ("claude", "agy"):
        return None
    now = time.time() if now is None else now
    full = [w for w in windows(project, name, kind, now) if w["used"] >= USED_FULL]
    if not full:
        return None
    w = max(full, key=lambda x: x["reset"] or 0)  # usable again only when the last full window resets
    when = _when(w["reset"], now)
    return f"{_label(w['key'])} 한도 소진" + (f" · {when} 리셋" if when else "") + " (statusLine 기록)"


def display(project, name: str, kind: str, now: float | None = None) -> str | None:
    """The `hctrl status` note: the most used window once it is 90% or more used ('5h 한도 95% · 15:01 리셋'), else None."""
    if kind not in ("claude", "agy"):
        return None
    now = time.time() if now is None else now
    hot = [w for w in windows(project, name, kind, now) if w["used"] >= USED_SHOWN]
    if not hot:
        return None
    w = max(hot, key=lambda x: x["used"])
    when = _when(w["reset"], now)
    return f"{_label(w['key'])} 한도 {int(round(w['used'] * 100))}%" + (f" · {when} 리셋" if when else "")
