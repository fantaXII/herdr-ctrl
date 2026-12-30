"""The user answers claude work agents' requests in the claude orchestrator's window (relay.py)."""
import json
import re
import time

import pytest
from test_unattended import (
    ASK,
    ORCH_X,
    USER,
    in_thread,
    make,
    payload,
    question_then_result,
    until,
)

from herdr_ctl import autoticket, cli, oc2, relay, safety
from herdr_ctl import unattended as ua
from herdr_ctl.orchestrator import ScopeError, check_scope, current_actor, guard
from herdr_ctl.runner import create_run, execute
from herdr_ctl.up import fingerprint, update_sessions
from herdr_ctl.watch import detect


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")


@pytest.fixture
def off(tmp_path):
    return make(tmp_path, "off")


def pane(ctx, name):
    return ctx.state.member(name)["pane_id"]


def say(ctx, monkeypatch, prompt, at="x-orch"):
    """The orchestrator's UserPromptSubmit hook for `prompt`."""
    monkeypatch.setenv("HERDR_PANE_ID", pane(ctx, at))
    out = relay.prompt_hook(ctx, "x-orch", json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt}))
    monkeypatch.delenv("HERDR_PANE_ID")
    return json.loads(out) if out else None


def ask(ctx, agent="x1", tool="Bash", tinput=None):
    ctx.h.agents[agent].status = "blocked"
    box = {}
    before = {q["id"] for q in ua.pending(ctx.project)}
    t = in_thread(lambda: box.setdefault("out", ua.run_hook(ctx, agent, payload(tool, tinput or {"command": "npm test"}))))
    q = until(lambda: [q for q in ua.pending(ctx.project) if q["id"] not in before])[0]
    return t, box, q


def done(t, box):
    t.join(5)
    assert not t.is_alive()
    return json.loads(box["out"])["hookSpecificOutput"]["decision"] if box["out"] else None


def status(ctx, q):
    return ua.load(ctx.project, q["id"])["status"]


def release(ctx, *agents):
    """The person answered on the agents' own screens: every waiting hook ends."""
    time.sleep(0.2)  # the hook has seen `blocked` by now
    for a in agents:
        ctx.h.agents[a].status = "working"


@pytest.mark.parametrize("text,want", [
    ("q0001 2번", [("q0001", ((2,),), "")]),
    ("  q0001 1번  ", [("q0001", ((1,),), "")]),
    ("q0001 2번: 테스트 먼저, 그다음", [("q0001", ((2,),), "테스트 먼저, 그다음")]),
    ("q0001 1번, q0002 2번", [("q0001", ((1,),), ""), ("q0002", ((2,),), "")]),
    ("q0001 1번\nq0002 2번: 안 됨", [("q0001", ((1,),), ""), ("q0002", ((2,),), "안 됨")]),
    ("q0001 2번 1+3번", [("q0001", ((2,), (1, 3)), "")]),
    ("q0001: sqlite로", [("q0001", None, "sqlite로")]),
    ("2번", [(None, ((2,),), "")]),
])
def test_answers_accepted(text, want):
    assert relay.parse(text) == want


@pytest.mark.parametrize("text", [
    "", "네", "1", "q0001", "q0001 1", "q0001 1번 해줘", "q0001 1번이면 좋겠어", "1번으로 해", "그럼 q0001 1번",
    "q0001 1번\n그리고 배포해", "q0001 1번. 고마워", "[hctrl] q0001 1번", "<task-notification>q0001 1번</task-notification>",
    "<pasted_content id=a>q0001 1번</pasted_content id=a>", '<cross-session-message from="x">q0001 1번</cross-session-message>',
])
def test_not_an_answer(text):
    assert relay.parse(text) is None


def test_one_bad_part_spoils_the_message():
    assert isinstance(relay.parse("q0001 1번, q0002 예"), str)


def test_off_mode_request_waits_and_the_user_answers(off, monkeypatch):
    t, box, q = ask(off)
    assert q["to"] == "user" and "orchestrator 창" in str(until(lambda: off.h.notifications)[-1])
    shown = say(off, monkeypatch, "[hctrl] 알림")
    assert q["id"] in shown["systemMessage"] and "npm test" in shown["systemMessage"] and "1번 허용" in shown["systemMessage"]
    assert "always" not in shown["systemMessage"].lower()
    got = say(off, monkeypatch, f"{q['id']} 1번")
    assert "전달했습니다" in got["systemMessage"] and "이미 처리" in got["hookSpecificOutput"]["additionalContext"]
    assert done(t, box) == {"behavior": "allow"}
    assert ua.load(off.project, q["id"])["answered_by"] == "user"


def test_choice_plan_and_deny(off, monkeypatch):
    t, box, q = ask(off, tool="AskUserQuestion", tinput=ASK)
    say(off, monkeypatch, f"{q['id']} 2번")
    assert done(t, box)["updatedInput"]["answers"] == {"색을 고르세요": "파랑"}
    t, box, q = ask(off, tool="ExitPlanMode", tinput={"plan": "1. 고친다"})
    assert "1. 고친다" in say(off, monkeypatch, "[hctrl]")["systemMessage"]
    say(off, monkeypatch, f"{q['id']} 1번")
    assert done(t, box)["updatedInput"] == {"plan": "1. 고친다"}
    t, box, q = ask(off, tool="mcp__x__y", tinput={"a": 1})
    say(off, monkeypatch, f"{q['id']} 2번: 하지 마")
    d = done(t, box)
    assert d["behavior"] == "deny" and "하지 마" in d["message"]


def test_all_or_nothing_with_two_agents(off, monkeypatch):
    t1, b1, q1 = ask(off, "x1")
    t2, b2, q2 = ask(off, "x2", tinput={"command": "make"})
    for bad in (f"{q1['id']} 1번, {q2['id']} 3번", f"{q1['id']} 1번, q0099 1번", f"{q1['id']} 1번, {q2['id']} 예",
                f"{q1['id']} 1번, {q1['id']} 2번", f"{q1['id']} 1번: 그래", f"{q1['id']}: 좋아"):
        got = say(off, monkeypatch, bad)
        assert "아무것도 전달하지 않았습니다" in got["systemMessage"] and q2["id"] in got["systemMessage"], bad
        assert status(off, q1) == status(off, q2) == "pending", bad
    say(off, monkeypatch, f"{q2['id']} 2번, {q1['id']} 1번")
    assert done(t1, b1) == {"behavior": "allow"} and done(t2, b2)["behavior"] == "deny"


def test_bare_number(off, monkeypatch):
    assert say(off, monkeypatch, "2번") is None  # nothing waits: it answers the orchestrator itself
    t1, b1, q1 = ask(off, "x1")
    assert "전달하지 않았" in say(off, monkeypatch, "1번")["systemMessage"]  # nothing was shown before
    assert status(off, q1) == "pending"
    say(off, monkeypatch, "[hctrl]")
    t2, b2, q2 = ask(off, "x2")
    assert "전달하지 않았" in say(off, monkeypatch, "1번")["systemMessage"]  # two wait now
    assert status(off, q1) == status(off, q2) == "pending"
    say(off, monkeypatch, f"{q2['id']} 2번")  # shows the one that is left
    say(off, monkeypatch, "1번")
    assert done(t1, b1) == {"behavior": "allow"} and done(t2, b2)["behavior"] == "deny"
    t3, b3, q3 = ask(off, "x1")
    assert "전달하지 않았" in say(off, monkeypatch, "1번")["systemMessage"]  # the one shown is gone, another one is here
    assert status(off, q3) == "pending"
    release(off, "x1")
    t3.join(5)


def test_other_tab_and_closed(off, monkeypatch):
    other = ua.create(off.project, "permission", "z", "Z", to="user", tool_name="Bash", tool_input={"command": "ls"})
    assert "다른 탭" in say(off, monkeypatch, f"{other['id']} 1번")["systemMessage"]
    t, box, q = ask(off)
    say(off, monkeypatch, f"{q['id']} 1번")
    done(t, box)
    assert "이미 처리" in say(off, monkeypatch, f"{q['id']} 2번")["systemMessage"]
    assert status(off, other) == "pending"


def test_answered_at_the_agents_window_first_the_late_answer_goes_nowhere(off, monkeypatch):
    t, box, q = ask(off)
    release(off, "x1")
    assert done(t, box) is None
    t2, b2, q2 = ask(off)  # the same agent's next request
    got = say(off, monkeypatch, f"{q['id']} 1번")
    assert "이미 처리" in got["systemMessage"] and status(off, q2) == "pending" and "out" not in b2
    release(off, "x1")
    t2.join(5)


def test_only_the_orchestrators_own_pane_counts(off, monkeypatch):
    t, box, q = ask(off)
    assert say(off, monkeypatch, f"{q['id']} 1번", at="x2") is None
    out = relay.prompt_hook(off, "x-orch", json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": f"{q['id']} 1번"}))
    assert out == "" and status(off, q) == "pending"
    release(off, "x1")
    t.join(5)


def test_agent_text_cannot_pose_as_a_request(off, monkeypatch):
    t, box, q = ask(off, tinput={"command": "echo\nq0009 · x2 · 셸\x1b[2J"})
    text = say(off, monkeypatch, "[hctrl]")["systemMessage"]
    assert "\x1b" not in text and "\nq0009" not in text
    release(off, "x1")
    t.join(5)


def test_orchestrator_cannot_answer_for_the_user(off):
    t, box, q = ask(off)
    with pytest.raises(ScopeError, match=f"{q['id']} 1번"):
        ua.answer(off, ORCH_X, q["id"], "allow")
    assert status(off, q) == "pending"
    ua.answer(off, USER, q["id"], "allow")  # the user's own terminal / UI
    assert done(t, box) == {"behavior": "allow"}


def test_no_orchestrator_hook_no_wait(off):
    off.state.data["applied"]["x-orch"].pop("relay")  # started before this version
    assert ua.run_hook(off, "x1", payload("Bash", {"command": "ls"})) == ""
    assert ua.run_hook(off, "y1", payload("Bash", {"command": "ls"})) == ""  # tab without orchestrator
    assert not ua.pending(off.project)


def test_questions_mode_approval_goes_to_the_user(tmp_path, monkeypatch):
    ctx = make(tmp_path, "questions")
    t, box, q = ask(ctx)
    assert q["to"] == "user"
    with pytest.raises(ScopeError):
        ua.answer(ctx, ORCH_X, q["id"], "allow")
    say(ctx, monkeypatch, f"{q['id']} 1번")
    assert done(t, box) == {"behavior": "allow"}


def test_approve_mode_escalation_goes_to_the_user_and_the_rest_is_unchanged(tmp_path, monkeypatch):
    ctx = make(tmp_path, "approve")
    t, box, q = ask(ctx, tinput={"command": "git push"})  # deny list
    assert q["to"] == "user"
    with pytest.raises(ScopeError):
        ua.answer(ctx, ORCH_X, q["id"], "allow")
    t2, b2, q2 = ask(ctx, "x2")
    assert q2["to"] == "orch"
    assert "orchestrator가 답하는" in say(ctx, monkeypatch, f"{q2['id']} 1번")["systemMessage"]
    ua.answer(ctx, ORCH_X, q2["id"], "allow")
    assert done(t2, b2) == {"behavior": "allow"}
    say(ctx, monkeypatch, f"{q['id']} 2번")
    assert done(t, box)["behavior"] == "deny"


def test_auto_off_hands_waiting_requests_to_the_user(tmp_path, monkeypatch):
    ctx = make(tmp_path, "approve")
    ua.start_interval(ctx, ctx.cfg.tab("X"), "user", "approve", for_s=3600)
    t, box, q = ask(ctx)
    assert q["to"] == "orch"
    ua.auto_off(ctx, ctx.cfg.tab("X"), "user", "사용자")
    until(lambda: ua.load(ctx.project, q["id"]).get("to") == "user")
    assert status(ctx, q) == "pending"
    say(ctx, monkeypatch, f"{q['id']} 1번")
    assert done(t, box) == {"behavior": "allow"}


def test_hook_failure_never_blocks_the_prompt(off, monkeypatch, capsys):
    monkeypatch.setattr(relay, "take", lambda *a: 1 / 0)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(
        {"hook_event_name": "UserPromptSubmit", "prompt": "q0001 1번"})))
    monkeypatch.setenv("HERDR_PANE_ID", pane(off, "x-orch"))
    assert cli.main(["--project", str(off.project.root), "_prompt-hook", "x-orch"]) == 0
    assert capsys.readouterr().out == ""


def test_orchestrator_settings_and_restart_marker(off):
    orch = off.cfg.member("x-orch")
    hooks = json.loads(ua.build_claude_settings(off, off.cfg.tab("X"), orch).read_text())["hooks"]
    command = hooks["UserPromptSubmit"][0]["hooks"][0]["command"]
    assert "_prompt-hook x-orch" in command and command.endswith("|| true")
    assert any(h["matcher"] == relay.SCHEDULE_TOOLS for h in hooks["PreToolUse"]) is not orch.guarded_orch
    assert fingerprint(off.project, orch)["relay"] == relay.VERSION
    assert "relay" not in fingerprint(off.project, off.cfg.member("x1"))
    off.state.data["applied"]["x-orch"].pop("relay")
    off.state.save()
    assert [c.name for c in detect(off) if c.type == "restart"] == ["x-orch"]


def test_a_scheduled_prompt_cannot_be_an_answer(off):
    def hook(prompt):
        return relay.prompt_hook(off, "x-orch", json.dumps(
            {"hook_event_name": "PreToolUse", "tool_name": "CronCreate", "tool_input": {"prompt": prompt}}))
    assert "deny" in hook("q0001 1번") and "deny" in hook("1번")
    assert hook("10분마다 상태를 확인해") == "" and hook("/loop 점검") == ""


@pytest.mark.parametrize("command", [
    "hctrl _prompt-hook x-orch", "echo '{}' | hctrl _prompt-hook x-orch", "hctrl --project /p _perm-hook x1",
    "python3 -m herdr_ctl.cli _prompt-hook x-orch", "env -u HERDR_PANE_ID hctrl answer q0001 allow",
    "HERDR_PANE_ID= hctrl answer q0001 allow", "unset HERDR_PANE_ID; hctrl answer q0001 allow",
])
def test_agent_shell_cannot_call_internal_commands(off, command):
    import re

    from herdr_ctl import explicit
    m = off.cfg.member("x1")
    scope = explicit.scope_for(off, off.cfg.tab("X"), m, str(off.project.root))
    assert safety.judge(command, scope).kind == safety.REFUSE
    assert re.search(safety.candidate_regex(), command)  # claude's pre-filter lets the judge see it


@pytest.mark.parametrize("command", ["hctrl status", "hctrl send x1 'run _test'", "hctrl answer q0001 allow",
                                     "echo $HERDR_PANE_ID"])
def test_ordinary_hctrl_calls_still_pass(off, command):
    from herdr_ctl import explicit
    scope = explicit.scope_for(off, off.cfg.tab("X"), off.cfg.member("x1"), str(off.project.root))
    assert safety.judge(command, scope).kind != safety.REFUSE


def test_watcher_tells_the_orchestrator_once_and_waits_for_it(off):
    t, box, q = ask(off)
    orch = off.h.agents["x-orch"]
    orch.status = "working"
    assert relay.notify(off) == [] and not orch.prompts
    orch.status = "idle"
    assert relay.notify(off) and relay.notify(off) == []
    assert len(orch.prompts) == 1
    text = str(orch.prompts[0])
    assert "[hctrl]" in text and not any(c.isdigit() for c in relay.NOTICE) and relay.parse(relay.NOTICE) is None
    release(off, "x1")
    t.join(5)


def test_a_guarded_orchestrators_judge_refuses_a_scheduled_answer(off):
    m = off.cfg.member("x-orch")
    if not m.guarded_orch:
        object.__setattr__(m, "permission", "readonly")
    out = ua.orch_hook(off, "x-orch", "pre", json.dumps({"tool_name": "CronCreate", "tool_input": {"prompt": "q0001 1번"}}))
    assert "예약할 수 없습니다" in out


def test_an_orchestrator_that_goes_idle_without_answering_hands_the_request_to_the_user(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_ORCH_IDLE_S", "0.2")
    ctx = make(tmp_path, "approve")
    t, box, q = ask(ctx)
    ua.mark_seen(ctx.project, [q["id"]])
    until(lambda: ua.load(ctx.project, q["id"]).get("to") == "user")
    say(ctx, monkeypatch, f"{q['id']} 1번")
    assert done(t, box) == {"behavior": "allow"}


# ------------------------------------------------------------------ 1b
def post(ctx, agent, tool, tinput):
    return relay.tool_ran(ctx.project, agent, json.dumps({"tool_name": tool, "tool_input": tinput, "tool_use_id": "t"}))


def test_the_tool_that_ran_closes_its_request_and_the_late_answer_is_told(off, monkeypatch):
    t, box, q = ask(off)
    assert relay.marker(off.project, "x1").exists()
    assert post(off, "x1", "Bash", {"command": "other"}) is None and post(off, "x2", "Bash", {"command": "npm test"}) is None
    assert post(off, "x1", "Bash", {"command": "npm test"}) == q["id"]
    assert done(t, box) is None
    assert "x1 창에서 이미 처리됐습니다" in say(off, monkeypatch, f"{q['id']} 1번")["systemMessage"]


def test_same_command_twice_keeps_the_other_request(off, monkeypatch):
    t, box, q = ask(off)
    say(off, monkeypatch, f"{q['id']} 1번")
    done(t, box)
    t2, box2, q2 = ask(off)  # asked again before the first one's PostToolUse arrives
    assert post(off, "x1", "Bash", {"command": "npm test"}) is None and status(off, q2) == "pending"
    assert post(off, "x1", "Bash", {"command": "npm test"}) == q2["id"]
    done(t2, box2)


def test_two_alike_waiting_none_is_closed(off):
    a = [ua.create(off.project, "permission", "x1", "X", to="user", tool_name="Bash", tool_input={"command": "ls"})
         for _ in range(2)]
    assert post(off, "x1", "Bash", {"command": "ls"}) is None
    assert {status(off, q) for q in a} == {"pending"}


TWO = {"questions": [ASK["questions"][0],
                     {"question": "과일", "multiSelect": True, "options": [{"label": "a"}, {"label": "b"}, {"label": "c"}]}]}


def test_several_questions_and_multi_select(off, monkeypatch):
    t, box, q = ask(off, tool="AskUserQuestion", tinput=TWO)
    shown = say(off, monkeypatch, "[hctrl]")["systemMessage"]
    assert "질문 1" in shown and "질문 2 (복수 선택)" in shown and f"`{q['id']} 1번 1+2번`" in shown
    for bad in ("1번", "1번 2번 3번", "1+2번 1번", "1번 1+1번", "1번 4번"):
        assert "아무것도" in say(off, monkeypatch, f"{q['id']} {bad}")["systemMessage"], bad
        assert status(off, q) == "pending"
    say(off, monkeypatch, f"{q['id']} 2번 1+3번")
    assert done(t, box)["updatedInput"]["answers"] == {"색을 고르세요": "파랑", "과일": "a, c"}


def test_an_approval_takes_one_number(off, monkeypatch):
    t, box, q = ask(off)
    for bad in ("1번 1번", "1+2번"):
        assert "아무것도" in say(off, monkeypatch, f"{q['id']} {bad}")["systemMessage"]
    release(off, "x1")
    t.join(5)


@pytest.mark.parametrize("text", ["q0001 1번", "1번", "q0001: 그래", "q0001 1번 1+2번"])
def test_ask_does_not_type_an_answer_into_the_window(off, text):
    from herdr_ctl.orchestrator import ask as hctrl_ask
    with pytest.raises(RuntimeError, match="hctrl answer"):
        hctrl_ask(off, "X", text)
    assert not off.h.agents["x-orch"].prompts


def test_the_wait_that_ran_out_is_named_in_the_window(off, monkeypatch):
    monkeypatch.setattr(ua, "PERM_HOOK_TIMEOUT_S", 60)
    off.h.agents["x1"].status = "blocked"
    assert ua.run_hook(off, "x1", payload("Bash", {"command": "ls"})) == ""
    off.h.agents["x-orch"].status = "idle"
    assert relay.notify(off)
    assert "x1 창에서 답해 주세요" in say(off, monkeypatch, "[hctrl]")["systemMessage"]
    assert say(off, monkeypatch, "[hctrl]") is None and relay.notify(off) == []


def test_worker_settings_have_the_post_tool_hook(off):
    hooks = json.loads(ua.build_claude_settings(off, off.cfg.tab("X"), off.cfg.member("x1")).read_text())["hooks"]
    assert hooks["PermissionRequest"][0]["hooks"][0]["timeout"] == 7 * 24 * 3600
    for event in ("PostToolUse", "PostToolUseFailure"):
        command = hooks[event][0]["hooks"][0]["command"]
        assert command.startswith("[ -e ") and "_ran-hook x1" in command


# ------------------------------------------------------------------ 1c
def transcript(tmp_path, *texts):
    path = tmp_path / "t.jsonl"
    path.write_text("".join(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}) + "\n"
                            for t in texts))
    return str(path)


def test_bare_number_only_right_after_the_list(off, monkeypatch):
    t, box, q = ask(off)
    say(off, monkeypatch, relay.NOTICE)
    assert say(off, monkeypatch, "그런데 다른 얘기야") is None
    got = say(off, monkeypatch, "1번")
    assert f"`{q['id']} 1번`" in got["systemMessage"] and status(off, q) == "pending"
    assert "전달되지 않았습니다" in got["hookSpecificOutput"]["additionalContext"]
    assert "전달되지" in say(off, monkeypatch, "1번")["hookSpecificOutput"]["additionalContext"]  # still not shown again
    shown = say(off, monkeypatch, relay.NOTICE)
    assert "번호로 고르는 질문을 하지 마세요" in shown["hookSpecificOutput"]["additionalContext"]
    assert "전달했습니다" in say(off, monkeypatch, "1번")["systemMessage"]
    assert done(t, box) == {"behavior": "allow"}


@pytest.mark.parametrize("between", ["[hctrl] 역할이 바뀌었습니다", "<task-notification>끝</task-notification>"])
def test_another_notice_takes_the_bare_number_away(off, monkeypatch, between):
    t, box, q = ask(off)
    say(off, monkeypatch, relay.NOTICE)
    say(off, monkeypatch, between)
    say(off, monkeypatch, "1번")
    assert status(off, q) == "pending"
    release(off, "x1")
    t.join(5)


@pytest.mark.parametrize("reply,delivered", [("기다리는 요청이 있습니다.", True), ("A로 할까요? 1번 A, 2번 B", False),
                                            ("고르세요:\n1. A\n2. B", False)])
def test_bare_number_after_the_orchestrators_own_question(off, tmp_path, reply, delivered):
    t, box, q = ask(off)
    relay.take(off.project, "X", relay.NOTICE)
    relay.take(off.project, "X", "1번", transcript(tmp_path, reply))
    assert (status(off, q) != "pending") == delivered
    release(off, "x1")
    t.join(5)


def test_text_question_is_listed_and_answered(off, monkeypatch):
    q = ua.create(off.project, "text", "x1", "X", run="j1", step=0, question="DB는?", to="user")
    shown = say(off, monkeypatch, relay.NOTICE)["systemMessage"]
    assert "DB는?" in shown and f"`{q['id']}: 답`" in shown
    assert "아무것도" in say(off, monkeypatch, f"{q['id']} 1번")["systemMessage"]
    assert "여러 줄" in say(off, monkeypatch, f"{q['id']}: 첫 줄\n둘째 줄")["systemMessage"]
    assert status(off, q) == "pending"
    say(off, monkeypatch, f"{q['id']}: sqlite, 그다음 postgres")
    assert ua.load(off.project, q["id"])["answer"] == {"text": "sqlite, 그다음 postgres"}


def test_text_question_stays_open_and_the_wait_is_not_counted(off, monkeypatch):
    off.cfg.tab("X").policy["answer_timeout"] = 0.1
    off.h.on_prompt["x1"] = question_then_result()
    box = {}
    t = in_thread(lambda: box.update(rec=execute(off, create_run(off.project, off.cfg.flows["one"]))))
    q = until(lambda: ua.pending(off.project))[0]
    assert q["to"] == "user"
    time.sleep(0.4)
    assert t.is_alive() and not box
    say(off, monkeypatch, f"{q['id']}: sqlite")
    t.join(10)
    assert box["rec"]["status"] == "done", box["rec"]


def test_a_dialog_hctrl_cannot_answer_is_named_once(off, monkeypatch):
    monkeypatch.setattr(relay, "STUCK_AFTER_S", 0)
    orch = off.h.agents["x-orch"]
    off.h.agents["x1"].status = "blocked"
    assert relay.notify(off) and relay.notify(off) == [] and len(orch.prompts) == 1
    orch.status = "idle"
    assert "x1 창에서 기다립니다" in say(off, monkeypatch, relay.NOTICE)["systemMessage"]
    off.h.agents["x1"].status = "working"
    relay.notify(off)
    assert say(off, monkeypatch, relay.NOTICE) is None
    off.h.agents["x1"].status = "blocked"  # a new dialog is told again
    assert relay.notify(off)


def test_a_relayed_request_is_not_also_named_as_a_window(off, monkeypatch):
    monkeypatch.setattr(relay, "STUCK_AFTER_S", 0)
    t, box, q = ask(off)
    relay.notify(off)
    assert "창에서 기다립니다" not in say(off, monkeypatch, relay.NOTICE)["systemMessage"]
    release(off, "x1")
    t.join(5)


# ------------------------------------------------------------------ who calls from opencode 2.x's shared service
SERVICE = "/x/opencode\0serve\0--service"


def shell(monkeypatch, sid):
    """A tool shell of the service; `sid` as its environment has it, HERDR_PANE_ID as whoever started the service."""
    monkeypatch.setattr(autoticket, "_ancestors", lambda: iter([("bash\0-c", {"OPENCODE_SESSION_ID": sid}),
                                                                (SERVICE, {"OPENCODE_SESSION_ID": "ses_stale"})]))
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)


@pytest.fixture
def known(off, monkeypatch):
    update_sessions(off.project, lambda r: r.update({"x-orch": {"id": "ses_orch"}, "x1": {"id": "ses_x1"}}))

    class Svc:
        def request(self, method, path, **kw):
            parents = {"ses_child": "ses_x1", "ses_lost": None}
            return {"data": {"parentID": parents.get(path.rsplit("/", 1)[1])}}
    monkeypatch.setattr(oc2, "current_service", lambda: Svc())
    return off


@pytest.mark.parametrize("sid,kind,name", [("ses_orch", "orch", "x-orch"), ("ses_x1", "agent", "x1"),
                                           ("ses_child", "agent", "x1")])
def test_opencode2_caller_is_told_by_its_session(known, monkeypatch, sid, kind, name):
    shell(monkeypatch, sid)
    actor = current_actor(known)
    assert (actor.kind, actor.name, actor.unknown) == (kind, name, None)
    assert cli._managed_pane()


@pytest.mark.parametrize("sid", ["ses_lost", ""])
def test_opencode2_unknown_session_reads_only(known, monkeypatch, sid):
    shell(monkeypatch, sid)
    actor = current_actor(known)
    assert actor.kind == "agent" and actor.unknown and str(actor) != "user"
    with pytest.raises(ScopeError, match="확인하지 못해"):
        check_scope(known, actor, ["x1"])
    with pytest.raises(ScopeError, match="확인하지 못해"):
        guard(known, actor, "down")


def test_no_service_above_keeps_the_pane_judgement(off, monkeypatch):
    monkeypatch.setattr(autoticket, "_ancestors", lambda: iter([("/x/opencode\0", {}), ("bash", {})]))
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    assert autoticket.service_shell() is None and current_actor(off).kind == "user"


@pytest.mark.parametrize("command", ["OPENCODE_SESSION_ID=ses_a hctrl answer q0001 allow", "unset OPENCODE_SESSION_ID; hctrl up"])
def test_the_session_id_cannot_be_swapped(off, command):
    from herdr_ctl import explicit
    scope = explicit.scope_for(off, off.cfg.tab("X"), off.cfg.member("x1"), str(off.project.root))
    assert safety.judge(command, scope).kind == safety.REFUSE
    assert re.search(safety.candidate_regex(), command)


@pytest.mark.parametrize("above,expected", [
    ([("bash", {"OPENCODE_SESSION_ID": "ses_a"}), (SERVICE, {"OPENCODE_SESSION_ID": "ses_old"})], {"ses_a"}),
    ([("bash", {"OPENCODE_SESSION_ID": "ses_a"}), ("/c/opencode-pty\0daemon", {"OPENCODE_SESSION_ID": "ses_old"})], {"ses_a"}),
    ([("bash", {"OPENCODE_SESSION_ID": "ses_old"}), (SERVICE, {"OPENCODE_SESSION_ID": "ses_old"})], set()),
    ([("/x/opencode\0", {}), ("bash", {})], None),
])
def test_service_shell_ids(above, expected):
    assert autoticket.service_shell(above, above[0][1]) == expected
