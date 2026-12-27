"""herdr keeps an opencode agent `blocked` after its work is over (a failed run without a retryable record, a request that
was never reported as answered). Nothing is open, so it is no approval wait; `herdr agent prompt` refuses it, typed input
does not (measured live on 1.19.4 and 2.4.3, docs/opencode2-probe.md H). hctrl tells it from a real wait only when it is
certain: nothing open (hook question, service permission/form list, dialog on the 1.x screen) AND the TUI sits at its
prompt (1.x: the footer; 2.x: the service's session times), for HC_STALE_BLOCKED_S in a row."""
import threading
import time
from pathlib import Path

import pytest

from herdr_ctl import ocadapter as oa
from herdr_ctl import unattended as ua
from herdr_ctl.runner import create_job, create_run, execute
from herdr_ctl.up import status
from test_llm_blocked import audit, make, result_path, run_one, typed  # noqa: F401
from test_ocadapter import fake_opencode, write_record  # noqa: F401

FOOTER = "  tab agents  ctrl+p commands\n"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    monkeypatch.setenv("HC_TYPE_WAIT_S", "1")
    monkeypatch.setenv("HC_STALE_BLOCKED_S", "0.3")
    monkeypatch.setenv("HC_LLM_BLOCKED_CHECK_S", "0.1")
    monkeypatch.setattr("herdr_ctl.runner.LLM_BLOCKED_CHECK_S", 0.1)


def stale(ctx, svc):
    """o1 is blocked with nothing behind it, sitting at its prompt."""
    ctx.h.agents["o1"].status = "blocked"
    if svc is None:
        ctx.h._pane(ctx.h.agents["o1"].pane_id).output += FOOTER


def writes_result(ctx):
    ctx.h.on_prompt["o1"] = lambda agent, text: (Path(result_path(text)).write_text("결과\n"), "done")[1]


@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("mode", ["off", "approve"])
def test_step_start_on_a_stale_blocked_agent_types_the_whole_prompt(tmp_path, monkeypatch, fake_opencode, major, mode):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, mode)
    stale(ctx, svc)
    writes_result(ctx)
    ctx.cfg.flows["one"].steps[0].prompt = "첫 줄\n둘째 줄\n\n넷째 줄 {out}"
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    assert len(typed(ctx)) == 1 and not [c for c in ctx.h.calls if c[0] == "agent_prompt"]
    text = typed(ctx)[0][2]
    assert text.startswith("[hctrl] 지시:\n첫 줄\n둘째 줄\n\n넷째 줄 ") and "[hctrl] 작업이 끝나면 결과 요약을 이 파일에" in text  # multi-line, intact
    assert any(r["event"] == "stuck_start" and r["kind"] == "stale" for r in audit(ctx))


def test_a_job_from_hctrl_send_takes_the_same_path(tmp_path, monkeypatch, fake_opencode):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    stale(ctx, svc)
    writes_result(ctx)
    rec = execute(ctx, create_job(ctx.project, "o1", "do it\nplease", None))
    assert rec["status"] == "done" and typed(ctx)[0][2].startswith("[hctrl] 지시:\ndo it\nplease")


@pytest.mark.parametrize("major", [1, 2])
def test_blocked_after_the_work_with_the_result_written_is_a_finished_step(tmp_path, monkeypatch, fake_opencode, major):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")

    def cb(agent, text):
        Path(result_path(text)).write_text("결과\n")
        stale(ctx, svc)
        return "blocked"
    ctx.h.on_prompt["o1"] = cb
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    assert not typed(ctx)  # nothing to resume: the work is there


@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("mode", ["off", "approve"])
def test_stale_blocked_without_a_result_is_resumed_by_typing(tmp_path, monkeypatch, fake_opencode, major, mode):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, mode)
    n = {"k": 0}

    def cb(agent, text):
        n["k"] += 1
        if n["k"] == 1:
            stale(ctx, svc)
            return "blocked"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = cb
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    assert len(rec["steps"][0]["stale_resumes"]) == 1 and not rec["steps"][0].get("llm_resumes")
    assert len(typed(ctx)) == 1 and typed(ctx)[0][2].startswith("[hctrl] 입력이 멈춰 있었습니다. 이어서 작업하고")
    assert [r["n"] for r in audit(ctx) if r["event"] == "stale_resume"] == [1]
    assert not [c for c in ctx.h.notifications if "승인 대기" in str(c)]


@pytest.mark.parametrize("major", [1, 2])
def test_stale_resumes_are_capped(tmp_path, monkeypatch, fake_opencode, major):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")

    def cb(agent, text):  # blocked again with nothing open after every input, never a result
        stale(ctx, svc)
        return "blocked"
    ctx.h.on_prompt["o1"] = cb
    rec = run_one(ctx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and "blocked가 반복" in s["error"] and len(s["stale_resumes"]) == 3
    assert len(typed(ctx)) == 3 and any(r["event"] == "stale_giveup" for r in audit(ctx))


def test_a_block_that_clears_within_the_window_is_not_stale(tmp_path, monkeypatch, fake_opencode):
    """The moment of an error, or of a dialog about to show: blocked for a blink only."""
    monkeypatch.setenv("HC_STALE_BLOCKED_S", "1.5")
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    stale(ctx, svc)
    threading.Timer(0.3, lambda: setattr(ctx.h.agents["o1"], "status", "idle")).start()
    writes_result(ctx)
    rec = run_one(ctx)
    assert rec["status"] == "done" and not typed(ctx)  # an ordinary prompt once it was idle
    assert len([c for c in ctx.h.calls if c[0] == "agent_prompt"]) == 1


@pytest.mark.parametrize("major", [1, 2])
def test_an_open_request_keeps_the_approval_wait(tmp_path, monkeypatch, fake_opencode, major):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")
    stale(ctx, svc)
    if svc:
        svc.permissions = [{"id": "per_1", "sessionID": "ses_o1", "action": "shell", "resources": ["ls"]}]
    else:
        ctx.h._pane(ctx.h.agents["o1"].pane_id).output += "  △ Permission required\n  Allow once   Allow always   Reject\n"
    rec = run_one(ctx)
    assert rec["status"] == "blocked" and "승인 대기" in rec["steps"][0]["error"] and not typed(ctx)


def test_the_reject_reason_box_and_a_form_are_open_requests(tmp_path, monkeypatch, fake_opencode):
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    stale(ctx, None)
    ctx.h._pane(ctx.h.agents["o1"].pane_id).output += "  △ Reject permission\n  Tell OpenCode what to do differently\n  enter confirm  esc cancel\n"
    assert not oa.stale_blocked_now(ctx, "o1")
    ctx2, svc = make(tmp_path / "b", monkeypatch, fake_opencode, 2, "off")
    svc.forms = [{"id": "frm_1", "sessionID": "ses_o1", "metadata": {"kind": "question"}}]
    ctx2.h.agents["o1"].status = "blocked"
    assert not oa.stale_blocked_now(ctx2, "o1")


def test_a_pending_hook_question_is_an_open_request(tmp_path, monkeypatch, fake_opencode):
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "approve")
    stale(ctx, None)
    assert oa.stale_blocked_now(ctx, "o1")
    ua.create(ctx.project, "permission", "o1", "X", tool="Bash")
    assert not oa.stale_blocked_now(ctx, "o1")


def test_not_certain_keeps_the_old_behaviour(tmp_path, monkeypatch, fake_opencode):
    # 1.x: the prompt's footer is not on screen (some other screen): cannot tell
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    ctx.h.agents["o1"].status = "blocked"
    rec = run_one(ctx)
    assert rec["status"] == "blocked" and "승인 대기" in rec["steps"][0]["error"] and not typed(ctx)
    # 2.x: the session is running (busy newer than idle), or the service does not answer
    ctx, svc = make(tmp_path / "b", monkeypatch, fake_opencode, 2, "off")
    ctx.h.agents["o1"].status = "blocked"
    svc.time = {"busy": 5, "idle": 2}
    rec = run_one(ctx)
    assert rec["status"] == "blocked" and "승인 대기" in rec["steps"][0]["error"] and not typed(ctx)
    svc.time = {"busy": 1, "idle": 2}
    svc.httpd.shutdown()
    svc.httpd.server_close()
    rec = run_one(ctx)
    assert rec["status"] == "blocked" and "승인 대기" in rec["steps"][0]["error"] and not typed(ctx)


def test_claude_agents_are_not_affected(tmp_path, monkeypatch, fake_opencode):
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    assert not oa.stale_blocked_now(ctx, "c1")


def test_a_block_that_appears_while_waiting_for_approvals_is_found(tmp_path, monkeypatch, fake_opencode):
    """approve mode: the agent is blocked (as far as the runner knew, on a dialog that hctrl does not handle); the dialog
    goes away without anything changing herdr's state: the wait ends instead of lasting until the step's limit."""
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "approve")
    n = {"k": 0}

    def cb(agent, text):
        n["k"] += 1
        if n["k"] == 1:
            ctx.h._pane(agent.pane_id).output += "  △ Permission required\n  Allow once\n"
            threading.Timer(0.5, lambda: setattr(ctx.h._pane(agent.pane_id), "output", "x\n" + FOOTER)).start()
            return "blocked"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = cb
    t0 = time.time()
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    assert time.time() - t0 < 20 and len(typed(ctx)) == 1


@pytest.mark.parametrize("major", [1, 2])
def test_status_shows_it_apart_from_an_approval_wait(tmp_path, monkeypatch, fake_opencode, major):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")
    stale(ctx, svc)
    line = [l for l in status(ctx) if l.strip().startswith("o1")][0]
    assert "blocked (멈춤: 열린 요청 없음)" in line
    if svc:
        svc.permissions = [{"id": "per_1"}]
    else:
        ctx.h._pane(ctx.h.agents["o1"].pane_id).output += "  Allow once\n"
    line = [l for l in status(ctx) if l.strip().startswith("o1")][0]
    assert "blocked" in line and "멈춤" not in line


@pytest.mark.parametrize("major", [1, 2])
def test_a_non_retryable_error_blocked_agent_is_resumed_too(tmp_path, monkeypatch, fake_opencode, major):
    """A 400 (context too long, bad request) leaves a record the LLM policy does not retry, yet herdr says `blocked`
    (measured live on 2.4.3: it stays until the next input)."""
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")
    n = {"k": 0}

    def cb(agent, text):
        n["k"] += 1
        if n["k"] == 1:
            write_record(ctx, [{"type": "error", "ts": time.time(), "name": "provider.invalid-request", "message": "fake 400",
                                "statusCode": 400, "isRetryable": False}])
            stale(ctx, svc)
            return "blocked"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = cb
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    assert len(rec["steps"][0]["stale_resumes"]) == 1 and not rec["steps"][0].get("llm_resumes") and len(typed(ctx)) == 1
