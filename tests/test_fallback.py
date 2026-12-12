"""`fallback_model`: a turn that failed on the configured model goes on in the same conversation on another (fallback.py)."""
import json
import threading
import time
from pathlib import Path

import pytest

from herdr_ctl import cli, fallback, oc2, statusline
from herdr_ctl import ocadapter as oa
from herdr_ctl.config import check_data
from herdr_ctl.up import fingerprint, status
from herdr_ctl.watch import detect
from test_ctxlimit import exits, row, transcript
from test_llm_blocked import audit, make, result_path, run_one
from test_ocadapter import fake_opencode, live, write_record  # noqa: F401


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for k, v in (("HC_LLM_RETRY_S", "0.05"), ("HC_SETTLE_S", "0"), ("HC_TYPE_WAIT_S", "1"), ("HC_QUESTION_POLL_S", "0.02")):
        monkeypatch.setenv(k, v)


# ------------------------------------------------------------------ config
def issues(agent: dict, major=2):
    data = {"session": "s", "tabs": {"T": {"orchestrator": "none", "agents": {"a": agent}}}}
    cfg, found = check_data(data, which=lambda b: b, opencode_major=lambda: major)
    return cfg, [(i.level, i.message) for i in found if "fallback_model" in i.path]


@pytest.mark.parametrize("agent,major,level,text,kept", [
    ({"kind": "claude", "model": "sonnet", "fallback_model": "haiku"}, 2, None, None, "haiku"),
    ({"kind": "claude", "model": "sonnet", "fallback_model": "sonnet"}, 2, "error", "model과 같은 값", None),
    ({"kind": "claude", "fallback_model": "haiku"}, 2, "warning", "429·한도 전환은 하지 않습니다", "haiku"),
    ({"kind": "opencode", "model": "pa/m", "fallback_model": "pb/ok2#high"}, 2, None, None, "pb/ok2#high"),
    ({"kind": "opencode", "model": "pa/m", "fallback_model": "ok2"}, 2, "error", "제공자/모델", None),
    ({"kind": "opencode", "model": "pa/m", "fallback_model": "pb/ok2"}, 1, "warning", "1.x는 아직 지원하지 않아", "pb/ok2"),
    ({"kind": "agy", "model": "x", "fallback_model": "y"}, 2, "warning", "적용되지 않습니다", None),
    ({"kind": "claude", "model": "sonnet", "fallback_model": "  "}, 2, None, None, None),
])
def test_validation(agent, major, level, text, kept):
    cfg, found = issues(agent, major)
    if level is None:
        assert not found
    else:
        (lv, msg), = found
        assert lv.startswith(level[:4]) and text in msg, found
    if cfg is not None:
        assert cfg.member("a").fallback_model == kept


# ------------------------------------------------------------------ claude settings and fingerprint
def test_claude_settings_and_fingerprint(tmp_path, fake_opencode):  # noqa: F811
    ctx = live(tmp_path)
    m = ctx.cfg.member("c1")
    before = fingerprint(ctx.project, m)
    assert "fallback_model" not in before
    m.fallback_model = "sonnet"  # model is haiku
    path = statusline.claude_settings(ctx, m, None, None)
    assert json.loads(path.read_text())["fallbackModel"] == ["sonnet"]
    assert fingerprint(ctx.project, m)["fallback_model"] == "sonnet"
    ctx.state["applied"]["c1"] = before
    assert [c.type for c in detect(ctx) if c.name == "c1"] == ["restart"]  # the settings file changes: restart
    from dataclasses import replace
    statusline.claude_settings(ctx, replace(m, model="sonnet"), path, None)  # started ON the fallback: it is not named again
    assert "fallbackModel" not in json.loads(path.read_text())
    o = ctx.cfg.member("o1")
    o.fallback_model = "pb/ok2"
    assert "fallback_model" not in fingerprint(ctx.project, o)  # read when a turn fails: no restart


def test_switch_model_requests():
    seen = []

    class Svc:
        def request(self, method, path, body=None):
            seen.append((method, path, body))
            return {"data": {"model": {"id": "m", "providerID": "pa"}}}
    oc2.switch_model(Svc(), "ses_1", {"id": "ok2", "providerID": "pb"})
    assert oc2.session_model(Svc(), "ses_1") == {"id": "m", "providerID": "pa"}
    assert seen[0] == ("POST", "/api/session/ses_1/model", {"model": {"id": "ok2", "providerID": "pb"}})
    assert seen[1][:2] == ("GET", "/api/session/ses_1")


# ------------------------------------------------------------------ opencode 2.x through the runner
def two(tmp_path, monkeypatch, fake_opencode, fb="pb/ok2", model="pa/m"):  # noqa: F811
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, 2)
    m = ctx.cfg.member("o1")
    m.model, m.fallback_model = model, fb
    session = {"model": oc2.model_object(model), "switches": []}

    def switch(s, sid, obj):
        assert sid == "ses_o1"
        session["model"] = dict(obj)
        session["switches"].append(dict(obj))
    monkeypatch.setattr(oc2, "switch_model", switch)
    monkeypatch.setattr(oc2, "session_model", lambda s, sid: session["model"])
    ctx.cfg.flows["one"].steps[0].timeout_s = 30
    return ctx, svc, session


def errors(ctx, *kinds, blocked=True):
    """o1's n-th input ends with the n-th error; the one after the last writes the result."""
    seen = []
    rec = {"limit": {"name": "provider.quota", "message": "You exceeded your current quota", "statusCode": 429, "isRetryable": False},
           "retry": {"name": "provider.rate-limit", "message": "too many requests", "statusCode": 429, "isRetryable": False},
           "auth": {"name": "provider.authentication", "message": "bad key", "statusCode": 401, "isRetryable": False},
           "invalid": {"name": "provider.invalid-request", "message": "bad schema", "statusCode": 400, "isRetryable": False}}

    def cb(agent, text):
        seen.append(text)
        if len(seen) <= len(kinds):
            write_record(ctx, [{"type": "error", "ts": time.time(), "final": True, **rec[kinds[len(seen) - 1]]}])
            return "blocked" if blocked else "done"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = cb
    return seen


def events(ctx, prefix="llm_"):
    return [a["event"] for a in audit(ctx) if a.get("event", "").startswith(prefix)]


@pytest.mark.parametrize("kind", ["limit", "retry"])
def test_2x_switches_at_once_goes_on_and_goes_back(tmp_path, monkeypatch, fake_opencode, kind):  # noqa: F811
    ctx, _, session = two(tmp_path, monkeypatch, fake_opencode)
    monkeypatch.setenv("HC_LLM_RETRY_S", "60")  # a same-model resume would sit out this wait: the switch does not
    seen = errors(ctx, kind)
    t0 = time.time()
    rec = run_one(ctx)
    step = rec["steps"][0]
    assert rec["status"] == "done", json.dumps(step, ensure_ascii=False)
    assert time.time() - t0 < 30 and not step.get("llm_resumes") and len(seen) == 2 and "이어서" in seen[1]
    assert step["fallback"]["to"] == "pb/ok2" and step["fallback"]["from"] == "pa/m"
    # switched, then back to the configured model when the step was over
    assert session["switches"] == [{"id": "ok2", "providerID": "pb"}, {"id": "m", "providerID": "pa"}]
    assert events(ctx) == ["llm_fallback", "llm_fallback_revert"] and fallback.record(ctx.project, "o1") is None
    sw = [a for a in audit(ctx) if a["event"] == "llm_fallback"][0]
    assert sw["from"] == "pa/m" and sw["to"] == "pb/ok2" and sw["agent"] == "o1" and sw["reason"]
    assert sum("fallback 전환" in str(n) for n in ctx.h.notifications) == 1


def test_2x_a_limit_does_not_move_within_the_same_provider(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _, session = two(tmp_path, monkeypatch, fake_opencode, fb="pa/other")
    errors(ctx, "limit")
    rec = run_one(ctx)
    assert rec["status"] in ("failed", "blocked") and not session["switches"] and "llm_fallback" not in events(ctx)


def test_2x_a_rate_limit_may_move_within_the_same_provider(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _, session = two(tmp_path, monkeypatch, fake_opencode, fb="pa/other")
    errors(ctx, "retry")
    assert run_one(ctx)["status"] == "done" and session["switches"][0] == {"id": "other", "providerID": "pa"}


@pytest.mark.parametrize("kind", ["auth", "invalid"])
def test_2x_auth_and_refused_requests_do_not_switch(tmp_path, monkeypatch, fake_opencode, kind):  # noqa: F811
    ctx, _, session = two(tmp_path, monkeypatch, fake_opencode)
    errors(ctx, kind)
    rec = run_one(ctx)
    # auth ends the step; a refused request is not an LLM error hctrl handles (the usual "blocked with nothing open" resume)
    assert (rec["status"] != "done") == (kind == "auth") and not session["switches"] and "llm_fallback" not in events(ctx)


def test_2x_a_second_error_ends_the_step_with_both_and_still_goes_back(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _, session = two(tmp_path, monkeypatch, fake_opencode)
    ctx.cfg.flows["one"].steps[0].max_retries = 2
    seen = errors(ctx, "limit", "retry", "retry", "retry")
    rec = run_one(ctx)
    step = rec["steps"][0]
    assert rec["status"] == "failed", step
    assert "current quota" in step["error"] and "too many requests" in step["error"] and "pb/ok2" in step["error"]
    assert len(seen) == 2 and step["attempts"] == 1  # once per step, and no retry of the step on the old model
    assert session["model"] == {"id": "m", "providerID": "pa"}
    assert events(ctx) == ["llm_fallback", "llm_fallback_giveup", "llm_fallback_revert"]


def test_2x_a_model_the_user_chose_meanwhile_is_left_alone(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _, session = two(tmp_path, monkeypatch, fake_opencode)
    errors(ctx, "limit")
    cb = ctx.h.on_prompt["o1"]

    def chooses(agent, text):
        if "이어서" in text:
            session["model"] = {"id": "mine", "providerID": "pc"}  # /models in the TUI
        return cb(agent, text)
    ctx.h.on_prompt["o1"] = chooses
    assert run_one(ctx)["status"] == "done"
    assert session["model"] == {"id": "mine", "providerID": "pc"} and len(session["switches"]) == 1
    assert [a["result"] for a in audit(ctx) if a["event"] == "llm_fallback_revert"] == ["kept"]
    assert fallback.record(ctx.project, "o1") is None


def test_without_a_fallback_model_nothing_changes(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _, session = two(tmp_path, monkeypatch, fake_opencode, fb=None)
    seen = errors(ctx, "retry")
    rec = run_one(ctx)
    assert rec["status"] == "done" and len(rec["steps"][0]["llm_resumes"]) == 1 and len(seen) == 2
    assert "fallback" not in rec["steps"][0] and not session["switches"] and events(ctx) == ["llm_retry"]
    errors(ctx, "limit")
    rec = run_one(ctx)
    assert rec["status"] in ("failed", "blocked") and not session["switches"]


def test_1x_is_not_switched(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)
    ctx.cfg.member("o1").fallback_model = "pb/ok2"
    assert fallback.target(ctx, "o1", "limit", "quota") is None and fallback.target(ctx, "o1", "retry", "429") is None


def test_status_shows_it(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _, _ = two(tmp_path, monkeypatch, fake_opencode)
    assert not any("fallback" in ln for ln in status(ctx))
    fallback.switch(ctx, "o1", "pb/ok2")
    assert any("o1" in ln and "fallback 중: pb/ok2" in ln for ln in status(ctx))
    fallback.revert(ctx, "o1")
    assert not any("fallback" in ln for ln in status(ctx))


# ------------------------------------------------------------------ claude: restart on the other model
def claude_ctx(tmp_path, monkeypatch, fake_opencode, model="haiku", fb="sonnet"):  # noqa: F811
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)
    m = ctx.cfg.member("c1")
    m.model, m.fallback_model = model, fb
    ctx.cfg.flows["one"].steps[0].agent = "c1"
    ctx.cfg.flows["one"].steps[0].timeout_s = 60
    transcript(ctx, [row("user", time.time() - 60, "x"), row("assistant", time.time() - 59, "ok")])
    starts = []
    real = ctx.h.agent_start

    def spy(name, kind, pane_id, args=None, timeout_ms=60000):
        starts.append((name, list(args or [])))
        return real(name, kind, pane_id, args, timeout_ms)
    monkeypatch.setattr(ctx.h, "agent_start", spy)
    return ctx, starts


def claude_errors(ctx, *lines):
    """c1's n-th input ends with the n-th API error (screen + transcript); the one after writes the result."""
    seen = []

    def cb(agent, text):
        seen.append(text)
        t = time.time()
        if len(seen) <= len(lines):
            ctx.h._pane(agent.pane_id).output += f"\n● {lines[len(seen) - 1]}\n"
            transcript(ctx, [row("user", t - 0.01, text), row("assistant", t, lines[len(seen) - 1], isApiErrorMessage=True)])
            return "done"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["c1"] = exits(ctx, "c1", cb)
    return seen


def model_arg(args):
    return args[args.index("--model") + 1], "--resume" in args


R429 = "API Error: Request rejected (429) · rate limit"


def test_claude_is_restarted_on_the_fallback_and_back(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, starts = claude_ctx(tmp_path, monkeypatch, fake_opencode)
    monkeypatch.setenv("HC_LLM_RETRY_S", "60")
    seen = claude_errors(ctx, R429)
    applied = dict(ctx.state["applied"]["c1"])
    rec = run_one(ctx)
    assert rec["status"] == "done", json.dumps(rec["steps"], ensure_ascii=False)[:1500]
    assert len(seen) == 2 and "이어서" in seen[1]
    assert [model_arg(a) for n, a in starts if n == "c1"] == [("sonnet", True), ("haiku", True)]  # switch, then back
    assert ctx.state["applied"]["c1"]["model"] == "haiku" and ctx.state["applied"]["c1"].keys() >= applied.keys() - {"sl"}
    assert events(ctx) == ["llm_fallback", "llm_fallback_revert"] and fallback.record(ctx.project, "c1") is None


def test_claude_second_error_fails_with_both(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, starts = claude_ctx(tmp_path, monkeypatch, fake_opencode)
    claude_errors(ctx, R429, "API Error: 529 Overloaded", "API Error: 529 Overloaded")
    rec = run_one(ctx)
    err = rec["steps"][0]["error"]
    assert rec["status"] == "failed" and "429" in err and "529" in err and "sonnet" in err, rec
    assert [model_arg(a)[0] for n, a in starts if n == "c1"] == ["sonnet", "haiku"]


def test_claude_turn_failed_reads_a_row_written_within_the_timestamp_resolution(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    """A row's timestamp is cut to milliseconds: an error written less than 1 ms after the switch must still count as the new turn's
    (this made test_claude_second_error_fails_with_both fail on a fast runner); one written clearly earlier is the replayed old one."""
    ctx, _ = claude_ctx(tmp_path, monkeypatch, fake_opencode)
    t = 1_700_000_000.125  # exact in binary and on a millisecond (iso() cuts, so .123 would read as .122)
    transcript(ctx, [row("user", t - 0.01, "x"), row("assistant", t, R429, isApiErrorMessage=True)])
    assert fallback.claude_turn_failed(ctx, "c1", t + 0.0007) is True
    assert fallback.claude_turn_failed(ctx, "c1", t + 0.01) is False


def test_claude_replayed_error_line_is_no_second_error(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    """After the switch the turn ends normally without a result; the old error is still on the screen."""
    ctx, _ = claude_ctx(tmp_path, monkeypatch, fake_opencode)
    seen = claude_errors(ctx, R429)
    cb = ctx.h.on_prompt["c1"]

    def no_result_after_switch(agent, text):
        if len(seen) == 1 and text != "/exit":
            seen.append(text)
            transcript(ctx, [row("assistant", time.time(), "다 했습니다")])
            return "done"
        return cb(agent, text)
    ctx.h.on_prompt["c1"] = no_result_after_switch
    rec = run_one(ctx)
    assert "llm_fallback_giveup" not in events(ctx) and "fallback 모델에서도" not in str(rec["steps"][0]["error"])


@pytest.mark.parametrize("model,line", [
    (None, R429),  # nothing to go back to
    ("haiku", "API Error: 400 invalid_request_error: bad tool schema"),
])
def test_claude_cases_that_are_not_switched(tmp_path, monkeypatch, fake_opencode, model, line):  # noqa: F811
    ctx, starts = claude_ctx(tmp_path, monkeypatch, fake_opencode, model=model)
    claude_errors(ctx, line)
    run_one(ctx)
    assert "llm_fallback" not in events(ctx) and not [a for n, a in starts if n == "c1" and "sonnet" in a and "--model" in a]


def test_claude_revert_waits_while_the_agent_is_busy(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, starts = claude_ctx(tmp_path, monkeypatch, fake_opencode)
    ctx.h.on_prompt["c1"] = exits(ctx, "c1", lambda a, t: "done")
    fallback.switch(ctx, "c1", "sonnet")
    ctx.h.agents["c1"].status = "working"
    assert fallback.revert(ctx, "c1") == "pending" and "복귀 대기" in fallback.note(ctx.project, "c1")
    assert len([a for n, a in starts if n == "c1"]) == 1
    ctx.h.agents["c1"].status = "idle"
    seen = claude_errors(ctx)  # the next step: first the revert, then the prompt
    rec = run_one(ctx)
    assert rec["status"] == "done" and len(seen) == 1
    assert [model_arg(a)[0] for n, a in starts if n == "c1"] == ["sonnet", "haiku"]
    assert fallback.record(ctx.project, "c1") is None


def test_an_ordinary_start_drops_the_record(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    from herdr_ctl.watch import restart
    ctx, starts = claude_ctx(tmp_path, monkeypatch, fake_opencode)
    ctx.h.on_prompt["c1"] = exits(ctx, "c1", lambda a, t: "done")
    fallback.switch(ctx, "c1", "sonnet")
    assert fallback.record(ctx.project, "c1")
    restart(ctx, "c1", handoff=False, resume=True, tell=False)
    assert fallback.record(ctx.project, "c1") is None and model_arg(starts[-1][1])[0] == "haiku"


def test_2x_an_old_limit_does_not_keep_the_next_step_from_starting(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    """Measured live (2.4.3): after both models hit their quota the agent stays `blocked`; the next step must still start (on
    the configured model, and switch again if the limit still holds)."""
    ctx, _, session = two(tmp_path, monkeypatch, fake_opencode)
    write_record(ctx, [{"type": "error", "ts": time.time() - 30, "final": True, "name": "provider.quota", "statusCode": 429,
                        "message": "You exceeded your current quota"}])
    seen = errors(ctx, "limit")
    ctx.h.agents["o1"].status = "blocked"
    rec = run_one(ctx)
    assert rec["status"] == "done", rec["steps"][0]
    assert len(seen) == 2 and [s["id"] for s in session["switches"]] == ["ok2", "m"]


LIMIT = "Usage limit reached · continuing automatically at 3pm"


@pytest.mark.parametrize("second", ["auto", "message"])
def test_claude_limit_on_the_fallback_too_waits_for_the_reset(tmp_path, monkeypatch, fake_opencode, second):  # noqa: F811
    """A subscription limit is the account's: the fallback model hits it too. The step waits (no failure) and goes back."""
    monkeypatch.setenv("HC_LIMIT_WAIT_S", "0.2")
    ctx, starts = claude_ctx(tmp_path, monkeypatch, fake_opencode)
    seen = []
    later = {}

    def cb(agent, text):
        seen.append(text)
        t = time.time()
        pane = ctx.h._pane(agent.pane_id)
        if len(seen) == 1:
            pane.output += "\n⚠ " + LIMIT + "\n"
        else:
            pane.output += "\n" * 30 + ("⚠ " + LIMIT if second == "auto" else "● You've hit your usage limit · resets 3pm") + "\n"
            transcript(ctx, [row("assistant", t, "You've hit your usage limit", isApiErrorMessage=True)])
            later["t"] = threading.Timer(1.2, lambda: Path(result_path(text)).write_text("결과\n"))  # the reset: it goes on
            later["t"].start()
        return "done"
    ctx.h.on_prompt["c1"] = exits(ctx, "c1", cb)
    rec = run_one(ctx)
    step = rec["steps"][0]
    assert rec["status"] == "done", json.dumps(step, ensure_ascii=False)
    assert len(seen) == 2 and "llm_fallback_giveup" not in events(ctx)  # nothing typed while waiting
    assert sum("fallback 모델도 한도입니다" in str(n) for n in ctx.h.notifications) == 1
    assert events(ctx).count("llm_limit_wait") == 1
    assert [model_arg(a)[0] for n, a in starts if n == "c1"] == ["sonnet", "haiku"]  # switched, and back at the end
