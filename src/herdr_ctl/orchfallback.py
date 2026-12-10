"""`fallback_model` for a tab's orchestrator (fallback.py does the switching; the watcher's orchresume calls this).

An orchestrator has no steps, so the unit is the user's request ("the last human text", as orchctx.py keys it):
- one switch per request. The instruction typed after it says in the conversation itself what happened (it is the user's);
- an error on the fallback model too: both errors are told and nothing more is resumed. claude's usage limit is the
  account's, so there it is only told, once, that the reset is waited for;
- back to the configured model when the user starts something new: `hctrl ask` reverts before it sends
  (orchestrator.ask), and the watcher reverts when it sees a newer text a person typed. A claude that is working is not cut:
  the revert stays pending until it rests. An ordinary start (also the context-limit restart) uses the configured model."""
from __future__ import annotations

import json

from . import fallback
from .state import LockBusy, acquire, digest, release

READY = ("idle", "done")
SWITCHED_TEXT = "[hctrl] LLM 오류({what})로 모델을 {to}로 바꿔 이어 갑니다\n하던 일을 이어서 진행하세요."
LIMIT_TOO = "fallback 모델도 한도입니다. 리셋까지 기다립니다"


def request_key(ctx, name: str) -> str | None:
    from . import ctxlimit
    texts = ctxlimit.human_texts(ctx, name)
    return digest(texts[-1]) if texts else None


class OrchFallback:
    def __init__(self, project, h, resumer):
        self.project, self.h, self.resumer = project, h, resumer

    def _used(self, name: str) -> set[str]:
        """The requests already switched (or given up on) for `name`, also by an earlier watcher (the audit log)."""
        from . import unattended as ua
        keys: set[str] = set()
        try:
            lines = ua.audit_path(self.project).read_text().splitlines()
        except OSError:
            return keys
        for line in lines:
            if '"llm_fallback' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("agent") == name and e.get("request"):
                keys.add(e["request"])
        return keys

    @staticmethod
    def _draft(h, ctx, o, a) -> bool:
        from .orchresume import draft_in_pane
        return draft_in_pane(h, (ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id"), o.kind)

    # ------------------------------------------------------------ back to the configured model
    def revert_if_new(self, ctx, tab, o, a, said: list[str]) -> None:
        rec = fallback.record(self.project, o.name)
        if rec is None:
            return
        if not rec.get("new_request"):
            from .orchestrator import last_user_prompt
            typed = last_user_prompt(ctx, o.name)
            key = request_key(ctx, o.name)
            if (typed is not None and typed > float(rec.get("at") or 0)) or (key and rec.get("request") and key != rec["request"]):
                fallback.update(self.project, o.name, new_request=True)
                rec["new_request"] = True
        if not (rec.get("new_request") or rec.get("pending")) or self._draft(self.h, ctx, o, a):
            return  # (a claude revert restarts it, which would wipe what the user is typing)
        result = fallback.revert(ctx, o.name)
        if result in ("reverted", "kept"):
            said.append(f"[hctrl watch] orchestrator '{o.name}': 새 요청이라 fallback 모델에서 "
                        + ("설정 모델로 되돌렸습니다" if result == "reverted" else "되돌리지 않았습니다 (직접 고른 모델 유지)"))
            s = self.resumer.st.get(o.name)
            if s is not None:
                s["fb_seen"] = None

    # ------------------------------------------------------------ an error
    def handle(self, ctx, tab, o, a, status, s, kind: str, reason: str, screen: str, ts, now: float, said: list[str]) -> bool:
        """True: this error is taken care of (switched, waiting, held, or given up): no "continue" and no usual notice."""
        from . import unattended as ua
        from .progress import screen_digest
        rec = fallback.record(self.project, o.name)
        who = {"agent": o.name, "tab": tab.name}
        error = "limit" if kind in ("limit", "wait") else kind
        to = key = None
        if rec is None:
            to = fallback.target(ctx, o.name, error, reason, tab.policy.get("llm_error_patterns"))
            if to is None:
                return False
            key = request_key(ctx, o.name)
            if key is not None and key in self._used(o.name):
                return False  # this request had its switch: the usual handling
        seen = (reason, ts, None if o.kind == "opencode" else screen_digest(screen, o.kind or "claude"))
        if s.get("fb_seen") != seen:  # an agent that has just stopped still settles: act on the second look
            s["fb_seen"] = seen
            s["pending"], s["settle"] = None, None
            return True
        if rec is not None:
            return self._on_fallback_too(o, s, rec, who, kind, reason, ts, said)
        if self._draft(self.h, ctx, o, a):
            if s.get("fb_held") != seen:
                s["fb_held"] = seen
                self.h.notify("hctrl: orchestrator fallback 보류", f"orchestrator '{o.name}': 입력창에 보내지 않은 글이 있어 "
                                                                f"{to}로 전환하지 않았습니다. 보내거나 지우면 전환합니다")
            return True
        v2 = o.kind == "opencode"
        extra = {"request": key, "first": reason[:200]}
        try:
            if v2:
                acquire(self.project, o.name, "fallback")  # claude: the restart takes the lock itself
            try:
                fallback.switch(ctx, o.name, to, extra=extra)
                self._switched(ctx, o, a, status, s, who, to, reason, key, ts, now, said)
            finally:
                if v2:
                    release(self.project, o.name, "fallback")
        except LockBusy:
            return True  # next tick
        except fallback.Unavailable as e:
            ua.audit(self.project, "llm_fallback_giveup", who, role="orchestrator", to=to, reason=str(e)[:200], first=reason[:200], request=key)
            return False
        except fallback.SwitchFailed as e:
            ua.audit(self.project, "llm_fallback_giveup", who, role="orchestrator", to=to, reason=str(e)[:200], first=reason[:200], request=key)
            self.h.notify("LLM fallback 실패", f"orchestrator '{o.name}': {to}로 전환하지 못했습니다 — {e}")
            said.append(f"[hctrl watch] orchestrator '{o.name}': {to}로 전환하지 못했습니다 ({e})")
            self.resumer._consume(s, {"ts": ts})
            s["gave_up"] = True
        return True

    def _switched(self, ctx, o, a, status, s, who, to: str, reason: str, key, ts, now: float, said: list[str]) -> None:
        from . import unattended as ua
        from .runner import wait_ready_grace
        ua.audit(self.project, "llm_fallback", who, role="orchestrator", reason=reason[:200], to=to, request=key, **{"from": o.model})
        self.h.notify("LLM fallback 전환", f"orchestrator '{o.name}': {o.model or '(기본 모델)'} → {to} ({reason[:120]}). "
                                          "대화 전체를 새 모델이 다시 읽습니다")
        said.append(f"[hctrl watch] orchestrator '{o.name}': LLM 오류로 모델을 {to}로 바꿔 이어 갑니다 ({reason[:100]})")
        text = SWITCHED_TEXT.format(what=" ".join(reason.split())[:80], to=to)
        try:
            if o.kind == "claude":
                wait_ready_grace(ctx, o.name)
                self.h.agent_prompt(o.name, text, wait=False)
            else:
                self.resumer._send(ctx, o, a, status, text)
        except Exception as e:  # noqa: BLE001 - it is on the other model but was not told to go on
            self.h.notify("hctrl: orchestrator 이어 하기 실패", f"orchestrator '{o.name}'는 {to}로 바꿨지만 이어서 하라는 지시를 넣지 못했습니다: {e}")
            said.append(f"[hctrl watch] orchestrator '{o.name}': 전환 뒤 지시를 넣지 못했습니다 ({e})")
        if ts is not None:  # the old record is handled
            s["consumed_ts"] = max(s["consumed_ts"], ts)
        s.update(pending=None, settle=None, consumed_flag=False, skip=None, fb_seen=None, since=now, streak=0)

    def _on_fallback_too(self, o, s, rec, who, kind: str, reason: str, ts, said: list[str]) -> bool:
        from . import unattended as ua
        if o.kind == "claude" and kind in ("limit", "wait"):
            if not rec.get("limit_told"):
                fallback.update(self.project, o.name, limit_told=True)
                ua.audit(self.project, "llm_limit_wait", who, role="orchestrator", reason=reason[:200], model=rec["to"])
                self.h.notify("LLM 사용 한도", f"orchestrator '{o.name}': {reason[:160]} — {LIMIT_TOO}")
                said.append(f"[hctrl watch] orchestrator '{o.name}': {LIMIT_TOO} ({reason[:100]})")
            return True
        if not rec.get("gave_up"):
            fallback.update(self.project, o.name, gave_up=True)
            both = f"원래 모델 {rec.get('from') or '(기본)'}: {rec.get('first')} / fallback {rec['to']}: {reason[:160]}"
            ua.audit(self.project, "llm_fallback_giveup", who, role="orchestrator", to=rec["to"], reason=reason[:200],
                     first=rec.get("first"), request=rec.get("request"))
            self.h.notify("LLM fallback 실패", f"orchestrator '{o.name}': {both[:300]}")
            said.append(f"[hctrl watch] orchestrator '{o.name}': fallback 모델에서도 LLM 오류라 더 재개하지 않습니다. {both}")
        if ts is not None:
            s["consumed_ts"] = max(s["consumed_ts"], ts)
        return True
