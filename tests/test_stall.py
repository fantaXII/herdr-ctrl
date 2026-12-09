"""Turns that stop being a turn (docs/opencode-stall-probe.md 6): the 1.x loop of `unknown` steps, a turn that only
thought, and 2.x giving up on a broken stream."""
import json
import time

import pytest

from herdr_ctl import oc2bridge, ocadapter as oa, orchresume as O, runner as runner_mod
from herdr_ctl.progress import screen_digest
from test_interrupted import events, plain
from test_llm_blocked import audit, make as make_oc, run_one as run_oc
from test_oc2bridge import drive, env, orch_env  # noqa: F401
from test_ocadapter import fake_opencode, live, oo_ctx, write_record  # noqa: F401
from test_orch_resume import ORCH, err, real, resumed, run, skips  # noqa: F401

# one finished step of the 1.x loop, a client whose abort is written to a file next to the record
STEP = """
const fs = await import("node:fs");
let n = 0;
const calls = [];
const part = (id, type, extra) => ev("message.part.updated", { part: { messageID: id, sessionID: s, type, ...extra } });
const step = async (finish, kind = "reasoning") => {
  const id = "msg_" + (++n);
  await answer({ id });
  await part(id, kind, { text: "x" });
  await answer({ id, finish });
  await answer({ id, finish, time: { completed: 1 } });  // updated again: counted once
};
const busy = () => ev("session.status", { sessionID: s, status: { type: "busy" } });
const aborted = () => ev("session.error", { sessionID: s, error: { name: "MessageAbortedError", data: {} } });
"""
WITH_CLIENT = """
const h2 = await (await import(process.argv[1])).default.server({ client: { session: { abort: async (o) => { calls.push(o.path.id); return {}; } } } });
Object.assign(hooks, h2);
"""


def js(path, script, aborts):
    events(path, STEP + WITH_CLIENT + script + f"if (calls.length !== {aborts}) throw new Error('aborts: ' + calls.length);")


def record(ctx, name="o1"):
    p = oa.OpenCodeV1().llm_path(ctx.project, name)
    return [(e["type"], e.get("name")) for e in json.loads(p.read_text())["events"]] if p.exists() else []


def record_plugin(ctx):
    return oa.OpenCodeV1().record_plugin_path(ctx.project, ctx.cfg.member("o1"))


STALL = ("stall", "unknown-finish")


@pytest.mark.parametrize("script,aborts,want", [
    ("await step('unknown'); await step('unknown');", 0, []),
    ("await step('unknown'); await step('unknown'); await step('unknown');", 1, [STALL]),
    ("await step('unknown'); await step('unknown'); await step('tool-calls'); await step('unknown'); await step('unknown');", 0, []),
    ("await step('unknown'); await step('unknown'); await step('unknown', 'tool'); await step('unknown'); await step('unknown');", 0, []),
    ("await step('unknown'); await step('unknown'); await idle(); await step('unknown'); await step('unknown');", 0, []),  # per turn
    # our own abort leaves no record, whenever its error arrives; the next turn's abort is the user's
    ("for (let i = 0; i < 3; i++) await step('unknown'); await busy(); await aborted(); await idle(); await idle();", 1, [STALL]),
    ("for (let i = 0; i < 3; i++) await step('unknown'); await aborted(); await idle(); await busy(); await aborted();", 1,
     [STALL, ("error", "MessageAbortedError")]),
])
def test_the_plugin_cuts_a_loop_of_unknown_steps(tmp_path, fake_opencode, script, aborts, want):  # noqa: F811
    ctx = plain(tmp_path)
    js(record_plugin(ctx), script, aborts)
    assert record(ctx) == want


def test_a_failed_abort_leaves_the_users_own_abort_visible(tmp_path, fake_opencode):  # noqa: F811
    ctx = plain(tmp_path)
    events(record_plugin(ctx), STEP + """
    const h2 = await (await import(process.argv[1])).default.server({ client: { session: { abort: async () => ({ error: "no" }) } } });
    Object.assign(hooks, h2);
    for (let i = 0; i < 3; i++) await step('unknown');
    await new Promise((r) => setTimeout(r, 20));
    await aborted();
    """)
    assert record(ctx) == [STALL, ("error", "MessageAbortedError")]


def test_a_sub_agents_loop_is_cut_without_a_record(tmp_path, fake_opencode):  # noqa: F811
    ctx = plain(tmp_path)
    js(record_plugin(ctx), """
    await ev("session.created", { info: { id: s, parentID: "ses_parent" } });
    for (let i = 0; i < 3; i++) await step('unknown');
    await aborted();
    """, 1)
    assert record(ctx) == []


THOUGHT = ("stall", "reasoning-only")
DONE = ("done", None)


@pytest.mark.parametrize("script,want", [
    ("await step('stop'); await idle();", [THOUGHT]),  # idle is announced twice: recorded once
    ("await step('length'); await idle();", [THOUGHT]),  # cut off by the output limit while thinking
    ("await step('stop', 'text'); await idle();", [DONE]),
    ("await step('stop', 'tool'); await idle();", [DONE]),
    ("await step('tool-calls'); await idle();", [DONE]),
    ("await ev('session.created', { info: { id: s, parentID: 'p' } }); await step('stop'); await idle();", []),
])
def test_the_orchestrator_plugin_records_a_turn_that_only_thought(tmp_path, fake_opencode, script, want):  # noqa: F811
    ctx = oo_ctx(tmp_path)
    path = ctx.project.secure_dir / "opencode" / "x-orch-plugin.js"
    js(path, script, 0)
    assert record(ctx, "x-orch") == want


def test_work_agents_get_no_think_stall(tmp_path, fake_opencode):  # noqa: F811
    ctx = plain(tmp_path)
    js(record_plugin(ctx), "await step('stop'); await idle();", 0)
    assert record(ctx) == []


# --------------------------------------------------------------- `done`: a turn that ended normally
APIERR = ("error", "APIError")
FAIL = "await ev('session.error', { sessionID: s, error: { name: 'APIError', data: {} } });"


@pytest.mark.parametrize("script,want", [
    ("await step('stop', 'text'); await idle(); await idle();", [DONE]),  # once, however often idle is announced
    ("await step('stop', 'text'); await idle(); await busy(); await step('stop', 'text'); await idle();", [DONE, DONE]),
    ("await step('length', 'text'); await idle();", [DONE]),
    ("await step('unknown', 'text'); await idle();", []),
    ("await step('error', 'text'); await idle();", []),
    ("await answer({ id: 'm', finish: 'stop', error: { name: 'APIError' } }); await idle();", []),
    ("await answer({ id: 'm' }); await idle();", []),  # not finished
    # the turn failed before it had an answer of its own: the finished one before it says nothing about this turn
    ("await step('tool-calls'); await busy(); " + FAIL + " await idle();", [APIERR]),
    ("await step('stop', 'text'); await idle(); await busy(); " + FAIL + " await idle();", [DONE, APIERR]),
    ("await busy(); " + FAIL + " await idle(); await busy(); await step('stop', 'text'); await idle();", [APIERR, DONE]),
    ("await step('tool-calls'); await aborted(); await idle();", [("error", "MessageAbortedError")]),  # the user's Esc
])
def test_the_plugin_records_done_only_for_a_turn_that_ended_normally(tmp_path, fake_opencode, script, want):  # noqa: F811
    ctx = plain(tmp_path)
    js(record_plugin(ctx), script, 0)
    assert record(ctx) == want


def test_a_done_record_leaves_the_reading_of_failures_alone(tmp_path, fake_opencode):  # noqa: F811
    ctx = live(tmp_path)
    ad, now = oa.OpenCodeV1(), time.time()
    done = {"ts": now, "type": "done"}
    assert ad.done_ts(ctx.project, "o1", 0) is None
    write_record(ctx, [done, err(now + 1)])
    assert ad.llm_status(ctx.project, "o1", 0)[0] == "retry" and ad.last_error_ts(ctx.project, "o1", 0) == now + 1
    assert ad.done_ts(ctx.project, "o1", now) == now and ad.done_ts(ctx.project, "o1", now + 0.5) is None
    write_record(ctx, [thought(now - 1), done])  # it went on after only thinking: that stall is over
    assert ad.think_stall(ctx.project, "o1", 0) is None and ad.llm_status(ctx.project, "o1", 0) is None
    assert ad.last_error_ts(ctx.project, "o1", 0) == now - 1


# --------------------------------------------------------------- 2.x
def msg(created, finish="stop", *kinds):
    return {"id": f"msg_{created}", "type": "assistant", "time": {"created": created}, "finish": finish,
            "content": [{"type": k, "text": "x"} for k in kinds]}


def succeeded(sid):
    return {"type": "session.execution.succeeded", "data": {"sessionID": sid}}


@pytest.mark.parametrize("messages,stalled", [
    ([msg(2, "stop", "reasoning"), msg(1, "stop", "text")], True),  # the newest by time, whatever the order
    ([msg(2, "stop", "reasoning", "text"), msg(1, "stop", "reasoning")], False),
    ([msg(2, "stop", "reasoning", "tool")], False),
    ([msg(2, "tool-calls", "reasoning")], False),
    ([msg(2, "stop")], False),
    ([msg(2, "length", "reasoning")], True),  # cut off by the output limit while thinking: the same stall
    ([msg(2, "length", "reasoning", "text")], False),  # an answer cut off is still `done` (out of scope)
])
def test_the_bridge_reads_the_orchestrators_last_message(env, messages, stalled):  # noqa: F811
    ad = orch_env(env)
    asked = []
    real_request = env.bridge.svc.request

    def request(method, path, *a, **k):
        if path.endswith("/message"):
            asked.append(path)
            return {"data": messages, "cursor": {}}
        return real_request(method, path, *a, **k)
    env.bridge.svc.request = request
    cfg = env.bridge.load()
    env.bridge.feed(succeeded("ses_orch"), cfg)
    env.bridge.feed(succeeded("ses_w1"), cfg)  # a work agent: not even read
    assert asked == ["/api/session/ses_orch/message"]
    assert (ad.think_stall(env.project, "x-orch", 0) is not None) is stalled
    assert (ad.done_ts(env.project, "x-orch", 0) is not None) is not stalled
    assert ad.done_ts(env.project, "w1", 0) is None
    assert ad.llm_status(env.project, "x-orch", 0) is None
    assert "session.execution.succeeded" in oc2bridge.EVENT_TYPES


@pytest.mark.parametrize("kind", ["provider.invalid-output", "provider.transport"])
def test_a_broken_stream_given_up_by_2x_is_resumable_a_retried_step_is_not(env, kind):  # noqa: F811
    ad = oa.OpenCodeV2()
    e = {"type": kind, "message": "broke off", "status": 200}
    drive(env, [{"type": "session.step.failed", "data": {"sessionID": "ses_w1", "error": e}}])
    assert ad.llm_status(env.project, "w1", 0) is None  # opencode may still get through
    drive(env, [{"type": "session.execution.failed", "data": {"sessionID": "ses_w1", "error": e}}])
    assert ad.llm_status(env.project, "w1", 0) == ("retry", f"{kind} 200 broke off")
    drive(env, [{"type": "session.execution.failed", "data": {"sessionID": "ses_w2", "error": {"type": "provider.invalid-request", "status": 400}}}])
    assert ad.llm_status(env.project, "w2", 0) is None


# --------------------------------------------------------------- reading the record
def test_what_each_stall_means(tmp_path, fake_opencode):  # noqa: F811
    ctx = live(tmp_path)
    ad, now = oa.OpenCodeV1(), time.time()
    write_record(ctx, [{"ts": now, "type": "stall", "name": "unknown-finish", "message": "m"}])
    assert ad.llm_status(ctx.project, "o1", 0)[0] == "retry" and ad.own_abort(ctx.project, "o1", 0)
    assert ad.last_error_ts(ctx.project, "o1", 0) == now and not ad.interrupted(ctx.project, "o1", 0)
    write_record(ctx, [err(now - 1), {"ts": now, "type": "stall", "name": "reasoning-only"}])
    assert ad.llm_status(ctx.project, "o1", 0) is None and ad.think_stall(ctx.project, "o1", 0) == now
    assert not ad.own_abort(ctx.project, "o1", 0)


SCREEN = "     ▣  Build · m · interrupted\n\n  ┃\n  ┃  Build · m fake\n   tab agents  ctrl+p commands\n"


def test_runner_resumes_a_cut_loop_although_the_screen_says_interrupted(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    ctx, _ = make_oc(tmp_path, monkeypatch, fake_opencode, 1, "off")
    out = []

    def cb(agent, text):
        from conftest import OUT_RE
        out.append(text)
        if len(out) == 1:
            write_record(ctx, [{"ts": time.time(), "type": "stall", "name": "unknown-finish", "message": "m"}])
            ctx.h._pane(agent.pane_id).output += SCREEN
        else:
            from pathlib import Path
            Path(OUT_RE.search(out[0]).group(1)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = cb
    rec = run_oc(ctx)
    assert rec["status"] == "done" and len(out) == 2 and "LLM 오류" in out[1], rec
    assert [r["event"] for r in audit(ctx) if r["event"].endswith(("retry", "resume"))] == ["llm_retry"]


def thought(ts):
    return {"ts": ts, "type": "stall", "name": "reasoning-only", "message": "생각만 하고 답 없이 끝남"}


def test_orchestrator_is_resumed_after_a_turn_that_only_thought_twice_at_most(real):  # noqa: F811
    ctx, write = real
    r = O.OrchResumer(ctx.project, ctx.h)
    t = time.time()
    for i in range(3):
        at = t + 100 * i
        write(thought(at))
        ctx.h.agents[ORCH].status = "working"
        run(ctx, r, at)
        ctx.h.agents[ORCH].status = "idle"
        said = run(ctx, r, at + 2, at + 14, at + 30)
    assert ctx.h.agents[ORCH].prompts == [O.THINK_RESUME_TEXT] * 2 and not resumed(ctx)
    assert "응답 끊김 반복" in "\n".join(said)


def test_orchestrator_cut_loop_is_resumed_despite_the_interrupted_screen(real):  # noqa: F811
    ctx, write = real
    t = time.time()
    write({"ts": t - 5, "type": "stall", "name": "unknown-finish", "message": "m"})
    ctx.h._pane(ctx.h.agents[ORCH].pane_id).output = SCREEN
    run(ctx, O.OrchResumer(ctx.project, ctx.h), t, t + 11, t + 30)
    assert len(resumed(ctx)) == 1 and not skips(ctx)


def test_1x_thinking_spinner_no_longer_counts_as_progress(monkeypatch):
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "1.19.6", "major": 1})
    a, b = ("  ┃  say hello\n     ⠦ Thinking\n   ⬝⬝⬝⬝⬝⬝⬝⬝  esc interrupt\n", "  ┃  say hello\n     ⠋ Thinking\n   ■⬝⬝⬝⬝⬝⬝⬝  esc interrupt\n")
    assert screen_digest(a, "opencode") == screen_digest(b, "opencode")
