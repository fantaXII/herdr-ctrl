"""(B) orchestrator LLM-error auto-resume (orchresume.OrchResumer), driven tick by tick with a fake clock."""
import json
import textwrap

import pytest

from herdr_ctl import ocadapter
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


def test_user_typing_during_the_wait_cancels(lv):
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100)
    show(lv, ERR + TAIL.replace("❯ ", "❯ 직접 쓰는 중"))  # the screen moved
    assert run(lv, r, 111) == [] and not resumed(lv)  # restarts the wait from here
    assert run(lv, r, 115) == [] and not resumed(lv)
    run(lv, r, 122)
    assert len(resumed(lv)) == 1


def test_working_cancels_and_clears(lv):
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100)
    lv.h.agents[ORCH].status = "working"
    run(lv, r, 105)
    show(lv, ERR + TAIL)
    run(lv, r, 111)  # new wait starts here, the old one is gone
    assert not resumed(lv)
    run(lv, r, 121)
    assert len(resumed(lv)) == 1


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
    rec = {"status": None, "blocked": None}

    class Ad:
        def llm_status(self, project, name, since):
            return rec["status"]
    monkeypatch.setattr(ocadapter, "adapter_for", lambda project: Ad())
    monkeypatch.setattr(ocadapter, "llm_blocked_now", lambda ctx, name, since: rec["blocked"])
    return ctx, rec


def test_opencode_idle_error_uses_the_adapter_record_not_the_screen(oc):
    ctx, rec = oc
    r = O.OrchResumer(ctx.project, ctx.h)
    show(ctx, "● 429 too many requests 라고 답변이 인용", status="idle")
    run(ctx, r, 100, 110)
    assert not resumed(ctx)  # no record: the words on screen mean nothing
    rec["status"] = ("retry", "APIError 529 Overloaded")
    run(ctx, r, 120, 130)
    assert len(resumed(ctx)) == 1


def test_opencode_blocked_by_the_error_is_typed_but_an_approval_wait_is_ignored(oc):
    ctx, rec = oc
    r = O.OrchResumer(ctx.project, ctx.h)
    show(ctx, "Allow once   Allow always   Reject", status="blocked")
    run(ctx, r, 100, 110, 120)
    assert not resumed(ctx) and not [c for c in ctx.h.calls if c[0] == "typed_prompt"]  # nothing open == False is required
    rec["blocked"] = ("retry", "APIError 529 Overloaded")
    show(ctx, "error", status="blocked")
    run(ctx, r, 200, 210)
    typed = [c for c in ctx.h.calls if c[0] == "typed_prompt"]
    assert len(typed) == 1 and typed[0][2] == O.ORCH_RESUME_TEXT
