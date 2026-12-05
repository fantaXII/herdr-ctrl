"""Shared 'waiting to retry after an LLM error' state, so the hc tab can show it (display only: nothing here retries).

Writers: runner._llm_recover and orchresume (source "hctrl": the wait hctrl itself is doing) and progress.sample (source
"claude": Claude Code's own "Retrying in Ns · attempt k/M" line on a working agent's screen). Reader: the hc tab watcher
(pane names, header line) and `hctrl status`. One entry per agent name in `llm_wait.json`:
`{source, until (epoch), n, max, reason, pid (hctrl only), at}`. An entry is dropped on load when its wait ended more than
GRACE_S ago (the writer died without clearing) or, for source hctrl, when its process is gone."""
from __future__ import annotations

import os
import time

from .project import Project
from .state import file_lock, read_json, write_json

GRACE_S = 30.0
REASON_MAX = 100
HCTRL, CLAUDE = "hctrl", "claude"


def wait_path(project: Project):
    return project.secure_dir / "llm_wait.json"


def _lock(project: Project):
    return file_lock(wait_path(project).with_suffix(".lock"))


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except OSError:  # PermissionError: it exists, it is just not ours
        return True
    return True


def _valid(e, now: float) -> bool:
    if not isinstance(e, dict) or e.get("source") not in (HCTRL, CLAUDE):
        return False
    try:
        if now > float(e["until"]) + GRACE_S:
            return False
    except (KeyError, TypeError, ValueError):
        return False
    return e["source"] != HCTRL or _alive(e.get("pid"))


def _read(project: Project) -> dict:
    d = read_json(wait_path(project))
    return d if isinstance(d, dict) else {}


def load(project: Project, now: float | None = None) -> dict[str, dict]:
    """The live entries ({agent: entry}); stale ones are left out."""
    now = time.time() if now is None else now
    return {k: v for k, v in _read(project).items() if _valid(v, now)}


def set_wait(project: Project, name: str, source: str, until: float, n: int, max_: int, reason: str = "",
             pid: int | None = None) -> None:
    entry = {"source": source, "until": float(until), "n": int(n), "max": int(max_),
             "reason": " ".join((reason or "").split())[:REASON_MAX], "at": time.time()}
    if source == HCTRL:
        entry["pid"] = os.getpid() if pid is None else pid
    with _lock(project):
        d = {k: v for k, v in _read(project).items() if _valid(v, time.time())}
        if source == CLAUDE and d.get(name, {}).get("source") == HCTRL:
            return  # hctrl's own wait is the one that counts; a claude line must not overwrite it
        d[name] = entry
        write_json(wait_path(project), d)


def clear(project: Project, name: str, source: str | None = None) -> None:
    """Drop `name`'s entry (only the one of `source`, when given). Never raises: this is display state."""
    try:
        with _lock(project):
            d = _read(project)
            e = d.get(name)
            if e is None or (source is not None and e.get("source") != source):
                return
            d.pop(name)
            write_json(wait_path(project), d)
    except OSError:
        pass


def safe_set(*a, **kw) -> None:
    try:
        set_wait(*a, **kw)
    except OSError:
        pass


def describe(e: dict, now: float | None = None) -> str:
    """'LLM 재시도 42초 후 (3/10)'; 'Claude 자체 재시도 …' for Claude Code's own; '… 재시도 중' once the time is up."""
    now = time.time() if now is None else now
    who = "Claude 자체 재시도" if e.get("source") == CLAUDE else "LLM 재시도"
    left = int(float(e["until"]) - now + 0.999)
    cnt = f" ({e['n']}/{e['max']})" if e.get("n") is not None and e.get("max") else ""
    return f"{who} {left}초 후{cnt}" if left > 0 else f"{who.replace('재시도', '재시도 중')}{cnt}"


def pane_label(name: str, e: dict | None, now: float | None = None) -> str:
    if not e:
        return f"hctrl:{name}"
    return f"hctrl:{name} ⏳ {describe(e, now)}"
