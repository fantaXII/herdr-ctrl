"""docs/cli-gap-probe.md: usage-limit detection (claude, opencode 1.x/2.x) and agy's Esc / noresult resume.
The screens and records are the measured originals of that document."""
import json
import time

import pytest

from conftest import make_ctx, make_project
from herdr_ctl import agy
from herdr_ctl import ocadapter as oa
from herdr_ctl import runner as rn
from herdr_ctl.orchresume import claude_screen_error
from herdr_ctl.up import up
from test_ocadapter import fake_opencode  # noqa: F401
from test_unattended import actx, cli_env  # noqa: F401

BOX = "─" * 60


def claude_screen(block: str) -> str:
    """Claude Code's screen: the block, the done line, the empty input box (measured)."""
    return f"❯ hello\n{block}\n✻ Brewed for 3m 8s · done 11:55 AM\n{BOX}\n❯ \n{BOX}\n  ⏵⏵ auto mode on (shift+tab to cycle)\n"


CREDIT = "  ⎿  Credit balance too low · Add funds: https://platform.claude.com/settings/billing"
SPEND = "● API Error: Request rejected (429) · spend limit reached (daily; resets 2026-12-11 00:00 UTC)"
RATE = "● API Error: Request rejected (429) · Number of request tokens has exceeded your per-minute rate limit"
LIMITED = "● API Error: Request rejected (429) · Rate limited"
OVERLOADED = "● API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again in a moment. If it persists, check your"


# ------------------------------------------------------------------ claude
@pytest.mark.parametrize("block,kind", [(CREDIT, "limit"), (SPEND, "limit"), (RATE, "retry"), (LIMITED, "retry"), (OVERLOADED, "retry")])
def test_claude_orchestrator_screen(block, kind):
    hit = claude_screen_error(claude_screen(block))
    assert hit is not None and hit[0] == kind, hit


@pytest.mark.parametrize("block,kind", [(CREDIT, "limit"), (SPEND, "limit"), (RATE, "retry"), (LIMITED, "retry"), (OVERLOADED, "retry")])
def test_claude_work_agent_screen(block, kind):
    hit = rn.classify_llm_error(claude_screen(block))
    assert hit is not None and hit[0] == kind, hit


def test_claude_retry_banners_are_not_errors():
    for banner in ("✻ 429 spend limit reached (daily; resets 2026-12-11 00:00 UTC) · Retrying in 2s · attempt 5/10",
                   "✻ 5-hour limit reached · Retrying in 2s (1:52pm) · attempt 5/10"):
        screen = f"❯ hello\n{banner}\n{BOX}\n❯ \n{BOX}\n  ⏵⏵ auto mode on (shift+tab to cycle) · esc to interrupt\n"
        assert claude_screen_error(screen) is None and rn.classify_llm_error(screen) is None


def test_claude_limit_words_in_plain_text_are_not_a_limit():
    # an agent reading this repository prints the phrases: only an error-marked block counts
    text = "● The regex matches \"spend limit reached\" and \"Credit balance too low\" and you've hit your limit.\n"
    assert claude_screen_error(claude_screen(text.strip())) is None
    assert rn.classify_llm_error(claude_screen(text.strip())) is None
    assert rn.classify_llm_error(claude_screen("  ⎿  Read 12 lines: usage limit reached is matched here")) is None  # `⎿` line, not at its start


def test_agy_limit_words_still_a_limit():
    assert rn.classify_llm_error("  ○ Thought\n  5-hour usage limit reached\n")[0] == "limit"


# ------------------------------------------------------------------ opencode records
def rec(ctx, ad, name, events):
    p = ad.llm_path(ctx.project, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"events": events}))


@pytest.fixture
def occtx(tmp_path):
    return make_ctx(make_project(tmp_path, "session: ocS\ntabs:\n  T:\n    agents:\n      o1: { kind: opencode }\n", name="ocP"))


def test_opencode_1x_records(occtx):
    ad, now = oa.OpenCodeV1(), time.time()
    cases = [
        ({"name": "APIError", "statusCode": 402, "isRetryable": False, "message": "Insufficient credits. Add more using https://openrouter.ai/settings/credits"}, "limit"),
        ({"name": "APIError", "statusCode": 402, "isRetryable": False, "message": "x"}, "limit"),
        ({"name": "APIError", "statusCode": 429, "isRetryable": True, "message": "You exceeded your current quota, please check your plan and billing details."}, "limit"),
        ({"name": "APIError", "statusCode": 429, "isRetryable": True, "message": "Rate limit reached for requests"}, "retry"),
        ({"name": "APIError", "statusCode": 529, "isRetryable": True, "message": "Overloaded"}, "retry"),
    ]
    for ev, kind in cases:
        rec(occtx, ad, "o1", [{"type": "error", "ts": now, **ev}])
        assert ad.llm_status(occtx.project, "o1", now - 5)[0] == kind, ev


def test_opencode_2x_records(occtx):
    ad, now = oa.OpenCodeV2(), time.time()
    cases = [
        ({"name": "provider.quota", "statusCode": 429, "isRetryable": False, "message": "You exceeded your current quota, please check your plan and billing details."}, "limit"),
        ({"name": "provider.quota", "statusCode": 402, "isRetryable": False, "message": "Insufficient credits. Add more using https://openrouter.ai/settings/credits", "final": True}, "limit"),
        ({"name": "provider.rate-limit", "statusCode": 429, "isRetryable": True, "message": "Rate limit reached for requests"}, "retry"),
    ]
    for ev, kind in cases:
        rec(occtx, ad, "o1", [{"type": "error", "ts": now, **ev}])
        assert ad.llm_status(occtx.project, "o1", now - 5)[0] == kind, ev


# ------------------------------------------------------------------ agy
AGY_INTERRUPTED = f"""\
> /plan Read src/herdr_ctl/runner.py in chunks of 100 lines, one read_file call per chunk, …
▸ Thought for 8s, 637 tokens
  Checking the location and line count of src/herdr_ctl/runner.py before drafting the plan.
● Ran (wc -l src/herdr_ctl/runner.py) (ctrl+o to expand)
  ⎿  Interrupted · What should Antigravity CLI do instead?
{BOX}
>
{BOX}
Gemini 4 Neon │   1% │ herdr-ctrl (main*) │ plan │ ● high
current ○○○○○○○○○○   0% ⟳ 5:01pm
weekly  ●○○○○○○○○○  18% ⟳ dec 13, 1:20pm
"""
AGY_DONE = AGY_INTERRUPTED.replace("  ⎿  Interrupted · What should Antigravity CLI do instead?", "▸ Thought for 7s, 276 tokens\n  ok")
AGY_DIALOG = f"""\
Requesting permission for:
wc -l src/herdr_ctl/runner.py
Run this command?
> 1. Yes, run command
  2. Yes, and always allow in this conversation for commands that start with 'wc'
  3. Yes, and always allow for commands that start with 'wc' (Persist to settings.json)
  4. No, cancel
  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command
Gemini 4 Neon │   1% │ herdr-ctrl (main*) │ plan │ ● high
"""


def test_agy_interrupted_screen():
    assert agy.interrupted(AGY_INTERRUPTED)
    assert not agy.interrupted(AGY_DONE)
    # the phrase typed into the box or printed far above does not count
    assert not agy.interrupted(AGY_DONE.replace("\n>\n", "\n> Interrupted · What should Antigravity CLI do instead?\n"))
    assert not agy.interrupted("")


def write_transcript(home, conv, rows):
    p = home / "brain" / conv / ".system_generated" / "logs" / "transcript.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_agy_transcript_canceled(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path))
    t = time.time()
    iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    user = {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": iso, "content": "x"}
    canceled = {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "CANCELED", "created_at": iso, "content": "Step was canceled"}
    done = {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": iso, "content": "ok"}
    write_transcript(tmp_path, "conv-aaaa-1111", [user, canceled])
    assert agy.transcript_canceled("conv-aaaa-1111", t - 5)
    assert not agy.transcript_canceled("conv-aaaa-1111", t + 60)  # an older cancellation
    write_transcript(tmp_path, "conv-aaaa-1111", [user, canceled, done])
    assert not agy.transcript_canceled("conv-aaaa-1111", t - 5)  # went on after it
    assert not agy.transcript_canceled("conv-missing-1", 0)


AGY_CFG = "session: agyG\ntabs:\n  T:\n    agents:\n      a1: { kind: agy, permission: auto }\n"


@pytest.fixture
def agyrun(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path / "agyhome"))
    monkeypatch.setenv("HC_NORESULT_MAX", "2")
    ctx = make_ctx(make_project(tmp_path, AGY_CFG, name="agyG"))
    up(ctx, start_watch=False)
    ctx.h.agents["a1"].status = "idle"
    out = tmp_path / "out.md"
    r = rn.Runner(ctx, rn.create_job(ctx.project, "a1", "do it", 10))
    return ctx, r, out


def show(ctx, screen):
    ctx.h._pane(ctx.h.agents["a1"].pane_id).output = screen


def test_runner_aborted_agy(agyrun, tmp_path):
    ctx, r, _ = agyrun
    show(ctx, AGY_INTERRUPTED)
    assert r._aborted("a1", time.time() - 5)
    show(ctx, AGY_DONE)
    assert not r._aborted("a1", time.time() - 5)
    # screen unreadable of its own, the transcript says the step was cancelled after the prompt
    t = time.time()
    iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    write_transcript(tmp_path / "agyhome", "fake-a1-session", [{"step_index": 2, "type": "GENERIC", "status": "CANCELED", "created_at": iso}])
    assert r._aborted("a1", t - 5)


def noresult(ctx, r, out):
    step = {"sent_at": time.time() - 1}
    return r._noresult_resume(step, "a1", out, time.time() + 600), step


def test_runner_noresult_resume_agy(agyrun, monkeypatch):
    ctx, r, out = agyrun
    monkeypatch.setattr(r, "_prompt", lambda *a, **k: (False, None))
    show(ctx, AGY_DONE)
    res, step = noresult(ctx, r, out)
    assert res == ("sent", False) and len(step["noresult_resumes"]) == 1


def test_runner_noresult_resume_agy_not_after_esc_or_over_a_dialog_or_a_draft(agyrun, monkeypatch):
    ctx, r, out = agyrun
    monkeypatch.setattr(r, "_prompt", lambda *a, **k: pytest.fail("typed into the agent"))
    show(ctx, AGY_INTERRUPTED)
    assert noresult(ctx, r, out)[0] is None  # the user's own Esc
    show(ctx, AGY_DIALOG)
    assert noresult(ctx, r, out)[0] is None  # a dialog is open: no typing over it
    show(ctx, AGY_DONE.replace("\n>\n", "\n> half a sentence\n"))
    res, _ = noresult(ctx, r, out)
    assert res is not None and res[0] == "final" and "입력창" in res[2]  # the existing draft guard


# ------------------------------------------------------------------ _agy_dialog must stay agy-only (a duplicate definition once overrode it)
def test_runner_defines_agy_dialog_once():
    import inspect
    src = inspect.getsource(rn.Runner)
    assert src.count("def _agy_dialog(") == 1


def test_claude_agent_is_never_read_as_an_agy_dialog(tmp_path):
    ctx = make_ctx(make_project(tmp_path, "session: clS\ntabs:\n  T:\n    agents:\n      c1: { kind: claude }\n", name="clP"))
    up(ctx, start_watch=False)
    ctx.h.agents["c1"].status = "idle"
    reads = []
    real = ctx.h.pane_read
    ctx.h.pane_read = lambda *a, **k: (reads.append(a), real(*a, **k))[1]
    r = rn.Runner(ctx, rn.create_job(ctx.project, "c1", "do it", 10))
    ctx.h._pane(ctx.h.agents["c1"].pane_id).output = AGY_DIALOG  # an agy-looking dialog on a claude pane
    assert r._agy_dialog("c1") is False
    assert r._status("c1") == "idle"  # not turned into blocked
    assert reads == []  # and the pane was not even read


def test_agy_status_blocked_over_a_dialog_still_works(agyrun):
    ctx, r, _ = agyrun
    show(ctx, AGY_DIALOG)
    assert r._status("a1") == "blocked"
    show(ctx, AGY_DONE)
    assert r._status("a1") == "idle"


# ================================================================== docs/cli-gap-probe.md §5 (A: claude 5-hour limit, B: opencode 1.x quota retry, C: subscription text)
from conftest import make_project as _mp  # noqa: E402
from herdr_ctl import llmwait  # noqa: E402
from herdr_ctl import orchresume  # noqa: E402

SUB_LIMIT = "  ⎿  You've hit your 5-hour limit · resets 3:34pm (Asia/Seoul)"  # measured: Claude Max, autoContinueAtUsageLimit off
SUB_AUTO = "● Usage limit reached · continuing automatically at 3:33pm · esc to cancel"  # measured: the default (auto-continue on)


@pytest.mark.parametrize("line", [
    SUB_LIMIT,
    "  ⎿  You've hit your weekly limit · resets Dec 13, 1:20pm (Asia/Seoul)",
    "  ⎿  You've hit your Opus limit · resets 3pm",
    "  ⎿  You've hit your monthly spend limit · raise it at https://x",
    "  ⎿  You're out of usage credits · resets 3pm",
    "  ⎿  Your org is out of usage · contact your admin",
    "  ⎿  Your seat type doesn't include usage credits",
])
def test_subscription_limit_texts_are_limits(line):
    assert claude_screen_error(claude_screen(line))[0] == "limit"
    assert rn.classify_llm_error(claude_screen(line))[0] == "limit"


def test_subscription_default_auto_continue_line_is_left_alone():
    # `● Usage limit reached · continuing automatically …`: Claude Code waits and goes on by itself (decision pending, docs §5.C)
    assert claude_screen_error(claude_screen(SUB_AUTO)) is None


@pytest.mark.parametrize("line", ["  ⎿  Weekly usage limit reached in the log file", "● Budget limit reached ($5.00)"])
def test_patterns_without_a_source_are_gone(line):
    assert claude_screen_error(claude_screen(line)) is None


def test_limit_retry_reasons():
    for r in ("5-hour limit reached", "429 spend limit reached (daily; resets 2026-12-11 00:00 UTC)", "weekly limit reached"):
        assert rn.claude_limit_retry(r), r
    for r in ("429 Number of request tokens has exceeded your per-minute rate limit", "529 Overloaded", "Rate limit reached for requests", ""):
        assert not rn.claude_limit_retry(r), r


def test_limit_seen_is_remembered_and_forgotten(tmp_path):
    proj = _mp(tmp_path)
    t = time.time()
    assert llmwait.limit_seen(proj, "x1", 0) is None
    llmwait.remember_limit(proj, "x1", "5-hour limit reached", t)
    assert llmwait.limit_seen(proj, "x1", t - 1, t + 10) == "5-hour limit reached"
    assert llmwait.limit_seen(proj, "x1", t + 1, t + 10) is None  # older than the turn asked about
    assert llmwait.limit_seen(proj, "x1", 0, t + llmwait.LIMIT_SEEN_S + 1) is None  # too old
    assert llmwait.limit_seen(proj, "other", 0, t) is None
    llmwait.forget_limit(proj, "x1")
    assert llmwait.limit_seen(proj, "x1", 0, t) is None


def test_final_429_becomes_a_limit_only_after_a_limit_retry(tmp_path):
    proj = _mp(tmp_path)
    t = time.time()
    final = "API Error: Request rejected (429) · Rate limited"  # measured: the line that is left after 10 retries of the 5-hour banner
    assert rn.claude_limit_after_retries(proj, "x1", final, t - 5) is None  # a plain rate limit stays a retry
    llmwait.remember_limit(proj, "x1", "5-hour limit reached", t)
    assert rn.claude_limit_after_retries(proj, "x1", final, t - 5) == "5-hour limit reached"
    assert rn.claude_limit_after_retries(proj, "x1", "API Error: 529 Overloaded", t - 5) is None  # only 429s


def test_progress_remembers_the_5_hour_banner_and_the_final_line_is_then_a_limit(actx):
    from herdr_ctl import progress
    from test_llm_progress import screen
    actx.h.agents["x1"].status = "working"
    now = time.time()
    screen(actx).output = "✻ 5-hour limit reached · Retrying in 2s (1:52pm) · attempt 5/10\n"  # measured
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=now)
    assert llmwait.limit_seen(actx.project, "x1", now - 1) == "5-hour limit reached"
    # a plain rate-limit banner is not remembered
    llmwait.forget_limit(actx.project, "x1")
    screen(actx).output = "✻ 429 Number of request tokens has exceeded your per-minute rate limit · Retrying in 6s · attempt 6/10\n"
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=now + 40, force=True)
    assert llmwait.limit_seen(actx.project, "x1", now - 1) is None


def test_work_agent_final_429_after_5_hour_banner_fails_the_step_as_a_limit(actx, monkeypatch):
    from test_llm_progress import erring, run_one
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    erring(actx, line="● API Error: Request rejected (429) · Rate limited", then_ok_on=99)
    llmwait.remember_limit(actx.project, "x1", "5-hour limit reached", time.time())
    rec = run_one(actx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and s["error"].startswith(rn.LLM_LIMIT_MSG) and "5-hour limit reached" in s["error"], s
    assert not s.get("llm_resumes")


def test_work_agent_final_429_without_a_limit_banner_is_still_resumed(actx, monkeypatch):
    from test_llm_progress import erring, run_one
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    erring(actx, line="● API Error: Request rejected (429) · Rate limited", then_ok_on=2)
    rec = run_one(actx)
    assert rec["status"] == "done" and len(rec["steps"][0]["llm_resumes"]) == 1


# ------------------------------------------------------------------ B: opencode 1.x retries `insufficient_quota` without end
QUOTA_MSG = "You exceeded your current quota, please check your plan and billing details."  # measured (TUI + plugin observe())


def put(ctx, events):
    ad = oa.OpenCodeV1()
    p = ad.llm_path(ctx.project, "o1")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"events": events}))
    return ad


def test_quota_retry_record_rules(occtx):
    now = time.time()
    retry = {"type": "retry", "attempt": 4, "message": QUOTA_MSG}
    ad = put(occtx, [{"ts": now, **retry}])
    assert ad.quota_retry(occtx.project, "o1", now - 5) == QUOTA_MSG
    assert ad.quota_retry(occtx.project, "o1", now + 5) is None  # from before the prompt
    put(occtx, [{"ts": now, "type": "retry", "attempt": 1, "message": "Rate limit reached for requests"}])
    assert ad.quota_retry(occtx.project, "o1", now - 5) is None  # a plain rate limit retries on its own
    put(occtx, [{"ts": now, **retry}, {"ts": now + 1, "type": "interrupted"}])
    assert ad.quota_retry(occtx.project, "o1", now - 5) is None  # it ended
    put(occtx, [{"ts": now, **retry}, {"ts": now + 1, "type": "done"}])
    assert ad.quota_retry(occtx.project, "o1", now - 5) is None
    put(occtx, [{"ts": now, "type": "error", "name": "APIError", "message": QUOTA_MSG}, {"ts": now + 1, **retry}])
    assert ad.quota_retry(occtx.project, "o1", now - 5) == QUOTA_MSG
    assert ad.quota_retry(occtx.project, "nobody", 0) is None


def test_work_agent_quota_retry_stops_the_step_and_sends_esc(tmp_path, monkeypatch, fake_opencode):
    from test_llm_blocked import audit, make as make_oc, run_one as run_oc
    monkeypatch.setenv("HC_QUOTA_POLL_S", "0.05")
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    ctx, _ = make_oc(tmp_path, monkeypatch, fake_opencode, 1, "off")

    def turn(agent, text):  # the TUI retries the quota 429 for ever: working until the user (hctrl) presses Esc
        put(ctx, [{"ts": time.time(), "type": "retry", "attempt": 2, "message": QUOTA_MSG}])
        end = time.time() + 5
        while time.time() < end and "esc" not in agent.keys:
            time.sleep(0.02)
        return "idle"
    ctx.h.on_prompt["o1"] = turn
    rec = run_oc(ctx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and s["error"].startswith(rn.LLM_LIMIT_MSG) and "exceeded your current quota" in s["error"], s
    assert "esc" in ctx.h.agents["o1"].keys
    assert [r for r in audit(ctx) if r["event"] == "llm_limit"]
    assert any("LLM 사용 한도" in str(n) for n in ctx.h.notifications)
    assert len(ctx.h.agents["o1"].prompts) == 1  # never resumed


def test_work_agent_without_quota_retry_is_untouched(tmp_path, monkeypatch, fake_opencode):
    from test_llm_blocked import make as make_oc, run_one as run_oc
    monkeypatch.setenv("HC_QUOTA_POLL_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    ctx, _ = make_oc(tmp_path, monkeypatch, fake_opencode, 1, "off")

    def turn(agent, text):
        put(ctx, [{"ts": time.time(), "type": "retry", "attempt": 1, "message": "Rate limit reached for requests"}])
        time.sleep(0.3)
        from conftest import OUT_RE
        import pathlib
        m = OUT_RE.search(text)
        if m:
            pathlib.Path(m.group(1)).write_text("결과\n")
        return "idle"
    ctx.h.on_prompt["o1"] = turn
    run_oc(ctx)
    assert "esc" not in ctx.h.agents["o1"].keys


def test_orchestrator_quota_retry_is_told_once_and_never_interrupted(tmp_path, monkeypatch, fake_opencode):
    from test_llm_blocked import make as make_oc
    ctx, _ = make_oc(tmp_path, monkeypatch, fake_opencode, 1, "off")
    o = ctx.cfg.member("o1")
    r = orchresume.OrchResumer(ctx.project, ctx.h)
    s, said, now = {}, [], time.time()
    put(ctx, [{"ts": now, "type": "retry", "attempt": 3, "message": QUOTA_MSG}])
    for k in range(3):
        r._quota_stuck(ctx, o, s, {"agent": "o1", "tab": "T"}, now + k, said)
    assert len(said) == 1 and rn.LLM_LIMIT_MSG in said[0] and len([n for n in ctx.h.notifications if "LLM 사용 한도" in str(n)]) == 1
    assert "esc" not in ctx.h.agents["o1"].keys
    put(ctx, [{"ts": now, "type": "retry", "attempt": 3, "message": QUOTA_MSG}, {"ts": now + 5, "type": "done"}])
    r._quota_stuck(ctx, o, s, {"agent": "o1", "tab": "T"}, now + 6, said)
    assert s["quota_told"] is False  # the next stretch is told again
    put(ctx, [{"ts": now + 9, "type": "retry", "attempt": 1, "message": QUOTA_MSG}])
    r._quota_stuck(ctx, o, s, {"agent": "o1", "tab": "T"}, now + 10, said)
    assert len(said) == 2


# ------------------------------------------------------------------ F: opencode 2.x limit (oc2-quota-probe.md, 2.4.3)
# The measured event payloads (data of session.step.failed / session.execution.failed / session.retry.scheduled).
OC2_QUOTA_429 = {"type": "provider.quota", "message": QUOTA_MSG, "status": 429,
                 "response": {"body": '{"error": {"message": "You exceeded your current quota", "type": "insufficient_quota"}}'}}
OC2_QUOTA_402 = {"type": "provider.quota", "message": "Insufficient credits. Add more credits to continue.", "status": 402,
                 "response": {"body": '{"error": {"type": "insufficient_credits"}}'}}
OC2_RATE_429 = {"type": "provider.rate-limit", "message": "Rate limit reached for requests", "status": 429,
                "response": {"body": '{"error": {"code": "rate_limit_exceeded"}}'}}


def write_oc2(ctx, events, name="o1"):
    from herdr_ctl.oc2bridge import Bridge
    bridge = Bridge(ctx.project, spawn_hook=lambda *a, **k: None, sleep=lambda s: None)
    ad = oa.OpenCodeV2()
    path = ad.llm_path(ctx.project, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"events": []}))

    def record(sid, rec, cfg):
        cur = json.loads(path.read_text())
        cur["events"].append({"ts": time.time(), **rec})
        path.write_text(json.dumps(cur))
    bridge._record = record
    for typ, err in events:
        bridge._record_llm(typ, {"sessionID": "ses_o1", "error": err}, None)
    return ad


@pytest.mark.parametrize("typ", sorted(oa.QUOTA_TYPES))
def test_opencode_2x_limit_types_are_a_limit(typ):
    assert oa.is_quota_error({"name": typ, "statusCode": 429, "isRetryable": False, "message": "x"})
    assert oa.QUOTA_TYPES == {"provider.quota", "provider.free-limit", "provider.go-limit", "provider.budget-limit",
                              "provider.model-budget-limit", "provider.chatgpt-limit", "provider.chatgpt-workspace-limit"}


@pytest.mark.parametrize("typ", ["provider.rate-limit", "provider.transport", "provider.internal", "provider.auth", "provider.timeout"])
def test_opencode_2x_other_types_are_not_a_limit(typ):
    assert not oa.is_quota_error({"name": typ, "statusCode": 429, "isRetryable": True, "message": "Rate limit reached for requests"})


@pytest.mark.parametrize("err,code", [(OC2_QUOTA_429, 429), (OC2_QUOTA_402, 402)])
def test_opencode_2x_measured_events_record_as_a_limit(occtx, err, code):
    ad = write_oc2(occtx, [("session.step.failed", err), ("session.execution.failed", err)])
    events = json.loads(ad.llm_path(occtx.project, "o1").read_text())["events"]
    assert [(e["type"], e["name"], e["statusCode"], e.get("final", False)) for e in events] == [
        ("error", "provider.quota", code, False), ("error", "provider.quota", code, True)]
    kind, reason = ad.llm_status(occtx.project, "o1", time.time() - 5)
    assert kind == "limit" and "provider.quota" in reason


def test_opencode_2x_measured_rate_limit_stays_a_retry(occtx):
    ad = write_oc2(occtx, [("session.retry.scheduled", OC2_RATE_429)] * 10
                   + [("session.step.failed", OC2_RATE_429), ("session.execution.failed", OC2_RATE_429)])
    assert ad.llm_status(occtx.project, "o1", time.time() - 5)[0] == "retry"
    assert ad.quota_retry(occtx.project, "o1", time.time() - 5) is None  # the message is no limit text


def test_opencode_2x_blocked_limit_is_told_not_resumed(tmp_path, monkeypatch, fake_opencode):
    """herdr keeps a failed 2.x turn `blocked`: llm_blocked_now gives 'limit', the work agent's step ends with the limit
    message (one notification, one audit row, never typed into) and no resume."""
    from test_llm_blocked import audit, make as make_oc, run_one as run_oc, typed, FakeService  # noqa: F401
    ctx, svc = make_oc(tmp_path, monkeypatch, fake_opencode, 2, "off")

    def cb(agent, text):
        write_oc2(ctx, [("session.step.failed", OC2_QUOTA_429), ("session.execution.failed", OC2_QUOTA_429)])
        return "blocked"
    ctx.h.on_prompt["o1"] = cb
    rec = run_oc(ctx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and rn.LLM_LIMIT_MSG in s["error"], rec
    assert len(ctx.h.agents["o1"].prompts) == 1 and not typed(ctx)  # never resumed
    assert len([r for r in audit(ctx) if r["event"] == "llm_limit"]) == 1
    assert len([n for n in ctx.h.notifications if n[0].endswith("LLM 사용 한도")]) == 1  # (the other one is the run's failed notice)
    assert not [r for r in audit(ctx) if r["event"] == "llm_retry"]
    hit = oa.llm_blocked_now(ctx, "o1", 0.0)
    assert hit is not None and hit[0] == "limit"


from test_orch_resume import ORCH, audit_rows, oc, resumed  # noqa: E402,F401
from test_orch_resume import run as orch_run, show as orch_show  # noqa: E402


def test_opencode_2x_blocked_orchestrator_limit_is_told_once(oc):
    """A 2.x orchestrator left `blocked` by provider.quota: the verdict comes from the real record (Bridge._record_llm ->
    llm_status), orchresume._hit's blocked branch tells it once and never resumes or types."""
    ctx, rec = oc
    write_oc2(ctx, [("session.step.failed", OC2_QUOTA_402), ("session.execution.failed", OC2_QUOTA_402)], name=ORCH)
    rec["blocked"] = oa.OpenCodeV2().llm_status(ctx.project, ORCH, 0.0)
    assert rec["blocked"][0] == "limit"
    rec["ts"] = time.time()
    r = orchresume.OrchResumer(ctx.project, ctx.h)
    orch_show(ctx, "error", status="blocked")
    said = orch_run(ctx, r, 100, 110, 120, 130)
    assert len([x for x in said if rn.LLM_LIMIT_MSG in x]) == 1 and "Insufficient credits" in " ".join(said)
    assert not resumed(ctx) and not [c for c in ctx.h.calls if c[0] == "typed_prompt"]
    assert len([x for x in audit_rows(ctx) if x["event"] == "llm_limit"]) == 1
    assert len([n for n in ctx.h.notifications if n[0] == "LLM 사용 한도"]) == 1
