"""An LLM error shows up as herdr `blocked` for opencode (measured live: 2.x keeps it until the next input and refuses
`herdr agent prompt`; 1.x shows it for a moment, so `prompt --wait` sometimes returns blocked). That is no approval wait:
hctrl resumes such an agent like one that stopped with an LLM error, in every tab mode."""
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from herdr_ctl import ocadapter as oa
from herdr_ctl import unattended as ua
from herdr_ctl.runner import create_run, execute
from herdr_ctl.up import status, update_sessions
from conftest import make_project
from test_ocadapter import CFG, fake_opencode, live, write_record  # noqa: F401

PASSWORD = "pw"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    monkeypatch.setenv("HC_TYPE_WAIT_S", "1")


class FakeService:
    """GET session / permission / form of one session; what they answer is set per test."""

    def __init__(self):
        self.outcome = "failed"
        self.time = {"busy": 1, "idle": 2}  # idle >= busy: not running (measured on 2.4.3)
        self.permissions: list = []
        self.forms: list = []
        self.requests: list = []
        svc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                svc.requests.append(self.path)
                if self.path.endswith("/permission"):
                    obj = {"data": svc.permissions}
                elif self.path.endswith("/form"):
                    obj = {"data": svc.forms}
                elif self.path == "/api/info":
                    obj = {}
                else:
                    obj = {"data": {"id": "ses_o1", "outcome": svc.outcome, "time": svc.time}}
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


def result_path(text):
    return re.search(r"결과를 (\S+?)에 쓰세요", text).group(1) if "결과를 " in text else re.search(r"파일에 쓰세요: (\S+)", text).group(1)


def make(tmp_path, monkeypatch, fake_opencode, major, mode="off"):
    """A started project with o1 (opencode) in a tab; `major` 2 = the 2.x adapter with a fake service."""
    ctx = live(tmp_path, mode)
    svc = None
    if major == 2:
        svc = FakeService()
        d = Path(os.environ["XDG_STATE_HOME"]) / "opencode"
        d.mkdir(parents=True, exist_ok=True)
        (d / "service.json").write_text(json.dumps({"url": svc.url, "password": PASSWORD}))
        monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x/opencode", "version": "2.4.3", "major": 2})
        update_sessions(ctx.project, lambda r: r.update({"o1": {"agent": "opencode", "id": "ses_o1"}}))
    return ctx, svc


def failing(ctx, svc, status_code=529, retryable=True, then_ok_on=2, blocked=True):
    """o1's turn ends with an LLM error record (the TUI plugin / the bridge write it) and herdr says `blocked`,
    until its `then_ok_on`-th input, which writes the result."""
    n = {"k": 0}

    def cb(agent, text):
        n["k"] += 1
        if n["k"] >= then_ok_on:
            Path(result_path(text)).write_text("결과\n")
            if svc:
                svc.outcome = "succeeded"
            return "done"
        write_record(ctx, [{"type": "error", "ts": time.time(), "name": "APIError", "message": "Overloaded",
                            "statusCode": status_code, "isRetryable": retryable}])
        return "blocked" if blocked else "done"
    ctx.h.on_prompt["o1"] = cb
    return n


def run_one(ctx):
    return execute(ctx, create_run(ctx.project, ctx.cfg.flows["one"]))


def waited_for_approval(ctx, monkeypatch):
    """Run the step into an approval wait it never leaves: the job waits (not final) until the step's time limit."""
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    monkeypatch.setenv("HC_HOOK_GRACE_S", "0.05")
    ctx.cfg.flows["one"].steps[0].timeout_s = 0.5
    before = len(ctx.h.notifications)
    rec = run_one(ctx)
    assert rec["status"] == "timeout" and "승인 대기" in rec["steps"][0]["error"] and "LLM" not in rec["steps"][0]["error"]
    assert any("승인 대기" in str(n) for n in ctx.h.notifications[before:])
    return rec


def typed(ctx):
    return [c for c in ctx.h.calls if c[0] == "typed_prompt"]


def audit(ctx):
    p = ua.audit_path(ctx.project)
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


@pytest.mark.parametrize("major", [1, 2])
@pytest.mark.parametrize("mode", ["off", "approve"])
def test_blocked_by_an_llm_error_is_resumed_by_typing(tmp_path, monkeypatch, fake_opencode, major, mode):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, mode)
    n = failing(ctx, svc)
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    step = rec["steps"][0]
    assert len(step["llm_resumes"]) == 1 and "Overloaded" in step["llm_resumes"][0]["reason"]
    assert n["k"] == 2
    # `herdr agent prompt` refuses a blocked agent: the resume went in as typed text
    assert [c[2] for c in typed(ctx)] == [ctx.h.agents["o1"].prompts[1]]
    assert typed(ctx)[0][2].startswith("[hctrl] LLM 오류로 중단됐습니다. 이어서 작업하고 결과를")
    assert [r["n"] for r in audit(ctx) if r["event"] == "llm_retry"] == [1]
    assert not [r for r in audit(ctx) if r["event"] == "llm_auth"]
    assert not [c for c in ctx.h.notifications if "승인 대기" in str(c)]


def test_one_x_transient_blocked_from_prompt_wait_is_not_final(tmp_path, monkeypatch, fake_opencode):
    """1.x: `prompt --wait` returns `blocked` for the instant of the error, the agent is `done` right after."""
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    failing(ctx, None, blocked=False)
    orig = ctx.h.agent_prompt

    def prompt(target, text, wait=True, timeout_ms=None):
        r = orig(target, text, wait=wait, timeout_ms=timeout_ms)
        r["agent"]["agent_status"] = "blocked"
        return r
    ctx.h.agent_prompt = prompt
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    assert len(rec["steps"][0]["llm_resumes"]) == 1 and not typed(ctx)  # it was `done`: an ordinary prompt


@pytest.mark.parametrize("major", [1, 2])
def test_auth_error_fails_at_once_without_typing(tmp_path, monkeypatch, fake_opencode, major):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")
    n = failing(ctx, svc, status_code=401, retryable=False, then_ok_on=99)
    rec = run_one(ctx)
    assert rec["status"] == "failed" and rec["steps"][0]["error"].startswith("LLM 인증 오류")
    assert n["k"] == 1 and not typed(ctx) and not rec["steps"][0].get("llm_resumes")
    assert any(r["event"] == "llm_auth" for r in audit(ctx))


@pytest.mark.parametrize("major", [1, 2])
def test_resumes_are_capped(tmp_path, monkeypatch, fake_opencode, major):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")
    ctx.cfg.tab("X").policy["llm_retry_max"] = 2
    n = failing(ctx, svc, then_ok_on=99)
    rec = run_one(ctx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and "LLM 오류 반복" in s["error"] and len(s["llm_resumes"]) == 2
    assert n["k"] == 3 and len(typed(ctx)) == 2  # the first prompt + 2 typed resumes
    assert any(r["event"] == "llm_giveup" for r in audit(ctx))


def test_open_permission_keeps_the_approval_wait_two_x(tmp_path, monkeypatch, fake_opencode):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, 2, "off")
    svc.permissions = [{"id": "per_1", "sessionID": "ses_o1", "action": "shell", "resources": ["ls"]}]
    n = failing(ctx, svc, then_ok_on=99)
    rec = waited_for_approval(ctx, monkeypatch)
    assert n["k"] == 1 and not typed(ctx) and not rec["steps"][0].get("llm_resumes")
    svc.permissions, svc.forms = [], [{"id": "frm_1", "sessionID": "ses_o1", "metadata": {"kind": "question"}}]
    rec = run_one(ctx)  # an open question counts the same
    assert rec["status"] == "blocked" and "승인 대기" in rec["steps"][0]["error"] and not typed(ctx)


def test_open_dialog_on_screen_keeps_the_approval_wait_one_x(tmp_path, monkeypatch, fake_opencode):
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "off")

    def cb(agent, text):
        write_record(ctx, [{"type": "error", "ts": time.time(), "statusCode": 529, "isRetryable": True, "message": "x"}])
        ctx.h._pane(agent.pane_id).output += "  △ Permission required\n  Allow once   Allow always   Reject\n"
        return "blocked"
    ctx.h.on_prompt["o1"] = cb
    waited_for_approval(ctx, monkeypatch)
    assert not typed(ctx)


def test_open_hook_question_keeps_the_approval_wait_one_x(tmp_path, monkeypatch, fake_opencode):
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "approve")
    write_record(ctx, [{"type": "error", "ts": time.time(), "statusCode": 529, "isRetryable": True, "message": "x"}])
    ad = oa.adapter_for(ctx.project)
    assert ad.llm_blocked(ctx, "o1", 0.0, "") is not None
    ua.create(ctx.project, "permission", "o1", "X", tool="Bash")  # the orchestrator/user still owes an answer
    assert ad.llm_blocked(ctx, "o1", 0.0, "") is None


def test_not_certain_keeps_the_old_behaviour(tmp_path, monkeypatch, fake_opencode):
    """2.x: no service to ask, a session that did not fail, or an error record older than the prompt."""
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, 2, "off")
    failing(ctx, svc, then_ok_on=99)
    svc.outcome, svc.time = "succeeded", {"busy": 5, "idle": 2}  # the last run did not fail, and the session is running
    waited_for_approval(ctx, monkeypatch)
    assert not typed(ctx)
    svc.outcome, svc.time = "failed", {"busy": 1, "idle": 2}
    svc.httpd.shutdown()  # the service does not answer
    svc.httpd.server_close()
    rec = run_one(ctx)
    assert rec["status"] == "blocked" and "승인 대기" in rec["steps"][0]["error"] and not typed(ctx)
    # an old record (before this prompt) is not about it
    ad = oa.adapter_for(ctx.project)
    write_record(ctx, [{"type": "error", "ts": time.time() - 600, "statusCode": 529, "isRetryable": True, "message": "old"}])
    assert ad.llm_blocked(ctx, "o1", time.time() - 5, "") is None


def test_claude_agents_are_not_affected(tmp_path, monkeypatch, fake_opencode):
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    write_record(ctx, [{"type": "error", "ts": time.time(), "statusCode": 529, "isRetryable": True, "message": "x"}])
    assert oa.llm_blocked_now(ctx, "o1", 0.0) is not None
    assert oa.llm_blocked_now(ctx, "c1", 0.0) is None  # claude: no adapter record, blocked keeps its meaning


@pytest.mark.parametrize("major", [1, 2])
def test_a_step_that_starts_on_an_llm_blocked_agent_types_its_prompt(tmp_path, monkeypatch, fake_opencode, major):
    """j0022 decision 1: no retry delay at the start of a step: the prompt goes in typed (herdr refuses `agent prompt`)."""
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")
    write_record(ctx, [{"type": "error", "ts": time.time(), "statusCode": 529, "isRetryable": True, "message": "Overloaded"}])
    ctx.h.agents["o1"].status = "blocked"
    ctx.h.on_prompt["o1"] = lambda agent, text: (Path(result_path(text)).write_text("결과\n"), "done")[1]
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    assert len(typed(ctx)) == 1 and "결과 요약을 이 파일에" in typed(ctx)[0][2]  # the step's own prompt, not a resume text
    assert not rec["steps"][0].get("llm_resumes") and not ctx.h.agents["o1"].prompts[:0]


@pytest.mark.parametrize("major", [1, 2])
def test_a_step_that_starts_on_an_auth_blocked_agent_stops_and_says_so(tmp_path, monkeypatch, fake_opencode, major):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")
    write_record(ctx, [{"type": "error", "ts": time.time(), "statusCode": 401, "isRetryable": False, "message": "bad key"}])
    ctx.h.agents["o1"].status = "blocked"
    rec = run_one(ctx)
    err = rec["steps"][0]["error"]
    assert rec["status"] == "blocked" and "LLM 오류로 멈춰" in err and "승인 대기가 아닙니다" in err and "bad key" in err
    assert not typed(ctx)


@pytest.mark.parametrize("major", [1, 2])
def test_status_tells_an_llm_error_from_an_approval_wait(tmp_path, monkeypatch, fake_opencode, major):
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major, "off")
    write_record(ctx, [{"type": "error", "ts": time.time(), "statusCode": 529, "isRetryable": True, "message": "Overloaded"}])
    ctx.h.agents["o1"].status = "blocked"
    line = [l for l in status(ctx) if l.strip().startswith("o1")][0]
    assert "blocked (LLM 오류)" in line
    if svc:
        svc.permissions = [{"id": "per_1"}]
    else:
        ctx.h._pane(ctx.h.agents["o1"].pane_id).output += "  Allow once\n"
    line = [l for l in status(ctx) if l.strip().startswith("o1")][0]
    assert "blocked" in line and "LLM" not in line
