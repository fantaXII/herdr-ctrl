"""Runtime unattended mode (PLAN 2-1/2-2/2-3/2-6): mode store, `hctrl auto`, two-phase answer time."""
import json
import textwrap
import time

import pytest

from herdr_ctl import cli
from herdr_ctl import unattended as ua
from herdr_ctl.orchestrator import Actor, LimitExceeded, ScopeError, enforce, start_ask
from herdr_ctl.runner import create_run, execute
from conftest import make_ctx
from test_unattended import (ASK, CFG, AGENT_X1, ORCH_X, USER, actx, cli_env, decision, hctrl,  # noqa: F401
                             hook_async, in_thread, make, old_orch, payload, question_then_result, until)


def tab(ctx):
    return ctx.cfg.tab("X")


def fresh(ctx):
    """A new process's view: config.yaml re-read, nothing cached."""
    return make_ctx(ctx.project, ctx.h)


# ------------------------------------------------------------- 2-1 mode store
def test_baseline_comes_from_config_at_up_and_lives_outside_the_project(tmp_path):
    ctx = make(tmp_path, "questions")
    assert ua.effective_mode(ctx, tab(ctx)) == "questions"
    path = ua.mode_path(ctx.project, "X")
    assert path.exists() and ctx.project.root not in path.parents
    assert ua.read_mode(ctx.project, "X")["set_by"] == "config"
    assert ua.effective_mode(ctx, ctx.cfg.tab("Y")) == "off"  # no orchestrator


def test_no_runtime_file_means_off_whatever_config_says(actx):
    ua.mode_path(actx.project, "X").unlink()
    assert ua.effective_mode(actx, tab(actx)) == "off"


def test_config_edit_cannot_raise_the_mode(tmp_path):
    """An acceptEdits work agent can edit config.yaml: the hook, the runner and `answer` must not follow it."""
    ctx = old_orch(make(tmp_path, "off"))
    ctx.project.config_path.write_text(textwrap.dedent(CFG.replace("@MODE@", "approve")))
    c2 = fresh(ctx)
    assert c2.cfg.tab("X").unattended == "approve"
    assert ua.effective_mode(c2, tab(c2)) == "off"
    ctx.h.agents["x1"].status = "blocked"
    assert ua.run_hook(c2, "x1", payload("Bash", {"command": "ls"})) == ""
    assert ua.run_hook(c2, "x1", payload("AskUserQuestion", ASK)) == ""
    assert ua.all_questions(ctx.project) == []
    p = ua.create(ctx.project, "permission", "x1", "X", tool_name="Bash", tool_input={"command": "ls"})
    with pytest.raises(ScopeError, match="off"):
        ua.answer(c2, ORCH_X, p["id"], "allow")
    # same for questions-mode: config says approve, permissions still go to the user
    ctx = old_orch(make(tmp_path / "q", "questions"))
    ctx.project.config_path.write_text(textwrap.dedent(CFG.replace("@MODE@", "approve")))
    c3 = fresh(ctx)
    ctx.h.agents["x1"].status = "blocked"
    assert ua.run_hook(c3, "x1", payload("Bash", {"command": "ls"})) == ""
    p = ua.create(ctx.project, "permission", "x1", "X", tool_name="Bash", tool_input={"command": "ls"})
    with pytest.raises(ScopeError, match="approve"):
        ua.answer(c3, ORCH_X, p["id"], "allow")


def test_config_edit_cannot_loosen_a_running_interval(actx):
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600)
    actx.project.config_path.write_text(textwrap.dedent(
        CFG.replace("@MODE@", "approve").replace("answer_timeout: 30s", "answer_timeout: 1h")))
    c2 = fresh(actx)
    assert c2.cfg.tab("X").policy["answer_timeout"] == 3600
    assert ua.answer_limits(c2, tab(c2))[0] == 30


def test_up_syncs_config_default_but_keeps_what_hctrl_auto_set(tmp_path):
    ctx = make(tmp_path, "off")
    ctx.project.config_path.write_text(textwrap.dedent(CFG.replace("@MODE@", "approve")))
    c2 = fresh(ctx)
    from herdr_ctl.up import up
    up(c2, start_watch=False)
    assert ua.effective_mode(c2, tab(c2)) == "approve"  # user-run `hctrl up` copies the start default
    ua.start_interval(c2, tab(c2), "user", "questions", for_s=600)
    ctx.project.config_path.write_text(textwrap.dedent(CFG.replace("@MODE@", "off")))
    c3 = fresh(ctx)
    up(c3, start_watch=False)
    assert ua.effective_mode(c3, tab(c3)) == "questions"  # an active interval is not overwritten


def test_time_interval_expires_to_off_once(actx):
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600)
    assert ua.effective_mode(actx, tab(actx)) == "approve"
    st = ua.read_mode(actx.project, "X")
    st["until"] = time.time() - 1
    ua.write_json(ua.mode_path(actx.project, "X"), st)
    n = len(actx.h.calls)
    assert ua.effective_mode(actx, tab(actx)) == "off" and ua.effective_mode(actx, tab(actx)) == "off"
    rows = [json.loads(l) for l in ua.audit_path(actx.project).read_text().splitlines()]
    ends = [r for r in rows if r["event"] == "mode" and r["mode"] == "off"]
    assert len(ends) == 1 and "시간 기준 종료" in ends[0]["reason"]
    assert ua.read_mode(actx.project, "X")["set_by"] == "system"
    sync = fresh(actx)
    from herdr_ctl.up import up
    up(sync, start_watch=False)
    assert ua.effective_mode(sync, tab(sync)) == "off"  # the end is not undone by hctrl up


def test_count_interval_ends_when_either_budget_is_used(actx):
    ua.start_interval(actx, tab(actx), "user", "approve", answers=2, steps=5)
    assert ua.note_use(actx, tab(actx), "answers") is None
    assert ua.effective_mode(actx, tab(actx)) == "approve"
    ua.note_use(actx, tab(actx), "answers")
    assert ua.effective_mode(actx, tab(actx)) == "off"
    assert "답변 횟수 2회 소진" in ua.read_mode(actx.project, "X")["ended"]["reason"]


def test_interval_budget_replaces_per_ask_caps_config_default_keeps_them(actx):
    start_ask(actx, tab(actx))
    for _ in range(3):  # max_answers_per_ask: 3 applies to the config start mode
        ua.answer(actx, ORCH_X, ua.create(actx.project, "text", "x1", "X", question="?")["id"], "답")
    with pytest.raises(LimitExceeded):
        ua.answer(actx, ORCH_X, ua.create(actx.project, "text", "x1", "X", question="?")["id"], "답")
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600, flood_guard=False)
    for _ in range(5):  # the interval's time basis replaces it
        ua.answer(actx, ORCH_X, ua.create(actx.project, "text", "x1", "X", question="?")["id"], "답")
    assert ua.read_mode(actx.project, "X")["used"]["answers"] == 5


def test_repeat_cap_still_applies_inside_an_interval(actx):
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600, flood_guard=False)
    start_ask(actx, tab(actx))
    for _ in range(3):
        enforce(actx, ORCH_X, ["x1"], "같은 지시")
    with pytest.raises(LimitExceeded, match="반복"):
        enforce(actx, ORCH_X, ["x1"], "같은 지시")


def test_flood_guard_ends_the_interval_and_refuses_the_action(actx, monkeypatch):
    tab(actx).policy["flood_guard"] = {"window": 600.0, "max": 3}
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600)
    for _ in range(3):
        ua.answer(actx, ORCH_X, ua.create(actx.project, "text", "x1", "X", question="?")["id"], "답")
    q = ua.create(actx.project, "text", "x1", "X", question="?")
    with pytest.raises(LimitExceeded, match="폭주 감지"):
        ua.answer(actx, ORCH_X, q["id"], "답")
    assert ua.effective_mode(actx, tab(actx)) == "off"
    assert ua.load(actx.project, q["id"])["status"] == "pending"  # not answered; text questions wait for a person
    assert "폭주" in ua.read_mode(actx.project, "X")["ended"]["reason"]


def test_flood_guard_off_for_this_interval(actx):
    tab(actx).policy["flood_guard"] = {"window": 600.0, "max": 1}
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600, flood_guard=False)
    for _ in range(4):
        ua.answer(actx, ORCH_X, ua.create(actx.project, "text", "x1", "X", question="?")["id"], "답")
    assert ua.effective_mode(actx, tab(actx)) == "approve"


# ------------------------------------------------------------- 2-2 hook always installed, off mid-wait
def test_hook_off_passes_and_on_works_without_restart(tmp_path):
    ctx = old_orch(make(tmp_path, "off"))
    ctx.h.agents["x1"].status = "blocked"
    assert ua.run_hook(ctx, "x1", payload("Bash", {"command": "npm test"})) == ""
    assert ua.all_questions(ctx.project) == []
    ua.start_interval(ctx, tab(ctx), "user", "approve", for_s=600)
    t, box, q = hook_async(ctx, "x1", payload("Bash", {"command": "npm test"}))
    ua.answer(ctx, ORCH_X, q["id"], "allow")
    t.join(5)
    assert decision(box["out"]) == {"behavior": "allow"}


def test_questions_mode_hook_only_takes_ask_user_question(tmp_path):
    ctx = old_orch(make(tmp_path, "questions"))
    ctx.h.agents["x1"].status = "blocked"
    assert ua.run_hook(ctx, "x1", payload("Bash", {"command": "ls"})) == ""
    t, box, q = hook_async(ctx, "x1", payload("AskUserQuestion", ASK))
    assert q["kind"] == "choice"
    ua.answer(ctx, ORCH_X, q["id"], "1")
    t.join(5)


def test_off_while_waiting_expires_the_question_at_once(actx):
    old_orch(actx)
    actx.h.agents["x1"].status = "blocked"
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600)
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "npm test"}))
    ua.end_interval(actx, tab(actx), "사용자가 껐습니다", by="user", include_answered=True)
    t.join(5)
    assert box["out"] == ""
    cur = ua.load(actx.project, q["id"])
    assert cur["status"] == "expired" and "무인 모드 off" in cur["closed_reason"]


def test_downgrade_to_questions_closes_a_waiting_permission(actx):
    old_orch(actx)
    actx.h.agents["x1"].status = "blocked"
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "npm test"}))
    ua.start_interval(actx, tab(actx), "user", "questions", for_s=600)  # approve -> questions
    t.join(5)
    assert box["out"] == "" and ua.load(actx.project, q["id"])["status"] == "expired"


# ------------------------------------------------------------- 2-6 two answer phases
def late_notes(ctx):
    return [n for n in ctx.h.notifications if "답변이 늦습니다" in n[0]]


def test_unseen_question_past_answer_timeout_tells_the_user_once_and_keeps_waiting(actx):
    tab(actx).policy["answer_timeout"] = 0.2
    actx.h.agents["x1"].status = "blocked"
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "ls"}))
    cur = until(lambda: (c := ua.load(actx.project, q["id"])) and c.get("escalated_at") and c)
    assert cur["status"] == "pending"
    time.sleep(0.3)  # still waiting, and no second notice
    assert not box and ua.load(actx.project, q["id"])["status"] == "pending"
    assert [n[0] for n in late_notes(actx)] == [f"hctrl: 질문 {q['id']}: orchestrator 답변이 늦습니다"]
    assert "화면에서 직접 처리해도 되고, orchestrator가 답하면 자동으로 이어집니다" in late_notes(actx)[0][1]
    ua.answer(actx, ORCH_X, q["id"], "allow")  # the late answer: delivered, budget and scope rules unchanged
    t.join(5)
    assert decision(box["out"]) == {"behavior": "allow"}
    rows = [json.loads(l) for l in ua.audit_path(actx.project).read_text().splitlines()]
    esc = [r for r in rows if r["event"] == "escalated"]
    assert len(esc) == 1 and esc[0]["late"] is True and esc[0]["phase"] == "확인"
    assert [r["event"] for r in rows if r["event"] == "late_answer"] == ["late_answer"]
    assert ua.load(actx.project, q["id"])["status"] == "resolved"


def test_late_answers_still_count_against_the_budget_and_scope(actx):
    tab(actx).policy["answer_timeout"] = 0.1
    actx.h.agents["x1"].status = "blocked"
    ua.start_interval(actx, tab(actx), "user", "approve", answers=1, flood_guard=False)
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "ls"}))
    until(lambda: ua.load(actx.project, q["id"]).get("escalated_at"))
    with pytest.raises(ScopeError):
        ua.answer(actx, AGENT_X1, q["id"], "allow")  # a work agent still cannot answer
    ua.answer(actx, ORCH_X, q["id"], "allow")
    t.join(5)
    assert decision(box["out"])["behavior"] == "allow"
    # The one answer used up the budget (answers=1). The interval ends at the next effective_mode() call, and the hook's wait
    # loop may make that call before or after the test reads the state: the count is in the live state or in the record of
    # the interval that just ended. Either way it is exactly one answer, and nothing else spent it.
    st = ua.read_mode(actx.project, "X")
    if st.get("interval"):
        used = st["used"]
    else:
        assert st["mode"] == "off" and "답변 횟수 1회 소진" in st["ended"]["reason"]
        used = st["ended"]["prev"]["used"]
    assert used["answers"] == 1 and used.get("steps", 0) == 0


def test_late_wait_ends_when_a_person_handles_the_dialog(actx):
    tab(actx).policy["answer_timeout"] = 0.1
    actx.h.agents["x1"].status = "blocked"
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "ls"}))
    until(lambda: ua.load(actx.project, q["id"]).get("escalated_at"))
    actx.h.agents["x1"].status = "working"  # the person pressed a key on the screen
    t.join(5)
    cur = ua.load(actx.project, q["id"])
    assert box["out"] == "" and cur["status"] == "expired" and "x1 창에서 이미 처리" in cur["closed_reason"]


def test_late_wait_ends_when_the_interval_ends(actx):
    tab(actx).policy["answer_timeout"] = 0.1
    old_orch(actx)
    actx.h.agents["x1"].status = "blocked"
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600)
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "ls"}))
    until(lambda: ua.load(actx.project, q["id"]).get("escalated_at"))
    ua.end_interval(actx, tab(actx), "사용자가 껐습니다", by="user")
    t.join(5)
    assert box["out"] == "" and "무인 모드 off" in ua.load(actx.project, q["id"])["closed_reason"]


def test_seen_question_gets_the_longer_answer_work_timeout(actx):
    tab(actx).policy.update(answer_timeout=0.2, answer_work_timeout=60.0)
    actx.h.agents["x1"].status = "blocked"
    actx.h.agents["x-orch"].status = "working"
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "ls"}))
    ua.mark_seen(actx.project, [q["id"]])
    time.sleep(0.6)  # well past answer_timeout
    assert ua.load(actx.project, q["id"])["status"] == "pending"
    ua.answer(actx, ORCH_X, q["id"], "allow")
    t.join(5)
    assert decision(box["out"]) == {"behavior": "allow"}
    rows = [json.loads(l)["event"] for l in ua.audit_path(actx.project).read_text().splitlines()]
    assert "seen" in rows


def test_work_phase_timeout_also_only_escalates(actx):
    tab(actx).policy.update(answer_timeout=60.0, answer_work_timeout=0.2)
    actx.h.agents["x1"].status = "blocked"
    actx.h.agents["x-orch"].status = "working"
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "ls"}))
    ua.mark_seen(actx.project, [q["id"]])
    cur = until(lambda: (c := ua.load(actx.project, q["id"])) and c.get("escalated_at") and c)
    assert cur["status"] == "pending"
    ua.answer(actx, ORCH_X, q["id"], "deny 나중에 하자")
    t.join(5)
    assert decision(box["out"])["behavior"] == "deny"
    assert [r["phase"] for r in (json.loads(l) for l in ua.audit_path(actx.project).read_text().splitlines()) if r["event"] == "escalated"] == ["작성"]


def test_idle_orchestrator_that_has_seen_it_hands_over_after_the_grace(actx, monkeypatch):
    monkeypatch.setenv("HC_ORCH_IDLE_S", "0.2")
    tab(actx).policy.update(answer_timeout=60.0, answer_work_timeout=60.0)
    old_orch(actx)
    actx.h.agents["x1"].status = "blocked"
    actx.h.agents["x-orch"].status = "idle"
    t, box, q = hook_async(actx, "x1", payload("Bash", {"command": "ls"}))
    ua.mark_seen(actx.project, [q["id"]])
    t.join(5)
    assert "답하지 않고 끝났습니다" in ua.load(actx.project, q["id"])["closed_reason"]


def test_pending_marks_seen_only_for_the_orchestrator(cli_env, monkeypatch):
    ctx = cli_env
    q = ua.create(ctx.project, "choice", "x1", "X", tool_name="AskUserQuestion", tool_input=ASK)
    assert hctrl(ctx, "pending") == 0
    assert not ua.load(ctx.project, q["id"]).get("seen_at")  # the user looking is not the orchestrator
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x-orch")["pane_id"])
    assert hctrl(ctx, "pending") == 0
    assert ua.load(ctx.project, q["id"])["seen_at"]


def test_step_deadline_stands_still_while_a_text_question_waits(actx, monkeypatch):
    """A step with a 1.5s timeout whose question is answered after 1.2s still gets its turn afterwards."""
    ctx = actx
    ctx.cfg.flows["one"].steps[0].timeout_s = 1.5
    ctx.h.on_prompt["x1"] = question_then_result()
    rec = create_run(ctx.project, ctx.cfg.flows["one"])
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    box = {}
    t = in_thread(lambda: box.update(rec=execute(ctx, rec)))
    q = until(lambda: ua.pending(ctx.project))[0]
    time.sleep(1.2)
    ua.answer(ctx, USER, q["id"], "mysql")
    t.join(10)
    assert box["rec"]["status"] == "done", box["rec"]


def test_text_question_wait_ends_when_mode_goes_off(actx, monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    ua.start_interval(actx, tab(actx), "user", "approve", for_s=600)
    actx.h.on_prompt["x1"] = question_then_result()
    box = {}
    t = in_thread(lambda: box.update(rec=execute(actx, create_run(actx.project, actx.cfg.flows["one"]))))
    q = until(lambda: ua.pending(actx.project))[0]
    from herdr_ctl.runner import QUESTION, load_run
    until(lambda: load_run(actx.project, "r0001")["status"] == QUESTION)  # the runner is in its wait (it read the mode as on)
    ua.end_interval(actx, tab(actx), "사용자가 껐습니다", by="user", include_answered=True)
    t.join(10)
    assert box["rec"]["status"] == "blocked"
    assert ua.load(actx.project, q["id"])["status"] == "pending"  # a person can still answer + resume


# ------------------------------------------------------------- 2-3 hctrl auto
def as_orch(ctx, monkeypatch, name="x-orch"):
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member(name)["pane_id"])
    monkeypatch.setenv("HC_PROJECT", str(ctx.project.root))  # a pane's hctrl carries no --project (an orchestrator's `auto on` may not)


def test_auto_status_on_off_by_the_user(cli_env, capsys):
    ctx = cli_env
    assert hctrl(ctx, "auto") == 0
    assert "탭 X: 무인 모드 approve" in capsys.readouterr().out
    assert hctrl(ctx, "auto", "on", "answer", "--for", "2h") == 0
    out = capsys.readouterr().out
    assert "무인 모드 questions" in out and "시간 기준" in out and "폭주 감지: 10분 20회" in out
    assert ua.read_mode(ctx.project, "X")["set_by"] == "user"
    q = ua.create(ctx.project, "choice", "x1", "X", tool_name="AskUserQuestion", tool_input=ASK)
    assert hctrl(ctx, "auto", "off") == 0
    out = capsys.readouterr().out
    assert "껐습니다" in out and "무인 구간 요약" in out and "아직 대기 중인 질문: 1개" in out
    assert ua.load(ctx.project, q["id"])["status"] == "expired"
    assert hctrl(ctx, "auto", "off") == 0 and "이미 off" in capsys.readouterr().out


def test_auto_on_basis_rules(cli_env, capsys):
    ctx = cli_env
    assert hctrl(ctx, "auto", "on", "approve", "--for", "1h", "--answers", "5") == 1  # one basis only
    assert "하나만" in capsys.readouterr().err
    assert hctrl(ctx, "auto", "on", "approve", "--for", "25h") == 1
    assert hctrl(ctx, "auto", "on", "approve", "--answers", "0") == 1
    capsys.readouterr()
    assert hctrl(ctx, "auto", "on", "approve") == 0  # default: 1 hour
    st = ua.read_mode(ctx.project, "X")
    assert st["kind"] == "time" and 3590 < st["until"] - st["since"] <= 3600
    assert hctrl(ctx, "auto", "on", "approve", "--answers", "4", "--steps", "6", "--no-flood-guard") == 0
    st = ua.read_mode(ctx.project, "X")
    assert st["kind"] == "count" and st["budget"] == {"answers": 4, "steps": 6} and st["flood_guard"] is None
    assert 86390 < st["until"] - st["since"] <= 86400  # count basis: only the 24h safety cap
    assert hctrl(ctx, "auto", "on", "bogus") == 1


def test_auto_actors(cli_env, monkeypatch, capsys):
    ctx = cli_env
    as_orch(ctx, monkeypatch, "x1")  # a work agent
    assert hctrl(ctx, "auto") == 1 and "작업 agent" in capsys.readouterr().err
    assert hctrl(ctx, "auto", "on", "approve") == 1
    as_orch(ctx, monkeypatch)  # the tab's own orchestrator
    assert hctrl(ctx, "auto", "on", "approve", "--for", "1h") == 0
    assert ua.read_mode(ctx.project, "X")["set_by"] == "x-orch"
    assert hctrl(ctx, "auto", "on", "approve", "--tab", "Y") == 1
    assert hctrl(ctx, "auto", "off") == 0
    assert ua.effective_mode(ctx, tab(ctx)) == "off"
    capsys.readouterr()
    monkeypatch.delenv("HERDR_PANE_ID")
    assert hctrl(ctx, "auto", "on", "approve", "--tab", "Y") == 1  # Y has no orchestrator
    assert "orchestrator가 없어" in capsys.readouterr().err


def test_auto_refuses_a_bypass_orchestrator(cli_env, monkeypatch, capsys):
    ctx = cli_env
    good = ctx.project.config_path.read_text()
    ctx.project.config_path.write_text(good.replace("orchestrator: { kind: claude, model: opus }",
                                                    "orchestrator: { kind: claude, model: opus, permission: bypass }"))
    assert hctrl(ctx, "auto", "on", "approve") == 1 and "bypass" in capsys.readouterr().err
    ctx.project.config_path.write_text(good)
    assert hctrl(ctx, "auto", "on", "approve") == 0
    hctrl(ctx, "auto", "off")
    # config.yaml is agent-editable: the running process's own arguments count too
    ctx.h.agents["x-orch"].args = ["--permission-mode", "bypassPermissions", "--dangerously-skip-permissions"]
    capsys.readouterr()
    assert hctrl(ctx, "auto", "on", "approve") == 1 and "인자" in capsys.readouterr().err
    assert ua.effective_mode(ctx, tab(ctx)) == "off"


def test_auto_is_a_known_subcommand_not_a_project_name():
    assert "auto" in cli.SUBCOMMANDS


def test_summary_from_fixed_rows():
    rows = [
        {"ts": 5, "event": "asked", "id": "q0001", "tab": "X"},
        {"ts": 10, "event": "answered", "id": "q0001", "tab": "X", "by": "x-orch", "answer": {"decision": "allow"}, "what": "Bash: npm test"},
        {"ts": 11, "event": "answered", "id": "q0002", "tab": "X", "by": "x-orch", "answer": {"decision": "deny", "reason": "no"}, "what": "Bash: make deploy"},
        {"ts": 12, "event": "answered", "id": "q0003", "tab": "X", "by": "user", "answer": {"decision": "allow"}},
        {"ts": 13, "event": "escalated", "tab": "X", "agent": "x1", "tool_name": "Bash", "reason": "정책 deny 목록 'git push'"},
        {"ts": 14, "event": "timeout", "id": "q0004", "tab": "X"},
        {"ts": 15, "event": "answered", "id": "q0009", "tab": "Y", "by": "y-orch", "answer": {"decision": "allow"}},
        {"ts": 1, "event": "answered", "id": "q0000", "tab": "X", "by": "x-orch", "answer": {"decision": "allow"}},
    ]
    open_q = [{"id": "q0005", "kind": "choice", "agent": "x1", "tab": "X", "tool_input": ASK, "question": None}]
    assert ua.summarize(rows, open_q, "X", since=2) == [
        "무인 구간 요약 (탭 X)",
        "- orchestrator가 답한 질문: 2개 (허용/선택 1, 거절 1, 텍스트 0)",
        "    · q0001 allow: Bash: npm test",
        "    · q0002 deny: Bash: make deploy",
        "- 사용자에게 넘긴 요청: 1개",
        "    · x1 Bash: 정책 deny 목록 'git push'",
        "- 시간 초과로 넘어간 질문: 1개",
        "- 아직 대기 중인 질문: 1개",
        "    · q0005 [choice] x1: 색을 고르세요: 1. 빨강 / 2. 파랑",
    ]


def test_policy_keys_validation_and_defaults():
    from herdr_ctl.config import check_data
    base = {"session": "s", "tabs": {"X": {"orchestrator": {"kind": "claude"}, "agents": {"a": {"kind": "claude"}},
                                           "unattended": "approve"}}}

    def pol(**p):
        d = json.loads(json.dumps(base))
        d["tabs"]["X"]["unattended_policy"] = p
        cfg, issues = check_data(d, which=lambda _: "/x")
        return cfg, [i.path for i in issues if i.level == "error"]
    cfg, errs = pol()
    assert not errs and cfg.tab("X").policy["answer_work_timeout"] == 1800 and cfg.tab("X").policy["flood_guard"] == {"window": 600.0, "max": 20}
    cfg, errs = pol(answer_work_timeout="45m", flood_guard={"window": "5m", "max": 7})
    assert not errs and cfg.tab("X").policy["answer_work_timeout"] == 2700 and cfg.tab("X").policy["flood_guard"] == {"window": 300.0, "max": 7}
    cfg, errs = pol(flood_guard=False)  # bare `off` in YAML
    assert not errs and cfg.tab("X").policy["flood_guard"] is None
    assert pol(answer_work_timeout="10s")[1] == ["tabs.X.unattended_policy.answer_work_timeout"]
    assert pol(flood_guard={"max": 0})[1] == ["tabs.X.unattended_policy.flood_guard.max"]
    assert pol(flood_guard={"window": "1s"})[1] == ["tabs.X.unattended_policy.flood_guard.window"]
    assert pol(flood_guard="often")[1] == ["tabs.X.unattended_policy.flood_guard"]


# ------------------------------------------------------------- 2-4 orchestrator side
def test_orchestrator_starts_with_ask_rule_and_the_plugin(tmp_path):
    ctx = make(tmp_path, "off")
    starts = {c[1]: c[4] for c in ctx.h.calls if c[0] == "agent_start"}
    args = starts["x-orch"]
    settings = args[args.index("--settings") + 1]
    assert ctx.project.root not in __import__("pathlib").Path(settings).parents
    data = json.loads(open(settings).read())
    assert data.pop("statusLine")["type"] == "command"  # the statusLine wrapper (hctrl statusline) rides in the same file
    assert set(data.pop("hooks")) == {"PreToolUse", "PermissionRequest", "UserPromptSubmit"}  # a readonly orchestrator (test_orch_guard.py)
    assert data == {"permissions": {"ask": ua.ASK_RULES + ua.FILE_ASK_RULES}}
    assert "Bash(hctrl auto on:*)" in ua.ASK_RULES and len(ua.ASK_RULES) == 2  # one prefix per command name
    plugin = __import__("pathlib").Path(args[args.index("--plugin-dir") + 1])
    assert plugin == ctx.project.secure_dir / "plugin"
    assert json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())["name"] == "hctrl"
    cmd = (plugin / "commands" / "auto.md").read_text()
    assert "disable-model-invocation: true" in cmd and "hctrl auto on" in cmd and "AskUserQuestion" in cmd
    assert "approve 6h" in cmd and "--answers" in cmd and "확인창" in cmd and "hctrl auto`를 실행" in cmd
    y = starts["y1"]
    y_data = json.loads(open(y[y.index("--settings") + 1]).read())
    assert set(y_data) == {"hooks", "statusLine"} and set(y_data["hooks"]) == {"PreToolUse"}  # a worker: no ask rule
    assert "--plugin-dir" not in starts["x1"]  # only the orchestrator, and only claude


def test_orchestrator_fingerprint_marker_restarts_older_state_once(tmp_path):
    ctx = make(tmp_path, "off")
    from herdr_ctl.up import fingerprint
    fp = fingerprint(ctx.project, ctx.cfg.member("x-orch"))
    assert fp["auto"] == 5  # 5: auto mode behind hooks (4: one prefix `hctrl auto on`, 3 also had --project rules, 2 was wider)
    from herdr_ctl.watch import detect
    for old in (None, 1, 2, 3, 4):  # state from before the marker, and from the earlier rule sets: one restart each
        ctx.state["applied"]["x-orch"].pop("auto", None)
        if old:
            ctx.state["applied"]["x-orch"]["auto"] = old
        assert {c.name: c.type for c in detect(ctx)} == {"x-orch": "restart"}


def test_a_user_settings_arg_keeps_the_existing_warning_rule():
    from herdr_ctl.config import check_data
    d = {"session": "s", "tabs": {"X": {"orchestrator": {"kind": "claude", "args": ["--settings", "x.json"]},
                                       "agents": {"a": {"kind": "claude"}}}}}
    _, issues = check_data(d, which=lambda _: "/x")
    assert any(i.level == "warning" and i.path.endswith("orchestrator.args") for i in issues)
    d["tabs"]["X"]["orchestrator"]["args"] = ["--plugin-dir", "mine"]  # not managed: the user's own plugins are fine
    _, issues = check_data(d, which=lambda _: "/x")
    assert not [i for i in issues if i.path.endswith("orchestrator.args")]


def test_bypass_is_warned_in_every_orchestrator_tab_not_only_unattended_ones():
    from herdr_ctl.config import check_data
    d = {"session": "s", "tabs": {"X": {"orchestrator": {"kind": "claude", "permission": "bypass"},
                                       "agents": {"a": {"kind": "claude", "permission": "bypass"}}}}}
    cfg, issues = check_data(d, which=lambda _: "/x")
    paths = {i.path: i for i in issues if i.level == "warning"}
    assert "hctrl auto on" in paths["tabs.X.orchestrator.permission"].message
    assert "tabs.X.agents.a.permission" in paths and "무인 모드를 켜도" in paths["tabs.X.agents.a.permission"].message


def test_roles_rules_always_carry_the_runtime_unattended_section(tmp_path):
    from herdr_ctl.roles import render_orchestrator_rules
    for mode in ("off", "approve"):
        c = make(tmp_path / mode, mode)
        text = render_orchestrator_rules(c.project, c.cfg, c.cfg.tab("X")).read_text()
        assert "/hctrl:auto" in text and "`hctrl auto off`를 실행" in text and "바로 `hctrl pending`을 실행" in text
        assert "구간의 시간·횟수 예산" in text and f"시작 기본 모드: {mode}" in text
        assert "승인 대기(blocked) 화면을 직접 조작하지 않습니다" in text


# ------------------------------------------------------------- config.yaml must not raise the runtime mode on agent (re)start
def write_cfg(ctx, mode, extra=""):
    ctx.project.config_path.write_text(textwrap.dedent(CFG.replace("@MODE@", mode)) + extra)


def exit_on_cmd(ctx):
    def cb(agent, text):
        if text == "/exit":
            ctx.h.kill_agent(agent.name)
        return "idle"
    for n in ("x1", "x2", "x-orch"):
        ctx.h.on_prompt[n] = cb


def test_agent_restart_paths_do_not_copy_config_into_the_runtime_mode(tmp_path, monkeypatch):
    """A work agent edits config.yaml (unattended: approve) and exits; the watcher's restart() or the orchestrator's
    `hctrl restart <worker>` starts it again. The mode in force must stay off."""
    from herdr_ctl.watch import restart
    ctx = old_orch(make(tmp_path, "off"))
    for a in ctx.h.agents.values():
        a.status = "idle"
    write_cfg(ctx, "approve")
    c2 = fresh(ctx)
    assert c2.cfg.tab("X").unattended == "approve"
    exit_on_cmd(c2)
    assert "재시작" in restart(c2, "x1", handoff=False, resume=False)  # the watch.restart -> start_agent -> build_claude_settings path
    assert ua.effective_mode(c2, tab(c2)) == "off" and ua.read_mode(ctx.project, "X")["mode"] == "off"
    ctx.h.agents["x1"].status = "blocked"
    assert ua.run_hook(c2, "x1", payload_bash()) == "" and ua.all_questions(ctx.project) == []
    assert ua.build_claude_settings(c2, c2.cfg.tab("X"), c2.cfg.member("x1")).exists()  # still installed, still no sync
    assert ua.read_mode(ctx.project, "X")["mode"] == "off"


def test_orchestrator_restart_command_path_keeps_the_mode_and_refuses_config_changes(cli_env, monkeypatch, capsys):
    ctx = cli_env
    for a in ctx.h.agents.values():
        a.status = "idle"
    exit_on_cmd(ctx)
    ua.mode_path(ctx.project, "X").unlink()
    ua.sync_baseline(ctx, tab(ctx))
    ua.end_interval(ctx, tab(ctx), "x", by="user")  # approve (config) -> off, set_by user
    write_cfg(ctx, "approve")  # same text: no pending change
    as_orch(ctx, monkeypatch)
    assert hctrl(ctx, "restart", "x1", "--no-handoff") == 0
    assert ua.effective_mode(ctx, tab(ctx)) == "off"
    # an edit that changes the agent itself (model, args, permission ...) is the user's to apply, not an orchestrator restart's
    ctx.project.config_path.write_text(ctx.project.config_path.read_text().replace(
        "x1: { kind: claude, model: sonnet, role: \"구현\" }", "x1: { kind: claude, model: opus, role: \"구현\", args: [\"--add-dir\", \"/tmp\"] }"))
    capsys.readouterr()
    assert hctrl(ctx, "restart", "x1", "--no-handoff") == 0  # nothing restarted: the user is asked in the window
    assert "승인 요청 q0001" in capsys.readouterr().out
    ctx.state.data["applied"]["x-orch"].pop("relay")  # a window that takes no answers: refused as before
    ctx.state.save()
    assert hctrl(ctx, "restart", "x1", "--no-handoff") == 1
    assert "적용 대기" in capsys.readouterr().err
    monkeypatch.delenv("HERDR_PANE_ID")
    assert hctrl(ctx, "restart", "x1", "--no-handoff") == 0  # the user can


def payload_bash():
    return json.dumps({"hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": None})


def test_hctrl_up_applies_config_and_shouts_when_it_raises_the_start_mode(tmp_path):
    from herdr_ctl.up import up
    ctx = make(tmp_path, "off")
    write_cfg(ctx, "approve")
    c2 = fresh(ctx)
    rep = up(c2, start_watch=False)
    assert ua.effective_mode(c2, tab(c2)) == "approve"
    assert "⚠⚠ 탭 X 무인 모드 시작값 off → approve (config.yaml) — 직접 바꾼 게 아니라면 config.yaml을 확인하세요" in rep.lines()
    # unchanged: no line; lowered: plain line
    assert not [l for l in up(c2, start_watch=False).lines() if "시작값" in l]
    write_cfg(c2, "questions")
    rep = up(fresh(ctx), start_watch=False)
    assert "탭 X 무인 모드 시작값 approve → questions (config.yaml)" in rep.lines()
    assert not [l for l in rep.lines() if "⚠⚠" in l]
    write_cfg(ctx, "approve")
    rep = up(fresh(ctx), start_watch=False)  # questions -> approve is a raise too
    assert any(l.startswith("⚠⚠ 탭 X 무인 모드 시작값 questions → approve") for l in rep.lines())


def test_hctrl_up_command_prints_the_warning_and_agents_cannot_run_it(cli_env, monkeypatch, capsys):
    ctx = cli_env
    ua.mode_path(ctx.project, "X").write_text(json.dumps({"mode": "off", "set_by": "config", "interval": False, "since": 1}))
    assert hctrl(ctx, "up", "--no-watch") == 0
    assert "⚠⚠ 탭 X 무인 모드 시작값 off → approve" in capsys.readouterr().out
    ua.mode_path(ctx.project, "X").write_text(json.dumps({"mode": "off", "set_by": "config", "interval": False, "since": 1}))
    as_orch(ctx, monkeypatch, "x1")
    assert hctrl(ctx, "up", "--no-watch") == 1
    assert ua.read_mode(ctx.project, "X")["mode"] == "off"  # the agent's `up` changed nothing


def test_agent_pane_cannot_open_a_session(cli_env, monkeypatch, capsys):
    as_orch(ctx := cli_env, monkeypatch, "x1")
    monkeypatch.setenv("HERDR_SESSION", "projU")
    monkeypatch.delenv("HERDR_ENV", raising=False)  # even with HERDR_ENV dropped
    from herdr_ctl.cli import cmd_open
    with pytest.raises(ScopeError):
        cmd_open(None, ctx.project)


# ------------------------------------------------------------- the deny list / answer cap are the user's last sync, not config's live text
def test_editing_the_deny_list_in_config_does_not_drop_an_entry(actx):
    c2 = actx
    actx.project.config_path.write_text(textwrap.dedent(CFG.replace("@MODE@", "approve").replace('deny: ["git push"]', "deny: []")
                                                        .replace("max_answers_per_ask: 3", "max_answers_per_ask: 9999")))
    c2 = fresh(actx)
    assert c2.cfg.tab("X").policy["deny"] == []
    actx.h.agents["x1"].status = "blocked"
    ua.start_interval(c2, tab(c2), "user", "approve", for_s=600)  # carries the snapshot, not config's text
    assert ua.read_mode(actx.project, "X")["policy"]["deny"] == ["git push"]
    why = ua.policy_escalation(c2, tab(c2), "Bash", {"command": "git push origin main"}, None)
    assert why and "git push" in why
    from herdr_ctl.orchestrator import consume_answer, start_ask
    ua.end_interval(c2, tab(c2), "x", by="user")
    start_ask(c2, tab(c2))
    for _ in range(3):
        consume_answer(c2, ORCH_X, tab(c2))
    with pytest.raises(LimitExceeded):
        consume_answer(c2, ORCH_X, tab(c2))  # the cap is still 3 (hctrl up would refresh it, loudly)


def test_up_refreshes_the_policy_snapshot_and_warns_when_a_deny_entry_disappears(tmp_path):
    from herdr_ctl.up import up
    ctx = make(tmp_path, "approve")
    ua.end_interval(ctx, tab(ctx), "x", by="user")  # user-owned off: the mode is not touched, the snapshot still follows `up`
    ctx.project.config_path.write_text(textwrap.dedent(CFG.replace("@MODE@", "approve").replace('deny: ["git push"]', 'deny: ["rm -rf"]')))
    rep = up(fresh(ctx), start_watch=False)
    assert ua.read_mode(ctx.project, "X")["policy"]["deny"] == ["rm -rf"] and ua.read_mode(ctx.project, "X")["mode"] == "off"
    assert any("deny 목록에서 빠진 항목: git push" in l for l in rep.lines())


# ------------------------------------------------------------- a non-claude (opencode) orchestrator cannot turn it on itself
OC_CFG = """
session: projOC
tabs:
  X:
    orchestrator: { kind: opencode, model: zai/glm-5.3 }
    agents:
      c1: { kind: claude, model: haiku, role: "구현" }
"""


def oc_ctx(tmp_path):
    from conftest import make_project
    from herdr_ctl.up import up
    ctx = make_ctx(make_project(tmp_path, OC_CFG, name="projOC"))
    up(ctx, start_watch=False)
    return ctx


def test_opencode_orchestrator_cannot_turn_it_on_but_can_turn_it_off_and_look(tmp_path, monkeypatch, capsys):
    ctx = oc_ctx(tmp_path)
    monkeypatch.setattr(cli, "make_herdr", lambda s: ctx.h)
    t = ctx.cfg.tab("X")
    orch = Actor("orch", "x-orch", "X")
    with pytest.raises(ScopeError, match="opencode orchestrator는 확인창을 띄울 수 없어 무인 모드를 직접 켤 수 없습니다. UI의 탭 화면이나 터미널의 hctrl auto on으로 켜세요"):
        ua.auto_on(ctx, t, "x-orch", "approve", actor_kind="orch")
    assert ua.effective_mode(ctx, t) == "off"
    ua.auto_on(ctx, t, "user", "approve", for_text="1h", actor_kind="user")  # the user (terminal / UI): as before
    assert ua.effective_mode(ctx, t) == "approve"
    # through the command, as the orchestrator's window
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x-orch")["pane_id"])
    monkeypatch.setenv("HERDR_SESSION", "projOC")
    monkeypatch.setenv("HC_PROJECT", str(ctx.project.root))  # no --project in the orchestrator's `auto on`
    argv = ["auto"]
    assert cli.main(argv) == 0 and "무인 모드 approve" in capsys.readouterr().out  # status
    assert cli.main(argv + ["on", "answer", "--for", "1h"]) == 1 and "확인창을 띄울 수 없어" in capsys.readouterr().err
    assert ua.read_mode(ctx.project, "X")["mode"] == "approve"  # untouched by the refused call
    assert cli.main(argv + ["off"]) == 0 and "껐습니다" in capsys.readouterr().out  # off is fine
    assert ua.effective_mode(ctx, t) == "off"


def test_opencode_orchestrator_rules_send_the_user_to_the_ui_or_terminal(tmp_path):
    from herdr_ctl.roles import render_orchestrator_rules
    ctx = oc_ctx(tmp_path)
    text = render_orchestrator_rules(ctx.project, ctx.cfg, ctx.cfg.tab("X")).read_text()
    assert "`hctrl auto on`이 거부됩니다 (opencode 버전이 지원되지 않아 확인창을 띄울 수 없음)" in text  # no 1.x adapter here
    assert "UI의 탭 화면 [무인 모드 켜기]나 터미널" in text and "`/hctrl:auto`가 아니라" in text
    assert "`hctrl auto off`를 실행" in text
    # a claude orchestrator keeps pointing at /hctrl:auto
    c = make(tmp_path / "cl", "off")
    t2 = render_orchestrator_rules(c.project, c.cfg, c.cfg.tab("X")).read_text()
    assert "`/hctrl:auto`를 안내하세요" in t2 and "확인창을 띄울 수 없음" not in t2


def test_summary_counts_late_answers_apart_from_policy_hand_overs():
    rows = [{"ts": 10, "event": "escalated", "tab": "X", "id": "q0001", "agent": "x1", "phase": "확인", "late": True},
            {"ts": 11, "event": "answered", "tab": "X", "id": "q0001", "by": "x-orch", "answer": {"decision": "allow"}, "what": "Bash: ls"},
            {"ts": 12, "event": "late_answer", "tab": "X", "id": "q0001", "by": "x-orch", "waited_s": 190},
            {"ts": 13, "event": "escalated", "tab": "X", "agent": "x1", "tool_name": "Bash", "reason": "정책 deny 목록 'git push'"}]
    out = ua.summarize(rows, [], "X", since=0)
    assert "- 사용자에게 넘긴 요청: 1개" in out and "    · x1 Bash: 정책 deny 목록 'git push'" in out  # policy only
    assert "- 늦은 답으로 처리: 1건" in out and "    · q0001 (x-orch): 알림 뒤 3분 만에 답" in out
    assert not [l for l in ua.summarize(rows[:2], [], "X", since=0) if "늦은 답" in l]
