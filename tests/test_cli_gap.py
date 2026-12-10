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
