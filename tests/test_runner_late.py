"""False failures of a work agent's turn: a killed `herdr agent prompt --wait`, and a turn that ends while a long
command still runs in the background (the agent wakes up and writes the result minutes later)."""
import time

import pytest

from herdr_ctl import herdr as herdr_mod
from herdr_ctl import roles
from herdr_ctl import runner as runner_mod
from herdr_ctl import watch as watch_mod
from herdr_ctl.herdr import HerdrError
from herdr_ctl.runner import create_job, execute, run_dir
from test_runner import ready  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.05")


def job(ready, timeout_s=None):
    """A one-step job for x1 (no later steps to muddy the prompt count). Returns (run record, its result path)."""
    rec = create_job(ready.project, "x1", "일을 하세요", timeout_s)
    return rec, (run_dir(ready.project, rec["id"]) / "step-1.md").resolve()


def after_polls(ready, n, action):
    """Run `action` when herdr's agent list is read the n-th time (the runner polls it while it waits)."""
    real, seen = ready.h.agent_list, {"n": 0}

    def agent_list():
        seen["n"] += 1
        if seen["n"] == n:
            action()
        return real()
    ready.h.agent_list = agent_list


def writer(out):
    return lambda: out.write_text("늦게 쓴 결과\n")


def killed(code="cli_failed", msg="exit -15"):
    def on_prompt(agent, text):  # `herdr agent prompt --wait` got SIGTERM: the prompt is in, the agent keeps going
        raise HerdrError(code, msg)
    return on_prompt


# ---------------------------------------------- `herdr agent prompt --wait` fails after the prompt went in
def test_cli_failed_then_the_result_appears_is_ok_and_not_resent(ready, monkeypatch):
    monkeypatch.setenv("HC_STALL_WATCH_S", "5")
    rec, out = job(ready)
    rec["steps"][0]["max_retries"] = 3
    ready.h.on_prompt["x1"] = killed()
    after_polls(ready, 3, writer(out))
    rec = execute(ready, rec)
    assert rec["steps"][0]["status"] == "ok", rec["steps"][0]
    assert len(ready.h.agents["x1"].prompts) == 1  # never sent again


def test_cli_failed_and_no_result_fails_without_a_resend(ready):
    rec, out = job(ready)
    rec["steps"][0]["max_retries"] = 3
    ready.h.on_prompt["x1"] = killed()
    rec = execute(ready, rec)
    s = rec["steps"][0]
    assert s["status"] == "failed" and s["attempts"] == 1
    assert "cli_failed" in s["error"] and "재전송하지 않습니다" in s["error"]
    assert len(ready.h.agents["x1"].prompts) == 1


def test_cli_failed_while_the_agent_keeps_working_waits_for_its_turn(ready):
    """The agent is still working when the waiter died: wait for its turn to end, then verify the file."""
    rec, out = job(ready)

    def on_prompt(agent, text):
        agent.status = "working"
        raise HerdrError("socket_error", "broken pipe")
    ready.h.on_prompt["x1"] = on_prompt
    real_wait = ready.h.agent_wait

    def agent_wait(target, until=None, timeout_ms=None):
        writer(out)()  # the turn ends with the result written
        return real_wait(target, until, timeout_ms)
    ready.h.agent_wait = agent_wait
    assert execute(ready, rec)["steps"][0]["status"] == "ok"


@pytest.mark.parametrize("code", sorted(herdr_mod.PROMPT_NOT_DELIVERED))
def test_a_prompt_that_was_never_delivered_fails_at_once(ready, monkeypatch, code):
    monkeypatch.setattr(runner_mod.Runner, "_after_stall",
                        lambda *a, **k: pytest.fail("must not watch for a prompt that never went in"))
    rec, out = job(ready)
    ready.h.on_prompt["x1"] = killed(code, "no such agent")
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "failed" and code in s["error"]


def test_the_not_delivered_list_is_shared_by_runner_and_handoff():
    assert watch_mod.PROMPT_NOT_DELIVERED is herdr_mod.PROMPT_NOT_DELIVERED
    assert {"agent_not_found", "pane_not_found"} <= herdr_mod.PROMPT_NOT_DELIVERED
    assert "cli_failed" not in herdr_mod.PROMPT_NOT_DELIVERED and "timeout" not in herdr_mod.PROMPT_NOT_DELIVERED


# ------------------------------------------- the turn ends, the result is not there (yet)
def test_a_late_result_after_idle_is_ok(ready, monkeypatch):
    monkeypatch.setenv("HC_LATE_RESULT_S", "5")
    rec, out = job(ready)
    ready.h.on_prompt["x1"] = lambda a, t: "done"  # ends the turn without writing the file
    after_polls(ready, 4, writer(out))
    assert execute(ready, rec)["steps"][0]["status"] == "ok"


def test_waking_up_again_goes_back_to_normal_waiting(ready, monkeypatch):
    """A background job's notice wakes the agent: working again, then its turn ends with the file written."""
    monkeypatch.setenv("HC_LATE_RESULT_S", "5")
    rec, out = job(ready)
    agent = ready.h.agents["x1"]
    ready.h.on_prompt["x1"] = lambda a, t: "done"
    after_polls(ready, 4, lambda: setattr(agent, "status", "working"))
    real_wait = ready.h.agent_wait

    def agent_wait(target, until=None, timeout_ms=None):
        writer(out)()
        return real_wait(target, until, timeout_ms)
    ready.h.agent_wait = agent_wait
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "ok" and len(agent.prompts) == 1


def test_staying_idle_to_the_end_fails_with_the_usual_message(ready, monkeypatch):
    monkeypatch.setenv("HC_LATE_RESULT_S", "0.3")
    rec, out = job(ready)
    ready.h.on_prompt["x1"] = lambda a, t: "done"
    t0 = time.monotonic()
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "failed" and "결과 파일이 없거나 비어 있습니다" in s["error"]
    assert time.monotonic() - t0 >= 0.3  # it did watch


def test_the_late_watch_never_outlives_the_step_deadline(ready, monkeypatch):
    monkeypatch.setenv("HC_LATE_RESULT_S", "600")
    rec, out = job(ready, timeout_s=1.0)
    ready.h.on_prompt["x1"] = lambda a, t: "done"
    t0 = time.monotonic()
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "failed" and time.monotonic() - t0 < 20


def test_late_watch_off_is_the_old_behaviour(ready):
    rec, out = job(ready)
    ready.h.on_prompt["x1"] = lambda a, t: "done"  # HC_LATE_RESULT_S=0 (conftest)
    after_polls(ready, 2, writer(out))
    assert execute(ready, rec)["steps"][0]["status"] == "failed"


def test_a_question_file_is_still_a_question_not_a_late_result(ready, monkeypatch):
    """The late watch must not swallow `## QUESTION`: the file that shows up is handled as before."""
    monkeypatch.setenv("HC_LATE_RESULT_S", "5")
    monkeypatch.setattr(runner_mod.Runner, "_await_text_answer", lambda self, step, q: None)  # nobody answers
    rec, out = job(ready)
    ready.h.on_prompt["x1"] = lambda a, t: "done"
    after_polls(ready, 4, lambda: out.write_text("## QUESTION\n어떤 DB를 쓸까요?\n"))
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "blocked" and s.get("questions") == 1 and "질문" in s["error"]


def test_defaults():
    assert runner_mod.LATE_RESULT_S == 60.0


# ------------------------------------------------------------------ the agent's rules
def test_rules_tell_the_agent_not_to_end_a_turn_with_work_in_the_background():
    text = roles.OUT_RULES
    assert "결과 파일을 쓰기 전에는 턴을 끝내지 마세요" in text
    assert "포그라운드로 실행하고 끝날 때까지 기다리세요" in text and "백그라운드로 돌려 두고 턴을 끝내면" in text
    assert "Monitor" not in text and "pytest" not in text  # general wording, no tool names


def test_the_rules_reach_the_agent_brief(ready):
    brief = roles.render_agent_brief(ready.project, ready.cfg, ready.cfg.member("x1"))
    assert "포그라운드로 실행하고 끝날 때까지 기다리세요" in brief.read_text()


# ---------------------------------------------- background work shown on claude's screen: keep waiting up to the step limit
BOX = "─" * 40


def chrome(summary="✻ Baked for 1m 20s · done 9:48 PM", mode="  ⏵⏵ bypass permissions on (shift+tab to cycle)"):
    return f"● 테스트를 백그라운드로 돌렸습니다\n\n{summary}\n\n{BOX}\n❯ \n{BOX}\n{mode}\n"


def test_background_marker_is_read_from_the_status_line_and_the_summary_line_only():
    bg = runner_mod.claude_background
    assert bg(chrome(mode="  ⏵⏵ bypass permissions on · 1 shell")) == "1 shell"
    assert bg(chrome(mode="  ⏵⏵ accept edits on (shift+tab to cycle) · 2 monitors")) == "2 monitors"
    assert bg(chrome(summary="✻ Baked for 1m 20s · done 9:48 PM · 1 shell still running")) == "1 still running"
    assert bg(chrome(summary="✻ Churned for 3m · 1 monitor still running")) == "1 still running"
    assert bg(chrome()) is None and bg("") is None and bg("no box here · 1 shell") is None
    # quotes inside the answer never count: they are in the conversation, not in the status line / right above the box
    quoted = ("● 화면 하단에 `· 1 shell` 과 `✻ Baked for 1m · 1 shell still running` 이 보이면 백그라운드입니다.\n"
              "  ✻ Baked for 1m 20s · done 9:48 PM · 1 shell still running\n"
              "  ⏵⏵ bypass permissions on · 1 shell\n"
              "● 그렇게 인용했습니다.\n\n✻ Baked for 5s · done 9:50 PM\n\n" + BOX + "\n❯ \n" + BOX + "\n  ⏵⏵ bypass permissions on\n")
    assert bg(quoted) is None


def bg_screen(ready, text):
    ready.h._pane(ready.h.agents["x1"].pane_id).output = text


def test_background_work_keeps_the_wait_past_the_late_window_until_the_result_appears(ready, monkeypatch):
    monkeypatch.setenv("HC_LATE_RESULT_S", "0.2")  # far shorter than the 1.5s the "job" runs
    monkeypatch.setenv("HC_BG_POLL_S", "0.05")
    rec, out = job(ready)
    ready.h.on_prompt["x1"] = lambda a, t: (bg_screen(ready, chrome(mode="  ⏵⏵ bypass permissions on · 1 shell")), "done")[1]
    started = time.monotonic()
    after_polls(ready, 6, lambda: None)
    import threading
    threading.Timer(1.5, lambda: (bg_screen(ready, chrome()), out.write_text("백그라운드 끝난 결과\n"))).start()
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "ok" and time.monotonic() - started >= 1.4 and len(ready.h.agents["x1"].prompts) == 1
    assert "bg_wait" not in s  # the flag is only for the time of the wait


def test_wait_for_background_work_shows_in_the_summary(ready, monkeypatch):
    monkeypatch.setenv("HC_LATE_RESULT_S", "0.1")
    monkeypatch.setenv("HC_BG_POLL_S", "0.05")
    rec, out = job(ready)
    ready.h.on_prompt["x1"] = lambda a, t: (bg_screen(ready, chrome(mode="  ⏵⏵ bypass permissions on · 1 shell")), "done")[1]
    seen = []
    real = runner_mod.save_run
    monkeypatch.setattr(runner_mod, "save_run", lambda project, r: (seen.append("\n".join(runner_mod.summary(r))), real(project, r))[1])
    import threading
    threading.Timer(0.8, lambda: out.write_text("끝\n")).start()
    assert execute(ready, rec)["steps"][0]["status"] == "ok"
    assert any("백그라운드 작업 대기 중: 1 shell" in t for t in seen)


def test_background_mark_gone_and_no_file_fails_after_the_usual_window(ready, monkeypatch):
    monkeypatch.setenv("HC_LATE_RESULT_S", "0.3")
    monkeypatch.setenv("HC_BG_POLL_S", "0.05")
    rec, out = job(ready)
    ready.h.on_prompt["x1"] = lambda a, t: (bg_screen(ready, chrome(mode="  ⏵⏵ bypass permissions on · 1 shell")), "done")[1]
    import threading
    threading.Timer(0.6, lambda: bg_screen(ready, chrome())).start()  # the job ended without writing anything
    t0 = time.monotonic()
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "failed" and "결과 파일이 없거나 비어 있습니다" in s["error"]
    assert 0.8 <= time.monotonic() - t0 < 10  # the mark's time + the usual window, not the step limit


def test_background_wait_ends_at_the_step_limit_and_on_stop(ready, monkeypatch):
    monkeypatch.setenv("HC_LATE_RESULT_S", "0.1")
    monkeypatch.setenv("HC_BG_POLL_S", "0.05")
    rec, out = job(ready, timeout_s=1.0)
    ready.h.on_prompt["x1"] = lambda a, t: (bg_screen(ready, chrome(mode="  ⏵⏵ bypass permissions on · 1 shell")), "done")[1]
    t0 = time.monotonic()
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "failed" and time.monotonic() - t0 < 15  # never past the step's own limit
    rec, out = job(ready)
    import threading
    from herdr_ctl.runner import run_dir
    threading.Timer(0.5, lambda: (run_dir(ready.project, rec["id"]) / "stop").write_text("")).start()
    t0 = time.monotonic()
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "stopped" and time.monotonic() - t0 < 15


def test_an_answer_quoting_the_marker_is_not_waited_for(ready, monkeypatch):
    monkeypatch.setenv("HC_LATE_RESULT_S", "0.2")
    monkeypatch.setenv("HC_BG_POLL_S", "0.05")
    rec, out = job(ready)
    quoted = ("● 이런 표시가 보이면 기다립니다: `✻ Baked for 1m · 1 shell still running`\n"
              "  ⏵⏵ bypass permissions on · 1 shell\n● 끝\n\n✻ Baked for 5s · done 9:50 PM\n\n" + BOX + "\n❯ \n" + BOX + "\n  ⏵⏵ bypass permissions on\n")
    ready.h.on_prompt["x1"] = lambda a, t: (bg_screen(ready, quoted), "done")[1]
    t0 = time.monotonic()
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "failed" and time.monotonic() - t0 < 5


# ---------------------------------------------- opencode TUI slow to start the turn although the prompt is on screen
def stalled_opencode(ready, monkeypatch, arrived_s, text_on_screen=True):
    monkeypatch.setenv("HC_STALL_WATCH_S", "0")
    monkeypatch.setenv("HC_STALL_ARRIVED_S", str(arrived_s))
    real_sleep = time.sleep
    monkeypatch.setattr(runner_mod.time, "sleep", lambda s: real_sleep(min(s, 0.05)))  # the 1 s polls, quickly
    rec = create_job(ready.project, "x2", "기능 X 구현", None)
    out = (run_dir(ready.project, rec["id"]) / "step-1.md").resolve()
    # herdr: agent_prompt_stalled (status stays idle); the text is on screen (or not)
    ready.h.on_prompt["x2"] = lambda a, t: "stalled" if text_on_screen else (_ for _ in ()).throw(HerdrError("agent_prompt_stalled", "x"))
    return rec, out


def test_opencode_prompt_on_screen_gets_more_time_to_start_and_is_not_resent(ready, monkeypatch):
    rec, out = stalled_opencode(ready, monkeypatch, 30)
    agent = ready.h.agents["x2"]
    after_polls(ready, 12, lambda: setattr(agent, "status", "working"))  # the first API request finally went out
    real_wait = ready.h.agent_wait

    def agent_wait(target, until=None, timeout_ms=None):
        writer(out)()
        agent.status = "done"
        return real_wait(target, until, timeout_ms)
    ready.h.agent_wait = agent_wait
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "ok", s
    assert len(agent.prompts) == 1  # never sent again


def test_opencode_prompt_on_screen_that_never_starts_fails_as_before_after_the_extra_wait(ready, monkeypatch):
    rec, out = stalled_opencode(ready, monkeypatch, 0.5)
    t0 = time.monotonic()
    s = execute(ready, rec)["steps"][0]
    assert s["status"] == "failed" and "--resend" in s["error"] and len(ready.h.agents["x2"].prompts) == 1
    assert 0.4 <= time.monotonic() - t0 < 10


def test_no_extra_wait_without_evidence_the_prompt_arrived(ready, monkeypatch):
    """Nothing on screen = the old behaviour: the dropped prompt is sent once more at once, no 90 s wait."""
    monkeypatch.setenv("HC_STALL_WATCH_S", "0")
    monkeypatch.setenv("HC_STALL_ARRIVED_S", "60")
    ready.h.drop_prompts = {"x2": 1}
    t0 = time.monotonic()
    rec = execute(ready, create_job(ready.project, "x2", "기능 X 구현", None))
    assert rec["status"] == "done" and time.monotonic() - t0 < 30


def test_claude_agents_do_not_get_the_extra_wait(ready, monkeypatch):
    monkeypatch.setenv("HC_STALL_WATCH_S", "0")
    monkeypatch.setenv("HC_STALL_ARRIVED_S", "60")
    ready.h.on_prompt["x1"] = lambda a, t: "stalled"
    t0 = time.monotonic()
    s = execute(ready, create_job(ready.project, "x1", "일을 하세요", None))["steps"][0]
    assert s["status"] == "failed" and "--resend" in s["error"] and time.monotonic() - t0 < 10
