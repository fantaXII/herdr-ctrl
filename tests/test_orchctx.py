"""An orchestrator whose conversation the context limit broke is restarted in a new one, once per user request (orchctx.py)."""
import json
import sqlite3
import time
from pathlib import Path

import pytest

from herdr_ctl import ctxlimit as C
from herdr_ctl import ocadapter, oc2
from herdr_ctl import orchresume as O
from herdr_ctl import unattended as ua
from herdr_ctl import watch as W
from herdr_ctl.state import write_json
from herdr_ctl.up import up
from conftest import SAMPLE, make_ctx, make_project
from test_ctxlimit import iso, ov, row
from test_ocadapter import fake_opencode  # noqa: F401

ORCH = "x-orch"


def build(tmp_path, monkeypatch, kind="claude", **policy):
    monkeypatch.setenv("HC_CTX_SETTLE_S", "0.2")
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    text = SAMPLE if kind == "claude" else SAMPLE.replace(
        'orchestrator: { kind: claude, model: opus, goal: "로그인 모듈" }', "orchestrator: { kind: opencode, model: anthropic/claude-sonnet-5-5 }")
    if policy:
        text = text.replace("    role_update: confirm\n", "    role_update: confirm\n    unattended_policy: " + json.dumps(policy) + "\n", 1)
    ctx = make_ctx(make_project(tmp_path, text))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
        a.prompts.clear()
    # `/exit` (what a restart types) ends the fake agent
    orig = ctx.h.on_prompt.get(ORCH)

    def on_prompt(agent, text):
        if text == "/exit":
            ctx.h.agents.pop(ORCH, None)
            return "idle"
        return orig(agent, text) if orig else "idle"
    ctx.h.on_prompt[ORCH] = on_prompt
    return ctx


def transcript(ctx, rows):
    sid = ctx.h.agent_get(ORCH)["agent_session"]["value"]
    d = Path(__import__("os").environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-p"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def broken_claude(ctx, request="로그인 모듈을 만들어 줘", at=None):
    t = at or time.time() - 30
    transcript(ctx, [row("user", t - 5, request), row("assistant", t - 3, "작업 시작"),
                     row("assistant", t, "Prompt is too long", isApiErrorMessage=True)])


def run(ctx, r, *times):
    out = []
    for t in times:
        out += r.tick(ctx, now=t)
    return out


def events(ctx, kind):
    p = ua.audit_path(ctx.project)
    return [e for e in (json.loads(l) for l in p.read_text().splitlines()) if e["event"] == kind] if p.exists() else []


def first_prompts(ctx):
    return [p for p in (ctx.h.agents[ORCH].prompts if ORCH in ctx.h.agents else [])]


@pytest.fixture
def cl(tmp_path, monkeypatch):
    return build(tmp_path, monkeypatch)


# ------------------------------------------------------------------ the user's last requests
def test_human_texts_claude_skips_hctrl_and_wrappers(cl):
    t = time.time()
    transcript(cl, [row("user", t - 9, "첫 요청"), row("user", t - 8, "[hctrl] '코더'가 재시작됐습니다."),
                    row("user", t - 7, "<task-notification>x</task-notification>"),
                    {"type": "user", "timestamp": iso(t - 6), "message": {"content": [{"type": "tool_result", "content": "x"}]}},
                    row("user", t - 5, "두번째 요청"), row("assistant", t - 4, "네")])
    assert C.human_texts(cl, ORCH) == ["첫 요청", "두번째 요청"]


def test_unreadable_record_is_none(cl):
    assert C.human_texts(cl, ORCH) is None  # no transcript at all
    assert "읽지 못했습니다" in C.quote_requests(None)[0]
    assert "직접 친 글이 없습니다" in C.quote_requests([])[0]


def test_quote_keeps_the_last_three_and_caps_the_total(cl):
    texts = [f"요청{i}" + "가" * 10 for i in range(5)]
    out = C.quote_requests(texts)
    assert "3건" in out[0] and "잘림" in out[0]  # older ones are left out: marked
    assert [o.split("\n")[1][:3] for o in out[1:]] == ["요청2", "요청3", "요청4"]
    big = C.quote_requests(["가" * 3000, "나" * 3000])
    body = "".join(big[1:])
    assert "잘림" in big[0] and len(body.encode()) < C.HUMAN_BYTES + 200 and "나" in body  # the newest comes first in the budget
    small = C.quote_requests(["하나", "둘"])
    assert "잘림" not in small[0] and "2건" in small[0]


def make_db(tmp_path, sid, msgs):
    d = tmp_path / "xdg-data" / "opencode"
    d.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(d / "opencode.db")
    con.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INT, data TEXT)")
    con.execute("CREATE TABLE part (id TEXT, message_id TEXT, data TEXT)")
    for i, (role, text, extra) in enumerate(msgs):
        con.execute("INSERT INTO message VALUES (?,?,?,?)", (f"m{i}", sid, 1000 + i, json.dumps({"role": role})))
        con.execute("INSERT INTO part VALUES (?,?,?)", (f"p{i}", f"m{i}", json.dumps({"type": "text", "text": text, **extra})))
    con.commit()
    con.close()


def test_human_texts_opencode_1x_database(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx = build(tmp_path, monkeypatch, "opencode")
    sid = "ses_abcdefgh12345"
    make_db(tmp_path, sid, [("user", "첫 요청", {}), ("assistant", "답", {}), ("user", "[hctrl] 알림", {}),
                            ("user", "자동 추가", {"synthetic": True}), ("user", "<system-reminder>x", {}), ("user", "마지막 요청", {})])
    real = ctx.h.agent_get
    monkeypatch.setattr(ctx.h, "agent_get", lambda n: {**real(n), "agent_session": {"agent": "opencode", "kind": "id", "value": sid}})
    assert C.human_texts(ctx, ORCH) == ["첫 요청", "마지막 요청"]


def test_human_texts_opencode_2x_service(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx = build(tmp_path, monkeypatch, "opencode")  # started as 1.x (the fake service cannot create a 2.x session), judged as 2.x
    monkeypatch.setattr(ocadapter, "adapter_for", lambda project, binary=None: ocadapter.OpenCodeV2())

    class Svc:
        def request(self, method, path, body=None, **kw):
            assert path == "/api/session/ses_v2/message"
            return {"data": [{"type": "user", "text": "[hctrl] 알림", "time": {"created": 3}},
                             {"type": "assistant", "time": {"created": 2}},
                             {"type": "user", "text": "나중 요청", "time": {"created": 4}},
                             {"type": "user", "content": [{"type": "text", "text": "먼저 요청"}], "time": {"created": 1}}]}
    monkeypatch.setattr(oc2, "current_service", lambda: Svc())
    real = ctx.h.agent_get
    monkeypatch.setattr(ctx.h, "agent_get", lambda n: {**real(n), "agent_session": {"agent": "opencode", "kind": "id", "value": "ses_v2"}})
    assert C.human_texts(ctx, ORCH) == ["먼저 요청", "나중 요청"]


# ------------------------------------------------------------------ the first instruction
def test_prompt_has_requests_work_state_and_no_file_content(cl):
    p = cl.project
    work = p.flow_dir / "work" / "X"
    work.mkdir(parents=True)
    (work / "task.md").write_text("비밀 내용 " * 1000)
    from herdr_ctl.runner import save_run
    import os
    save_run(p, {"id": "j0001", "flow": "send:x1", "status": "running", "current": 0, "created": 1.0, "actor": ORCH, "pid": 2 ** 22 + 5,
                 "steps": [{"out": str(p.root / ".herdr-flow/runs/j0001/step-1.md")}]})
    save_run(p, {"id": "j0002", "flow": "send:x2", "status": "done", "current": 0, "created": 2.0, "actor": ORCH, "steps": [{"out": "/o/step-1.md"}]})
    save_run(p, {"id": "j0003", "flow": "send:y1", "status": "running", "current": 0, "created": 3.0, "actor": "y-orch", "pid": os.getpid(), "steps": []})
    jobs = C.job_lines(p, ORCH)
    assert len(jobs) == 2 and "j0001" in jobs[1] and "hctrl resume j0001" in jobs[1] and "j0002 (send:x2) done" in jobs[0]
    assert "j0003" not in "".join(jobs)
    prompt = C.orch_prompt(["로그인 모듈을 만들어 줘"], C.work_files(p, "X"), jobs, ["q0001 (x1): 삭제해도 될까요?"], [" M a.py"], brief="/b.md")
    assert prompt.startswith("[hctrl] 먼저 /b.md") and "이전 대화 내용은 없습니다" in prompt and "중복으로 보내지 마세요" in prompt
    assert "로그인 모듈을 만들어 줘" in prompt and "task.md" in prompt and "비밀 내용" not in prompt
    assert "hctrl resume j0001" in prompt and "q0001" in prompt and " M a.py" in prompt
    assert len(prompt) < 2500


def test_prompt_says_so_when_there_is_nothing():
    prompt = C.orch_prompt(None, [], [], [], [])
    for s in ("읽지 못했습니다", "파일이 없습니다", "job/run이 없습니다", "질문이 없습니다", "git 변경이 없거나"):
        assert s in prompt


# ------------------------------------------------------------------ the watcher
def test_claude_orchestrator_is_restarted_once_and_told_what_it_was_doing(cl):
    broken_claude(cl)
    t = time.time()
    r = O.OrchResumer(cl.project, cl.h)
    said = run(cl, r, t)
    assert any("context 한도로 새 대화로 재시작됨" in s for s in said)
    [e] = events(cl, "orch_ctx_restart")
    assert e["agent"] == ORCH and e["role"] == "orchestrator" and e["request"] and "Prompt is too long" in e["reason"]
    assert any("재시작" in str(n) and "context 한도로 새 대화로 재시작됨" in str(n) for n in cl.h.notifications)
    [first] = first_prompts(cl)  # the new conversation's only input
    assert "로그인 모듈을 만들어 줘" in first and "이전 대화 내용은 없습니다" in first
    assert O.ORCH_RESUME_TEXT not in first
    assert not any(c[0] == "agent_prompt" and c[1] == ORCH and c[2] == O.ORCH_RESUME_TEXT for c in cl.h.calls)  # never "continue"
    # a lock is neither kept nor needed afterwards
    from herdr_ctl.state import lock_holder
    assert lock_holder(cl.project, ORCH) is None


def test_no_continue_text_for_the_judged_error_even_before_it_is_settled(cl):
    """A fresh overflow (not yet settled) is held: neither restarted nor resumed."""
    t = time.time()
    transcript(cl, [row("user", t - 5, "x"), row("assistant", t, "Prompt is too long", isApiErrorMessage=True)])
    r = O.OrchResumer(cl.project, cl.h)
    assert run(cl, r, t + 0.01, t + 0.02) == [] and not first_prompts(cl) and not events(cl, "orch_ctx_restart")


def test_same_request_is_not_restarted_twice_even_by_a_new_watcher(cl):
    broken_claude(cl)
    t = time.time()
    run(cl, O.OrchResumer(cl.project, cl.h), t)
    # the new conversation broke again with the same last human text (a conversation record that still holds it)
    for a in cl.h.agents.values():
        a.status = "idle"
    broken_claude(cl, at=time.time() + 0.0)
    cl.h.notifications.clear()
    r2 = O.OrchResumer(cl.project, cl.h)
    r2.t0 = time.time() - 60
    r2.ctxg.t0 = r2.t0
    said = run(cl, r2, time.time() + 1, time.time() + 2)
    assert len(events(cl, "orch_ctx_restart")) == 1
    [g] = events(cl, "orch_ctx_giveup")
    assert g["agent"] == ORCH and g["policy"] is True
    assert sum("새 대화에서도 context 한도 초과" in s for s in said) == 1  # told once, not every tick
    assert any("context 한도" in str(n) for n in cl.h.notifications)


def test_a_new_conversation_that_breaks_before_anyone_typed_is_given_up_on(cl):
    broken_claude(cl)
    r = O.OrchResumer(cl.project, cl.h)
    t = time.time()
    run(cl, r, t)
    for a in cl.h.agents.values():
        a.status = "idle"
    t2 = time.time() + 1
    transcript(cl, [row("user", t2, "[hctrl] 안내"), row("assistant", t2 + 0.01, "Request too large", isApiErrorMessage=True)])
    time.sleep(0.3)
    run(cl, r, time.time() + 1, time.time() + 2)
    assert len(events(cl, "orch_ctx_restart")) == 1 and len(events(cl, "orch_ctx_giveup")) == 1
    assert len(first_prompts(cl)) == 1  # no second restart, nothing typed


def test_a_new_request_in_the_new_conversation_may_restart_again(cl):
    broken_claude(cl)
    r = O.OrchResumer(cl.project, cl.h)
    run(cl, r, time.time())
    for a in cl.h.agents.values():
        a.status = "idle"
    t2 = time.time()
    transcript(cl, [row("user", t2, "전혀 다른 새 요청"), row("assistant", t2 + 0.01, "Prompt is too long", isApiErrorMessage=True)])
    time.sleep(0.3)
    run(cl, r, time.time() + 1)
    assert len(events(cl, "orch_ctx_restart")) == 2 and not events(cl, "orch_ctx_giveup")


def test_policy_off_only_tells(tmp_path, monkeypatch):
    ctx = build(tmp_path, monkeypatch, llm_context_restart=False)
    broken_claude(ctx)
    r = O.OrchResumer(ctx.project, ctx.h)
    said = run(ctx, r, time.time(), time.time() + 1)
    assert not events(ctx, "orch_ctx_restart") and not first_prompts(ctx)
    [g] = events(ctx, "orch_ctx_giveup")
    assert g["policy"] is False and sum("llm_context_restart: false" in s for s in said) == 1
    assert any("context 한도" in str(n) for n in ctx.h.notifications)


def test_a_draft_in_the_input_box_holds_the_restart(cl):
    broken_claude(cl)
    cl.h._pane(cl.h.agents[ORCH].pane_id).output = "─" * 30 + "\n❯ 쓰는 중\n" + "─" * 30 + "\n"
    r = O.OrchResumer(cl.project, cl.h)
    run(cl, r, time.time(), time.time() + 1)
    assert not events(cl, "orch_ctx_restart") and any("보류" in str(n) for n in cl.h.notifications)


def test_an_ordinary_error_is_still_resumed(cl):
    """529 on the screen: nothing to do with the context limit: the old retry path runs."""
    t = time.time()
    transcript(cl, [row("user", t - 5, "x"), row("assistant", t - 1, "ok")])
    cl.h._pane(cl.h.agents[ORCH].pane_id).output = ("● API Error: 529 Overloaded. try again\n\n✻ Worked for 5s\n\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n")
    r = O.OrchResumer(cl.project, cl.h)
    run(cl, r, 100, 104, 115)
    assert any(p == O.ORCH_RESUME_TEXT for p in cl.h.agents[ORCH].prompts) and not events(cl, "orch_ctx_restart")


# ------------------------------------------------------------------ opencode orchestrators
def write_rec(ctx, *evs, ad=None):
    ad = ad or ocadapter.OpenCodeV1()
    write_json(ad.llm_path(ctx.project, ORCH), {"events": list(evs)})


def test_opencode_1x_orchestrator_with_the_plugins_final_marker(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx = build(tmp_path, monkeypatch, "opencode")
    sid = "ses_abcdefgh12345"
    make_db(tmp_path, sid, [("user", "배포 스크립트 고쳐줘", {})])
    real = ctx.h.agent_get
    monkeypatch.setattr(ctx.h, "agent_get", lambda n: {**real(n), "agent_session": {"agent": "opencode", "kind": "id", "value": sid}} if n == ORCH else real(n))
    write_rec(ctx, ov(time.time() - 5, final=True, compaction=True))
    r = O.OrchResumer(ctx.project, ctx.h)
    run(ctx, r, time.time())
    [e] = events(ctx, "orch_ctx_restart")
    assert e["agent"] == ORCH and "compaction도 실패" in e["reason"]
    [first] = first_prompts(ctx)
    assert "배포 스크립트 고쳐줘" in first
    # the new conversation's record is the old one's no more
    assert not ocadapter.OpenCodeV1().llm_path(ctx.project, ORCH).exists()


def test_opencode_2x_orchestrator_final_failure(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx = build(tmp_path, monkeypatch, "opencode")
    ad = ocadapter.OpenCodeV2()
    monkeypatch.setattr(ocadapter, "adapter_for", lambda project, binary=None: ad)
    write_rec(ctx, {"type": "error", "ts": time.time() - 5, "name": "provider.invalid-request", "statusCode": 400, "isRetryable": False,
                    "final": True, "message": "prompt is too long: 6858 tokens > 5000 maximum"}, ad=ad)
    monkeypatch.setattr(W, "restart", lambda c, name, **kw: f"{name}: 재시작 완료")  # the fake service cannot create a session
    r = O.OrchResumer(ctx.project, ctx.h)
    run(ctx, r, time.time())
    [e] = events(ctx, "orch_ctx_restart")
    assert "opencode 2.x" in e["reason"]


def test_opencode_orchestrator_that_recovered_is_left_alone(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx = build(tmp_path, monkeypatch, "opencode")
    now = time.time()
    write_rec(ctx, ov(now - 5), {"type": "done", "ts": now - 2})
    run(ctx, O.OrchResumer(ctx.project, ctx.h), now, now + 1)
    assert not events(ctx, "orch_ctx_restart")


def test_a_failed_restart_is_told_once(cl, monkeypatch):
    broken_claude(cl)
    monkeypatch.setattr(W, "restart", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("창이 없습니다")))
    r = O.OrchResumer(cl.project, cl.h)
    said = run(cl, r, time.time(), time.time() + 1, time.time() + 2)
    assert len(events(cl, "orch_ctx_giveup")) == 1 and sum("재시작하지 못했습니다" in s for s in said) == 1


# ------------------------------------------------------------------ nothing goes to a broken orchestrator meanwhile
def test_a_work_agents_restart_notice_is_not_sent_to_a_broken_orchestrator(cl):
    broken_claude(cl)
    time.sleep(0.3)
    cl.h.agents[ORCH].prompts.clear()
    W._tell_orchestrator(cl, cl.cfg.member("x1"), "[hctrl] 'x1'가 재시작됐습니다")
    assert not cl.h.agents[ORCH].prompts and any("전달 못 함" in str(n) for n in cl.h.notifications)
    transcript(cl, [row("user", time.time() - 3, "ok"), row("assistant", time.time() - 1, "정상")])  # healthy: delivered
    W._tell_orchestrator(cl, cl.cfg.member("x1"), "[hctrl] 'x1'가 재시작됐습니다")
    assert cl.h.agents[ORCH].prompts == ["[hctrl] 'x1'가 재시작됐습니다"]


def test_hctrl_ask_refuses_a_broken_orchestrator(cl):
    from herdr_ctl import orchestrator as orch
    broken_claude(cl)
    time.sleep(0.3)
    with pytest.raises(RuntimeError, match="context 한도"):
        orch.ask(cl, "X", "새 일")
    assert not cl.h.agents[ORCH].prompts



def test_a_pasted_wrapper_does_not_make_hctrls_own_prompt_the_users(cl):
    """Measured live (claude 2.1.316): a long multi-line input comes back in the transcript as <pasted_content id=..>...</..>;
    hctrl's own restart prompt looked like the user's request that way (and a long request of the user kept its wrapper)."""
    t = time.time()
    own = "<pasted_content id=\"f3f9\">\n[hctrl] 이전 대화가 context 한도를 넘어 새 대화로 다시 시작했습니다.\n\n작업\n</pasted_content id=\"f3f9\">"
    mine = "<pasted_content id=\"a1\">\n여러 줄\n사용자 요청\n</pasted_content id=\"a1\">"
    transcript(cl, [row("user", t - 9, mine), row("user", t - 5, own)])
    assert C.human_texts(cl, ORCH) == ["여러 줄\n사용자 요청"]
    from herdr_ctl.orchestrator import _typed_by_user
    assert not _typed_by_user(own) and _typed_by_user(mine) and not _typed_by_user("<task-notification>x</task-notification>")


def test_claudes_own_compaction_summary_is_not_a_request(cl):
    """Measured live (2.1.316): after a compaction the transcript holds the summary as a user row (isCompactSummary)."""
    t = time.time()
    transcript(cl, [row("user", t - 9, "진짜 요청"),
                    row("user", t - 8, "This session is being continued from a previous conversation that ran out of context.", isCompactSummary=True)])
    assert C.human_texts(cl, ORCH) == ["진짜 요청"]
