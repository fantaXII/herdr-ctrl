"""The other "users only" steps answered in a claude orchestrator's window (docs/hctrl_single_window.md §3 C): approving
a task.md, a proposed role, a review that went to the user, and a restart that applies changed settings.

The orchestrator running the command it may not run makes a request (`q…`, answered `1번`/`2번` like any other). hctrl
writes what is to be approved from its own records, binds the request to a digest of it, and after the user's answer does
the step in a process of its own (relayhold's ticket). Content that changed since it was shown is not acted on.
"""
from __future__ import annotations

import hashlib
import json

from . import relay
from . import unattended as ua
from .config import orch_name

TASK, ROLE, REVIEW, RESTART = "task", "role", "review", "restart"


def _digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, default=str).encode()).hexdigest()


def _content(ctx, tab: str, action: str, args: dict) -> tuple[str, str, list[str]]:
    """(digest, text shown, [what 1번 does, what 2번 does]) as things are now; raises when there is nothing to
    approve."""
    project = ctx.project
    if action == TASK:
        from . import approval, loopcmd, taskcmd
        path = taskcmd.resolve_path(ctx, ctx.cfg.tab(tab), args.get("flow"))
        text = approval.read_text(path)
        if text is None:
            raise ValueError(f"승인할 task.md가 없습니다: {path}")
        if not loopcmd.has_done_criteria(text):
            raise ValueError("`완료 기준` 제목과 그 내용이 없어 승인하지 않습니다")
        return (_digest(str(path), text), f"무인 작업 시작 승인: {path}\n\n{text}", ["승인", "승인 안 함"])
    if action == ROLE:
        from . import roles
        p = next((p for p in roles.proposals(project) if p["id"] == args["id"]), None)
        m = ctx.cfg.member(p["name"]) if p else None
        if m is None or m.tab != tab:
            raise ValueError(f"대기 중인 제안 {args['id']}번이 없습니다")
        now = roles.effective_role(project, m)[0]
        return (_digest(p["id"], p["name"], now, p["role"], p["reason"]),
                (f"역할 변경 제안 #{p['id']} ({p['name']}, 제안: {p['actor']})\n지금: {now or '-'}\n새 역할: {p['role']}\n"
                 f"이유: {p['reason'] or '-'}"), ["승인", "거절"])
    if action == REVIEW:
        from . import review, snapshot
        rid = args["run"]
        rec = review.get(project, rid)
        cur = review.current(rec)
        if cur is None or rec["tab"] != tab or cur[1].get("verdict") or not cur[1].get("gave_up"):
            raise ValueError(f"{rid}에는 사용자에게 넘어온 검토가 없습니다")
        tree = snapshot.snapshot(rec["root"], review.dir_for(project, rid)) if rec["root"] else None
        return (_digest(rid, cur[0], tree),
                (f"loop {rid}의 {cur[0]}회차 검토가 넘어왔습니다 ({cur[1]['gave_up']})\n"
                 f"변경: {review._lines(project, rid, rec)}\n자세히 보려면 orchestrator에게 `hctrl diff {rid}`를 보여 달라고 하세요"),
                ["통과시키고 이어 가기", "다시 고치기 (`2번: 고칠 점`)"])
    if action == RESTART:
        from .up import fingerprint
        from .watch import detect
        name = args["agent"]
        m = ctx.cfg.member(name)
        pend = [c for c in detect(ctx) if c.name == name and c.type == "restart"]
        if m is None or m.tab != tab or not pend:
            raise ValueError(f"'{name}'에는 재시작으로 반영할 설정이 없습니다")
        return (_digest(fingerprint(project, m)),
                (f"'{name}'를 재시작해 바뀐 설정을 반영합니다\n바뀌는 것: {pend[0].detail}\n"
                 f"새 값: {json.dumps(fingerprint(project, m), ensure_ascii=False, default=str)}"), ["재시작", "그대로 두기"])
    raise ValueError(action)


def request(ctx, tab: str, action: str, args: dict) -> str | None:
    """Ask the user in the window. Returns what to tell the caller, or None when this tab's window does not take
    answers (the caller then refuses as before). Raises ValueError when there is nothing to approve."""
    t = ctx.cfg.tab(tab)
    if not relay.window(ctx, t):
        return None
    digest, text, options = _content(ctx, tab, action, args)
    mine = [q for q in ua.pending(ctx.project, tab)
            if q["kind"] == "approval" and (q["tool_input"]["action"], q["tool_input"]["args"]) == (action, args)]
    q = next((q for q in mine if q["tool_input"]["digest"] == digest), None)
    for old in mine:
        if old is not q:
            ua.update(ctx.project, old["id"], lambda c: c.update(status="expired", closed_reason="내용이 바뀌었습니다"))
    if q is None:
        q = ua.create(ctx.project, "approval", orch_name(tab), tab, to="user", question=text, tool_name=f"hctrl:{action}",
                      tool_input={"action": action, "args": args, "digest": digest, "options": options})
        ua.audit(ctx.project, "asked", q)
    return (f"사용자의 답이 필요해 창에 승인 요청 {q['id']}을 올렸습니다. 직접 답하거나 명령을 되풀이하지 말고, 이 턴을 끝내거나 "
            "다른 일을 하세요. 사용자가 답하면 hctrl이 실행하고 결과를 창에 보여 줍니다.")


def execute(ctx, qid: str) -> str:
    """The step the user answered; returns what to show in the window."""
    from .orchestrator import Actor
    q = ua.load(ctx.project, qid)
    asked, answer = q["tool_input"], q["answer"]
    action, args, tab = asked["action"], asked["args"], q["tab"]
    yes = answer["decision"] == "allow"
    if _content(ctx, tab, action, args)[0] != asked["digest"]:
        return f"{qid}: 보여 준 뒤 내용이 바뀌어 하지 않았습니다. orchestrator에게 다시 요청하게 하세요"
    user = Actor("user")
    if action == TASK:
        if not yes:
            return f"{qid}: 승인하지 않았습니다"
        from . import approval, loopcmd, taskcmd
        path = taskcmd.resolve_path(ctx, ctx.cfg.tab(tab), args.get("flow"))
        with loopcmd.start_lock(ctx.project):
            text = approval.read_text(path)
            if _content(ctx, tab, action, args)[0] != asked["digest"]:
                return f"{qid}: 보여 준 뒤 내용이 바뀌어 하지 않았습니다"
            approval.approve(ctx.project, tab, str(path), text)
        return f"{qid}: 작업을 승인했습니다"
    if action == ROLE:
        from . import roles
        p = roles.resolve_proposal(ctx.project, ctx.cfg, args["id"], accept=yes)
        return f"{qid}: 역할 제안 #{p['id']}을 {'승인' if yes else '거절'}했습니다" + (
            f" (실행 중 agent에는 `hctrl role {p['name']} --apply`)" if yes else "")
    if action == RESTART:
        if not yes:
            return f"{qid}: 재시작하지 않았습니다"
        from .watch import restart
        return f"{qid}: {restart(ctx, args['agent'], resume=True)}"
    from . import review
    from .cli import resume_detached
    rid = args["run"]
    why = "" if yes else answer.get("reason") or ""
    if not yes and not why:
        return f"{qid}: 아무것도 하지 않았습니다. 다시 고치게 하려면 새 요청에 `2번: 고칠 점`으로 답하세요"
    said = review.verdict(ctx, user, rid, "pass" if yes else "fail", why, None)
    try:
        resume_detached(ctx, rid)
    except Exception as e:  # noqa: BLE001 - the verdict stands: say what did not follow it
        return f"{qid}: {said}\n{rid}을 이어 실행하지 않았습니다 ({e})"
    return f"{qid}: {said}\n{rid}을 이어 실행합니다"
