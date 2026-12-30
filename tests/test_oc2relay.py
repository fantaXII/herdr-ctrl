"""opencode 2.x work agents' requests answered in the claude orchestrator's window (oc2bridge + relay)."""
import threading

import pytest
from test_oc2bridge import asked, created, env, form, perm, wait_until  # noqa: F401 - env is a fixture

from herdr_ctl import explicit, ocadapter, relay
from herdr_ctl import unattended as ua
from herdr_ctl.oc2bridge import Bridge


class Hooks:
    """`hctrl _oc-hook` run in a thread of this process instead of a child."""

    def __init__(self, ctx):
        self.ctx = ctx

    def __call__(self, name, payload):
        ctx = self.ctx

        class Proc:
            def communicate(self, text):
                return ocadapter.handle_hook(ctx, name, text), None

            def kill(self):
                pass  # the bridge closes the record, which ends the loop
        return Proc()


@pytest.fixture
def win(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    ctx = env.ctx
    ua.end_interval(ctx, ctx.cfg.tab("X"), "test") if ua.interval_state(ctx, ctx.cfg.tab("X")) else None
    st = ua.read_mode(env.project, "X") or {}
    st["mode"] = "off"
    ua.write_json(ua.mode_path(env.project, "X"), st)
    ctx.state.data.setdefault("applied", {})["x-orch"] = {"relay": True}
    ctx.state.save()
    env.bridge.spawn_hook = Hooks(ctx)
    env.bridge.sleep = lambda s: None
    yield env
    for q in ua.pending(env.project):  # end the waiting loops
        ua.update(env.project, q["id"], lambda c: c.update(status="expired", closed_reason="test"))
    for t in env.bridge.threads:
        t.join(5)


def feed(win, *events):
    for e in events:
        win.bridge.feed(e)


def one(win, n=1):
    wait_until(lambda: len(ua.pending(win.project)) == n)
    return ua.pending(win.project)[-1]


def answer(win, text):
    return relay.take(win.project, "X", text)[0]


def settle(win):
    for t in win.bridge.threads:
        t.join(10)
        assert not t.is_alive()


def test_shell_approval_and_deny_with_reason(win):
    feed(win, asked(perm("a")))
    q = one(win)
    assert q["to"] == "user" and q["request_id"] == "per_a" and q["tool_input"] == {"command": "echo hi"}
    answer(win, f"{q['id']} 1번")
    settle(win)
    feed(win, asked(perm("b", resources=("make lint", "make test"))))
    q2 = one(win)
    assert "make lint\nmake test" == q2["tool_input"]["command"]
    answer(win, f"{q2['id']} 2번: 나중에")
    settle(win)
    assert [b for _, _, b in win.replies] == [{"decision": "once"}, {"decision": "reject", "message": "[hctrl user] 나중에"}]


def test_another_action_and_a_subagents_question(win):
    feed(win, asked(perm("w", action="webfetch", resources=("https://example.invalid",))))
    q = one(win)
    assert q["tool_name"] == "webfetch" and q["to"] == "user"
    win.sessions["ses_child"] = {"parentID": "ses_w1"}
    feed(win, created(form("s", sid="ses_child")))
    q2 = one(win, 2)
    assert q2["agent"] == "w1" and q2["kind"] == "choice"
    answer(win, f"{q2['id']} 2번")
    wait_until(lambda: win.replies)
    assert win.replies[0][2] == {"answer": {"q0": "blue"}} and "ses_child/form/frm_s" in win.replies[0][1]


def test_answered_at_the_screen_first(win):
    feed(win, asked(perm("a")), created(form("f")))
    qs = [q for q in (one(win, 2), *ua.pending(win.project))]
    perm_q = next(q for q in qs if q["kind"] == "permission")
    form_q = next(q for q in qs if q["kind"] == "choice")
    feed(win, {"type": "permission.replied", "data": {"requestID": "per_a", "sessionID": "ses_w1", "reply": "once"}},
         {"type": "form.replied", "data": {"id": "frm_f"}})
    settle(win)
    assert win.replies == []
    for q in (perm_q, form_q):
        assert "w1 창에서 이미 처리" in answer(win, f"{q['id']} 1번")


def test_without_a_bridge_the_request_waits_and_the_next_one_takes_it_up(win, monkeypatch):
    feed(win, asked(perm("a")))
    q = one(win)
    ppid = ocadapter.os.getppid()
    monkeypatch.setattr(ua.os, "getppid", lambda: ppid if threading.current_thread() not in old else 1)
    old = list(win.bridge.threads)
    settle(win)  # the orphaned hook ends without touching the record
    ua.update(win.project, q["id"], lambda c: c.update(hook_pid=999999999, hook_start="0"))
    assert ua.load(win.project, q["id"])["status"] == "pending"
    assert "지금은 전달할 수 없습니다" in answer(win, f"{q['id']} 1번")
    win.pending["permission"]["ses_w1"] = [perm("a")]
    new = Bridge(win.project, spawn_hook=Hooks(win.ctx), sleep=lambda s: None)
    new.svc = win.bridge.svc
    new.pending(new.svc, new.load())
    wait_until(lambda: ua.load(win.project, q["id"])["hook_pid"] != 999999999)
    assert [x["id"] for x in ua.all_questions(win.project)] == [q["id"]]
    answer(win, f"{q['id']} 1번")
    wait_until(lambda: win.replies)
    assert len(win.replies) == 1


def test_gone_while_away_is_closed_on_reconnect(win):
    feed(win, asked(perm("a")))
    q = one(win)
    win.bridge.pending(win.bridge.svc, win.bridge.load())  # nothing is open at the service any more
    settle(win)
    assert ua.load(win.project, q["id"])["status"] == "expired" and win.replies == []


@pytest.mark.parametrize("status,said", [(500, "전달하지 못했습니다. w1 창에서 답해 주세요"),
                                         (404, "w1 창에서 이미 처리됐습니다")])
def test_a_reply_that_does_not_arrive_is_told(win, status, said):
    win.reply_status = status
    feed(win, asked(perm("a")))
    q = one(win)
    answer(win, f"{q['id']} 1번")
    settle(win)
    assert said in (relay.show(win.project, "X") or "")
    assert len(ua.all_questions(win.project)) == 1


def test_the_orchestrator_and_its_auto_on_are_not_carried(win):
    feed(win, asked(perm("o", sid="ses_orch0")))
    settle(win)
    assert ua.all_questions(win.project) == [] and win.replies == []
    assert explicit.granting([]) is None


# ------------------------------------------------------------------ H: how long what was said keeps allowing
NOW = 1_000_000.0


def said(*texts, age=60.0):
    rows = [(NOW - age + i, t) for i, t in enumerate(texts)]
    got = explicit.granting(rows, now=NOW)
    return explicit.requested(got) if got else set()


@pytest.mark.parametrize("texts,want", [
    (("push해 줘",), {"push"}),
    (("push해 줘", "어디까지 됐어?"), {"push"}),
    (("push해 줘", "멈추지 말고 계속해"), {"push"}),
    (("push해 줘", "don't stop"), {"push"}),
    (("push해 줘", "q0001 1번", "h0002 실행", "보류", "1번"), {"push"}),
    (("release까지 해 줘", "좋아, 계속해"), {"deploy"}),
    (("push해 줘", "잠깐 멈춰"), set()),
    (("push해 줘", "그건 취소"), set()),
    (("push해 줘", "stop"), set()),
    (("push해 줘", "하지 마"), set()),
    (("push해 줘", "[Request interrupted by user for tool use]"), set()),
    (("push해 줘", "[Request interrupted by user]", "어디까지 됐어?"), set()),
    (("push는 하지 마",), set()),
    (("push해 줘", "push하면 어떻게 돼?"), set()),
    (("잠깐 멈춰", "이제 push해 줘"), {"push"}),
    (("push해 줘", ""), set()),
    (("어디까지 됐어?",), set()),
])
def test_what_still_allows(texts, want):
    assert said(*texts) == want


def test_it_lasts_two_hours(tmp_path):
    assert said("push해 줘", age=7100) == {"push"}
    assert said("push해 줘", age=7300) == set()
