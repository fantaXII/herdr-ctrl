"""An Esc while opencode waits to retry leaves nothing on screen and no error: the record says `interrupted`, and nothing is resumed."""
import json
import shutil
import subprocess
import time

import pytest

from herdr_ctl import oc2bridge, ocadapter as oa, orchresume as O, runner as runner_mod
from herdr_ctl.up import fingerprint, opencode_config_path, up
from conftest import make_ctx, make_project
from test_llm_blocked import audit, make as make_oc, run_one as run_oc, typed
from test_oc2bridge import drive, env  # noqa: F401
from test_ocadapter import CFG, fake_opencode, live, write_record  # noqa: F401
from test_orch_resume import ORCH, err, real, resumed, run, skips  # noqa: F401

PLAIN = CFG.replace("    orchestrator: { kind: claude, model: opus }\n", "").replace("@MODE@", "off").replace(
    '    unattended_policy: { answer_timeout: 30s, deny: ["git push"] }\n', "")


def plain(tmp_path):
    """A tab without an orchestrator."""
    ctx = make_ctx(make_project(tmp_path, PLAIN.replace("    unattended: off\n", ""), name="projP"))
    up(ctx, start_watch=False)
    return ctx


# --------------------------------------------------------------- 1.x plugins
def events(path, script):
    if shutil.which("node") is None:
        pytest.skip("node가 없습니다")
    js = """
    const hooks = await (await import(process.argv[1])).default.server({});
    const ev = (type, properties) => hooks.event({ event: { type, properties } });
    const s = "ses_1";
    const answer = (extra) => ev("message.updated", { info: { role: "assistant", sessionID: s, ...extra } });
    const retry = () => ev("session.status", { sessionID: s, status: { type: "retry", attempt: 1, message: "503" } });
    const idle = async () => { await ev("session.status", { sessionID: s, status: { type: "idle" } }); await ev("session.idle", { sessionID: s }); };
    """ + script
    r = subprocess.run(["node", "--input-type=module", "-e", js, str(path)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def types(ctx, name):
    p = oa.OpenCodeV1().llm_path(ctx.project, name)
    return [e["type"] for e in json.loads(p.read_text())["events"]] if p.exists() else []


@pytest.mark.parametrize("script,want", [
    ("await answer({}); await retry(); await answer({ time: { completed: 1 } }); await idle();", ["retry", "interrupted"]),
    ("await retry(); await answer({ finish: 'stop' }); await idle();", ["retry", "done"]),  # the retry worked
    ("await answer({}); await retry(); await ev('session.error', { sessionID: s, error: { name: 'APIError', data: {} } }); await idle();",
     ["retry", "error"]),  # it gave up
    ("await answer({}); await idle();", []),  # no retry: not this case
    ("await retry(); await answer({ finish: 'stop' }); await idle(); await answer({}); await idle();", ["retry", "done"]),  # an older turn's retry
])
def test_the_plugin_tells_a_stop_during_a_retry(tmp_path, fake_opencode, script, want):  # noqa: F811
    ctx = plain(tmp_path)
    events(oa.OpenCodeV1().record_plugin_path(ctx.project, ctx.cfg.member("o1")), script)
    assert types(ctx, "o1") == want


def test_the_unattended_plugin_records_it_too(tmp_path, fake_opencode):  # noqa: F811
    ctx = live(tmp_path, "off")
    events(oa.OpenCodeV1().plugin_path(ctx.project, ctx.cfg.member("o1")), "await answer({}); await retry(); await idle();")
    assert types(ctx, "o1") == ["retry", "interrupted"]


def test_a_tab_without_an_orchestrator_gets_the_record_only_plugin(tmp_path, fake_opencode):  # noqa: F811
    ctx = plain(tmp_path)
    ad, m = oa.OpenCodeV1(), ctx.cfg.member("o1")
    path = ad.record_plugin_path(ctx.project, m)
    cfg = json.loads(opencode_config_path(ctx.project, m).read_text())
    assert cfg["plugin"] == [f"file://{path}"] and "permission" not in cfg
    src = path.read_text()
    assert "permission.asked" not in src and "Bun.spawn" not in src and "tool.execute" not in src  # it answers nothing
    assert not ad.handles(ctx, m) and not oa.unattended_capable(ctx, m)  # requests stay with the user, as before
    assert fingerprint(ctx.project, m)["oc"] == oa.ADAPTER_VERSION == 4  # a running agent restarts once to load it
    events(path, "await ev('permission.asked', { id: 'p', sessionID: s });")
    assert types(ctx, "o1") == []


# --------------------------------------------------------------- reading the record
def rec_events(now, *tail):
    return [{"ts": now, "type": "error", "name": "APIError", "message": "Overloaded", "statusCode": 429, "isRetryable": True},
            {"ts": now, "type": "retry", "attempt": 1}, *tail]


def test_nothing_before_a_stop_is_resumable(tmp_path, fake_opencode):  # noqa: F811
    ctx = live(tmp_path)
    ad, now = oa.OpenCodeV1(), time.time()
    write_record(ctx, rec_events(now))
    assert ad.llm_status(ctx.project, "o1", 0) and not ad.interrupted(ctx.project, "o1", 0)
    write_record(ctx, rec_events(now, {"ts": now, "type": "interrupted"}))
    assert ad.llm_status(ctx.project, "o1", 0) is None and ad.interrupted(ctx.project, "o1", 0)
    write_record(ctx, rec_events(now, {"ts": now, "type": "interrupted"}, *rec_events(now + 1)))  # a later failure is new
    assert ad.llm_status(ctx.project, "o1", 0) and not ad.interrupted(ctx.project, "o1", 0)
    assert not ad.interrupted(ctx.project, "o1", now + 60)


@pytest.mark.parametrize("state", ["done", "blocked"])
def test_runner_does_not_resume_a_stop_during_a_retry(tmp_path, monkeypatch, fake_opencode, state):  # noqa: F811
    monkeypatch.delenv("HC_NORESULT_MAX")
    for k, v in (("HC_LLM_RETRY_S", "0.05"), ("HC_SETTLE_S", "0"), ("HC_STALE_BLOCKED_S", "0.2")):
        monkeypatch.setenv(k, v)
    ctx, _ = make_oc(tmp_path, monkeypatch, fake_opencode, 1, "off")
    ctx.cfg.flows["one"].steps[0].timeout_s = 20
    ctx.cfg.flows["one"].steps[0].max_retries = 2

    def cb(agent, text):
        write_record(ctx, rec_events(time.time(), {"ts": time.time(), "type": "interrupted"}))
        ctx.h._pane(agent.pane_id).output += "  ┃  Build · m fake\n  tab agents  ctrl+p commands\n"  # no `interrupted` here
        return state
    ctx.h.on_prompt["o1"] = cb
    rec = run_oc(ctx)
    assert rec["status"] == "failed" and runner_mod.ABORTED_MSG in rec["steps"][0]["error"], rec
    assert len(ctx.h.agents["o1"].prompts) == 1 and not typed(ctx)
    assert not [r for r in audit(ctx) if r["event"] in ("noresult_resume", "llm_resume")]


@pytest.mark.parametrize("failure", [err, lambda ts: {"ts": ts, "type": "retry", "attempt": 1, "message": "503"}])
def test_orchestrator_stopped_during_a_retry_is_not_resumed_and_logged_once(real, failure):  # noqa: F811
    ctx, write = real
    t = time.time()
    write(failure(t - 30), {"ts": t - 20, "type": "interrupted"})
    r = O.OrchResumer(ctx.project, ctx.h)
    assert run(ctx, r, t, t + 11, t + 30) == [] and not resumed(ctx)
    row, = skips(ctx)
    assert row["reason"] == "aborted" and row["agent"] == ORCH and row["previous"]


def test_a_plain_stop_is_not_worth_a_log_line(real):  # noqa: F811
    ctx, write = real
    t = time.time()
    write({"ts": t - 20, "type": "interrupted"})
    run(ctx, O.OrchResumer(ctx.project, ctx.h), t, t + 11)
    assert not skips(ctx) and not resumed(ctx)


# --------------------------------------------------------------- 2.x bridge
def stop(sid, reason="user"):
    return {"type": "session.execution.interrupted", "data": {"sessionID": sid, "reason": reason}}


def test_the_bridge_records_the_users_stop(env):  # noqa: F811
    ad = oa.OpenCodeV2()
    fail = {"type": "session.retry.scheduled", "data": {"sessionID": "ses_w1", "error": {"type": "provider.internal", "status": 503}}}
    drive(env, [fail, stop("ses_w2", "shutdown"), stop("ses_nobody"), stop("ses_w1")])
    ev = json.loads(ad.llm_path(env.project, "w1").read_text())["events"]
    assert [e["type"] for e in ev] == ["retry", "interrupted"] and ad.interrupted(env.project, "w1", 0)
    assert not ad.llm_path(env.project, "w2").exists()  # only the user's own stop
    assert "session.execution.interrupted" in oc2bridge.EVENT_TYPES


def test_the_bridge_looks_after_agents_without_an_orchestrator(tmp_path, monkeypatch):
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "2.4.3", "major": 2})
    ctx = make_ctx(make_project(tmp_path, PLAIN.replace("    unattended: off\n", ""), name="projQ"))
    from herdr_ctl.up import update_sessions
    update_sessions(ctx.project, lambda r: r.update({"o1": {"agent": "opencode", "id": "ses_o1"}}))
    assert oc2bridge.wanted(ctx.project, ctx.cfg)
    assert oc2bridge.llm_session_map(ctx.project, ctx.cfg) == {"ses_o1": "o1"}
    assert oc2bridge.session_map(ctx.project, ctx.cfg) == {"ses_o1": "o1"}  # their dangerous calls are judged
