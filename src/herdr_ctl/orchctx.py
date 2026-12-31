"""An orchestrator whose conversation the context limit broke is restarted in a new one (the watcher's orchresume tick calls
`CtxGuard.one` for every orchestrator before the LLM-error auto-resume looks at it).

Why not the "continue" resume: the same conversation fails the same way (docs/context-limit-probe-claude-agy.md C3), so a
conversation `ctxlimit.check` judges dead (or may still turn dead: the CLI is compacting) is taken away from orchresume.
The restart is `watch.restart(handoff=False, resume=False, tell=False)` (= `hctrl restart --no-handoff`), then the first
instruction (ctxlimit.orch_prompt): the user's last requests read from the old conversation's record, paths and one-liners of the
working state. Once per user request: the same "last human text" is not restarted twice, and a new conversation that
breaks again before the user typed anything new is given up on (notification + `orch_ctx_giveup`). Policy
`llm_context_restart: false`: notification only. What was done is in answers.jsonl (`orch_ctx_restart`, `orch_ctx_giveup`)."""
from __future__ import annotations

import json
import time

from . import ctxlimit, explicit, llmwait, review
from .state import LockBusy, digest

LOOKBACK_S = 600.0  # as orchresume: a conversation that broke longer before the watcher started is the user's to look at
READY = ("idle", "done")


class CtxGuard:
    def __init__(self, project, h, t0: float, on_restart=None):
        self.project, self.h, self.t0, self.on_restart = project, h, t0, on_restart
        self.st: dict[str, dict] = {}

    # ------------------------------------------------------------ what earlier watchers did (the audit log)
    def _history(self, name: str) -> dict:
        from . import unattended as ua
        out = {"last": 0.0, "keys": set(), "gave": set()}
        try:
            lines = ua.audit_path(self.project).read_text().splitlines()
        except OSError:
            return out
        for line in lines:
            if '"orch_ctx_' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("agent") != name:
                continue
            if e.get("event") == "orch_ctx_restart":
                out["last"] = max(out["last"], float(e.get("ts") or 0))
                if e.get("request"):
                    out["keys"].add(e["request"])
            elif e.get("event") == "orch_ctx_giveup" and e.get("sig"):
                out["gave"].add(e["sig"])
        return out

    def _state(self, name: str) -> dict:
        s = self.st.get(name)
        if s is None:
            s = self.st[name] = {**self._history(name), "pending": None}
        return s

    # ------------------------------------------------------------ one orchestrator
    def one(self, ctx, tab, o, a, now: float, said: list[str]) -> bool:
        """True: this orchestrator is taken care of here (dead, or maybe dying): orchresume must not resume it."""
        if o.kind not in ("claude", "opencode"):
            return False
        status = a.get("agent_status")
        if status == "working":
            return False
        s = self._state(o.name)
        since = max(self.t0 - LOOKBACK_S, s["last"])
        reason, wait = ctxlimit.check(ctx, o.name, since, status, now)
        if reason is None:
            return wait is not None  # an overflow that may still recover: not resumed meanwhile
        texts = ctxlimit.human_texts(ctx, o.name)
        key = digest(texts[-1]) if texts else None
        sig = f"{key}:{digest(reason)}"
        who = {"agent": o.name, "tab": tab.name}
        if sig in s["gave"]:
            return True  # this very breakage was already told
        pol = tab.policy.get("llm_context_restart", True)
        why = None
        if not pol:
            why = ctxlimit.ORCH_OFF_MSG
        elif key is not None and key in s["keys"]:
            why = ctxlimit.ORCH_GIVEUP_MSG
        elif key is None and s["last"]:
            why = ctxlimit.ORCH_GIVEUP_MSG  # the new conversation broke before anyone typed into it
        if why:
            return self._giveup(o, who, s, sig, why, reason, said, policy=bool(pol))
        pane = (ctx.state.member(o.name) or {}).get("pane_id") or a.get("pane_id")
        from .orchresume import draft_in_pane
        if draft_in_pane(self.h, pane, o.kind):  # the user is typing: Ctrl+C of the restart would wipe it; try again later
            if s.get("held") != sig:
                s["held"] = sig
                self.h.notify("hctrl: orchestrator 재시작 보류", f"orchestrator '{o.name}': context 한도로 대화가 망가졌지만 입력창에 글이 있어 "
                                                             "재시작하지 않았습니다. 보내거나 지우면 재시작합니다")
            return True
        return self._restart(ctx, tab, o, who, s, sig, key, reason, now, said)

    def _giveup(self, o, who, s, sig, why: str, reason: str, said: list[str], policy: bool = True) -> bool:
        from . import unattended as ua
        s["gave"].add(sig)
        ua.audit(self.project, "orch_ctx_giveup", who, role="orchestrator", reason=reason[:200], sig=sig, policy=policy, restarts=len(s["keys"]))
        self.h.notify("hctrl: orchestrator context 한도", f"orchestrator '{o.name}': {why} ({reason[:100]})")
        said.append(f"[hctrl watch] orchestrator '{o.name}': {why} ({reason[:100]})")
        return True

    def _restart(self, ctx, tab, o, who, s, sig, key, reason: str, now: float, said: list[str]) -> bool:
        from . import unattended as ua
        from .runner import wait_ready_grace
        from .up import clear_pending_brief, pending_brief_path
        from .watch import restart
        # what the new conversation is told is read from the OLD one: before it is stopped
        texts = ctxlimit.human_texts(ctx, o.name)
        carried = explicit.carry_out(ctx, tab, o.name)  # a push asked for before stays asked for
        ctxlimit.wait_unblocked(self.h, o.name)
        try:
            res = restart(ctx, o.name, handoff=False, wait_working=False, resume=False, tell=False)
        except LockBusy:
            return True  # a run/restart holds it: next tick
        except Exception as e:  # noqa: BLE001 - whatever stops the restart is told, once
            return self._giveup(o, who, s, sig, f"새 대화로 재시작하지 못했습니다 — {e}", reason, said)
        if "확인 필요" in res:
            return self._giveup(o, who, s, sig, f"재시작이 끝나지 않았습니다 — {res}", reason, said)
        s["last"] = time.time()
        if key is not None:
            s["keys"].add(key)
        ua.audit(self.project, "orch_ctx_restart", who, role="orchestrator", reason=reason[:200], request=key, n=len(s["keys"]))
        if self.on_restart:
            self.on_restart(o.name)
        llmwait.clear(self.project, o.name, llmwait.HCTRL)
        self.h.notify("hctrl: orchestrator 재시작", f"orchestrator '{o.name}'가 context 한도로 새 대화로 재시작됨")
        said.append(f"[hctrl watch] orchestrator '{o.name}'가 context 한도로 새 대화로 재시작됨 ({reason[:100]})")
        try:
            unclean = wait_ready_grace(ctx, o.name)
            explicit.carry_in(ctx, tab, o.name, carried)
            pb = pending_brief_path(ctx, o.name)
            waiting = review.pending_reviews(self.project, tab.name)
            prompt = ctxlimit.orch_prompt(texts, ctxlimit.work_files(self.project, tab.name), ctxlimit.job_lines(self.project, o.name),
                                          ctxlimit.question_lines(self.project, tab.name), ctxlimit.git_status_lines(self.project.root), brief=pb,
                                          reviews=[line for _, line in waiting])
            if unclean:
                raise RuntimeError("입력창에 보내지 않은 글이 있어 넣지 않았습니다. 창에서 지우고 지시하세요")
            self.h.agent_prompt(o.name, prompt, wait=False)
            pane = (ctx.state.member(o.name) or {}).get("pane_id")
            if o.kind == "opencode" and pane:  # just started: its Enter may have been eaten
                from .up import resend_enter_if_unsent
                resend_enter_if_unsent(ctx, o, pane, prompt)
            for rid, _ in waiting:
                review.mark_run_told(self.project, rid)
            if pb:
                clear_pending_brief(ctx, o.name)
        except Exception as e:  # noqa: BLE001 - the conversation is new but nobody told it what to do
            self.h.notify("hctrl: orchestrator 첫 지시 실패", f"orchestrator '{o.name}'는 새 대화로 시작했지만 첫 지시를 넣지 못했습니다: {e}")
            said.append(f"[hctrl watch] orchestrator '{o.name}': 새 대화의 첫 지시를 넣지 못했습니다 ({e})")
        return True
