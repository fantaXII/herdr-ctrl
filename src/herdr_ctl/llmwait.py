"""Shared 'waiting to retry after an LLM error' state, so the hc tab can show it (display only: nothing here retries).

Writers: runner._llm_recover and orchresume (source "hctrl": the wait hctrl itself is doing) and progress.sample (source
"claude": Claude Code's own "Retrying in Ns · attempt k/M" line on a working agent's screen). Reader: the hc tab watcher
(pane names, header line) and `hctrl status`. One entry per agent name in `llm_wait.json`:
`{source, until (epoch), n, max, reason, pid (hctrl only), at, first_at}`. Claude Code hides its "Retrying in Ns" line while it
is really retrying, so a claude entry is HELD (kept, shown as "재시도 중") until progress.sample sees the agent stop working
or the line stay away for HOLD_S; it then becomes `{source, recovered: {n, took_s, at}}`, shown as "✓ 복구됨" for RECOVERED_S.
An entry is dropped on load when its wait ended more than GRACE_S ago (HOLD_S after the line was last seen, for claude: the
writer died without clearing) or, for source hctrl, when its process is gone."""
from __future__ import annotations

import os
import time

from .project import Project
from .state import file_lock, read_json, write_json

GRACE_S = 30.0
HOLD_S = 90.0  # a claude entry survives this long without its retry line being seen again (one real request can take that long)
RECOVERED_S = 180.0  # "✓ 복구됨" is shown this long
HIGH_N = 7  # from this attempt on the display turns red (whatever the max is)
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
    if "recovered" in e:
        try:
            return now <= float(e["recovered"]["at"]) + RECOVERED_S
        except (KeyError, TypeError, ValueError):
            return False
    try:
        end = float(e["until"])
        if e["source"] == CLAUDE:
            end = max(end, float(e.get("at", 0)) + HOLD_S)
        if now > end + GRACE_S:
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
             pid: int | None = None, now: float | None = None, first_at: float | None = None) -> None:
    """Publish/refresh `name`'s wait. `first_at` (the first error of this run of retries) is kept from the entry already
    there when it is of the same source and still a wait, else it is `first_at` or now."""
    now = time.time() if now is None else now
    entry = {"source": source, "until": float(until), "n": int(n), "max": int(max_),
             "reason": " ".join((reason or "").split())[:REASON_MAX], "at": now}
    if source == HCTRL:
        entry["pid"] = os.getpid() if pid is None else pid
    with _lock(project):
        d = {k: v for k, v in _read(project).items() if _valid(v, now)}
        old = d.get(name) or {}
        if source == CLAUDE and old.get("source") == HCTRL and "recovered" not in old:
            return  # hctrl's own wait is the one that counts; a claude line must not overwrite it
        keep = None
        if old.get("source") == source:
            rec = old.get("recovered")
            if rec is None:
                keep = old.get("first_at")
            elif int(n) >= int(rec.get("n", 0)) and rec.get("first_at") is not None:
                keep = rec["first_at"]  # it was no recovery after all: the same run of retries goes on
        entry["first_at"] = float(keep if keep is not None else (first_at if first_at is not None else now))
        d[name] = entry
        write_json(wait_path(project), d)


def clear(project: Project, name: str, source: str | None = None, keep_recovered: bool = False) -> None:
    """Drop `name`'s entry (only the one of `source`, when given; a "recovered" record stays with keep_recovered).
    Never raises: this is display state."""
    try:
        with _lock(project):
            d = _read(project)
            e = d.get(name)
            if e is None or (source is not None and e.get("source") != source) or (keep_recovered and "recovered" in e):
                return
            d.pop(name)
            write_json(wait_path(project), d)
    except OSError:
        pass


def finish(project: Project, name: str, source: str, now: float | None = None) -> None:
    """`name`'s wait of `source` is over (the agent got going again / stopped): leave a "recovered" record instead of it.
    Nothing for an entry that is not a wait of that source. Never raises."""
    now = time.time() if now is None else now
    try:
        with _lock(project):
            d = _read(project)
            e = d.get(name)
            if not isinstance(e, dict) or e.get("source") != source or "recovered" in e or "n" not in e:
                return
            first = float(e.get("first_at", now))
            d[name] = {"source": source, "recovered": {"n": int(e["n"]), "took_s": max(0.0, now - first), "at": now, "first_at": first}}
            write_json(wait_path(project), d)
    except (OSError, TypeError, ValueError):
        pass


# ---- the last limit-like reason Claude Code showed while retrying (display state above never keeps it: the entry is dropped when
# the retries end). `5-hour limit reached · Retrying in 4s` ends as a plain `API Error: Request rejected (429) · Rate limited`
# (docs/cli-gap-probe.md 5.A): what was seen during the retries is the only trace of why. Never raises.
LIMIT_SEEN_S = 900.0


def _seen_path(project: Project):
    return project.secure_dir / "llm-limit-seen.json"


def remember_limit(project: Project, name: str, reason: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    try:
        with _lock(project):
            d = read_json(_seen_path(project))
            d = {k: v for k, v in (d if isinstance(d, dict) else {}).items()
                 if isinstance(v, dict) and now - float(v.get("at", 0)) <= LIMIT_SEEN_S}
            d[name] = {"reason": " ".join((reason or "").split())[:REASON_MAX], "at": now}
            write_json(_seen_path(project), d)
    except (OSError, TypeError, ValueError):
        pass


def limit_seen(project: Project, name: str, since: float, now: float | None = None) -> str | None:
    """The limit-like retry reason noted for `name` at or after `since` (and within LIMIT_SEEN_S), else None."""
    now = time.time() if now is None else now
    try:
        e = (read_json(_seen_path(project)) or {}).get(name)
        if isinstance(e, dict) and float(e["at"]) >= since and now - float(e["at"]) <= LIMIT_SEEN_S:
            return str(e.get("reason") or "")
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        pass
    return None


def forget_limit(project: Project, name: str) -> None:
    try:
        with _lock(project):
            d = read_json(_seen_path(project))
            if isinstance(d, dict) and name in d:
                d.pop(name)
                write_json(_seen_path(project), d)
    except (OSError, TypeError, ValueError):
        pass


def hold(project: Project, name: str, now: float | None = None) -> None:
    """The claude retry line is not on the screen: keep the entry (Claude Code hides it while it really retries) until it
    has not been seen for HOLD_S, then finish it."""
    now = time.time() if now is None else now
    e = _read(project).get(name)
    if isinstance(e, dict) and e.get("source") == CLAUDE and "recovered" not in e \
            and now > max(float(e.get("until", 0)), float(e.get("at", 0)) + HOLD_S):
        finish(project, name, CLAUDE, now)


def safe_recovered(project: Project, name: str, source: str, n: int, first_at: float | None, now: float | None = None) -> None:
    """Record a recovery directly (hctrl's own waits are cleared after every wait, so there is no entry left to finish)."""
    now = time.time() if now is None else now
    if n < 1:
        return
    try:
        with _lock(project):
            d = _read(project)
            if (d.get(name) or {}).get("source") == source and "recovered" not in d[name]:
                return  # a wait is on again
            first = float(first_at if first_at else now)
            d[name] = {"source": source, "recovered": {"n": int(n), "took_s": max(0.0, now - first), "at": now, "first_at": first}}
            write_json(wait_path(project), d)
    except (OSError, TypeError, ValueError):
        pass


def safe_set(*a, **kw) -> None:
    try:
        set_wait(*a, **kw)
    except OSError:
        pass


def _took(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec}초" if sec < 60 else f"{sec // 60}분"


def level(e: dict) -> str:
    """'ok' (recovered), 'high' (attempt >= HIGH_N) or 'low'."""
    if "recovered" in e:
        return "ok"
    return "high" if int(e.get("n") or 0) >= HIGH_N else "low"


def describe(e: dict, now: float | None = None) -> str:
    """'재시도 42초 후 (3/10)'; '재시도 중 (3/10)' once the time is up (or while Claude Code hides its line); '✓ 복구됨 (3회, 2분 걸림)'."""
    now = time.time() if now is None else now
    if "recovered" in e:
        r = e["recovered"]
        return f"✓ 복구됨 ({r['n']}회, {_took(r['took_s'])} 걸림)"
    left = int(float(e["until"]) - now + 0.999)
    cnt = f" ({e['n']}/{e['max']})" if e.get("n") is not None and e.get("max") else ""
    return f"재시도 {left}초 후{cnt}" if left > 0 else f"재시도 중{cnt}"


EMOJI = {"low": "🟡", "high": "🔴", "ok": "🟢"}


def pane_label(name: str, e: dict | None, now: float | None = None) -> str:
    """'🟡 재시도 4초 후 (3/10) │ hctrl:coder2' (🔴 from attempt HIGH_N on, 🟢 once recovered); plain 'hctrl:<name>' without an entry."""
    if not e:
        return f"hctrl:{name}"
    return f"{EMOJI[level(e)]} {describe(e, now)} │ hctrl:{name}"
