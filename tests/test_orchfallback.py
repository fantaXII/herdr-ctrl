"""`fallback_model` of an orchestrator: one switch per user request, back to the configured model at the next one (orchfallback.py)."""
import json
import time

import pytest

from herdr_ctl import fallback, oc2, ocadapter
from herdr_ctl import orchestrator as orch
from herdr_ctl import orchresume as O
from herdr_ctl.config import check_data
from herdr_ctl.up import status, update_sessions
from herdr_ctl.watch import restart
from test_ctxlimit import row
from test_ocadapter import fake_opencode  # noqa: F401
from test_orchctx import ORCH, build, events, run, transcript

E429 = "API Error: Request rejected (429) · rate limit"
BORDER = "─" * 40
ASKED = "로그인 모듈을 만들어 줘"


def screen(line):
    return f"● {line}\n\n✻ Worked for 5s\n\n{BORDER}\n❯ \n{BORDER}\n  ? for shortcuts\n"


def failed(ctx, line=E429, request=ASKED, at=None, marker="●"):
    """The orchestrator stopped on `line`: its screen and its transcript (the user's `request`, then the API error).
    A request keeps the time it was first typed, as a real transcript does: written anew after a slow switch it would
    look newer than the switch, i.e. like a new request of the user."""
    t = at or time.time()
    ctx.h._pane(ctx.h.agents[ORCH].pane_id).output = screen(line).replace("●", marker, 1)
    ctx.asked = getattr(ctx, "asked", {})
    typed = ctx.asked.setdefault(request, t - 5)
    transcript(ctx, [row("user", typed, request), row("assistant", t, line, isApiErrorMessage=True)])
    ctx.h.agents[ORCH].status = "idle"


def claude(tmp_path, monkeypatch, fb="sonnet"):
    monkeypatch.setenv("HC_READY_GRACE_S", "0")
    ctx = build(tmp_path, monkeypatch)
    ctx.cfg.member(ORCH).fallback_model = fb  # model: opus
    ctx.starts = []
    real = ctx.h.agent_start

    def spy(name, kind, pane_id, args=None, timeout_ms=60000):
        ctx.starts.append((name, list(args or [])))
        return real(name, kind, pane_id, args, timeout_ms)
    monkeypatch.setattr(ctx.h, "agent_start", spy)
    return ctx


def models(ctx):
    return [a[a.index("--model") + 1] for n, a in ctx.starts if n == ORCH]


def prompts(ctx):
    return list(ctx.h.agents[ORCH].prompts)


def ticks(ctx, r, n=2):
    for a in ctx.h.agents.values():
        if a.status not in ("working", "blocked"):
            a.status = "idle"
    t = time.time()
    return run(ctx, r, *[t + i for i in range(n)])


def switched(tmp_path, monkeypatch):
    ctx = claude(tmp_path, monkeypatch)
    failed(ctx, at=time.time() - 30)
    r = O.OrchResumer(ctx.project, ctx.h)
    ticks(ctx, r)
    assert models(ctx) == ["sonnet"], (ctx.starts, events(ctx, "llm_fallback_giveup"))
    return ctx, r


def test_the_orchestrator_takes_the_key():
    data = {"session": "s", "tabs": {"T": {"orchestrator": {"kind": "claude", "model": "opus", "fallback_model": "sonnet"},
                                           "agents": {"a": {"kind": "claude"}}}}}
    cfg, found = check_data(data, which=lambda b: b)
    assert not [i for i in found if "fallback" in i.path] and cfg.member("t-orch").fallback_model == "sonnet"


def test_claude_orchestrator_switches_and_says_so_in_the_conversation(tmp_path, monkeypatch):
    ctx, r = switched(tmp_path, monkeypatch)
    [text] = prompts(ctx)  # the new process got exactly this
    assert text.startswith("[hctrl] LLM 오류(") and "429" in text.split("\n")[0] and "sonnet로 바꿔 이어 갑니다" in text.split("\n")[0]
    [e] = events(ctx, "llm_fallback")
    assert e["role"] == "orchestrator" and e["from"] == "opus" and e["to"] == "sonnet" and e["request"]
    assert any("fallback 전환" in str(n) for n in ctx.h.notifications) and not events(ctx, "llm_retry")
    assert any(ORCH in ln and "fallback 중: sonnet" in ln for ln in status(ctx))
    # the restarted screen replays the old error: nothing more happens
    ctx.h._pane(ctx.h.agents[ORCH].pane_id).output = screen(E429)
    ctx.h.agents[ORCH].prompts.clear()
    ticks(ctx, r, 4)
    assert not prompts(ctx) and not events(ctx, "llm_fallback_giveup")


def test_an_error_on_the_fallback_too_is_told_once_with_both(tmp_path, monkeypatch):
    ctx, r = switched(tmp_path, monkeypatch)
    ctx.h.agents[ORCH].prompts.clear()
    failed(ctx, "API Error: 529 Overloaded", at=time.time() + 0.5)
    said = ticks(ctx, r, 5)
    [g] = events(ctx, "llm_fallback_giveup")
    assert "429" in g["first"] and "529" in g["reason"] and g["role"] == "orchestrator"
    assert sum("더 재개하지 않습니다" in s for s in said) == 1 and "429" in "".join(said) and "529" in "".join(said)
    assert not prompts(ctx) and models(ctx) == ["sonnet"]


def test_a_claude_limit_on_the_fallback_is_waited_out(tmp_path, monkeypatch):
    ctx, r = switched(tmp_path, monkeypatch)
    ctx.h.agents[ORCH].prompts.clear()
    failed(ctx, "You've hit your usage limit · resets 3pm", at=time.time() + 0.5, marker="⎿")
    said = ticks(ctx, r, 6)
    assert sum("fallback 모델도 한도입니다" in s for s in said) == 1 and not events(ctx, "llm_fallback_giveup")
    assert not prompts(ctx) and models(ctx) == ["sonnet"] and fallback.record(ctx.project, ORCH)


def test_a_newer_text_of_the_user_brings_the_configured_model_back(tmp_path, monkeypatch):
    ctx, r = switched(tmp_path, monkeypatch)
    t = time.time() + 1
    transcript(ctx, [row("user", t - 40, ASKED), row("user", t, "이제 결제 모듈"), row("assistant", t + 0.1, "네")])
    ctx.h._pane(ctx.h.agents[ORCH].pane_id).output = "● 네\n" + BORDER + "\n❯ \n" + BORDER + "\n"
    ticks(ctx, r, 1)
    assert models(ctx) == ["sonnet", "opus"] and fallback.record(ctx.project, ORCH) is None
    [e] = [x for x in events(ctx, "llm_fallback_revert") if x["result"] == "reverted"]
    assert e["role"] == "orchestrator" and e["to"] == "opus"
    ticks(ctx, r, 3)
    assert models(ctx) == ["sonnet", "opus"]


def test_a_working_claude_is_reverted_when_it_rests(tmp_path, monkeypatch):
    ctx, r = switched(tmp_path, monkeypatch)
    t = time.time() + 1
    transcript(ctx, [row("user", t, "새 일")])
    ctx.h.agents[ORCH].status = "working"
    ticks(ctx, r, 2)
    assert models(ctx) == ["sonnet"] and fallback.record(ctx.project, ORCH)["pending"]
    ctx.h.agents[ORCH].status = "idle"
    ctx.h._pane(ctx.h.agents[ORCH].pane_id).output = "● 네\n" + BORDER + "\n❯ \n" + BORDER + "\n"
    ticks(ctx, r, 1)
    assert models(ctx) == ["sonnet", "opus"] and fallback.record(ctx.project, ORCH) is None


def test_hctrl_ask_goes_back_before_it_sends(tmp_path, monkeypatch):
    ctx, _ = switched(tmp_path, monkeypatch)
    ctx.h._pane(ctx.h.agents[ORCH].pane_id).output = "● 네\n" + BORDER + "\n❯ \n" + BORDER + "\n"
    ctx.h.agents[ORCH].status = "idle"
    transcript(ctx, [row("user", time.time() - 60, ASKED), row("assistant", time.time(), "네")])
    orch.ask(ctx, "X", "다음 요청")
    assert models(ctx) == ["sonnet", "opus"] and prompts(ctx) == ["다음 요청"] and fallback.record(ctx.project, ORCH) is None


def test_a_draft_holds_the_switch_and_is_told_once(tmp_path, monkeypatch):
    ctx = claude(tmp_path, monkeypatch)
    failed(ctx, at=time.time() - 30)
    pane = ctx.h._pane(ctx.h.agents[ORCH].pane_id)
    pane.output = screen(E429).replace("❯ ", "❯ 쓰는 중")
    r = O.OrchResumer(ctx.project, ctx.h)
    ticks(ctx, r, 5)
    assert not models(ctx) and not prompts(ctx) and sum("fallback 보류" in str(n) for n in ctx.h.notifications) == 1
    pane.output = screen(E429)
    ticks(ctx, r, 3)
    assert models(ctx) == ["sonnet"]


def test_one_switch_per_request(tmp_path, monkeypatch):
    ctx, _ = switched(tmp_path, monkeypatch)
    restart(ctx, ORCH, handoff=False, resume=True, tell=False)  # an ordinary restart: back on opus, the record gone
    assert fallback.record(ctx.project, ORCH) is None
    failed(ctx, at=time.time() + 1)  # the same request fails again
    r = O.OrchResumer(ctx.project, ctx.h)
    ctx.h.agents[ORCH].prompts.clear()
    t = time.time()
    run(ctx, r, t, t + 1, t + 15, t + 30)
    assert models(ctx) == ["sonnet", "opus"] and O.ORCH_RESUME_TEXT in prompts(ctx)  # the usual resume
    failed(ctx, request="전혀 다른 요청", at=time.time() + 100)  # a new one may switch
    r2 = O.OrchResumer(ctx.project, ctx.h)
    ticks(ctx, r2)
    assert models(ctx)[-1] == "sonnet"


def test_without_a_fallback_model_the_usual_resume(tmp_path, monkeypatch):
    ctx = claude(tmp_path, monkeypatch, fb=None)
    failed(ctx, at=time.time() - 30)
    r = O.OrchResumer(ctx.project, ctx.h)
    t = time.time()
    run(ctx, r, t, t + 1, t + 15)
    assert prompts(ctx) == [O.ORCH_RESUME_TEXT] and not models(ctx) and not events(ctx, "llm_fallback")


def test_a_context_overflow_goes_to_the_context_restart_not_the_fallback(tmp_path, monkeypatch):
    ctx = claude(tmp_path, monkeypatch)
    t = time.time() - 30
    transcript(ctx, [row("user", t - 5, ASKED), row("assistant", t, "Prompt is too long", isApiErrorMessage=True)])
    r = O.OrchResumer(ctx.project, ctx.h)
    ticks(ctx, r, 3)
    assert events(ctx, "orch_ctx_restart") and not events(ctx, "llm_fallback") and models(ctx) == ["opus"]
    assert fallback.record(ctx.project, ORCH) is None


# ------------------------------------------------------------------ opencode 2.x
def v2(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx = build(tmp_path, monkeypatch, "opencode")  # started as 1.x (the fake cannot create a 2.x session), judged as 2.x
    ad = ocadapter.OpenCodeV2()
    monkeypatch.setattr(ocadapter, "adapter_for", lambda project, binary=None: ad)
    monkeypatch.setattr(ocadapter, "is_v2", lambda project=None, run=None: True)
    m = ctx.cfg.member(ORCH)
    m.model, m.fallback_model = "pa/orig", "pb/backup"
    update_sessions(ctx.project, lambda r: r.update({ORCH: {"agent": "opencode", "id": "ses_orch"}}))
    session = {"model": {"id": "orig", "providerID": "pa"}, "switches": [], "typed": []}

    def switch(s, sid, obj):
        session["model"] = dict(obj)
        session["switches"].append(obj["id"])
    monkeypatch.setattr(oc2, "current_service", lambda: object())
    monkeypatch.setattr(oc2, "switch_model", switch)
    monkeypatch.setattr(oc2, "session_model", lambda s, sid: session["model"])
    monkeypatch.setattr("herdr_ctl.ctxlimit.human_texts", lambda c, n: list(session["typed"]))
    monkeypatch.setattr("herdr_ctl.ocadapter.llm_blocked_now", lambda c, n, since: None)

    def quota(at=None):
        ad.llm_path(ctx.project, ORCH).parent.mkdir(parents=True, exist_ok=True)
        ocadapter.write_json(ad.llm_path(ctx.project, ORCH), {"events": [
            {"type": "error", "ts": at or time.time(), "final": True, "name": "provider.quota", "statusCode": 429,
             "isRetryable": False, "message": "You exceeded your current quota"}]})
    session["typed"] = [ASKED]
    return ctx, session, quota


def test_2x_orchestrator_switches_by_the_api_and_keeps_a_model_the_user_chose(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, session, quota = v2(tmp_path, monkeypatch, fake_opencode)
    quota(time.time() - 5)
    r = O.OrchResumer(ctx.project, ctx.h)
    ticks(ctx, r, 3)
    assert session["switches"] == ["backup"]
    [text] = prompts(ctx)
    assert text.startswith("[hctrl] LLM 오류(provider.quota") and "pb/backup로 바꿔 이어 갑니다" in text
    assert events(ctx, "llm_fallback")[0]["role"] == "orchestrator"
    session["model"] = {"id": "mine", "providerID": "pc"}  # /models in the TUI
    session["typed"].append("다음 일")
    ticks(ctx, r, 1)
    assert session["switches"] == ["backup"] and session["model"]["id"] == "mine" and fallback.record(ctx.project, ORCH) is None
    assert events(ctx, "llm_fallback_revert")[-1]["result"] == "kept"


def test_2x_orchestrator_goes_back_at_a_new_request(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, session, quota = v2(tmp_path, monkeypatch, fake_opencode)
    quota(time.time() - 5)
    r = O.OrchResumer(ctx.project, ctx.h)
    ticks(ctx, r, 3)
    session["typed"].append("다음 일")
    ticks(ctx, r, 1)
    assert session["switches"] == ["backup", "orig"] and fallback.record(ctx.project, ORCH) is None


def test_claude_2_1_337_prints_its_api_error_under_another_mark():
    """Measured live: `∷ API Error: Request rejected (429) · …`. Without that mark an orchestrator's error was not seen at all
    (no resume either)."""
    from herdr_ctl.runner import claude_limit_line
    hit = O.claude_screen_error("❯ 요청\n\n" + screen(E429).replace("●", "∷", 1))
    assert hit and hit[0] == "retry" and hit[1].startswith("API Error")
    assert O.claude_screen_error(screen("Switched to Haiku 5.5 due to high demand for Sonnet 5.5").replace("●", "∷", 1)) is None
    assert claude_limit_line("∷ You've hit your usage limit · resets 3pm") and not claude_limit_line("∷ Switched to Haiku 5.5")
