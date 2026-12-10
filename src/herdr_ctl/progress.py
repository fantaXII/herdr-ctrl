"""Progress signal (PLAN 2-7): is a `working` agent still changing its screen?

`hctrl status`, `hctrl auto` and the UI show "working · 마지막 변화 3분 전". The watcher (_hc tab) and those
commands sample the screen of every working agent; a digest that leaves out what animates by itself
(probe j0003 P6: the spinner line `<glyph> <verb>… (<elapsed> · ↓ tokens)`, the retry countdown, and the
status line under the input box) changes only when real output appears. `working` with no change for
`stall_notice` (default 10 minutes) sends ONE notification and is recorded; nothing is stopped or re-sent.
"""
from __future__ import annotations

import os
import re
import time

from . import llmwait
from .herdr import HerdrError, read_screen
from .project import Project
from .state import digest, file_lock, read_json, write_json

SPINNER_RE = re.compile(r"^\s*[✻✽✢✶✳·*]\s")
BORDER_RE = re.compile(r"^\s*[─━╌╍┄]{10,}\s*$")
RETRY_RE = re.compile(r"Retrying in (\d+)\s*(?:s\b|sec\w*)?.*?attempt (\d+)\s*/\s*(\d+)")
RETRY_TAIL_LINES = 20  # same reach as runner.LLM_TAIL_LINES: only the end of the screen counts
MIN_GAP_S = 5.0  # on-demand samples (status commands) are not repeated faster than this


def sample_interval_s() -> float:
    return float(os.environ.get("HC_PROGRESS_S", 30))


def progress_path(project: Project):
    return project.secure_dir / "progress.json"


def screen_digest(text: str, kind: str = "claude") -> str:
    """Digest of what a screen shows apart from the parts that change on their own."""
    lines = text.splitlines()
    if kind == "opencode":
        from .ocadapter import OpenCodeV1, OpenCodeV2, is_v2
        mask = (OpenCodeV2 if is_v2() else OpenCodeV1).MASK_RE  # the animation differs by major version
        keep = [ln.rstrip() for ln in lines if ln.strip() and not mask.search(ln)]
        return digest("\n".join(keep[-80:]))
    last = max((i for i, ln in enumerate(lines) if BORDER_RE.match(ln)), default=None)
    if last is not None:
        lines = lines[:last]  # the status line below the input box (usage %, toasts, hints)
    keep = [ln.rstrip() for ln in lines
            if ln.strip() and not BORDER_RE.match(ln) and not SPINNER_RE.match(ln) and "Retrying in" not in ln]
    return digest("\n".join(keep[-80:]))


def claude_retry(screen: str) -> tuple[int, int, int, str] | None:
    """(seconds, attempt, max, reason) when the end of a Claude Code screen shows its own retry line
    ("✻ 529 Overloaded · Retrying in 4s · attempt 4/10"). reason: what stands before "Retrying" on that line, else the line above."""
    tail = [ln.strip() for ln in screen.splitlines() if ln.strip()][-RETRY_TAIL_LINES:]
    for i in range(len(tail) - 1, -1, -1):
        m = RETRY_RE.search(tail[i])
        if m is None:
            continue
        reason = re.sub(r"^[✻✽✢✶✳·*⎿●∷\s]+|[\s·]+$", "", tail[i][:m.start()].rstrip(" ·"))
        if not reason and i > 0:
            reason = re.sub(r"^[✻✽✢✶✳·*⎿●∷\s]+", "", tail[i - 1])
        return int(m.group(1)), int(m.group(2)), int(m.group(3)), reason
    return None


IDLE_KEEP_S = 7 * 86400.0
IDLE_STATES = ("idle", "done")  # herdr.READY_STATES: the orchestrator is resting, waiting for its next turn (working/blocked are not)


def idle_path(project: Project):
    return project.secure_dir / "orch-idle.json"


def record_orch_idle(project: Project, cfg, live: dict, now: float) -> None:
    """Ledger of the time each tab's orchestrator spent idle/done (orch-idle.json: {name: [{start, seen, open}]}), for
    orchestrator._orch_minutes: resting between /loop turns is not 'used' time. While the idleness lasts `seen` follows the
    clock; a span that stops being renewed ends at its `seen` (a dead watcher never makes it longer). Spans older than 7 days go."""
    names = {tab.orchestrator.name: live.get(tab.orchestrator.name) for tab in cfg.open_tabs if tab.orchestrator}
    with file_lock(idle_path(project).with_suffix(".lock")):
        led = read_json(idle_path(project))
        led = led if isinstance(led, dict) else {}
        for name, a in names.items():
            spans = [sp for sp in led.get(name, []) if isinstance(sp, dict) and sp.get("seen", 0) >= now - IDLE_KEEP_S]
            last = spans[-1] if spans else None
            if a is not None and a.get("agent_status") in IDLE_STATES:
                if last is not None and last.get("open"):
                    last["seen"] = now
                else:
                    spans.append({"start": now, "seen": now, "open": True})
            elif last is not None:
                last["open"] = False  # working / blocked / gone: the idle span is over
            led[name] = spans
        for name in [n for n in led if n not in names]:  # an orchestrator no longer in an open tab: close its span, keep it for the age limit
            spans = [sp for sp in led[name] if isinstance(sp, dict) and sp.get("seen", 0) >= now - IDLE_KEEP_S]
            if spans:
                spans[-1]["open"] = False
            led[name] = spans
        write_json(idle_path(project), led)


def idle_spans(project: Project, name: str) -> list[tuple[float, float]]:
    """[(start, seen)] of the orchestrator's recorded idle spans (empty without a watcher)."""
    led = read_json(idle_path(project))
    out = []
    for sp in (led.get(name) or []) if isinstance(led, dict) else []:
        try:
            out.append((float(sp["start"]), float(sp["seen"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def load(project: Project) -> dict:
    d = read_json(progress_path(project))
    return d if isinstance(d, dict) else {}


def _release_claude_wait(project: Project, h, pane, name: str, status, now: float) -> None:
    """The agent is not working any more: a held claude retry entry becomes "복구됨" only when it rests (idle/done) with no
    LLM error at the end of its screen; blocked, an error screen or an unreadable screen just drop it (a stop because of the
    error is not a recovery; hctrl's own retry takes over)."""
    e = llmwait.load(project, now).get(name)
    if not e or e.get("source") != llmwait.CLAUDE or "recovered" in e:
        return
    if status in ("idle", "done") and pane:
        try:
            screen = read_screen(h, pane, 120)
        except HerdrError:
            screen = None
        from .runner import classify_llm_error
        if screen is not None and classify_llm_error(screen) is None:
            llmwait.finish(project, name, llmwait.CLAUDE, now)
            llmwait.forget_limit(project, name)  # it recovered: an older limit-like retry reason says nothing about the next error
            return
    llmwait.clear(project, name, llmwait.CLAUDE)


def sample(project: Project, cfg, h, state, now: float | None = None, force: bool = False) -> dict:
    """Read the screen of each live, working agent (and note every agent's status). Returns the table."""
    now = time.time() if now is None else now
    try:
        live = {a["name"]: a for a in h.agent_list() if a.get("name")}
    except HerdrError:
        return load(project)
    notices = []
    with file_lock(progress_path(project).with_suffix(".lock")):
        table = load(project)
        for tab in cfg.open_tabs:
            for m in tab.agents + ([tab.orchestrator] if tab.orchestrator else []):
                a = live.get(m.name)
                if not a:
                    table.pop(m.name, None)
                    llmwait.clear(project, m.name, llmwait.CLAUDE)
                    continue
                status = a.get("agent_status")
                e = table.get(m.name) or {}
                if not force and e.get("status") == status and now - e.get("sampled", 0) < MIN_GAP_S:
                    continue
                if status != "working":
                    table[m.name] = {"status": status, "last_change": now, "sampled": now, "hash": None, "notified": False,
                                     "stalls": e.get("stalls", [])}
                    _release_claude_wait(project, h, (state.member(m.name) or {}).get("pane_id") or a.get("pane_id"),
                                         m.name, status, now)
                    continue
                pane = (state.member(m.name) or {}).get("pane_id") or a.get("pane_id")
                try:
                    screen = h.pane_read(pane, lines=120) if pane else None
                except HerdrError:
                    continue
                cur = screen_digest(screen, m.kind or "claude") if screen is not None else None
                retry = claude_retry(screen) if screen is not None and (m.kind or "claude") == "claude" else None
                if retry is None:
                    llmwait.hold(project, m.name, now)  # Claude Code hides the line while it really retries (hctrl's entries are not touched)
                else:  # Claude Code retries by itself: shown by the hc tab, never acted on
                    from .runner import claude_limit_retry
                    if claude_limit_retry(retry[3]):  # `5-hour limit reached`: the final line will not say so (see llmwait.remember_limit)
                        llmwait.remember_limit(project, m.name, retry[3], now)
                    llmwait.safe_set(project, m.name, llmwait.CLAUDE, now + retry[0], retry[1], retry[2], retry[3], now=now)
                if e.get("status") != "working" or cur != e.get("hash") or cur is None:
                    e = {"status": "working", "hash": cur, "last_change": now, "sampled": now, "notified": False,
                         "stalls": e.get("stalls", [])}
                else:
                    e["sampled"] = now
                    e["status"] = "working"
                    limit = float(tab.policy.get("stall_notice", 600.0))
                    if not e.get("notified") and now - e["last_change"] >= limit:
                        e["notified"] = True
                        e.setdefault("stalls", []).append({"at": now, "for_s": now - e["last_change"]})
                        notices.append((tab, m, now - e["last_change"]))
                table[m.name] = e
        write_json(progress_path(project), table)
    try:
        record_orch_idle(project, cfg, live, now)
    except OSError:
        pass
    from . import unattended as ua
    for tab, m, idle in notices:  # outside the lock
        ua.audit(project, "stall", {"agent": m.name, "tab": tab.name}, for_s=int(idle))
        try:
            h.notify(f"hctrl: {m.name} 멈춤 의심", f"working이지만 화면이 {int(idle // 60)}분째 그대로입니다. 화면을 확인하세요 (자동으로 중단하거나 다시 지시하지 않습니다)")
        except HerdrError:
            pass
    return table


def ago(sec: float) -> str:
    sec = int(max(0, sec))
    if sec < 60:
        return f"{sec}초 전"
    if sec < 3600:
        return f"{sec // 60}분 전"
    return f"{sec // 3600}시간 {sec % 3600 // 60}분 전"


def line(table: dict, name: str, status: str | None, now: float | None = None) -> str | None:
    """'마지막 변화 3분 전' for a working agent (None otherwise)."""
    e = table.get(name)
    if status != "working" or not e or e.get("status") != "working":
        return None
    now = time.time() if now is None else now
    return "마지막 변화 " + ago(now - e["last_change"]) + (" · 멈춤 의심" if e.get("notified") else "")
