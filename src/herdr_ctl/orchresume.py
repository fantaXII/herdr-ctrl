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
import re
import time

from . import llmwait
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
    from .runner import is_auth_line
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
        return ("auth" if is_auth_line(body) else "retry"), body
    return None


def input_has_text(kind: str, screen: str) -> bool:
    """True when the TUI's input box holds text the user typed and did not send (a resume typed now would be appended to
    it and sent along). False for an empty box and whenever the box cannot be found: then nothing is assumed."""
    from .progress import BORDER_RE
    if kind == "agy":
        from . import agy
        return agy.input_has_text(screen)
    lines = screen.splitlines()
    if kind == "opencode":
        # the box is the block of `┃` lines that ends with the `<agent> · <model> <provider>` line; the placeholder is `Ask anything…`
        ends = [i for i, ln in enumerate(lines) if re.match(r"^\s*┃\s+\S.* · \S", ln)]
        if not ends:
            return False
        i, text = ends[-1] - 1, []
        while i >= 0 and re.match(r"^\s*┃", lines[i]):
            text.append(re.sub(r"^\s*┃\s*", "", lines[i]).strip())
            i -= 1
        joined = " ".join(t for t in text if t)
        return bool(joined) and not joined.startswith("Ask anything")
    borders = [i for i, ln in enumerate(lines) if BORDER_RE.match(ln)]
    if len(borders) < 2:
        return False
    box = " ".join(ln.strip() for ln in lines[borders[-2] + 1:borders[-1]]).lstrip("❯>").strip()  # `❯ Try "fix lint errors"` is the placeholder
    return bool(box) and not box.startswith('Try "')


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
                llmwait.clear(self.project, o.name, llmwait.HCTRL)
                continue
            try:
                self._one(ctx, tab, o, a, now, said)
            except HerdrError:
                continue
            finally:  # display only: the shared wait entry lives exactly as long as a pending resume does
                if (self.st.get(o.name) or {}).get("pending") is None:
                    llmwait.clear(self.project, o.name, llmwait.HCTRL)
        return said

    # ------------------------------------------------------------------ one orchestrator
    def _hit(self, ctx, tab, o, a, status, s):
        """(kind, reason, screen, record ts or None) for an LLM error at the end of this idle/done/blocked orchestrator, else None."""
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
            ts = ad.last_error_ts(ctx.project, o.name, s["since"]) if hasattr(ad, "last_error_ts") else None
            return hit[0], hit[1], self.h.pane_read(pane, lines=80, source="visible"), ts
        if status not in READY:
            return None
        screen = self.h.pane_read(pane, lines=80)
        if o.kind == "agy":  # agy retries by itself; only an answer no retry changes (quota / usage limit) is told to the user
            from .agy import screen_limit
            line = screen_limit(screen)
            return None if line is None else ("limit", line, screen, None)
        hit = claude_screen_error(screen, tab.policy.get("llm_error_patterns"))
        return None if hit is None else (hit[0], hit[1], screen, None)

    def _one(self, ctx, tab, o, a, now, said):
        from .progress import screen_digest
        from . import unattended as ua
        from .runner import llm_interval, llm_streak_reset_s
        s = self.st.setdefault(o.name, {"since": self.t0, "streak": 0, "last": None, "worked": False, "pending": None,
                                        "gave_up": False, "auth_told": False,
                                        "consumed_ts": 0.0, "consumed_flag": False})
        status = a.get("agent_status")
        who = {"agent": o.name, "tab": tab.name}
        if status == "working":  # it is going: the error (if any) is over, a pending resume is moot
            self._consume(s)  # someone else got it going
            s["consumed_flag"] = False  # a turn ran after that error: whatever claude's screen shows next is a NEW error (consumed_ts stays: opencode tells errors apart by ts)
            s["settle"] = None  # (our own resume cleared `pending` when it was sent)
            s["pending"], s["gave_up"], s["auth_told"] = None, False, False
            if s["last"] is not None:
                s["worked"] = True
            s["since"] = now
            return
        hit = self._hit(ctx, tab, o, a, status, s)
        if hit is None:
            s["pending"], s["settle"], s["consumed_flag"] = None, None, False  # nothing (any more) to resume; the next error is a new one
            return
        kind, reason, screen, ts = hit
        dig = screen_digest(screen, o.kind or "claude")
        if (ts is not None and ts <= s["consumed_ts"]) or (ts is None and s["consumed_flag"]):
            s["pending"], s["settle"] = None, None  # this very error was already given up on because of user activity: only a NEW one counts
            return
        if kind == "limit":
            if not s["auth_told"]:
                s["auth_told"] = True
                from .runner import LLM_LIMIT_MSG
                ua.audit(self.project, "llm_limit", who, role="orchestrator", reason=reason[:200])
                self.h.notify("LLM 사용 한도", f"orchestrator '{o.name}': {reason[:160]} — 사용자 확인이 필요합니다")
                said.append(f"[hctrl watch] orchestrator '{o.name}': {LLM_LIMIT_MSG} ({reason[:100]})")
            return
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
        seq = a.get("state_change_seq")  # herdr counts every status change: another turn ran since we saw the error (it may have
        for w in (p, s.get("settle")):  # been too short for a tick to catch as `working`), so this error is old news
            if w is not None and seq is not None and w.get("seq") is not None and w["seq"] != seq:
                self._consume(s, w)
                s["pending"], s["settle"] = None, None
                return
        if p is None or (ts is not None and p["ts"] is not None and ts > p["ts"]):
            # A new error. The screen of an agent that has just stopped still settles for a few seconds (measured: it
            # changed once between two ticks), which is no user activity: the wait starts from the first sighting of a
            # screen that then stayed the same for one more tick.
            sg = s.get("settle")
            if sg is None or sg["digest"] != dig or sg["ts"] != ts or sg["reason"] != reason:
                s["settle"], s["pending"] = {"at": now, "digest": dig, "reason": reason, "ts": ts, "seq": seq}, None
                return
            s["pending"] = p = {"at": sg["at"], "digest": dig, "reason": reason, "ts": ts, "seq": seq}
            s["settle"] = None
        if p["digest"] != dig or p["reason"] != reason:  # the screen moved while we waited: the user is at it
            self._consume(s)
            s["pending"] = None
            return
        if now - p["at"] < interval:
            self._show_wait(o, s, p, interval, tab.policy["llm_retry_max"])
            return
        if input_has_text(o.kind or "claude", screen):  # a draft the user did not send: our text would be appended to it
            self._consume(s)
            s["pending"] = None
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

    def _show_wait(self, o, s: dict, p: dict, interval: float, limit: int) -> None:
        """Publish the pending wait (until / n of max) for the hc tab to show; the first wait of a run of errors also notifies once."""
        from .runner import llm_streak_reset_s
        streak = s["streak"]
        if s["last"] is not None and s["worked"] and p["at"] > s["last"] + llm_streak_reset_s(interval):
            streak = 0  # same reset the send path applies
        if streak >= limit:
            return  # the send path gives up instead of resuming: nothing is being waited for
        llmwait.safe_set(self.project, o.name, llmwait.HCTRL, p["at"] + interval, streak + 1, limit, p["reason"])
        if streak == 0 and not p.get("told"):
            p["told"] = True
            self.h.notify(f"hctrl: {o.name} LLM 오류 — {interval:g}초 후 재시도", p["reason"][:200])

    @staticmethod
    def _consume(s: dict, p: dict | None = None) -> None:
        """The error being waited on (the `pending` wait, or the `settle` look before it) was overtaken by user activity
        (screen change, another turn, the agent working): never resume it. Only a newer error re-arms: opencode = a record
        with a later ts; claude = the error line was gone once, then back."""
        p = p or s.get("pending") or s.get("settle")
        if not p:
            return
        if p.get("ts") is not None:
            s["consumed_ts"] = max(s["consumed_ts"], p["ts"])
        else:
            s["consumed_flag"] = True

    def _send(self, ctx, o, a, status) -> None:
        if status == "blocked":  # opencode `blocked` by the error only: `herdr agent prompt` refuses it, typed input is taken
            pane = (ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id")
            self.h.pane_send_text(pane, ORCH_RESUME_TEXT)
            self.h.pane_send_keys(pane, "Enter")
        else:
            self.h.agent_prompt(o.name, ORCH_RESUME_TEXT, wait=False)
