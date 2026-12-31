"""Config/role change detection (`hctrl watch`, `hctrl changes`) and agent restart (`hctrl restart`)."""
from __future__ import annotations

import math
import os
import re
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from typing import Callable

import yaml

from .config import check_file, format_issues
from . import agyresp, draft, llmwait, orchresume
from . import progress as progress_mod
from .herdr import PROMPT_NOT_DELIVERED, READY_STATES, HerdrError, agent_status
from .state import LockBusy, State, acquire, digest, lock_holder, read_json, release, write_json
from .up import (
    Ctx,
    Reapplier,
    deliver_pending_brief,
    flows_fingerprint,
    refresh_orchestrator_rules,
    rules_note,
    fingerprint,
    hc_command,
    pending_brief_path,
    reapply_interval_s,
    start_agent,
    sync_mode_titles,
    up,
)

HANDOFF_PROMPT = ("[hctrl] 곧 새 설정으로 다시 시작됩니다. 지금까지의 작업 상태(완료한 것, 진행 중인 것, "
                  "다음에 할 일, 주의점)를 이 파일에 요약해 쓰세요. 전에 쓴 적이 있어도 지금 상태로 "
                  "다시 써야 합니다 (파일을 새로 만드세요): {path}")


@dataclass
class Change:
    name: str
    type: str  # role | restart | relayout | add | remove | flow
    detail: str
    error: str | None = None  # why the last attempt to apply it failed (kept while it stays pending)
    error_at: float | None = None

    @property
    def needs_restart(self) -> bool:
        return self.type == "restart"


LAYOUT_KEYS = ("type", "tab", "cwd", "tab_cwd", "worktree")


def detect(ctx: Ctx, tab: str | None = None) -> list[Change]:
    """Config changes not applied to the running session yet (archived tabs are not watched).
    `tab`: only that tab's members."""
    applied = ctx.state["applied"]
    changes: list[Change] = []
    names = set()
    for t in ctx.cfg.open_tabs:
        if tab is not None and t.name.lower() != tab.lower():
            names.update(m.name for m in t.members)
            continue
        for m in t.members:
            names.add(m.name)
            old = applied.get(m.name)
            new = fingerprint(ctx.project, m)
            if old is None:
                changes.append(Change(m.name, "add", f"새 {m.type} (탭 {t.name})"))
                continue
            diffs = [k for k in ("kind", "model", "effort", "fallback_model", "primary_agent", "args", "permission", "type", "tab", "cwd", "hook", "pre", "auto", "oc", "ocask", "ocperm", "agy", "sl", "relay",
                                 "tab_cwd", "worktree")
                     if old.get(k) != new.get(k)
                     and not (k in ("tab_cwd", "worktree") and "v" not in old)]  # pre-upgrade: never recorded
            detail = ", ".join(f"{k} {old.get(k)!r} → {new.get(k)!r}" for k in diffs)
            # Pane placement (tab, cwd, worktree) and shells can't change in place: restart reuses the pane.
            if diffs and (m.type == "shell" or old.get("type") == "shell"
                          or any(k in LAYOUT_KEYS for k in diffs)):
                changes.append(Change(m.name, "relayout",
                                      detail + f" (재배치 필요: hctrl down {t.name} && hctrl up {t.name})"))
            elif diffs:
                changes.append(Change(m.name, "restart", detail + " (재시작 필요)"))
            elif m.is_agent and old.get("role") != new.get("role"):
                changes.append(Change(m.name, "role", "역할 변경"))
    for name in applied:
        was = (ctx.state.member(name) or {}).get("tab")
        if name not in names and (tab is None or (was or "").lower() == tab.lower()):
            changes.append(Change(name, "remove", "설정에서 삭제됨"))
    if tab is None and ctx.state.get("applied_flows") and ctx.state["applied_flows"] != flows_fingerprint(ctx.cfg):
        changes.append(Change("flows", "flow", "flow 변경 (다음 hctrl run부터 적용)"))
    return changes


# --------------------------------------------------------------- applying
def notify_role(ctx: Ctx, name: str) -> str:
    """Tell a live agent its role changed (agent must be idle)."""
    m = ctx.cfg.member(name)
    from .up import brief_for, seal_brief
    seal_brief(ctx, m)  # the copy a fresh conversation / hand-started agent reads its role from
    brief = brief_for(ctx, m)
    st = agent_status(ctx.h, name)
    if st not in READY_STATES:
        raise RuntimeError(f"'{name}' 상태가 {st}라 지금은 알릴 수 없습니다")
    if orchresume.draft_in_pane(ctx.h, (ctx.state.member(name) or {}).get("pane_id"), m.kind):
        why = f"'{name}' 입력창에 보내지 않은 글이 있어 알리지 않았습니다. 보내거나 지운 뒤 hctrl role {name} --apply"
        ctx.h.notify("hctrl: 역할 변경 알림 보류", why)
        raise RuntimeError(why)
    acquire(ctx.project, name, "role-apply")
    try:
        ctx.h.agent_prompt(name, f"[hctrl] 역할이 변경됐습니다. {brief} 파일을 다시 읽고 새 역할을 따르세요. "
                                 "확인했으면 '확인'이라고만 답하세요.", wait=True, timeout_ms=120000)
    finally:
        release(ctx.project, name, "role-apply")
    ctx.state["applied"][name] = fingerprint(ctx.project, m)
    ctx.state.save()
    return f"{name}: 새 역할을 알렸습니다"


STALLED_IDLE_S = 90.0  # a stalled handoff prompt: give up if the agent stays idle with no file this long
_sleep = time.sleep    # tests replace these two
_now = time.time


class HandoffMissing(RuntimeError):
    """The agent answered the handoff prompt (turned=True) or never started on it, without a file."""

    def __init__(self, msg: str, turned: bool):
        super().__init__(msg)
        self.turned = turned


def _missing(name: str, path, turned: bool) -> HandoffMissing:
    return HandoffMissing(f"인수인계 파일이 작성되지 않았습니다: {path} (agent가 응답하지 못하면, 예: LLM 오류·"
                          f"context 한도, 인수인계 없이 새로 시작: _hc 탭 [r] → [n], 변경 반영에서 [f], "
                          f"또는 hctrl restart {name} --no-handoff)", turned)


def _await_handoff(ctx: Ctx, name: str, path, timeout_s: float) -> None:
    """herdr's `prompt --wait` gives up (agent_prompt_stalled) when the agent does not LOOK busy
    within 5 s, but the prompt was already typed in. Wait for the file and for the turn to end."""
    start = _now()
    seen_busy = False
    idle_since = None
    while _now() - start < timeout_s:
        st = agent_status(ctx.h, name)
        if st == "blocked":
            raise RuntimeError(f"'{name}'가 인수인계 중 승인 대기에 걸렸습니다. 화면에서 처리한 뒤 다시 반영하세요")
        if st is None:
            raise RuntimeError(f"'{name}'가 인수인계 중에 종료됐습니다")
        seen_busy = seen_busy or st not in READY_STATES
        written = path.exists() and path.read_text().strip()
        if written and st in READY_STATES:
            return
        if not written and not seen_busy and _now() - start > STALLED_IDLE_S:
            break  # the prompt never started a turn
        if not written and seen_busy and st in READY_STATES:  # the turn ended without writing it
            idle_since = idle_since or _now()
            if _now() - idle_since > 5:
                raise _missing(name, path, turned=True)
        else:
            idle_since = None
        _sleep(1.0)
    raise _missing(name, path, turned=seen_busy)


def _wait_agent_gone(ctx: Ctx, name: str, pane: str | None = None, timeout_s: float = 10.0) -> bool:
    """The shell prompt can be back a moment before herdr notices the agent exited; starting the
    new agent in that gap is refused (or the name lands on the dying record). Wait until herdr no
    longer lists it, nor any agent in `pane` (one started there by hand has no name)."""
    deadline = time.time() + timeout_s
    while True:
        try:
            if not any(a.get("name") == name or (pane and a.get("pane_id") == pane)
                       for a in ctx.h.agent_list()):
                return True
        except HerdrError:
            pass
        if time.time() >= deadline:
            return False
        _sleep(0.3)


START_CHECK_S = 3.0  # after a start: how long the new agent must stay listed under its name


def _started_alive(ctx: Ctx, name: str, pane: str) -> bool:
    """herdr accepted the start; check the agent is still listed under its name a moment later.
    A CLI that quits right away (e.g. resuming a conversation it cannot load) leaves the pane at a
    shell with no agent, which used to be reported as "재시작 완료"."""
    for i in range(int(START_CHECK_S / 0.5) + 1):
        if i:
            _sleep(0.5)
        try:
            if not any(a.get("name") == name and a.get("pane_id") == pane for a in ctx.h.agent_list()):
                return False
        except HerdrError:
            pass
    return True


def _wait_shell(ctx: Ctx, pane: str, timeout_s: float = 20.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if ctx.h.pane_shell_idle(pane):
            return True
        time.sleep(0.5)
    return False


DRAFT_RECHECK_S = 3.0  # collect_handoff: how long unsent text in the box may stay before the handoff is refused
DRAFT_RECHECK_STEP_S = 0.5


def _clear_of_draft(ctx: Ctx, name: str, kind: str | None, timeout_s: float,
                    recheck_s: float | None = None) -> draft.Draft | None:
    """A handoff request typed into a box with unsent text would be sent together with it. Text that is only just being
    sent (hctrl's own notice, a turn about to start) goes within moments, so the box is looked at again for `recheck_s`
    first; once it is gone, wait for the agent's turn to end. Text that stays is saved to a file, the box is emptied and
    the text returned, to be typed back later (draft.py). RuntimeError, with nothing deleted, when that cannot be done
    for certain."""
    pane = (ctx.state.member(name) or {}).get("pane_id")
    kind = kind or "claude"

    def refuse(why: str):
        raise RuntimeError(f"'{name}' 입력창에 보내지 않은 글이 있어 인수인계를 요청하지 않았습니다: {why}. 보내거나 지운 뒤 다시 하거나 "
                           f"hctrl restart {name} --no-handoff (보이는 글을 저장하고 입력창은 지워집니다)")

    def busy() -> bool:
        if orchresume.draft_in_pane(ctx.h, pane, kind):
            return True
        found, d = draft.inspect(ctx.h, pane, kind)
        return not found and d is not None and bool(d.why)  # taller than the screen

    def wait_turn():
        st = agent_status(ctx.h, name)
        if st is not None and st not in READY_STATES:  # the sent text started a turn: let it end first
            if st != "blocked":
                res = ctx.h.agent_wait(name, timeout_ms=int(timeout_s * 1000))
                st = (res.get("agent") or {}).get("agent_status")
            if st == "blocked":
                raise RuntimeError(f"'{name}'가 승인 대기 중이라 인수인계를 요청하지 않았습니다. 화면에서 먼저 처리하세요")

    if not busy():
        return None
    wait = DRAFT_RECHECK_S if recheck_s is None else recheck_s
    for _ in range(max(1, math.ceil(wait / DRAFT_RECHECK_STEP_S))):
        _sleep(DRAFT_RECHECK_STEP_S)
        if not busy():
            break
    wait_turn()
    if not busy():
        return None
    _, d = draft.inspect(ctx.h, pane, kind)
    if kind not in draft.CLEARABLE:
        refuse(f"{kind}의 입력창은 안전하게 비울 방법이 없습니다")
    if d is None:
        refuse("입력창의 글을 읽지 못했습니다")
    if d.why:
        refuse(d.why)
    if d.text and not draft.only_marks(d):
        try:
            draft.save(ctx.project, name, d)
        except OSError as e:
            refuse(f"글을 저장하지 못했습니다 ({e})")
    _, now = draft.inspect(ctx.h, pane, kind)  # right before the key: still the text that was saved?
    if now is None or now.why or draft.compact(now.text) != draft.compact(d.text):
        refuse("읽는 사이에 글이 바뀌었습니다")
    if not draft.clear(ctx.h, pane, kind):
        refuse("입력창이 비워지지 않았습니다" + (f" (저장한 글: {d.path})" if d.path else ""))
    return d if d.path else None


def collect_handoff(ctx: Ctx, name: str, timeout_s: float = 1800, keep: list | None = None) -> Path:
    """Ask live agent `name` (idle) to write its handoff file and wait for it. Raises HandoffMissing
    (or RuntimeError) when no file came. Unsent text in its box is taken out for the request and typed back
    afterwards; with `keep`, it is appended there instead (the caller types it back, into the restarted agent)."""
    m = ctx.cfg.member(name)
    pane = (ctx.state.member(name) or {}).get("pane_id")
    taken = _clear_of_draft(ctx, name, m.kind if m else None, timeout_s)
    try:
        hp = _ask_handoff(ctx, name, timeout_s)
    except BaseException as e:
        if taken is not None:
            note = draft.put_back(ctx, name, pane, taken)
            e.args = (f"{e.args[0] if e.args else e} — {note}", *e.args[1:])
        raise
    if taken is not None:
        if keep is None:
            draft.put_back(ctx, name, pane, taken)
        else:
            keep.append(taken)
    return hp


def _ask_handoff(ctx: Ctx, name: str, timeout_s: float) -> Path:
    hp = (ctx.project.handoff_dir / f"{name}.md").resolve()
    ctx.project.handoff_dir.mkdir(parents=True, exist_ok=True)
    # an earlier handoff of this agent: it may answer "already written, nothing changed"
    previous = hp.read_text() if hp.exists() else ""
    hp.unlink(missing_ok=True)
    turned = True  # `prompt --wait` returned: the agent finished a turn on it
    t0 = _now()
    try:
        try:
            ctx.h.agent_prompt(name, HANDOFF_PROMPT.format(path=hp), wait=True,
                               timeout_ms=int(timeout_s * 1000))
        except HerdrError as e:
            if e.code in PROMPT_NOT_DELIVERED:
                raise RuntimeError(f"인수인계 요청 실패: {e}") from e
            # The prompt may already be typed in (stalled, wait timeout, a dropped socket, ...): keep waiting
            # for the file within what is left of the timeout instead of giving up on the agent's turn.
            _await_handoff(ctx, name, hp, max(timeout_s - (_now() - t0), 1.0))
    except HandoffMissing as e:
        turned = e.turned
    if not (hp.exists() and hp.read_text().strip()):
        if not (turned and previous.strip()):
            raise _missing(name, hp, turned)
        hp.write_text(previous)  # the agent kept its earlier handoff as current
    return hp


STOP_HOLDER_WAIT_S = 10.0  # `restart --stop-holder`: how long the stopped run's lock may take to go


def holder_run(holder: dict | None) -> str | None:
    """The run/job id holding an agent lock; None for any other holder (restart, role-apply, relocate): not to be stopped."""
    owner = str((holder or {}).get("owner") or "")
    return owner if re.fullmatch(r"[rj]\d{4,}", owner) else None


def busy_message(e: LockBusy) -> str:
    rid = holder_run(e.holder)
    if rid is None:
        return str(e)
    return f"{e}. 작업 {rid}을(를) 중단하고 재시작하려면: hctrl restart {e.name} --stop-holder"


def stop_holder(ctx: Ctx, e: LockBusy) -> str:
    """Stop the run that holds the lock and wait for the lock to go. Returns the run id."""
    from .runner import stop
    rid = holder_run(e.holder)
    stop(ctx, rid)
    deadline = _now() + STOP_HOLDER_WAIT_S
    while (lock_holder(ctx.project, e.name) or {}).get("owner") == rid:
        if _now() >= deadline:
            raise RuntimeError(f"{rid}을(를) 중단했지만 '{e.name}'의 잠금이 {STOP_HOLDER_WAIT_S:g}초 안에 풀리지 않았습니다. "
                               "hctrl status로 확인한 뒤 다시 재시작하세요")
        _sleep(0.2)
    return rid


def _nothing_open(ctx: Ctx, m) -> bool:
    """An opencode agent herdr reports as `blocked` although it certainly waits for nobody (ocadapter.stale_blocked),
    for HC_STALE_BLOCKED_S in a row. Anything uncertain is False: `blocked` stays an approval wait."""
    from .ocadapter import stale_blocked_now
    from .runner import stale_blocked_s
    if m.kind != "opencode":
        return False
    end = _now() + stale_blocked_s()
    while agent_status(ctx.h, m.name) == "blocked" and stale_blocked_now(ctx, m.name):
        if _now() >= end:
            return True
        _sleep(min(1.0, max(0.05, end - _now())))
    return False


def restart(ctx: Ctx, name: str, handoff: bool = True, wait_working: bool = True,
            timeout_s: float = 1800, resume: bool = False, tell: bool = True, lock_owner: str | None = None,
            model: str | None = None, notices: list[str] | None = None, keep_draft: bool = True) -> str:
    """Stop agent `name` and start it again in the same pane with the current config.
    resume: continue the same conversation (reloads skills/MCP/settings, keeps the context); when the
    agent's CLI cannot, falls back to a handoff (or a fresh start with handoff=False).
    tell: let the tab's orchestrator know. With tell=False, a list given as `notices` gets the notice text instead (the
    caller sends it later, e.g. restart_tab bundles them).
    lock_owner: the caller (a run's step, runner.py) already holds the agent's lock under this owner and keeps it: restart
    neither takes nor drops the lock then (dropping and retaking it would let another run in between).
    model: continue the conversation on this model instead of the configured one (resume only: refused before anything is
    stopped when there is no conversation to continue).
    keep_draft: unsent text in the input box is saved and typed back into the restarted agent, without Enter (not for a
    run's step, which sends its prompt next: the file is only named)."""
    m = ctx.cfg.member(name)
    if m is None or not m.is_agent:
        raise KeyError(f"'{name}'는 설정된 agent가 아닙니다")
    rec = ctx.state.member(name)
    if not rec:
        raise RuntimeError(f"'{name}'의 창이 없습니다 (hctrl up)")
    pane = rec["pane_id"]
    notice = None
    if handoff:
        from . import agy
        if agy.handoff_blocked(m):  # it could not write the handoff: start without one and say so
            handoff, notice = False, agy.NO_HANDOFF_NOTICE
    if lock_owner is None:
        acquire(ctx.project, name, "restart")
    else:
        held = lock_holder(ctx.project, name)
        if not held or held.get("owner") != lock_owner or int(held.get("pid") or 0) != os.getpid():
            raise RuntimeError(f"'{name}'의 잠금을 {lock_owner}가 쥐고 있지 않습니다")
    try:
        from .up import adopt_agent
        st = agent_status(ctx.h, name)
        adopted = None
        if st is None:  # an agent started by hand in the pane: stop it like ours
            adopted = adopt_agent(ctx, name)
            st = adopted.get("agent_status") if adopted else None
        stuck = st == "blocked" and _nothing_open(ctx, m)  # `herdr agent prompt` refuses it: only typing works
        if st == "blocked" and not stuck:
            raise RuntimeError(f"'{name}'가 승인 대기 중이라 재시작하지 않습니다. 화면에서 먼저 처리하세요")
        if st is not None and st not in READY_STATES and not stuck:
            if not wait_working:
                raise RuntimeError(f"'{name}'가 작업 중({st})입니다")
            res = ctx.h.agent_wait(name, timeout_ms=int(timeout_s * 1000))
            st = (res.get("agent") or {}).get("agent_status")
            stuck = st == "blocked" and _nothing_open(ctx, m)
            if st == "blocked" and not stuck:
                raise RuntimeError(f"'{name}'가 승인 대기 중이라 재시작하지 않습니다")
        from .up import (
            FOREIGN_TUI,
            live_session,
            load_sessions,
            resume_id,
            update_sessions,
        )
        resume_failed = False
        sess = live_session(ctx, name) if st is not None else None
        if st is None and ctx.state["attention"].get(name) == FOREIGN_TUI.format(name=name):
            sess = load_sessions(ctx.project).get(name)  # not the TUI's conversation: back to the member's own
        rid = resume_id(ctx, m, sess) if resume else None
        if model and not rid:
            raise RuntimeError(f"'{name}'의 이어 갈 대화를 찾지 못해 다른 모델로 이어 갈 수 없습니다")
        if rid:
            update_sessions(ctx.project, lambda rec: rec.update({name: {"agent": m.kind, "id": rid, "at": time.time()}}))
        handoff_path = None
        held: list = []  # unsent text taken from the box, to type back
        newer = None  # typed while the handoff ran
        hp = (ctx.project.handoff_dir / f"{name}.md").resolve()
        # a hand-started agent with no conversation yet has nothing to hand off
        if handoff and st is not None and not rid and not (adopted and sess is None):
            if stuck:
                raise RuntimeError(f"'{name}'가 blocked로 멈춰 있어 인수인계를 요청할 수 없습니다. 인수인계 없이 새로 시작: "
                                   f"hctrl restart {name} --no-handoff")
            handoff_path = collect_handoff(ctx, name, timeout_s, keep=held)
        elif handoff and st is None and hp.exists() and hp.read_text().strip() \
                and hp.stat().st_mtime > float(rec.get("started_at") or 0):
            handoff_path = hp  # an earlier attempt got the handoff written, then failed to start
        try:
            if st is not None:
                from .runner import wait_ready_grace
                wait_ready_grace(ctx, name)  # just started: /exit and ctrl+c would be dropped
                if keep_draft:
                    found = _save_before_stop(ctx, name, pane, m.kind)  # ctrl+c below would wipe it
                    if found is not None and held:
                        newer = found
                    elif found is not None:
                        held.append(found)
                _stop_agent(ctx, name, pane, typed=stuck, kind=m.kind)
            elif not ctx.h.pane_shell_idle(pane):
                _stop_stray_agent(ctx, pane)  # an agent CLI herdr lost track of (or started by hand)
            if not ctx.h.pane_shell_idle(pane):
                names = _foreground(ctx, pane)
                running = ", ".join(names) or "다른 프로그램"
                from .herdr import AGENT_KINDS
                cli = next((n for n in names if n in AGENT_KINDS), None)
                what = (f"{cli} 종료 훅 실행 중일 수 있습니다: {running}" if cli and _exit_hooks(ctx, pane)
                        else f"{running} 실행 중")
                raise RuntimeError(f"'{name}' 창이 쉘 프롬프트로 돌아오지 않았습니다 ({what}). "
                                   "창에서 직접 종료한 뒤 다시 반영하세요")
            _wait_agent_gone(ctx, name, pane)
            if not rid:
                update_sessions(ctx.project, lambda rec: rec.pop(name, None))
            other = {"model": model} if model else {}
            why = start_agent(ctx, m, pane, handoff_path, resume=rid, **other)
            if why and why.startswith("시작 실패"):  # one more try: herdr may still be settling the pane
                _sleep(2.0)
                if ctx.h.pane_shell_idle(pane):
                    _wait_agent_gone(ctx, name, pane)
                    why = start_agent(ctx, m, pane, handoff_path, resume=rid, **other)
            if why is None and not _started_alive(ctx, name, pane):
                if rid and ctx.h.pane_shell_idle(pane):
                    # the conversation could not be continued (e.g. past the context limit): a new one
                    _wait_agent_gone(ctx, name, pane)
                    update_sessions(ctx.project, lambda rec: rec.pop(name, None))
                    rid, resume_failed = None, True
                    why = start_agent(ctx, m, pane, handoff_path)
                    if why is None and not _started_alive(ctx, name, pane):
                        why = "시작 실패: agent가 시작 직후 종료됐습니다"
                else:
                    why = "시작 실패: agent가 시작 직후 종료됐습니다"
            ctx.state.save()
            if why and why.startswith("시작 실패"):
                raise RuntimeError(f"'{name}' {why}. 창은 쉘 상태입니다. 다시 반영하면 "
                                   + ("이미 써 둔 인수인계 파일로 " if handoff_path else "") + "시작합니다")
        except BaseException as e:
            if held:  # back into an agent that is still there, else say where it is
                note = draft.put_back(ctx, name, pane, held[0]) if agent_status(ctx.h, name) is not None \
                    else f"입력창의 글: {held[0].path}"
                e.args = (f"{e.args[0] if e.args else e} — {note}", *e.args[1:])
            raise
        kept = None
        if held:
            if newer is not None:
                kept = f"그 사이 새로 친 글이 있어 다시 넣지 않았습니다: {held[0].path}, {newer.path}"
            elif why or lock_owner is not None:
                kept = f"입력창의 글은 다시 넣지 않았습니다: {held[0].path}"
            else:
                kept = draft.put_back(ctx, name, pane, held[0])
            if not held[0].restored or "다시 넣었습니다" not in kept:
                ctx.h.notify("hctrl: 입력창의 글", f"{name}: {kept}")
    finally:
        if lock_owner is None:
            release(ctx.project, name, "restart")
    if tell or notices is not None:
        text = (f"[hctrl] '{name}'가 " + ("같은 대화로 다시 시작됐습니다 (설정·skill·MCP 다시 불러옴)."
                                          if rid else "새 설정으로 재시작됐습니다.") +
                (f" 인수인계: {handoff_path}" if handoff_path else "") +
                (f" {kept}" if kept and "다시 넣었습니다" not in kept else ""))
        if tell:
            _tell_orchestrator(ctx, m, text)
        else:
            notices.append(text)
    how = " (대화 유지)" if rid else (f" (인수인계 {handoff_path.name})" if handoff_path else "")
    if resume_failed:
        how += " — 이어 갈 대화로 시작하지 못해 새 대화로 시작"
    elif resume and not rid and st is not None:
        how += " — 이어 갈 대화를 찾지 못해 " + ("인수인계로 새로 시작" if handoff_path else "새로 시작")
    if notice and not rid:
        how += f" — {notice}"
    text_note = f" — {kept}" if kept else ""
    if why:
        return f"{name}: 재시작했지만 확인 필요 — {why}{text_note}"
    return f"{name}: 재시작 완료{how}{text_note}"


def _save_before_stop(ctx: Ctx, name: str, pane: str, kind: str | None) -> draft.Draft | None:
    """What is unsent in the box, saved, as far as it can be read; None when there is nothing to keep. A failing save
    raises: nothing is to be wiped then."""
    _, d = draft.inspect(ctx.h, pane, kind)
    if (d is None or not (d.text or d.shell)) and orchresume.draft_in_pane(ctx.h, pane, kind) \
            and not (kind != "opencode" and agent_status(ctx.h, name) == "blocked"):  # a dialog is no one's text
        d = draft.visible(ctx.h, pane, kind)  # something is there that cannot be read for certain
    if d is None or not d.text or draft.only_marks(d):
        return None
    try:
        draft.save(ctx.project, name, d)
    except OSError as e:
        raise RuntimeError(f"'{name}' 입력창의 글을 저장하지 못해 재시작하지 않았습니다: {e}") from e
    return d


def _stop_agent(ctx: Ctx, name: str, pane: str, typed: bool = False, kind: str | None = None) -> None:
    """typed: the agent is stuck `blocked`, so /exit goes into its window. With a draft in the input box nothing is typed
    ("/exit" would be appended to it and the whole sent as an instruction): Ctrl+C clears the box and quits."""
    h = ctx.h
    draft = orchresume.draft_in_pane(h, pane, kind)
    if not draft:
        try:
            if not typed:
                h.agent_prompt(name, "/exit", wait=False)
            else:
                h.pane_send_text(pane, "/exit")
                h.pane_send_keys(pane, "Enter")
        except HerdrError:
            pass
        if _wait_shell(ctx, pane, 15):
            return
        if _wait_exit_hooks(ctx, pane):
            return
    for _ in range(2):
        _ctrl_c_burst(ctx, pane)
        if _wait_shell(ctx, pane, 5) or (draft and _wait_exit_hooks(ctx, pane)):
            return


EXIT_HOOK_WAIT_S = 45.0  # how long past the first 15 s a quitting agent CLI may keep running its exit hooks


def exit_hook_wait_s() -> float:
    return float(os.environ.get("HC_EXIT_HOOK_WAIT_S", EXIT_HOOK_WAIT_S))


def _exit_hooks(ctx: Ctx, pane: str) -> list[str]:
    """Foreground processes of the pane that are not an agent CLI. After /exit these are the CLI's own exit hooks
    (claude's SessionEnd hooks: node, sh, python ...): it is quitting, not stuck. Judged by 'something besides the
    agent CLI is in the foreground', not by a list of hook names."""
    from .herdr import AGENT_KINDS
    return [n for n in _foreground(ctx, pane) if n not in AGENT_KINDS]


def _wait_exit_hooks(ctx: Ctx, pane: str) -> bool:
    """/exit was typed and the pane is still not at its shell after 15 s. While exit hooks run alongside the agent CLI,
    wait for them without Ctrl+C (it would cut them off, or hit the hook instead of quitting claude), up to
    EXIT_HOOK_WAIT_S. True when the shell is back; False when no hook is running (a CLI that does not leave: the
    caller presses Ctrl+C) or the limit passed."""
    deadline = time.time() + exit_hook_wait_s()
    while _exit_hooks(ctx, pane):
        if ctx.h.pane_shell_idle(pane):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)
    return ctx.h.pane_shell_idle(pane)


def _ctrl_c_burst(ctx: Ctx, pane: str) -> None:
    """Ctrl+C pressed in quick succession: claude quits only on a second press within about a
    second (the first interrupts a turn or clears the input); one press every few seconds never
    gets it out."""
    for i in range(3):
        if i:
            _sleep(0.3)
            if ctx.h.pane_shell_idle(pane):
                return
        try:
            ctx.h.pane_send_keys(pane, "ctrl+c")
        except HerdrError:
            return


def _foreground(ctx: Ctx, pane: str) -> list[str]:
    try:
        return [n for n in ctx.h.pane_foreground_names(pane) if n]
    except HerdrError:
        return []


def _stop_stray_agent(ctx: Ctx, pane: str) -> None:
    """Quit an agent CLI running in the pane that herdr does not list as an agent (herdr lost it,
    or it was started there by hand). Anything else (a build, an editor) is left alone."""
    from .herdr import AGENT_KINDS
    if not any(n in AGENT_KINDS for n in _foreground(ctx, pane)):
        return
    for _ in range(2):
        _ctrl_c_burst(ctx, pane)
        if _wait_shell(ctx, pane, 5):
            return


def _tell_orchestrator(ctx: Ctx, m, text: str) -> None:
    tab = ctx.cfg.tab(m.tab)
    if not tab or not tab.orchestrator or tab.orchestrator.name == m.name:
        return
    oname = tab.orchestrator.name
    pane = (ctx.state.member(oname) or {}).get("pane_id")
    try:
        st = agent_status(ctx.h, oname)
        from . import ctxlimit
        if st in READY_STATES and ctxlimit.broken(ctx, oname, st):  # a conversation the context limit broke fails on this too
            ctx.h.notify("hctrl: orchestrator에게 전달 못 함", f"(context 한도로 대화가 망가져 보내지 않음) {text}")
            return
        if st in READY_STATES \
                and not orchresume.draft_in_pane(ctx.h, pane, tab.orchestrator.kind):
            ctx.h.agent_prompt(oname, text, wait=False)
            return
    except HerdrError:
        pass
    ctx.h.notify("hctrl: orchestrator에게 전달 못 함", text)


def remove_member(ctx: Ctx, name: str) -> str:
    rec = ctx.state.member(name)
    if rec:
        try:
            ctx.h.pane_close(rec["pane_id"])
        except HerdrError:
            pass
    ctx.state["members"].pop(name, None)
    ctx.state["applied"].pop(name, None)
    ctx.state.save()
    return f"{name}: 창을 닫았습니다"


def apply_change(ctx: Ctx, ch: Change, action: str, handoff: bool = True) -> str:
    """action: notify | restart | add | remove | skip | ack | move (relayout: the whole tab, relocate.py)"""
    if action == "skip":
        return f"{ch.name}: 건너뜀"
    if ch.type == "flow":
        note = rules_note(refresh_orchestrator_rules(ctx))  # before recording: a failure leaves the change pending
        ctx.state["applied_flows"] = flows_fingerprint(ctx.cfg)
        ctx.state.save()
        return "flow 변경 확인" + (f" · {note}" if note else "")
    if ch.type == "relayout" and action == "ack":
        m = ctx.cfg.member(ch.name)
        if m is None:
            raise KeyError(f"'{ch.name}'가 설정에 없습니다")
        ctx.state["applied"][ch.name] = fingerprint(ctx.project, m)
        ctx.state.save()
        return f"{ch.name}: 확인함 (창 배치는 hctrl down {m.tab} && hctrl up {m.tab}로 반영)"
    if ch.type == "relayout" and action == "move":
        m = ctx.cfg.member(ch.name)
        if m is None:
            raise KeyError(f"'{ch.name}'가 설정에 없습니다")
        from .relocate import relocate_tab
        return f"탭 {m.tab}: " + "; ".join(relocate_tab(ctx, m.tab))
    if action == "notify":
        return notify_role(ctx, ch.name)
    if action == "restart":
        return restart(ctx, ch.name, handoff=handoff)
    if action == "fresh":
        return restart(ctx, ch.name, handoff=False)
    if action == "add":
        m = ctx.cfg.member(ch.name)
        rep = up(ctx, tab=m.tab, start_watch=False, resume=True)  # a closed tab continues its conversations
        return f"{ch.name}: 추가됨 — " + "; ".join(rep.lines())
    if action == "remove":
        return remove_member(ctx, ch.name)
    raise ValueError(action)


def default_actions(ch: Change) -> list[str]:
    return {"role": ["notify", "restart", "fresh", "skip"], "restart": ["restart", "fresh", "skip"],
            "relayout": ["move", "ack", "skip"],
            "add": ["add", "skip"], "remove": ["remove", "skip"], "flow": ["ack"]}[ch.type]


# ------------------------------------------------------------------ watch
def pending_path(project):
    return project.var_dir / "pending_changes.json"


def _key(c) -> tuple:
    get = c.get if isinstance(c, dict) else lambda k: getattr(c, k)
    return get("name"), get("type"), get("detail")


def with_errors(project, changes: list[Change]) -> list[Change]:
    """Fill in the last failure saved for each still-pending change (detect() knows nothing of it)."""
    old = {_key(c): c for c in load_pending(project) if isinstance(c, dict) and c.get("error")}
    for ch in changes:
        prev = old.get(_key(ch))
        if prev and ch.error is None:
            ch.error, ch.error_at = prev["error"], prev.get("error_at")
    return changes


def record_failure(project, ch: Change, err, echo: bool = False) -> None:
    """Remember why applying `ch` failed (pending_changes.json) and put one line in hc.log."""
    ch.error, ch.error_at = str(err), time.time()
    line = f"[hctrl] 변경 반영 실패: {ch.name} — {err}"
    (say if echo else log_line)(project, line)


def save_pending(project, changes: list[Change]) -> None:
    with_errors(project, changes)  # a change still waiting keeps its last error; solved or gone ones lose it
    write_json(pending_path(project), [asdict(c) for c in changes])


def error_line(error: str, at: float | None) -> str:
    """'지난 반영 실패 (HH:MM): <이유>'"""
    return "지난 반영 실패" + (f" ({time.strftime('%H:%M', time.localtime(at))})" if at else "") + f": {error}"


def load_pending(project) -> list[dict]:
    return read_json(pending_path(project), []) or []

def _custom_role_files(project) -> list:
    """role_file paths named in config.yaml (best effort: a broken config just yields none)."""
    try:
        data = yaml.safe_load(project.config_path.read_text())
        root = project.root.resolve()
        out = set()
        for tdata in (data.get("tabs") or {}).values():
            for adata in ((tdata or {}).get("agents") or {}).values():
                rf = (adata or {}).get("role_file")
                if isinstance(rf, str) and rf:
                    p = (project.root / rf).resolve()
                    if p.is_relative_to(root):
                        out.add(p)
        return sorted(out)
    except Exception:
        return []


def _signature(project) -> str:
    parts = []
    roles = sorted(project.roles_dir.glob("*.md")) if project.roles_dir.exists() else []
    for p in [project.config_path, *roles, *_custom_role_files(project)]:
        try:
            # content, not just mtime: two quick edits can share an mtime tick (coarse fs clocks)
            parts.append(f"{p}:{p.stat().st_mtime_ns}:{digest(p.read_text(errors='replace'))}")
        except OSError:
            parts.append(f"{p}:-")
    return digest("|".join(parts))


def watch_once(project, h, last_sig: str | None, which=None) -> tuple[str, list[Change] | None, str | None]:
    """One poll. Returns (signature, changes or None if unchanged, error text)."""
    sig = _signature(project)
    if sig == last_sig:
        return sig, None, None
    kw = {"which": which} if which else {}
    cfg, issues = check_file(project.config_path, **kw)
    if cfg is None:
        return sig, [], format_issues(issues)
    ctx = Ctx(project, cfg, h, State(project))
    changes = detect(ctx)
    save_pending(project, changes)  # separate file: never rewrites state.json concurrently
    return sig, changes, None


def pull_tab_titles(project, h, which=None) -> list[str]:
    """Tabs renamed in herdr → config `title` (up.pull_titles). Reads state.json, never writes it."""
    from .up import pull_titles
    kw = {"which": which} if which else {}
    cfg, _ = check_file(project.config_path, **kw)
    if cfg is None:
        return []
    return pull_titles(Ctx(project, cfg, h, State(project)), rename_rest=True)


def sync_wait_labels(project, h, last: dict[str, str], now: float | None = None) -> None:
    """Pane names show an LLM retry wait: `🟡 재시도 42초 후 (3/10) │ hctrl:<name>` (🔴 from attempt 7, 🟢 once recovered), back to `hctrl:<name>` when it is over.
    Only the hc tab's watcher does this. `last` remembers the label each pane was given: herdr is called on a change only
    (the first look at a pane renames it too, which also undoes a label left behind by an earlier watcher)."""
    cfg, _ = check_file(project.config_path)
    if cfg is None:
        return
    st = State(project)
    waits = llmwait.load(project, now)
    for t in cfg.open_tabs:
        for m in t.members:
            pane = (st.member(m.name) or {}).get("pane_id")
            if not pane:
                continue
            want = llmwait.pane_label(m.name, waits.get(m.name), now)
            if last.get(pane) == want:
                continue
            try:
                h.pane_rename(pane, want)
            except HerdrError:
                continue
            last[pane] = want


MENU_LINES = ("[Tab] 대상 탭 바꾸기  [s] 설정  [c] 변경 반영  [t] 상태  [l] 화면 지우기",
              "[p] 질문  [r] 재시작  [x] 탭 종료  [o] 탭 열기  [D] 탭 설정 삭제  [?] 도움말")
MENU = "  ".join(MENU_LINES)
CANCELLED = "[hctrl] 취소했습니다 (바뀐 것 없음)"
LOG_MAX = 1_000_000
KEY_LABELS = {"s": "설정", "c": "변경 반영", "t": "상태", "p": "질문", "r": "재시작", "x": "탭 종료",
              "o": "탭 열기", "D": "탭 설정 삭제", "?": "도움말", "l": "화면 지우기"}


def log_path(project) -> Path:
    return project.var_dir / "hc.log"


def log_line(project, text: str) -> None:
    """Append to .herdr-flow/var/hc.log (rotated once to hc.log.1 past 1 MB). Never raises."""
    try:
        path = log_path(project)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_MAX:
            os.replace(path, path.with_name(path.name + ".1"))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as f:
            f.write("".join(f"{stamp} {ln}\n" for ln in (text.splitlines() or [""])))
    except OSError:
        pass


def say(project, text: str) -> None:
    """A line the watcher prints itself: on screen and in hc.log."""
    print(text, flush=True)
    log_line(project, text)


BRIDGE_CHECK_S = 60.0  # how often watch makes sure the opencode 2.x bridge runs (and is the installed version)
MENU_COMMANDS = {"c": ["changes"], "t": ["status"], "p": ["pending"]}
HELP = """\
[hctrl] _hc 메뉴 도움말 — 맨 위 '대상'이 지금 고른 탭입니다. 키는 그 탭에만 적용됩니다.
  [Tab] / ←→ / 숫자   대상 탭 바꾸기 (0 = 전체). worktree 탭(별도 workspace)도 여기서 고릅니다.
  [s] 설정 화면(브라우저)   [c] 변경 반영   [t] 상태   [p] 답을 기다리는 질문
  [l] / Ctrl-L  화면 지우기. 명령 키(s c t p r x o D ?)를 누를 때도 이전 출력을 지우고 구분선을 찍습니다
                (대상 탭 전환과 감시 이벤트 로그는 지우지 않음). 지운 내용은 .herdr-flow/var/hc.log 에 남습니다
  [r] 재시작: 먼저 [a] 탭 전체 또는 목록의 agent 번호(그 탭의 agent만. 10개 이상이면 번호+Enter), 이어서
      [c] 같은 대화로 이어서(설정·skill·MCP 다시 불러옴)  [f] 인수인계 파일을 남기고 새 대화
      [n] 새 대화 — 복구 (인수인계 없이, 작업 기록 유지 · LLM 오류·context 한도로 대화가 망가졌을 때. 손으로 다시 띄운 agent도 이 창의 agent로 다룸)
      [t] 다른 주제로 새로 시작 (탭 전체만: 이전 히스토리 초기화 후 새 대화, 삭제 목록 확인 뒤 실행)
  [x] [1] 잠시 닫기  창만 닫음. 다시 열면 이전 대화 이어서
      [2] 탭 종료    이 탭의 hctrl 세션을 끝내고 산출물(작업 폴더·인수인계·실행 기록·대화 기록)을 지움.
                    탭 설정과 prompt(역할 상세)는 남고, 다시 열면 새 세션으로 시작
      worktree는 기준 브랜치(main 등)에 모두 병합됐을 때만 정리하고, 아니면 남깁니다.
  [o] 닫힌 탭 열기: [c] 이전 대화 이어서  [f] 새로 시작. 종료된 탭은 [y/N] 확인 뒤 새로 시작
  [D] 탭 설정 삭제 (대문자 D): config.yaml에서 탭과 그 flow를 지움. prompt·작업 파일은 남음
  대상이 '전체'일 때 탭이 필요한 키(r x o D)를 누르면 탭 번호를 묻습니다 (Enter는 취소).
  취소: 모든 질문에서 Enter·q·Esc·알 수 없는 입력·Ctrl-C는 아무것도 실행하지 않습니다.
      [y/N] 질문은 y만 실행하고 나머지는 모두 취소입니다. Enter는 실행이 아닙니다.
  LLM(claude/opencode)의 대화 원본은 어떤 경우에도 지우지 않습니다.
"""


class TtyKeys:
    """Single key presses from the terminal (cbreak), with cooked mode back for interactive commands."""

    def __init__(self, fd: int | None = None):
        self.fd = sys.stdin.fileno() if fd is None else fd
        self.saved = None

    def __enter__(self) -> "TtyKeys":
        import termios
        import tty
        self.saved = termios.tcgetattr(self.fd)
        tty.setcbreak(self.fd)
        self._no_flow_control()
        return self

    def _no_flow_control(self) -> None:
        """Ctrl+S (XOFF) must not freeze the pane's output: turn IXON/IXOFF off."""
        import termios
        attrs = termios.tcgetattr(self.fd)
        attrs[0] &= ~(termios.IXON | termios.IXOFF)
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)

    def __exit__(self, *exc) -> None:
        import termios
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def __call__(self, timeout: float) -> str | None:
        ready, _, _ = select.select([self.fd], [], [], max(timeout, 0))
        return os.read(self.fd, 1).decode(errors="ignore") if ready else None

    @contextmanager
    def cooked(self):
        import termios
        import tty
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        try:
            yield
        finally:
            tty.setcbreak(self.fd)
            self._no_flow_control()


def _width(text: str) -> int:
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _clip(text: str, cols: int) -> str:
    """The first `cols` columns of `text`; ANSI colour codes take no width and are kept (a reset closes a cut colour)."""
    out, w, i, colour = [], 0, 0, False
    while i < len(text):
        m = _ANSI.match(text, i)
        if m:
            out.append(m.group())
            colour = m.group() != "\x1b[0m"
            i = m.end()
            continue
        cw = _width(text[i])
        if w + cw > cols:
            break
        out.append(text[i])
        w += cw
        i += 1
    if colour:
        out.append("\x1b[0m")
    return "".join(out)


class Menu:
    """Key actions of the _hc tab. The _hc pane is the user's (never an agent's), so it may open the UI.

    Keys act on the target tab shown in the header ("전체" = every tab). With `fixed`, the header stays
    pinned at the top of the pane (a terminal scroll region keeps command output below it)."""

    def __init__(self, project, cooked=None, run: Callable[[list[str]], int] = subprocess.call,
                 fixed: bool = False, ask: Callable[[str], str] = input, h=None):
        self.project = project
        self.h = h  # herdr client: a member counts as running only while its recorded pane is still live
        self._live: set[str] | None = None
        self._live_at = -1e9
        self.cooked = cooked
        self.run = run
        self.ui = None
        self.fixed = fixed
        self.ask = ask
        self.target: str | None = None  # None: every tab
        self._shown: tuple | None = None
        self._hdr_rows = 0  # rows the header (with its rule) took the last time it was drawn
        self._esc = 0  # inside an escape sequence (arrow keys arrive as ESC [ C, one byte at a time)
        self._last_hint: str | None = None  # last "not a menu key" line, so a held key does not flood the pane
        self._set_default_target()

    # ---------------------------------------------------------- target tab
    LIVE_TTL_S = 5.0

    def live_panes(self, fresh: bool = False) -> set[str] | None:
        """Pane ids herdr has now (cached LIVE_TTL_S; the header is drawn every tick). None: unknown (no client,
        herdr not answering), so state.json alone decides, as before."""
        if self.h is None:
            return None
        if fresh or time.monotonic() - self._live_at >= self.LIVE_TTL_S:
            try:
                self._live = {p["pane_id"] for p in self.h.pane_list() if p.get("pane_id")}
            except (HerdrError, OSError, KeyError, TypeError):
                self._live = None
            self._live_at = time.monotonic()
        return self._live

    def tabs(self) -> list[dict]:
        """[{name, label, closed, running, worktree, changes}] from the saved config and state, with `running` checked
        against herdr's live panes: a tab closed outside hctrl leaves its pane ids in state.json."""
        cfg, _ = check_file(self.project.config_path, which=lambda _k: "found")
        if cfg is None:
            return []
        st = State(self.project)
        pending = load_pending(self.project)
        live = self.live_panes()
        out = []
        for t in cfg.tabs:
            names = {m.name for m in t.members}
            pids = [(st.member(n) or {}).get("pane_id") for n in names]
            running = any(pid and (live is None or pid in live) for pid in pids)
            label = f"{t.display} ({t.name})" if t.display != t.name else t.name  # shown; commands take `name`
            out.append({"name": t.name, "label": label, "closed": t.closed, "running": running,
                        "members": [m.name for m in t.members],
                        "worktree": (t.worktree or {}).get("branch"),
                        "changes": sum(1 for c in pending if c.get("name") in names)})
        return out

    @staticmethod
    def label(tab: dict) -> str:
        return tab.get("label") or tab["name"]

    def _set_default_target(self) -> None:
        tabs = self.tabs()
        self.target = tabs[0]["name"] if len(tabs) == 1 else None

    def cycle(self, step: int = 1) -> None:
        names = [None] + [t["name"] for t in self.tabs()]
        i = names.index(self.target) if self.target in names else 0
        self.target = names[(i + step) % len(names)]

    def pick(self, n: int) -> None:
        tabs = self.tabs()
        if n == 0:
            self.target = None
        elif n <= len(tabs):
            self.target = tabs[n - 1]["name"]

    def header_lines(self) -> list[str]:
        tabs = self.tabs()
        names = [t["name"] for t in tabs]
        if self.target not in names:
            self.target = None
        if self.target is None:
            run = sum(1 for t in tabs if t["running"] and not t["closed"])
            arch = sum(1 for t in tabs if t["closed"])
            info = f"탭 {len(tabs)}개 · 실행 {run}" + (f" · 종료 {arch}" if arch else "")
            head = f"대상: ◀ [전체] ▶  {info}"
        else:
            t = tabs[names.index(self.target)]
            state = "■ 종료됨" if t["closed"] else ("● 실행 중" if t["running"] else "○ 닫힘")
            bits = [state] + ([f"worktree {t['worktree']}"] if t["worktree"] else []) \
                + ([f"변경 {t['changes']}건"] if t["changes"] else [])
            head = f"대상: ◀ [{names.index(self.target) + 1}/{len(names)}] {self.label(t)} ▶  " + " · ".join(bits)
        from . import __version__
        return [f"{head}  ·  hctrl v{__version__}", *MENU_LINES, *self.wait_lines(tabs)]

    WAIT_COLOURS = {"low": "\x1b[30;43m", "high": "\x1b[97;41m", "ok": "\x1b[32m"}  # yellow / red (attempt >= 7) / green

    def wait_lines(self, tabs: list[dict]) -> list[str]:
        """One coloured line per agent waiting for an LLM retry (the target tab's, or every tab's when the target is 전체):
        `⏳ coder2  재시도 4초 후 (3/10) · 첫 오류 14:02 · <reason>`, `✓ coder2  ✓ 복구됨 (3회, 2분 걸림)` for a recovered one.
        Without colour when NO_COLOR is set."""
        waits = llmwait.load(self.project)
        out = []
        for t in tabs:
            if self.target not in (None, t["name"]):
                continue
            for name in t.get("members") or []:
                e = waits.get(name)
                if not e:
                    continue
                who = f"{self.label(t)}/{name}" if self.target is None else name
                lv = llmwait.level(e)
                text = f"{'✓' if lv == 'ok' else '⏳'} {who}  {llmwait.describe(e)}"
                if lv != "ok" and e.get("first_at"):
                    text += f" · 첫 오류 {time.strftime('%H:%M', time.localtime(e['first_at']))}"
                if lv != "ok" and e.get("reason"):
                    text += f" · {e['reason'][:60]}"
                out.append(text if "NO_COLOR" in os.environ else f"{self.WAIT_COLOURS[lv]}{text}\x1b[0m")
        return out

    def draw(self, force: bool = False) -> None:
        lines = self.header_lines()
        key = (tuple(lines), shutil.get_terminal_size().lines if self.fixed else 0)
        if key == self._shown and not force:
            return
        self._shown = key
        if not self.fixed:
            print("\n".join(lines), flush=True)
            return
        size = shutil.get_terminal_size()
        rows, cols = size.lines, size.columns
        top = len(lines) + 1  # + a rule under the header
        out = ["\x1b7", "\x1b[r"]  # save cursor, whole screen scrolls while drawing
        for i, line in enumerate(lines + ["─" * cols]):
            out.append(f"\x1b[{i + 1};1H\x1b[2K{_clip(line, cols)}")
        for i in range(top, self._hdr_rows):  # the header got shorter (a retry wait ended): erase the rows it left
            out.append(f"\x1b[{i + 1};1H\x1b[2K")
        self._hdr_rows = top
        out.append(f"\x1b[{top + 1};{rows}r\x1b8")  # only the lines below the header scroll
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def start(self) -> None:
        if self.fixed:
            top = len(self.header_lines()) + 2
            sys.stdout.write(f"\x1b[2J\x1b[{top};1H")
        self.draw(force=True)

    def stop(self) -> None:
        if self.fixed:
            sys.stdout.write("\x1b[r")
            sys.stdout.flush()

    # --------------------------------------------------------------- keys
    def say(self, text: str) -> None:
        say(self.project, text)

    def clear(self) -> None:
        """Erase the scroll area below the header (fixed mode only); what was there stays in hc.log."""
        if not self.fixed:
            return
        top = len(self.header_lines()) + 1  # header + the rule under it
        sys.stdout.write(f"\x1b[{top + 1};1H\x1b[J")
        sys.stdout.flush()

    def _begin(self, key: str) -> None:
        """A menu command starts: clear the scroll area (fixed mode), then a divider naming it."""
        if key == "l":
            self.clear()
            log_line(self.project, "-- 화면 지움 --")
            return
        self.clear()
        target = "전체"
        if self.target is not None:
            target = next((self.label(t) for t in self.tabs() if t["name"] == self.target), self.target)
        self.say(f"── [{key}] {KEY_LABELS[key]} · {target} · {time.strftime('%H:%M')} ──")

    def _hctrl(self, *args: str) -> int:
        cmd = hc_command() + ["--project", str(self.project.root)] + list(args)
        log_line(self.project, "$ hctrl " + " ".join(args))
        code = 130
        with self.cooked() if self.cooked else nullcontext():
            try:  # the child's output is not piped: its questions must reach the terminal
                code = self.run(cmd)
            except KeyboardInterrupt:  # Ctrl-C reaches this process too (same foreground group): cancel, keep watching
                self._cancel()
        log_line(self.project, f"  → 종료 코드 {code}")
        return code

    def _input(self, prompt: str, lower: bool = True) -> str:
        """One answer line. EOF and Ctrl-C (KeyboardInterrupt) answer "" so they cancel instead of ending _hc."""
        with self.cooked() if self.cooked else nullcontext():
            try:
                ans = self.ask(prompt).strip()
            except (EOFError, KeyboardInterrupt):
                print(flush=True)
                return ""
            return ans.lower() if lower else ans

    def _cancel(self) -> None:
        say(self.project, CANCELLED)

    def _choose(self, prompt: str, keys: str) -> str | None:
        """Ask for one of `keys`. Anything else (Enter, q, Esc, unknown) runs nothing: it prints the cancel
        line and returns None. Enter is never an action."""
        ans = self._input(prompt)
        if len(ans) == 1 and ans in keys:
            return ans
        self._cancel()
        return None

    def _yes(self, prompt: str) -> bool:
        """[y/N]: only y runs; n, Enter and everything else cancel."""
        if self._input(prompt + " [y/N] > ") == "y":
            return True
        self._cancel()
        return False

    def _need_tab(self, action: str = "선택") -> dict | None:
        """The target tab for a key that needs one. With target '전체' ask for it here (number, Enter cancels)
        instead of ending: the user would otherwise not know whether the menu is stuck or waiting."""
        self._live_at = -1e9  # a key acts on what herdr has now, not on the header's cached look
        tabs = self.tabs()
        by_name = {t["name"]: t for t in tabs}
        if self.target in by_name:
            return by_name[self.target]
        if not tabs:
            say(self.project, "[hctrl] 대상으로 고를 탭이 없습니다")
            return None
        say(self.project, "[hctrl] 대상이 '전체'입니다. 탭: " + "  ".join(f"[{i}] {self.label(t)}" for i, t in enumerate(tabs, 1)))
        ans = self._input(f"{action}할 탭 번호 [Enter] 취소 > ")
        if ans.isascii() and ans.isdigit() and 1 <= int(ans) <= len(tabs):
            self.target = tabs[int(ans) - 1]["name"]
            return tabs[int(ans) - 1]
        self._cancel()
        return None

    def _hint(self, text: str) -> None:
        """One line for a key that does nothing; the same line twice in a row is printed once."""
        if text != self._last_hint:
            self._last_hint = text
            say(self.project, text)

    def _escape(self, key: str) -> bool:
        """Swallow escape sequences; ←/→ move the target tab. True when the key was part of one."""
        if key == "\x1b":
            self._esc = 1
            return True
        if self._esc == 1:
            self._esc = 2 if key in "[O" else 0
            return True
        if self._esc == 2:
            if key.isdigit() or key == ";":  # parameters, e.g. ESC [ 1 ; 5 C
                return True
            self._esc = 0
            if key in "CD":
                self.cycle(1 if key == "C" else -1)
                self.draw(force=self.fixed)
            return True
        return False

    def handle(self, key: str) -> None:
        if not key or self._escape(key):
            return
        if key == "\t":
            self.cycle()
        elif key.isdigit():
            self.pick(int(key))
        elif key == "\x0c":  # Ctrl-L
            self._begin("l")
        elif key == "?":
            self._begin("?")
            print(HELP, flush=True)
        elif key == "D":  # uppercase only: deleting settings should not be one stray keypress away
            self._begin("D")
            self.delete()
        else:
            key = key.lower()
            if key in KEY_LABELS and key not in "?D":
                self._begin(key)
            if key == "s":
                self.settings()
            elif key == "l":
                pass
            elif key in MENU_COMMANDS:
                extra = []
                if self.target is not None:
                    extra = ["--tab", self.target] if key == "c" else ([self.target] if key == "t" else [])
                self._hctrl(*MENU_COMMANDS[key], *extra)
            elif key in "rxo":
                getattr(self, {"r": "restart", "x": "finish", "o": "reopen"}[key])()
            else:
                if key in "\r\n":
                    self._hint("[hctrl] Enter는 명령이 아닙니다. 위 메뉴의 키 하나를 누르세요 ([?] 도움말)")
                elif key.isprintable():
                    self._hint(f"[hctrl] '{key}'는 메뉴 키가 아닙니다. 위 메뉴의 키 하나를 누르세요 ([?] 도움말)")
                else:
                    self._hint("[hctrl] 메뉴 키가 아닙니다. 위 메뉴의 키 하나를 누르세요 ([?] 도움말)")
                return
        self._last_hint = None
        if self.fixed:
            self.draw(force=True)
        else:
            print(*MENU_LINES, sep="\n", flush=True)
            self.draw()

    def restart(self) -> None:
        t = self._need_tab("재시작")
        if t is None:
            return
        if t["closed"] or not t["running"]:
            say(self.project, f"[hctrl] '{self.label(t)}' 탭은 실행 중이 아닙니다. [o]로 여세요")
            return
        names = t.get("members") or []
        target = self._pick_restart_target(t["name"], names, self.label(t))
        if target is None:
            return
        whole_tab = target[0] == "--tab"
        prompt = ("[c] 같은 대화로 이어서 (설정·skill·MCP 다시 불러옴)  [f] 새 대화 (인수인계)  "
                  "[n] 새 대화 — 복구 (인수인계 없이, 작업 기록 유지 · LLM 오류·context 한도로 대화가 망가졌을 때)"
                  + ("  [t] 다른 주제로 새로 시작 (이전 히스토리 초기화)" if whole_tab else "")
                  + "  [Enter] 취소 > ")
        how = self._choose(prompt, "cfnt" if whole_tab else "cfn")
        if how is None:
            return
        flag = {"f": ["--fresh"], "n": ["--no-handoff"], "t": ["--reset"]}.get(how, [])
        if self._hctrl("restart", *target, *flag) not in (0, 130) and how != "t":
            self._offer_stop_holder(names if target[0] == "--tab" else target, flag)

    def _offer_stop_holder(self, names: list[str], flag: list[str]) -> None:
        """A restart failed: for agents a run/job still holds, offer to stop that work and restart them."""
        held = {n: holder_run(lock_holder(self.project, n)) for n in names}
        held = {n: rid for n, rid in held.items() if rid}
        if not held:
            return
        what = ", ".join(f"{n} ← {rid}" for n, rid in held.items())
        if self._choose(f"작업이 잠금을 잡고 있습니다 ({what})  [s] 작업 중단 후 재시작  [Enter] 취소 > ", "s") is None:
            return
        for n in held:
            self._hctrl("restart", n, "--stop-holder", *flag)

    def _pick_restart_target(self, tab: str, names: list[str], label: str) -> list[str] | None:
        """[a] whole tab or an agent by its number in the list (never by typed name: no typos). Up to 9 agents: one key.
        10 or more: the number and Enter; a number out of range or not a number is asked once more. None = cancelled."""
        listing = "  ".join(f"[{i}] {n}" for i, n in enumerate(names, 1))
        head = f"재시작: [a] 탭 '{label}' 전체" + (f"  {listing}" if listing else "")
        if len(names) <= 9:
            ans = self._choose(head + "  [Enter] 취소 > ", "a" + "".join(str(i) for i in range(1, len(names) + 1)))
            if ans is None:
                return None
            return ["--tab", tab] if ans == "a" else [names[int(ans) - 1]]
        prompt = head + f"\n번호(1-{len(names)})를 입력하고 Enter  ([a] 전체  [Enter] 취소) > "
        for attempt in (0, 1):
            ans = self._input(prompt)
            if not ans or "\x1b" in ans:
                break
            if ans == "a":
                return ["--tab", tab]
            if ans.isascii() and ans.isdigit() and 1 <= int(ans) <= len(names):
                return [names[int(ans) - 1]]
            if attempt == 0:
                say(self.project, f"[hctrl] '{ans}'은(는) 목록의 번호가 아닙니다. 1-{len(names)} 사이의 번호를 입력하세요")
        self._cancel()
        return None

    def finish(self) -> None:
        t = self._need_tab("종료")
        if t is None:
            return
        if t["closed"]:
            say(self.project, f"[hctrl] '{self.label(t)}'은 이미 종료된 탭입니다: [o] 다시 시작  [D] 탭 설정 삭제")
            return
        ans = self._choose(f"'{self.label(t)}' 탭: [1] 잠시 닫기 (다시 열면 대화 이어서)  "
                           "[2] 탭 종료 (세션 산출물 정리, 설정·prompt는 남음)  [Enter] 취소 > ", "12")
        if ans == "1":
            self._hctrl("down", t["name"])
        elif ans == "2":
            self._hctrl("tab", "end", t["name"])  # lists what goes and what stays, then asks

    def reopen(self) -> None:
        t = self._need_tab("열기")
        if t is None:
            return
        if t["running"] and not t["closed"]:
            say(self.project, f"[hctrl] '{self.label(t)}' 탭은 이미 실행 중입니다")
            return
        if t["closed"]:  # an ended tab has no conversation left to continue
            if self._yes(f"종료된 탭 '{self.label(t)}'을 새로 시작합니다 (이전 대화 없음)."):
                self._hctrl("tab", "reopen", t["name"], "--fresh")
            return
        how = self._choose("[c] 이전 대화 이어서  [f] 새로 시작  [Enter] 취소 > ", "cf")
        if how is not None:
            self._hctrl("tab", "reopen", t["name"], *(["--fresh"] if how == "f" else []))

    def delete(self) -> None:
        t = self._need_tab("설정 삭제")
        if t is None:
            return
        self._hctrl("tab", "delete", t["name"])  # lists what goes and what stays, then asks

    def settings(self) -> None:
        from . import __version__, update
        from .ui import UIServer, announce
        new = update.disk_version()
        if new and new != __version__:
            # A newer hctrl is installed: pressing [s] must open that version's UI, not the old process's page.
            # Pressing it is an explicit choice, so it wins over the "unsaved edits" deferral in _upgrade();
            # cmd_watch re-execs and resumes the same port/cookie, so an already open page keeps working.
            raise Reexec(new, reopen_ui=True, announce=True)
        if self.ui is None:  # one server per watch process; each press mints a fresh one-time link
            self.ui = UIServer("session", cwd=self.project.root, start=self.project).start()
        announce(self.ui, self.project.name)

    def resume_ui(self, port: int, secret: str) -> bool:
        """After a watcher restart: serve the settings UI again on the same port with the same cookie,
        so a page that was open keeps working (it reloads itself into the new version)."""
        from .ui import UIServer
        try:
            self.ui = UIServer("session", cwd=self.project.root, start=self.project, port=port,
                               secret=secret).start()
        except OSError as e:
            print(f"[hctrl watch] 설정 UI를 같은 주소(포트 {port})로 다시 열지 못했습니다 ({e.strerror or e}). "
                  "[s]로 새로 여세요", flush=True)
            return False
        return True

    def close(self) -> None:
        if self.ui is not None:
            self.ui.stop()
            self.ui = None


def _pause(interval: float, keys, menu) -> None:
    if keys is None:
        time.sleep(interval)
        return
    deadline = time.monotonic() + interval
    while (left := deadline - time.monotonic()) > 0:
        key = keys(left)
        if key and menu is not None:
            menu.handle(key)


UPDATE_POLL_S = 600.0  # how often the _hc tab re-reads the (daily) update cache


def _update_notice(h, seen: str | None) -> str | None:
    """Print (and notify) a newer release once per version; refresh the daily cache in the background."""
    from . import update
    update.refresh_in_background()
    tag = update.available()
    if tag and tag != seen:
        msg = update.notice()
        print(f"[hctrl] ℹ {msg}", flush=True)
        try:
            h.notify("hctrl: 새 버전", msg)
        except Exception:  # a notice must never stop the watcher
            pass
    return tag or seen


class Reexec(Exception):
    """The installed hctrl changed under this watcher: restart it as the new version (see cmd_watch)."""

    def __init__(self, new: str, reopen_ui: bool = False, announce: bool = False):
        super().__init__(new)
        self.new = new
        self.reopen_ui = reopen_ui
        self.announce = announce  # the user pressed [s]: the new process must open a fresh link even if it resumed the UI


def _upgrade(menu: Menu | None, told: str | None) -> str | None:
    """Raise Reexec when the installed hctrl differs from this process, unless an open settings page
    holds unsaved edits. Returns the version already reported as deferred."""
    from . import __version__, update
    ui = menu.ui if menu else None
    new = update.disk_version()
    if ui is not None and ui.restart_requested:  # "지금 적용" in the settings UI
        raise Reexec(new or __version__, reopen_ui=True)
    if not new or new == __version__:
        return told
    if ui is not None and ui.editing():
        if told != new:
            print(f"[hctrl watch] 새 버전 v{new} 설치됨 — 설정 UI에 저장 안 된 변경이 있어, 저장하거나 닫은 뒤 "
                  "자동으로 전환합니다",
                  flush=True)
        return new
    raise Reexec(new)


def deliver_pending_briefs(project, h) -> list[str]:
    st = State(project)
    if not any(rec.get("pending_brief") for rec in st["members"].values()):
        return []
    cfg, _ = check_file(project.config_path)
    if cfg is None:
        return []
    ctx = Ctx(project, cfg, h, st)
    out: list[str] = []
    for t in cfg.open_tabs:
        for m in t.members:
            if m.is_agent and pending_brief_path(ctx, m.name) and deliver_pending_brief(ctx, m):
                out.append(f"[hctrl watch] '{m.name}' 역할 프롬프트 전달")
    return out


def watch_loop(project, h, interval: float = 2.0, iterations: int | None = None,
               keys: Callable[[float], str | None] | None = None, menu: Menu | None = None) -> None:
    sig = _signature(project)
    notified: str | None = None
    n = 0
    if keys is not None and menu is not None:
        menu.start()
    say(project, f"[hctrl watch] {project.flow_dir} 감시 중 (간격 {interval}s)")
    if keys is not None and menu is None:
        print(*MENU_LINES, sep="\n", flush=True)
    update_seen, update_at = None, -UPDATE_POLL_S  # interactive _hc only: new-version notice (cache read, no network)
    upgrade_told: str | None = None
    wait_labels: dict[str, str] = {}  # pane id -> the name it was last given (LLM retry wait shown in the pane name)
    prog_at = -1e9  # progress signal (PLAN 2-7): sample every HC_PROGRESS_S
    orch_llm_at = -1e9  # orchestrators' LLM-error auto-resume (orchresume): looked at every HC_ORCH_LLM_S
    orch_llm = None
    bridge_at = -1e9  # opencode 2.x unattended mode: the project's bridge process is looked after every BRIDGE_CHECK_S
    agy_at = -1e9  # agy unattended mode: approval / question dialogs on agy agents' screens (agyresp), every HC_AGY_RESP_S
    agy_resp = None
    reapply_at = time.monotonic()  # not at once: `up`, which starts this watcher, is looking at the same agents
    reapplier = Reapplier()
    while iterations is None or n < iterations:
        n += 1
        if keys is not None:
            upgrade_told = _upgrade(menu, upgrade_told)  # one stat per tick; the zip is read on change only
        if keys is not None and time.monotonic() - update_at >= UPDATE_POLL_S:
            update_at = time.monotonic()
            update_seen = _update_notice(h, update_seen)
        _pause(interval, keys, menu)
        try:
            for line in pull_tab_titles(project, h):
                say(project, f"[hctrl watch] {line}")
        except (HerdrError, OSError):
            pass
        try:
            for line in deliver_pending_briefs(project, h):
                say(project, line)
        except Exception as e:  # noqa: BLE001 - never stop watching for it
            log_line(project, f"[hctrl watch] 역할 프롬프트 전달 점검 실패: {e}")
        try:
            sync_wait_labels(project, h, wait_labels)
        except Exception as e:  # noqa: BLE001 - display only: never stop watching for it
            log_line(project, f"[hctrl watch] LLM 재시도 표시 갱신 실패: {e}")
        if time.monotonic() - prog_at >= progress_mod.sample_interval_s():
            prog_at = time.monotonic()
            try:
                cfg_, _ = check_file(project.config_path)
                if cfg_ is not None:
                    st_ = State(project)
                    progress_mod.sample(project, cfg_, h, st_)
                    sync_mode_titles(Ctx(project, cfg_, h, st_))  # also notices an interval that ended by itself
            except (HerdrError, OSError):
                pass
        if time.monotonic() - bridge_at >= BRIDGE_CHECK_S:
            bridge_at = time.monotonic()
            try:
                cfg_, _ = check_file(project.config_path)
                if cfg_ is not None:
                    from .explicit import write_deploy_commands
                    write_deploy_commands(project, cfg_.deploy_commands)
                    from .oc2bridge import ensure_or_alert
                    why = ensure_or_alert(Ctx(project, cfg_, h, State(project)))
                    if why is not None:
                        log_line(project, f"[hctrl watch] opencode 2.x bridge 점검 실패: {why}")
            except Exception as e:  # noqa: BLE001 - never stop watching for it
                log_line(project, f"[hctrl watch] opencode 2.x bridge 점검 실패: {e}")
        if time.monotonic() - agy_at >= agyresp.check_interval_s():
            agy_at = time.monotonic()
            try:
                cfg_, _ = check_file(project.config_path)
                if cfg_ is not None:
                    if agy_resp is None:
                        agy_resp = agyresp.AgyResponder(project, h)
                    for line in agy_resp.tick(Ctx(project, cfg_, h, State(project))):
                        say(project, line)
            except Exception as e:  # noqa: BLE001 - never stop watching for it
                log_line(project, f"[hctrl watch] agy 무인 응답 점검 실패: {e}")
        try:
            cfg_, _ = check_file(project.config_path)
            if cfg_ is not None:
                from .relay import notify as relay_notify
                for line in relay_notify(Ctx(project, cfg_, h, State(project))):
                    say(project, line)
        except Exception as e:  # noqa: BLE001 - never stop watching for it
            log_line(project, f"[hctrl watch] 사용자 답 대기 알림 실패: {e}")
        if time.monotonic() - orch_llm_at >= orchresume.check_interval_s():
            orch_llm_at = time.monotonic()
            try:
                cfg_, _ = check_file(project.config_path)
                if cfg_ is not None:
                    if orch_llm is None:
                        orch_llm = orchresume.OrchResumer(project, h)
                    for line in orch_llm.tick(Ctx(project, cfg_, h, State(project))):
                        say(project, line)
            except Exception as e:  # noqa: BLE001 - never stop watching for it
                log_line(project, f"[hctrl watch] orchestrator LLM 오류 점검 실패: {e}")
        if time.monotonic() - reapply_at >= reapply_interval_s():
            try:
                cfg_, _ = check_file(project.config_path)
                if cfg_ is not None:
                    for line in reapplier.tick(Ctx(project, cfg_, h, State(project))):
                        say(project, f"[hctrl watch] {line}")
            except Exception as e:  # noqa: BLE001 - never stop watching for it
                log_line(project, f"[hctrl watch] hctrl 설정 확인 실패: {e}")
            reapply_at = time.monotonic()  # after: a restart takes a while, and rest is counted between two looks
        sig2, changes, err = watch_once(project, h, sig)
        if menu is not None:
            menu.draw()  # header: target tab state and its pending changes
        if changes is None:
            continue
        sig = sig2
        if err:
            say(project, "[hctrl watch] 설정 오류:\n" + err)
            h.notify("hctrl: 설정 오류 (반영 안 함)", err.splitlines()[0])
            continue
        if not changes:
            notified = None  # nothing pending: the same change set later is news again
            continue
        key = digest(str([asdict(c) for c in changes]))
        if key == notified:
            continue
        notified = key
        text = ", ".join(f"{c.name} {c.detail}" for c in changes)
        say(project, f"[hctrl watch] 변경 감지: {text}")
        h.notify("hctrl: 설정 변경 감지", text[:200] + " — 'hctrl changes' 또는 _hc 탭에서 [c]")
