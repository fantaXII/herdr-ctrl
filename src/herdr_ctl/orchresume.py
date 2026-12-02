"""Auto-resume of a tab's ORCHESTRATOR after an LLM error (the work agents are the runner's job: runner._llm_recover).

The hc tab's watcher calls `OrchResumer.tick` about every HC_ORCH_LLM_S (5s) seconds. One tick never sleeps: a detected
error becomes a pending resume that fires once llm_retry_interval has passed with the orchestrator still idle/done and its
screen unchanged (a change = the user is at it, or it started working: cancel). Same llm_retry_max / consecutive-count
rules as the runner (llm_streak_reset_s). An authentication error is only announced, once.

What counts as an error on a claude orchestrator's screen: its answers may quote 'too many requests', '429' or 'rate limit',
so unlike the runner's classify_llm_error (a work agent has no reason to print those) only what Claude Code itself prints is
read. Measured form (docs/unattended-probe.md, 529): the last block of the screen above the input box is
`● API Error: 529 Overloaded. ...` (older: `⎿  API Error ...`) followed by `✻ Worked for …`. So the LAST block-start line
(`●`/`⎿`) above the input box must itself *begin* with `API Error` (after the marker), or with one of the tab's own
llm_error_patterns; a quote inside an answer paragraph never begins a block with those words, and a later answer
paragraph means the agent went on."""
from __future__ import annotations

import os
import time

from .herdr import HerdrError

ORCH_CHECK_S = 5.0
ORCH_RESUME_TEXT = "[hctrl] LLM 오류로 중단됐습니다. 하던 일을 이어서 진행하세요."
READY = ("idle", "done")
_MARKERS = "●⎿"


def check_interval_s() -> float:
    return float(os.environ.get("HC_ORCH_LLM_S", ORCH_CHECK_S))


def claude_screen_error(screen: str, extra: list[str] | None = None) -> tuple[str, str] | None:
    """('auth'|'retry', line) when the last block Claude Code printed above the input box is an API error, else None."""
    from .progress import BORDER_RE
    from .runner import LLM_AUTH_RE
    lines = screen.splitlines()
    border = max((i for i, ln in enumerate(lines) if BORDER_RE.match(ln)), default=None)
    if border is not None:
        lines = lines[:border]
    tail = [ln.strip() for ln in lines if ln.strip()][-12:]
    starts = [ln for ln in tail if ln[0] in _MARKERS]
    if not starts:
        return None
    last = starts[-1]
    body = last.lstrip(_MARKERS + " \t")
    if "Retrying in" in body:
        return None  # Claude Code's own retry: the agent is (about to be) working again
    low = body.lower()
    if body.startswith("API Error") or any(p.strip() and low.startswith(p.strip().lower()) for p in (extra or [])):
        return ("auth" if LLM_AUTH_RE.search(body) else "retry"), body
    return None


class OrchResumer:
    def __init__(self, project, h):
        self.project, self.h = project, h
        self.t0 = time.time()
        self.st: dict[str, dict] = {}

    def tick(self, ctx, now: float | None = None) -> list[str]:
        """Look at every open tab's orchestrator once. Returns the lines to show (also audited/notified)."""
        now = time.time() if now is None else now
        said: list[str] = []
        try:
            live = {a["name"]: a for a in self.h.agent_list() if a.get("name")}
        except HerdrError:
            return said
        for tab in ctx.cfg.open_tabs:
            o = tab.orchestrator
            if o is None:
                continue
            a = live.get(o.name)
            if a is None:
                self.st.pop(o.name, None)
                continue
            try:
                self._one(ctx, tab, o, a, now, said)
            except HerdrError:
                continue
        return said

    # ------------------------------------------------------------------ one orchestrator
    def _hit(self, ctx, tab, o, a, status, s):
        """(kind, reason, screen) for an LLM error at the end of this idle/done/blocked orchestrator, else None."""
        pane = (ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id")
        if not pane:
            return None
        if o.kind == "opencode":
            from .ocadapter import adapter_for, llm_blocked_now
            ad = adapter_for(ctx.project)
            if ad is None:
                return None
            if status == "blocked":  # an approval/question wait is never touched: llm_blocked answers only when nothing is open
                hit = llm_blocked_now(ctx, o.name, s["since"])
            elif status in READY:
                hit = ad.llm_status(ctx.project, o.name, s["since"])
            else:
                hit = None
            if hit is None:
                return None
            return hit[0], hit[1], self.h.pane_read(pane, lines=80, source="visible")
        if status not in READY:
            return None
        screen = self.h.pane_read(pane, lines=80)
        hit = claude_screen_error(screen, tab.policy.get("llm_error_patterns"))
        return None if hit is None else (hit[0], hit[1], screen)

    def _one(self, ctx, tab, o, a, now, said):
        from .progress import screen_digest
        from . import unattended as ua
        from .runner import llm_interval, llm_streak_reset_s
        s = self.st.setdefault(o.name, {"since": self.t0, "streak": 0, "last": None, "worked": False, "pending": None,
                                        "gave_up": False, "auth_told": False})
        status = a.get("agent_status")
        who = {"agent": o.name, "tab": tab.name}
        if status == "working":  # it is going: the error (if any) is over, a pending resume is moot
            s["pending"], s["gave_up"], s["auth_told"] = None, False, False
            if s["last"] is not None:
                s["worked"] = True
            s["since"] = now
            return
        hit = self._hit(ctx, tab, o, a, status, s)
        if hit is None:
            s["pending"] = None  # nothing (any more) to resume: also when the user got it going again
            return
        kind, reason, screen = hit
        dig = screen_digest(screen, o.kind or "claude")
        if kind == "auth":
            if not s["auth_told"]:
                s["auth_told"] = True
                from .runner import LLM_AUTH_MSG
                ua.audit(self.project, "llm_auth", who, role="orchestrator", reason=reason[:200])
                self.h.notify("LLM 인증 오류", f"orchestrator '{o.name}': {reason[:160]} — 사용자 확인이 필요합니다")
                said.append(f"[hctrl watch] orchestrator '{o.name}': {LLM_AUTH_MSG} ({reason[:100]})")
            return
        if s["gave_up"]:
            return
        interval = llm_interval(tab.policy)
        p = s["pending"]
        if p is None or p["digest"] != dig or p["reason"] != reason:
            s["pending"] = {"at": now, "digest": dig, "reason": reason}  # (re)start the wait: new error, or the screen moved
            return
        if now - p["at"] < interval:
            return
        if s["last"] is not None and s["worked"] and p["at"] > s["last"] + llm_streak_reset_s(interval):
            s["streak"] = 0  # it got going after the last resume: this is a new error, count from 0
        limit = tab.policy["llm_retry_max"]
        if s["streak"] >= limit:
            s["gave_up"], s["pending"] = True, None
            ua.audit(self.project, "llm_giveup", who, role="orchestrator", reason=reason[:200], n=s["streak"])
            self.h.notify("LLM 오류 반복", f"orchestrator '{o.name}': 자동 재개 {s['streak']}회 연속 후에도 {reason[:160]}")
            said.append(f"[hctrl watch] orchestrator '{o.name}': LLM 오류 반복 — 자동 재개 {s['streak']}회 연속 후에도 그대로라 멈춥니다 ({reason[:100]})")
            return
        self._send(ctx, o, a, status)
        s["streak"] += 1
        s["last"], s["worked"], s["pending"], s["since"] = now, False, None, now
        ua.audit(self.project, "llm_retry", who, role="orchestrator", n=s["streak"], streak=s["streak"], reason=reason[:200], wait_s=interval)
        said.append(f"[hctrl watch] orchestrator '{o.name}': LLM 오류로 멈춰 이어서 하라고 지시했습니다 "
                    f"({s['streak']}/{limit}회, {interval:g}초 대기): {reason[:100]}")

    def _send(self, ctx, o, a, status) -> None:
        if status == "blocked":  # opencode `blocked` by the error only: `herdr agent prompt` refuses it, typed input is taken
            pane = (ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id")
            self.h.pane_send_text(pane, ORCH_RESUME_TEXT)
            self.h.pane_send_keys(pane, "Enter")
        else:
            self.h.agent_prompt(o.name, ORCH_RESUME_TEXT, wait=False)
