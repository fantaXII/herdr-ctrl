"""(B) orchestrator LLM-error auto-resume (orchresume.OrchResumer), driven tick by tick with a fake clock."""
import json
import os
import textwrap
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from herdr_ctl import llmwait, ocadapter
from herdr_ctl import orchresume as O
from herdr_ctl import unattended as ua
from herdr_ctl.up import up
from conftest import SAMPLE, make_ctx, make_project

ERR = "● API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again in a moment."
BORDER = "─" * 40
TAIL = f"\n✻ Worked for 2m 55s\n\n{BORDER}\n❯ \n{BORDER}\n  ? for shortcuts\n"
ORCH = "x-orch"


def screen_of(ctx, name=ORCH):
    return ctx.h._pane(ctx.h.agents[name].pane_id)


def show(ctx, text, status="done", name=ORCH):
    screen_of(ctx, name).output = text
    ctx.h.agents[name].status = status


@pytest.fixture
def lv(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")  # interval 10s on the fake clock
    ctx = make_ctx(make_project(tmp_path))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    return ctx


def audit_rows(ctx):
    p = ua.audit_path(ctx.project)
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def resumed(ctx):
    return [p for p in ctx.h.agents[ORCH].prompts if p == O.ORCH_RESUME_TEXT]


def run(ctx, r, *times):
    out = []
    for t in times:
        out += r.tick(ctx, now=t)
    return out


# --------------------------------------------------------------- claude screen reading (false positives)
def test_error_screen_forms():
    assert O.claude_screen_error(ERR + TAIL)[0] == "retry"
    assert O.claude_screen_error("● 작업했습니다\n  ⎿  API Error: 529 Overloaded" + TAIL)[0] == "retry"
    assert O.claude_screen_error("● API Error: 401 invalid api key · Please run /login" + TAIL)[0] == "auth"
    assert O.claude_screen_error("● 접속자가 너무 많습니다" + TAIL, ["접속자가 너무 많"])[0] == "retry"
    assert O.claude_screen_error("✻ 529 Overloaded · Retrying in 4s · attempt 4/10\n  ⎿ API Error: Retrying in 4s" + TAIL) is None


def test_answer_quoting_error_words_is_not_an_error():
    quoted = ("● 원인은 다음과 같습니다.\n"
              "  - 서버가 too many requests 로 429 를 돌려주고 rate limit 에 걸렸습니다.\n"
              "  - 로그에는 API Error: 429 가 남아 있습니다.\n"
              "  - overloaded 상태였고 fetch failed 도 보입니다.")
    assert O.claude_screen_error(quoted + TAIL) is None
    assert O.claude_screen_error("● 이전 오류:\n  ⎿  API Error: 529\n● 이제 복구됐습니다. 계속 진행하세요." + TAIL) is None  # a later answer: went on


# --------------------------------------------------------------- the state machine
def test_resumes_after_the_interval_with_a_line_in_the_log(lv):
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    assert run(lv, r, 100, 105) == [] and not resumed(lv)  # seen at 100, interval 10s not over
    said = run(lv, r, 110)
    assert len(resumed(lv)) == 1 and len(said) == 1 and "x-orch" in said[0] and "1/10" in said[0]
    ev = [a for a in audit_rows(lv) if a["event"] == "llm_retry"]
    assert len(ev) == 1 and ev[0]["agent"] == ORCH and ev[0]["role"] == "orchestrator" and ev[0]["streak"] == 1


def test_unsent_text_in_the_input_box_cancels_the_resume_for_that_error(lv):
    """The user typed (no Enter) while we waited: that error is given up on, so the resume text is never appended to
    their draft and sent. Same screen afterwards = same error = still nothing."""
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 104)  # settled: the wait is running
    show(lv, ERR + TAIL.replace("❯ ", "❯ 직접 쓰는 중"))  # the screen moved
    assert run(lv, r, 106, 125, 200, 400) == [] and not resumed(lv)
    assert [c for c in lv.h.calls if c[0] in ("agent_prompt", "pane_send_text") and O.ORCH_RESUME_TEXT in str(c)] == []


def test_a_new_error_after_the_user_activity_arms_again(lv):
    """claude: the error line must have been gone once (the user's request ran) and be back."""
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 104)
    show(lv, ERR + TAIL.replace("❯ ", "❯ draft"))
    run(lv, r, 106)  # consumed
    show(lv, "● 정상 응답입니다" + TAIL.replace("2m 55s", "5s"))  # no error on screen (None) ...
    run(lv, r, 120)
    show(lv, ERR + TAIL.replace("2m 55s", "9m 1s"))  # ... and an error again
    run(lv, r, 130)
    assert not resumed(lv)  # the wait starts now
    run(lv, r, 141)
    assert len(resumed(lv)) == 1


def test_working_consumes_the_pending_error_and_only_a_new_one_arms(lv):
    """The pending error is given up on when the agent is seen working; a later error screen needs the error line to have
    been gone once (here: a normal answer), or `working` to have been seen again (next test)."""
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 104)
    lv.h.agents[ORCH].status = "working"
    run(lv, r, 105)
    assert r.st[ORCH]["pending"] is None and not resumed(lv)
    show(lv, "● 정상" + TAIL)
    run(lv, r, 310)
    show(lv, ERR + TAIL)
    run(lv, r, 320, 331)
    assert len(resumed(lv)) == 1


def test_claude_error_after_an_observed_working_turn_is_new_even_without_a_none_in_between(lv):
    """The user typed during our wait and the turn they started was seen `working`; it ended with the same kind of
    `API Error` block. No tick saw the error line gone, yet this is a NEW error and gets its resume."""
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 104)  # waiting
    show(lv, ERR + TAIL.replace("❯ ", "❯ 다시 해 줘"))
    run(lv, r, 106)  # user activity: that error is consumed
    assert not resumed(lv) and r.st[ORCH]["consumed_flag"] is True
    lv.h.agents[ORCH].status = "working"
    run(lv, r, 108)
    assert r.st[ORCH]["consumed_flag"] is False
    show(lv, ERR + TAIL.replace("2m 55s", "4m 1s"))  # the turn failed again; status done, no None tick in between
    assert run(lv, r, 120, 124) == [] and not resumed(lv)  # waiting
    run(lv, r, 135)
    assert len(resumed(lv)) == 1


def test_our_own_resume_is_not_user_activity(lv):
    """After we sent the text the screen changes by itself; if the agent fails again the next resume still comes."""
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 110)
    assert len(resumed(lv)) == 1
    show(lv, ERR + TAIL.replace("2m 55s", "9m 1s"))  # failed again (the fake agent never worked in between)
    run(lv, r, 120, 131)
    assert len(resumed(lv)) == 2 and r.st[ORCH]["streak"] == 2


def test_cap_gives_up_once_and_stays_quiet_until_it_works_again(lv):
    lv.cfg.tab("X").policy["llm_retry_max"] = 2
    r = O.OrchResumer(lv.project, lv.h)
    t, said = 100, []
    for _ in range(8):
        show(lv, ERR + TAIL)
        said += run(lv, r, t, t + 10)
        t += 20
    assert len(resumed(lv)) == 2
    assert sum("LLM 오류 반복" in s for s in said) == 1 and sum("LLM 오류 반복" in n[0] for n in lv.h.notifications) == 1
    assert [a["event"] for a in audit_rows(lv)].count("llm_giveup") == 1
    lv.h.agents[ORCH].status = "working"
    run(lv, r, t)  # the error is over: armed again (the streak stays, as the runner's does until the reset rule)
    assert not r.st[ORCH]["gave_up"]


def test_retry_max_zero_never_resumes(lv):
    lv.cfg.tab("X").policy["llm_retry_max"] = 0
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 110)
    assert not resumed(lv) and [a["event"] for a in audit_rows(lv)] == ["llm_giveup"]


def test_streak_resets_after_it_worked_and_a_new_error_comes_later(lv, monkeypatch):
    monkeypatch.setenv("HC_LLM_STREAK_RESET_S", "50")  # threshold max(50, 2x10) after the last resume
    lv.cfg.tab("X").policy["llm_retry_max"] = 1
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 110)
    assert len(resumed(lv)) == 1
    lv.h.agents[ORCH].status = "working"
    run(lv, r, 115)
    show(lv, ERR + TAIL.replace("2m 55s", "9m 1s"))  # a new error 60s+ after the resume
    run(lv, r, 200, 210)
    assert len(resumed(lv)) == 2 and r.st[ORCH]["streak"] == 1  # counted from 0 again


def test_quick_repeat_is_not_a_new_streak(lv, monkeypatch):
    monkeypatch.setenv("HC_LLM_STREAK_RESET_S", "300")
    lv.cfg.tab("X").policy["llm_retry_max"] = 1
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 110)
    lv.h.agents[ORCH].status = "working"
    run(lv, r, 112)
    show(lv, ERR + TAIL.replace("2m 55s", "9m 1s"))
    run(lv, r, 120, 130)  # only 20s after the resume: still the same streak, and it is at the cap
    assert len(resumed(lv)) == 1 and r.st[ORCH]["gave_up"]


def test_auth_error_is_announced_once_and_never_resumed(lv):
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, "● API Error: 401 invalid api key · Please run /login" + TAIL)
    said = run(lv, r, 100, 110, 120, 200)
    assert not resumed(lv) and len(said) == 1 and "인증" in said[0]
    assert len(lv.h.notifications) == 1 and [a["event"] for a in audit_rows(lv)] == ["llm_auth"]


def test_a_quoting_answer_is_never_resumed_through_the_tick(lv):
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, "● 조사 결과: 서버가 429 too many requests 와 rate limit 오류를 냈습니다.\n  API Error: 429 도 로그에 있습니다." + TAIL)
    assert run(lv, r, 100, 110, 200) == [] and not resumed(lv) and not audit_rows(lv)


def test_busy_or_non_error_screens_are_left_alone(lv):
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL, status="working")
    run(lv, r, 100, 110)
    show(lv, "● 끝났습니다" + TAIL, status="idle")
    run(lv, r, 120, 130)
    assert not resumed(lv)


# --------------------------------------------------------------- opencode orchestrator
@pytest.fixture
def oc(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    ctx = make_ctx(make_project(tmp_path, SAMPLE.replace("orchestrator: { kind: claude, model: opus, goal: \"로그인 모듈\" }",
                                                         "orchestrator: { kind: opencode, model: anthropic/claude-sonnet-5-5 }")))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    rec = {"status": None, "blocked": None, "ts": 0.0}

    class Ad:
        def llm_status(self, project, name, since):
            return rec["status"]

        def last_error_ts(self, project, name, since):
            return rec["ts"] if rec["status"] or rec["blocked"] else None
    monkeypatch.setattr(ocadapter, "adapter_for", lambda project: Ad())
    monkeypatch.setattr(ocadapter, "llm_blocked_now", lambda ctx, name, since: rec["blocked"])
    return ctx, rec


def test_opencode_idle_error_uses_the_adapter_record_not_the_screen(oc):
    ctx, rec = oc
    r = O.OrchResumer(ctx.project, ctx.h)
    show(ctx, "● 429 too many requests 라고 답변이 인용", status="idle")
    run(ctx, r, 100, 110)
    assert not resumed(ctx)  # no record: the words on screen mean nothing
    rec["status"], rec["ts"] = ("retry", "APIError 529 Overloaded"), 1000.0
    run(ctx, r, 120, 130)
    assert len(resumed(ctx)) == 1


def test_opencode_blocked_by_the_error_is_typed_but_an_approval_wait_is_ignored(oc):
    ctx, rec = oc
    r = O.OrchResumer(ctx.project, ctx.h)
    show(ctx, "Allow once   Allow always   Reject", status="blocked")
    run(ctx, r, 100, 110, 120)
    assert not resumed(ctx) and not [c for c in ctx.h.calls if c[0] == "typed_prompt"]  # nothing open == False is required
    rec["blocked"], rec["ts"] = ("retry", "APIError 529 Overloaded"), 2000.0
    show(ctx, "error", status="blocked")
    run(ctx, r, 200, 210)
    typed = [c for c in ctx.h.calls if c[0] == "typed_prompt"]
    assert len(typed) == 1 and typed[0][2] == O.ORCH_RESUME_TEXT


def test_opencode_short_normal_turn_after_the_error_is_not_resumed_by_the_old_record(oc):
    """1.x: the user answers during our wait and the 3 s turn falls between two ticks (no `working` seen). opencode tells
    turns apart by its record (no state_change_seq guard): the turn's `done` record is newer than the error, so the old
    error is gone (llm_status None) and never fires -- until a newer error record arrives."""
    ctx, rec = oc
    box = {"n": 1}
    with_seq(ctx, box)
    r = O.OrchResumer(ctx.project, ctx.h)
    rec["status"], rec["ts"] = ("retry", "APIError 429 too many requests"), 1000.0
    show(ctx, "┃  too many requests\n", status="idle")
    run(ctx, r, 100, 103)  # settled: pending
    show(ctx, "┃  too many requests\n┃  이제 정상입니다\n  ok\n", status="idle")  # the user's message and its answer
    box["n"] = 3
    rec["status"] = None  # ... which ended with a `done` record
    assert run(ctx, r, 105, 120, 300) == [] and not resumed(ctx)
    rec["status"], rec["ts"] = ("retry", "APIError 429 too many requests"), 3000.0  # a NEW error record
    show(ctx, "┃  too many requests\n┃  이제 정상입니다\n  ok\n┃  too many requests (again)\n", status="idle")
    run(ctx, r, 400, 404)
    assert not resumed(ctx)
    run(ctx, r, 411)
    assert len(resumed(ctx)) == 1


def test_status_line_shows_the_background_wait(lv):
    from herdr_ctl import up
    from herdr_ctl.runner import create_job, save_run
    rec = create_job(lv.project, "x-orch" if False else "x1", "일", None)
    rec["status"] = "running"
    assert not any("백그라운드" in l for l in up.status(lv))
    rec["steps"][0]["bg_wait"] = "1 shell"
    save_run(lv.project, rec)
    line = [l for l in up.status(lv) if l.startswith("실행 중: ")][0]
    assert "(백그라운드 작업 대기 중: 1 shell)" in line


def test_a_screen_that_is_still_settling_right_after_the_error_is_no_user_activity(lv):
    """Measured live: the screen of an agent that has just stopped changes once between two ticks. That must not
    count as the user being at it (the wait starts from the first screen that then stays the same)."""
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL.replace("2m 55s", "2m 5"))
    run(lv, r, 100)
    show(lv, ERR + TAIL)  # settled
    assert run(lv, r, 105, 108) == [] and not resumed(lv)
    run(lv, r, 115)
    assert len(resumed(lv)) == 1  # 10 s after the settled screen was first seen (105)


# ---------------------------------------------------- a draft in the input box (checked again right before sending)
def test_input_has_text_reads_the_input_box_only():
    f = O.input_has_text
    assert not f("claude", ERR + TAIL) and not f("claude", "") and not f("claude", ERR)
    assert f("claude", ERR + TAIL.replace("❯ ", "❯ 쓰던 글"))
    assert not f("claude", ERR + TAIL.replace("❯ ", '❯ Try "fix lint errors"'))  # the placeholder
    box_empty = "  ┃  The service is currently receiving too many requests.\n     ▣  Sisyphus - Ultraworker · GLM-4.7\n\n  ┃\n  ┃\n  ┃\n  ┃  Sisyphus - Ultraworker · GLM-4.7 Z.AI\n  ╹▀▀▀\n"
    assert not f("opencode", box_empty) and not f("opencode", "")
    assert f("opencode", box_empty.replace("  ┃\n  ┃\n  ┃\n", "  ┃  사용자가 쓰는 중\n  ┃\n  ┃\n"))
    assert not f("opencode", box_empty.replace("  ┃\n  ┃\n  ┃\n", "  ┃  Ask anything… \"Fix broken tests\"\n  ┃\n  ┃\n"))
    assert f("opencode", box_empty.replace("  ┃\n  ┃\n  ┃\n", "  ┃\n  ┃  Build 를 돌려 줘\n  ┃\n").replace("Sisyphus - Ultraworker · GLM-4.7 Z.AI", "Build · GLM-4.7 Z.AI"))


def test_a_draft_typed_before_the_wait_started_is_never_resumed_on(lv):
    """The user's typing can land before the watcher has even seen the error (nothing to compare with): the check right
    before sending still keeps our text away from the draft."""
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL.replace("❯ ", "❯ 쓰던 글"))
    said = run(lv, r, 100, 104, 115, 200)
    assert len(said) == 1 and "보내지 않은 글" in said[0] and not resumed(lv)  # told once, nothing typed
    show(lv, ERR + TAIL.replace("2m 55s", "9m").replace("❯ ", "❯ "))  # draft cleared, a fresh error screen... same error line:
    assert run(lv, r, 300, 304, 320) == []  # still the same (consumed) error: only a gone-and-back error re-arms


def with_seq(lv, box):
    """herdr's agent list with a `state_change_seq` the test controls (every status change bumps it)."""
    real = lv.h.agent_list

    def agent_list():
        return [{**a, "state_change_seq": box["n"]} for a in real()]
    lv.h.agent_list = agent_list


def test_another_turn_since_the_error_is_old_news_even_if_no_tick_saw_it_working(lv):
    """The user answered during our wait and the short turn fell between two ticks: herdr's status-change counter moved."""
    box = {"n": 7}
    with_seq(lv, box)
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 104)  # pending
    box["n"] = 9  # working and done again, unseen
    show(lv, ERR + TAIL)  # the error is still the last block on screen
    assert run(lv, r, 106, 130, 300) == [] and not resumed(lv)


def test_activity_before_the_wait_even_started_is_also_old_news(lv):
    box = {"n": 1}
    with_seq(lv, box)
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100)  # first sighting only
    box["n"] = 3
    assert run(lv, r, 104, 130, 300) == [] and not resumed(lv)


def test_claude_seq_plus_one_between_two_resting_states_is_no_new_turn(lv):
    """done -> idle is one status change with no turn in it: the error is still the last thing, so it is resumed."""
    box = {"n": 7}
    with_seq(lv, box)
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL, status="done")
    run(lv, r, 100, 104)  # pending
    box["n"] = 8
    show(lv, ERR + TAIL, status="idle")
    run(lv, r, 106, 120)
    assert len(resumed(lv)) == 1


def test_claude_seq_plus_two_is_still_old_news(lv):
    box = {"n": 7}
    with_seq(lv, box)
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL, status="done")
    run(lv, r, 100, 104)
    box["n"] = 9
    show(lv, ERR + TAIL, status="idle")
    assert run(lv, r, 106, 130, 300) == [] and not resumed(lv)


def test_claude_seq_plus_one_through_working_is_old_news(lv):
    box = {"n": 7}
    with_seq(lv, box)
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL, status="done")
    run(lv, r, 100, 104)
    box["n"] = 8
    show(lv, ERR + TAIL, status="blocked")  # not a resting state
    show(lv, ERR + TAIL, status="done")
    box["n"] = 9
    assert run(lv, r, 106, 130, 300) == [] and not resumed(lv)


def test_opencode_ignores_the_seq_guard(oc):
    """The record's ts tells the turns apart: done -> idle (seq +1) must not eat the error."""
    ctx, rec = oc
    box = {"n": 1}
    with_seq(ctx, box)
    r = O.OrchResumer(ctx.project, ctx.h)
    rec["status"], rec["ts"] = ("retry", "APIError 529 Overloaded"), 1000.0
    show(ctx, "error", status="done")
    run(ctx, r, 100, 103)
    box["n"] = 2
    show(ctx, "error", status="idle")
    run(ctx, r, 106, 120)
    assert len(resumed(ctx)) == 1


# ---------------------------------------------------- late status, restarted watcher, why nothing was resumed
def skips(ctx):
    return [a for a in audit_rows(ctx) if a["event"] == "llm_skip"]


@pytest.fixture
def real(tmp_path, monkeypatch):
    """opencode orchestrator with a real adapter's record reading; returns (ctx, write(*events))."""
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    ctx = make_ctx(make_project(tmp_path, SAMPLE.replace("orchestrator: { kind: claude, model: opus, goal: \"로그인 모듈\" }",
                                                         "orchestrator: { kind: opencode, model: anthropic/claude-sonnet-5-5 }")))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    ad = ocadapter.OpenCodeV1()
    monkeypatch.setattr(ocadapter, "adapter_for", lambda project: ad)

    def write(*events):
        ocadapter.write_json(ad.llm_path(ctx.project, ORCH), {"events": list(events)})
    return ctx, write


def err(ts, name="APIError", code=429, message="too many requests"):
    return {"ts": ts, "type": "error", "name": name, "message": message, "statusCode": code, "isRetryable": code == 429}


def test_an_error_recorded_while_the_status_still_said_working_is_resumed(real):
    ctx, write = real
    t = time.time()
    r = O.OrchResumer(ctx.project, ctx.h)
    write(err(t + 100))
    ctx.h.agents[ORCH].status = "working"
    run(ctx, r, t + 105, t + 110)  # herdr is 10s late
    ctx.h.agents[ORCH].status = "idle"
    run(ctx, r, t + 115, t + 126)
    assert len(resumed(ctx)) == 1
    ctx.h.agents[ORCH].status = "working"
    run(ctx, r, t + 128)  # the resumed turn: the window reaches back over the handled record
    ctx.h.agents[ORCH].status = "idle"
    run(ctx, r, t + 140, t + 160)
    assert len(resumed(ctx)) == 1


def test_opencode_resumes_although_the_screen_keeps_changing(oc):
    ctx, rec = oc
    r = O.OrchResumer(ctx.project, ctx.h)
    rec["status"], rec["ts"] = ("retry", "APIError 429"), 1000.0
    for t in (100, 104, 111):
        show(ctx, f"┃  화면 {t}\n", status="idle")
        run(ctx, r, t)
    assert len(resumed(ctx)) == 1


def test_aborted_is_not_resumed_and_is_logged_once_with_the_error_before_it(real):
    ctx, write = real
    t = time.time()
    write(err(t - 30), err(t - 20, "MessageAbortedError", None, "aborted"))
    r = O.OrchResumer(ctx.project, ctx.h)
    assert run(ctx, r, t, t + 11, t + 30, t + 60) == [] and not resumed(ctx)
    row, = skips(ctx)
    assert row["reason"] == "aborted" and row["agent"] == ORCH and "429" in row["previous"]


def test_a_restarted_watcher_takes_up_a_recent_error_but_not_a_handled_one(real):
    ctx, write = real
    t = time.time()
    write(err(t - 120))
    run(ctx, O.OrchResumer(ctx.project, ctx.h), t, t + 11)
    assert len(resumed(ctx)) == 1
    run(ctx, O.OrchResumer(ctx.project, ctx.h), t + 20, t + 31)  # restarted again: already resumed
    assert len(resumed(ctx)) == 1


@pytest.mark.parametrize("age,status", [(700, "idle"), (700, "blocked"), (120, "unknown")])
def test_the_lookback_is_ten_minutes_and_for_stopped_orchestrators_only(real, age, status):
    ctx, write = real
    t = time.time()
    write(err(t - age))
    ctx.h.agents[ORCH].status = status
    run(ctx, O.OrchResumer(ctx.project, ctx.h), t, t + 11)
    assert not resumed(ctx) and not [c for c in ctx.h.calls if c[0] == "typed_prompt"]


@pytest.mark.parametrize("screen,typed", [("error", 1), ("Allow once   Allow always   Reject", 0)])
def test_a_restarted_watcher_takes_up_the_error_a_blocked_orchestrator_stopped_on(real, screen, typed):
    ctx, write = real
    t = time.time()
    write(err(t - 120))
    show(ctx, screen, status="blocked")
    run(ctx, O.OrchResumer(ctx.project, ctx.h), t, t + 11)
    assert len([c for c in ctx.h.calls if c[0] == "typed_prompt"]) == typed  # never over an open request


def test_skip_reasons_are_logged_once_per_state(lv):
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL.replace("❯ ", "❯ 쓰던 글"))
    run(lv, r, 100, 111, 120, 130, 200)
    assert [a["reason"] for a in skips(lv)] == ["input_draft"]
    lv.h.agents[ORCH].status = "working"
    run(lv, r, 210, 215)
    show(lv, ERR + TAIL)
    run(lv, r, 220, 224)
    lv.h.agents[ORCH].status = "working"
    run(lv, r, 226, 228, 230)
    assert [a["reason"] for a in skips(lv)] == ["input_draft", "working"]


def test_approval_wait_and_not_retryable_are_logged(real):
    ctx, write = real
    t = time.time()
    r = O.OrchResumer(ctx.project, ctx.h)
    write(err(t + 1))
    show(ctx, "Allow once   Allow always   Reject", status="blocked")
    run(ctx, r, t + 5, t + 10, t + 15)
    write(err(t + 20, code=400, message="bad request"))
    show(ctx, "", status="idle")
    run(ctx, r, t + 25, t + 30)
    assert [a["reason"] for a in skips(ctx)] == ["approval_wait", "not_retryable"] and not resumed(ctx)


def test_an_orchestrator_the_user_stopped_is_not_resumed_although_the_record_is_retryable(oc):
    ctx, rec = oc
    r = O.OrchResumer(ctx.project, ctx.h)
    rec["status"], rec["ts"] = ("retry", "APIError 429"), 1000.0
    show(ctx, "     Build · m · 3.0s · interrupted\n\n  ┃\n  ┃  Build · m fake\n", status="idle")
    assert run(ctx, r, 100, 111, 130) == [] and not resumed(ctx)
    assert [a["reason"] for a in skips(ctx)] == ["aborted"]


# ---------------------------------------------------- the count starts over after a turn that ended normally
def fail_after_resumes(ctx, r, t, rounds, fail, between=lambda at: None):
    """`rounds` errors 20s apart (well inside llm_streak_reset_s), each seen after the orchestrator worked."""
    for i in range(rounds):
        at = t + 20 * i
        ctx.h.agents[ORCH].status = "working"
        run(ctx, r, at)
        ctx.h.agents[ORCH].status = "idle"
        fail(at)
        run(ctx, r, at + 2, at + 14)
        between(at)


def counts(ctx, event="llm_retry"):
    return [a["n"] for a in audit_rows(ctx) if a["event"] == event]


def small_limit(ctx, n=2):
    ctx.cfg.tab("X").policy["llm_retry_max"] = n


@pytest.mark.parametrize("done_after_resume,expected", [(True, [1, 1, 1, 1]), (False, [1, 2])])
def test_opencode_count_starts_over_after_a_done_record(real, done_after_resume, expected):
    ctx, write = real
    small_limit(ctx)
    t = time.time()
    events = []

    def fail(at):
        events.append(err(at + 1))
        write(*events)

    def between(at):
        if done_after_resume:
            events.append({"ts": at + 16, "type": "done"})
            write(*events)
    fail_after_resumes(ctx, O.OrchResumer(ctx.project, ctx.h), t, 4, fail, between)
    assert counts(ctx) == expected
    assert counts(ctx, "llm_giveup") == ([] if done_after_resume else [2, 2])


def test_opencode_done_before_the_last_resume_does_not_count(real):
    ctx, write = real
    small_limit(ctx)
    t = time.time()
    events = []

    def fail(at):
        events.extend([{"ts": at - 10, "type": "done"}, err(at + 1)])  # a success older than the last resume (at - 6)
        write(*events)
    fail_after_resumes(ctx, O.OrchResumer(ctx.project, ctx.h), t, 3, fail)
    assert counts(ctx) == [1, 2] and counts(ctx, "llm_giveup") == [2]


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def answer(ts, stop="end_turn", kind="text", **extra):
    return {"type": "assistant", "timestamp": iso(ts), **extra,
            "message": {"model": "claude-x", "stop_reason": stop, "content": [{"type": kind, kind: "x"}]}}


def api_error(ts):
    return {"type": "assistant", "timestamp": iso(ts), "isApiErrorMessage": True,
            "message": {"model": "<synthetic>", "stop_reason": "stop_sequence", "content": [{"type": "text", "text": "API Error: 529"}]}}


def write_transcript(rows, name=ORCH):
    d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "p"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"fake-{name}-session.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.mark.parametrize("row,reset", [
    (lambda ts: answer(ts), True),
    (lambda ts: answer(ts, "tool_use", "tool_use"), False),  # mid-turn
    (lambda ts: answer(ts, kind="thinking"), False),  # only thought
    (lambda ts: answer(ts, isSidechain=True), False),  # a sub-agent's
    (lambda ts: answer(ts - 60), False),  # before the resume
    (api_error, False),
])
def test_claude_count_starts_over_after_a_turn_ended_in_the_transcript(lv, row, reset):
    small_limit(lv)
    t = time.time()
    rows = []

    def fail(at):
        rows.append(api_error(at + 1))
        write_transcript(rows)
        show(lv, ERR + TAIL)

    def between(at):
        rows.append(row(at + 16))  # the next error row comes after it: the success need not be the last row
        write_transcript(rows)
    fail_after_resumes(lv, O.OrchResumer(lv.project, lv.h), t, 4, fail, between)
    assert counts(lv) == ([1, 1, 1, 1] if reset else [1, 2])
    assert counts(lv, "llm_giveup") == ([] if reset else [2, 2])


def test_claude_wait_shows_the_count_from_one_again_after_a_success(lv):
    t = time.time()
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, t, t + 11)
    write_transcript([answer(t + 13)])
    lv.h.agents[ORCH].status = "working"
    run(lv, r, t + 15)
    show(lv, ERR + TAIL)
    run(lv, r, t + 20, t + 22)
    assert r.st[ORCH]["streak"] == 0
    assert llmwait.load(lv.project)[ORCH]["n"] == 1


# ---------------------------------------------------- opencode 1.19.4 / 2.4.3 input box (measured in j0098)
_OC1_WIDE_EMPTY = "\n".join([
    '\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;10;10;10m          \x1b[0m\x1b[38;2;92;156;245m\x1b[48;2;10;10;10m┃\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;30;30;30m                                                                          \x1b[0m',
    '\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;10;10;10m          \x1b[0m\x1b[38;2;92;156;245m\x1b[48;2;10;10;10m┃\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;30;30;30m  \x1b[0m\x1b[38;2;128;128;128m\x1b[48;2;30;30;30mAsk anything… "Fix a TODO in the codebase"\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;30;30;30m                              \x1b[0m',
    '\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;10;10;10m          \x1b[0m\x1b[38;2;92;156;245m\x1b[48;2;10;10;10m┃\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;30;30;30m                                                                          \x1b[0m',
    '\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;10;10;10m          \x1b[0m\x1b[38;2;92;156;245m\x1b[48;2;10;10;10m┃\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;30;30;30m  \x1b[0m\x1b[38;2;92;156;245m\x1b[48;2;30;30;30mBuild\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;30;30;30m \x1b[0m\x1b[38;2;128;128;128m\x1b[48;2;30;30;30m·\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;30;30;30m \x1b[0m\x1b[38;2;238;238;238m\x1b[48;2;30;30;30mClaude Sonnet 4.6\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;30;30;30m \x1b[0m\x1b[38;2;128;128;128m\x1b[48;2;30;30;30mGitHub Copilot\x1b[0m',
    '\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;10;10;10m          \x1b[0m\x1b[38;2;92;156;245m\x1b[48;2;10;10;10m╹\x1b[0m\x1b[38;2;30;30;30m\x1b[48;2;10;10;10m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\x1b[0m',
])

_OC1_36_EMPTY = "\n".join([
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m\x1b[48;2;30;30;30m                               \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m\x1b[48;2;30;30;30m  \x1b[38;2;128;128;128mAsk anything… "Fix a TODO \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m\x1b[48;2;30;30;30m  \x1b[38;2;128;128;128min the codebase"\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m\x1b[48;2;30;30;30m                               \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m\x1b[48;2;30;30;30m  \x1b[38;2;92;156;245mBuil\x1b[38;2;128;128;128m·\x1b[38;2;238;238;238mClaude Sonnet 4.6 \x1b[38;2;128;128;128mGit\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m\x1b[48;2;30;30;30m  \x1b[38;2;92;156;245md\x1b[0m                      \x1b[38;2;128;128;128mHub\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m                         \x1b[38;2;128;128;128m Co\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m                         \x1b[38;2;128;128;128mpil\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m                         \x1b[38;2;128;128;128mot\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m\x1b[48;2;30;30;30m                               \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m\x1b[48;2;30;30;30m                               \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m╹\x1b[38;2;30;30;30m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\x1b[0m',
])

_OC1_22_EMPTY = "\n".join([
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m                 ',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;128;128;128mAsk \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;128;128;128manything… \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;128;128;128m"Fix a TODO \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;128;128;128min the \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;128;128;128mcodebase"\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m                 ',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;92;156;245mBui\x1b[38;2;128;128;128m·\x1b[38;2;238;238;238mClaude \x1b[38;2;128;128;128mG\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;92;156;245mld\x1b[0m  \x1b[38;2;238;238;238mSonnet \x1b[38;2;128;128;128mi\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m      \x1b[38;2;238;238;238m4.6\x1b[0m     \x1b[38;2;128;128;128mt\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m╹\x1b[38;2;30;30;30m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\x1b[0m',
])

_OC1_WIDE_TYPED = _OC1_WIDE_EMPTY.replace(
    '\x1b[38;2;128;128;128m\x1b[48;2;30;30;30mAsk anything… "Fix a TODO in the codebase"',
    '\x1b[38;2;238;238;238m\x1b[48;2;30;30;30mhello draft test',
)

_OC1_45_TYPED = "\n".join([
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;238;238;238m\x1b[48;2;30;30;30mhello draft test\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;92;156;245mBuild\x1b[38;2;128;128;128m·\x1b[38;2;238;238;238mClaude Sonnet 4.6 \x1b[38;2;128;128;128mGitHub \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m                          \x1b[38;2;128;128;128mCopilot\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m╹\x1b[38;2;30;30;30m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\x1b[0m',
])

_OC1_22_TYPED = "\n".join([
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;238;238;238m\x1b[48;2;30;30;30mhello draft \x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;238;238;238m\x1b[48;2;30;30;30mtest\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;92;156;245mBui\x1b[38;2;128;128;128m·\x1b[38;2;238;238;238mClaude \x1b[38;2;128;128;128mG\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m  \x1b[38;2;92;156;245mld\x1b[0m  \x1b[38;2;238;238;238mSonnet \x1b[38;2;128;128;128mi\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m┃\x1b[0m      \x1b[38;2;238;238;238m4.6\x1b[0m     \x1b[38;2;128;128;128mt\x1b[0m',
    '\x1b[0m  \x1b[38;2;92;156;245m╹\x1b[38;2;30;30;30m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\x1b[0m',
])

_OC2_WIDE_EMPTY = "\n".join([
    '\x1b[0m          \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m                                                                          \x1b[0m',
    '\x1b[0m          \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m  \x1b[38;2;128;128;128mAsk anything… "Fix a TODO in the codebase"\x1b[0m',
    '\x1b[0m          \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m                                                                          \x1b[0m',
    '\x1b[0m          \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m  \x1b[38;2;118;153;254mBuild\x1b[0m \x1b[38;2;128;128;128m·\x1b[0m\x1b[38;2;255;255;255m GPT-6.3 Astra \x1b[38;2;128;128;128mOpenCode\x1b[0m',
    '\x1b[0m          \x1b[38;2;118;153;254m╹\x1b[38;2;32;32;32m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\x1b[0m',
])

_OC2_36_EMPTY = "\n".join([
    '\x1b[0m \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m                                 \x1b[0m',
    '\x1b[0m \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m \x1b[38;2;128;128;128mAsk anything… "Fix a TODO in th\x1b[0m',
    '\x1b[0m \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m                                 \x1b[0m',
    '\x1b[0m \x1b[38;2;118;153;254m┃\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;32;32;32m GPT-6.3 Astra                   \x1b[0m',
    '\x1b[0m \x1b[38;2;118;153;254m╹\x1b[38;2;32;32;32m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\x1b[0m',
])

_OC2_22_EMPTY = "\n".join([
    '\x1b[0m \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m                   \x1b[0m',
    '\x1b[0m \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m \x1b[38;2;128;128;128mAsk anything… "Fi\x1b[0m',
    '\x1b[0m \x1b[38;2;118;153;254m┃\x1b[0m\x1b[48;2;32;32;32m                   \x1b[0m',
    '\x1b[0m \x1b[38;2;118;153;254m┃\x1b[0m\x1b[38;2;255;255;255m\x1b[48;2;32;32;32m GPT-6.3 Astra     \x1b[0m',
    '\x1b[0m \x1b[38;2;118;153;254m╹\x1b[38;2;32;32;32m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\x1b[0m',
])

_OC2_36_TYPED = _OC2_36_EMPTY.replace(
    '\x1b[38;2;128;128;128mAsk anything… "Fix a TODO in th',
    '\x1b[38;2;255;255;255mhello draft test               ',
)

_OC2_22_TYPED = _OC2_22_EMPTY.replace(
    '\x1b[38;2;128;128;128mAsk anything… "Fi',
    '\x1b[38;2;255;255;255mhello draft test ',
)


@pytest.mark.parametrize("screen", [
    _OC1_WIDE_EMPTY,
    _OC1_36_EMPTY,
    _OC1_22_EMPTY,
    _OC2_WIDE_EMPTY,
    _OC2_36_EMPTY,
    _OC2_22_EMPTY,
])
def test_opencode_empty_box_across_versions_and_widths(screen):
    assert O.opencode_box(screen) == ""
    assert O.input_has_text("opencode", screen) is False


@pytest.mark.parametrize("screen", [
    _OC1_WIDE_TYPED,
    _OC1_45_TYPED,
    _OC1_22_TYPED,
    _OC2_36_TYPED,
    _OC2_22_TYPED,
    O.ESCAPE_RE.sub("", _OC2_36_TYPED),
    O.ESCAPE_RE.sub("", _OC2_22_TYPED),
])
def test_opencode_typed_box_across_versions_and_widths(screen):
    assert O.opencode_box(screen) == "hello draft test"
    assert O.input_has_text("opencode", screen) is True


def test_opencode_placeholder_arbitrary_text_and_custom_theme_muted_rgb():
    arbitrary = _OC1_WIDE_EMPTY.replace('Ask anything… "Fix a TODO in the codebase"', "Type any custom future prompt...")
    assert O.opencode_box(arbitrary) == ""
    assert O.input_has_text("opencode", arbitrary) is False

    custom_theme = "\n".join([
        '\x1b[0m  \x1b[38;2;137;180;250m┃\x1b[0m',
        '\x1b[0m  \x1b[38;2;137;180;250m┃\x1b[0m  \x1b[38;2;108;112;134mCustom theme placeholder text\x1b[0m',
        '\x1b[0m  \x1b[38;2;137;180;250m┃\x1b[0m',
        '\x1b[0m  \x1b[38;2;137;180;250m┃\x1b[0m  \x1b[38;2;137;180;250mBuild\x1b[0m \x1b[38;2;108;112;134m·\x1b[0m \x1b[38;2;205;214;244mModel\x1b[0m',
        '\x1b[0m  \x1b[38;2;137;180;250m╹\x1b[0m▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀',
    ])
    assert O.opencode_box(custom_theme) == ""
    assert O.input_has_text("opencode", custom_theme) is False


def test_opencode_plain_text_placeholder_fallback():
    narrow_plain = " ┃\n ┃ Ask any…\n ┃\n ┃ GPT-6.3 Astra\n ╹▀▀▀▀▀▀▀▀▀▀\n"
    real_draft = " ┃\n ┃ Ask for help\n ┃\n ┃ GPT-6.3 Astra\n ╹▀▀▀▀▀▀▀▀▀▀\n"
    assert O.input_has_text("opencode", narrow_plain) is False
    assert O.opencode_box(real_draft) == "Ask for help"
    assert O.input_has_text("opencode", real_draft) is True


def test_draft_in_pane_passes_ansi_for_opencode():
    calls = []

    class H:
        def __init__(self, screen):
            self.screen = screen

        def pane_read(self, pane_id, lines=80, source="visible", ansi=False):
            calls.append((pane_id, lines, source, ansi))
            return self.screen if ansi else O.ESCAPE_RE.sub("", self.screen)

    assert O.draft_in_pane(H(_OC2_22_EMPTY), "w1:p1", "opencode") is False
    assert O.draft_in_pane(H(_OC2_22_TYPED), "w1:p1", "opencode") is True
    assert calls == [("w1:p1", 80, "visible", True), ("w1:p1", 80, "visible", True)]
