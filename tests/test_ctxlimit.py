"""A work agent whose conversation the context limit broke is restarted in a new conversation, once per step
(docs/opencode-context-probe.md, docs/context-limit-probe-claude-agy.md)."""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from herdr_ctl import ctxlimit as C
from herdr_ctl import ocadapter as oa
from herdr_ctl import unattended as ua
from herdr_ctl.runner import create_run, execute
from herdr_ctl.state import lock_holder
from herdr_ctl.up import update_sessions
from test_llm_blocked import FakeService, audit, make, result_path, run_one  # noqa: F401
from test_ocadapter import fake_opencode, live, write_record  # noqa: F401


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    monkeypatch.setenv("HC_TYPE_WAIT_S", "1")
    monkeypatch.setenv("HC_CTX_SETTLE_S", "0.3")


def ov(now, **kw):
    return {"type": "error", "ts": now, "name": "ContextOverflowError", "message": "prompt is too long: 13015 tokens > 12000 maximum", **kw}


# ------------------------------------------------------------------ the regex
@pytest.mark.parametrize("text,want", [
    ("prompt is too long: 13015 tokens > 12000 maximum", True),
    ("This model's maximum context length is 12000 tokens. However, your messages resulted in 24346 tokens.", True),
    ("context_length_exceeded", True),
    ("Prompt is too long", True),
    ("Request too large (max 32MB). Accumulated images", True),
    ("Conversation history too large to compact - exceeds model context limit", True),
    ("The compaction request cannot be reduced further without losing the latest exchange or checkpoint", True),
    ("Context limit reached · /compact or /clear to continue", True),
    ("Compaction summary did not match the required template", False),
    ("Compaction produced no summary", False),
    ("Overloaded", False),
    ("rate limit reached for requests", False),
    ("", False), (None, False),
])
def test_overflow_messages(text, want):
    assert C.is_overflow(text) is want


# ------------------------------------------------------------------ opencode 1.x
def test_1x_final_marker_counts_at_once_a_plain_error_waits_and_a_recovery_is_no_error(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    monkeypatch.setenv("HC_CTX_SETTLE_S", "20")
    ctx = live(tmp_path)
    now = time.time()
    # the plugin's final marker (the compaction itself overflowed): at once, whatever herdr shows
    write_record(ctx, [ov(now), ov(now, final=True, compaction=True, message="Conversation history too large to compact")])
    assert "compaction" in C.dead(ctx, "o1", now - 5, "idle", now) and C.dead(ctx, "o1", now - 5, "blocked", now)
    # a loop the plugin cut
    write_record(ctx, [ov(now, final=True, loop=True)])
    assert "무한 반복" in C.dead(ctx, "o1", now - 5, "done", now)
    # no marker: the newest record is an overflow; opencode may still be compacting, so only after CTX_SETTLE_S and when idle
    write_record(ctx, [ov(now)])
    assert C.check(ctx, "o1", now - 5, "idle", now + 1) == (None, pytest.approx(C.settle_s() - 1))
    assert C.dead(ctx, "o1", now - 5, "working", now + 100) is None
    assert C.dead(ctx, "o1", now - 5, "idle", now + 1000)
    # a `done` after it: it recovered by itself (the measured 1.x case: two errors, then done)
    write_record(ctx, [ov(now), ov(now + 1), {"type": "done", "ts": now + 2}])
    assert C.dead(ctx, "o1", now - 5, "idle", now + 1000) is None
    # an older turn's marker is not about this prompt
    write_record(ctx, [ov(now - 100, final=True)])
    assert C.dead(ctx, "o1", now, "idle", now + 1000) is None
    # other errors are not this
    write_record(ctx, [{"type": "error", "ts": now, "name": "APIError", "message": "Overloaded", "statusCode": 529}])
    assert C.dead(ctx, "o1", now - 5, "idle", now + 1000) is None
    # and llm_status stays as it was (no resume of an orchestrator, no LLM-error resume of the agent for it)
    write_record(ctx, [ov(now, final=True)])
    assert oa.OpenCodeV1().llm_status(ctx.project, "o1", now - 5) is None


# ------------------------------------------------------------------ opencode 2.x
@pytest.mark.parametrize("rec,status,want", [
    ({"name": "compaction.failed", "message": "The compaction request cannot be reduced further without losing the latest exchange or checkpoint", "final": True}, "blocked", True),
    ({"name": "provider.invalid-request", "statusCode": 400, "message": "prompt is too long: 6858 tokens > 5000 maximum", "final": True}, "blocked", True),
    ({"name": "provider.invalid-request", "statusCode": 400, "message": "prompt is too long: 6858 tokens > 5000 maximum", "final": True}, "idle", True),
    ({"name": "compaction.failed", "message": "Compaction summary did not match the required template", "final": True}, "blocked", False),
    ({"name": "compaction.failed", "message": "Compaction produced no summary", "final": True}, "blocked", False),
    ({"name": "provider.invalid-request", "statusCode": 400, "message": "messages.0.content: field required", "final": True}, "blocked", False),
    ({"name": "provider.invalid-request", "statusCode": 400, "message": "prompt is too long: 1 tokens > 5 maximum"}, "blocked", False),  # step.failed, not final
    ({"name": "provider.rate-limit", "statusCode": 429, "message": "too many requests", "final": True}, "blocked", False),
])
def test_2x_final_errors(tmp_path, monkeypatch, fake_opencode, rec, status, want):  # noqa: F811
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 2)
    now = time.time()
    write_record(ctx, [{"type": "error", "ts": now, "isRetryable": False, **rec}])
    assert bool(C.dead(ctx, "o1", now - 5, status, now)) is want
    write_record(ctx, [{"type": "error", "ts": now, "isRetryable": False, **rec}, {"type": "done", "ts": now + 1}])
    assert C.dead(ctx, "o1", now - 5, status, now) is None  # it went on


# ------------------------------------------------------------------ claude
def transcript(ctx, rows, name="c1"):
    sid = ctx.h.agent_get(name)["agent_session"]["value"]
    d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-p"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t % 1 * 1000):03d}Z"


def row(kind, t, text, **kw):
    return {"type": kind, "timestamp": iso(t), "message": {"content": [{"type": "text", "text": text}]}, **kw}


def test_claude_transcript(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    monkeypatch.setenv("HC_CTX_SETTLE_S", "20")
    ctx = live(tmp_path)
    now = time.time()
    err = row("assistant", now, "Prompt is too long", isApiErrorMessage=True, error="invalid_request")
    transcript(ctx, [row("user", now - 1, "remember: ..."), err, {"type": "system", "subtype": "turn_duration", "timestamp": iso(now)}])
    assert C.dead(ctx, "c1", now - 5, "idle", now + 5) is None  # not yet: claude may still compact (settle)
    assert C.check(ctx, "c1", now - 5, "idle", now + 5)[1] > 0
    assert "Prompt is too long" in C.dead(ctx, "c1", now - 5, "idle", now + 60)
    assert C.dead(ctx, "c1", now - 5, "done", now + 60)
    assert C.dead(ctx, "c1", now - 5, "working", now + 60) is None
    assert C.dead(ctx, "c1", now + 1, "idle", now + 60) is None  # older than this prompt
    # the 413 wording
    transcript(ctx, [row("assistant", now, "Request too large (max 32MB). Accumulated images", isApiErrorMessage=True)])
    assert C.dead(ctx, "c1", now - 5, "idle", now + 60)
    # a normal answer or a new user prompt after the error: it went on
    transcript(ctx, [err, row("assistant", now + 1, "OK", stop_reason="end_turn")])
    assert C.dead(ctx, "c1", now - 5, "idle", now + 60) is None
    transcript(ctx, [err, row("user", now + 1, "이어서")])
    assert C.dead(ctx, "c1", now - 5, "idle", now + 60) is None
    # another API error (overloaded) is the LLM-error resume's, not this
    transcript(ctx, [row("assistant", now, "API Error: 529 Overloaded", isApiErrorMessage=True)])
    assert C.dead(ctx, "c1", now - 5, "idle", now + 60) is None
    # no transcript at all
    shutil.rmtree(Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects")
    assert C.dead(ctx, "c1", now - 5, "idle", now + 60) is None


def test_agy_and_unknown_kinds_are_never_dead(tmp_path, fake_opencode):  # noqa: F811
    ctx = live(tmp_path)
    assert C.check(ctx, "nobody", 0, "idle") == (None, None)


# ------------------------------------------------------------------ the first instruction
def test_new_conversation_prompt(tmp_path):
    out, prev = tmp_path / "step-1.md", tmp_path / "step-0.md"
    text = C.new_conversation_prompt("작업을 하세요", out, prev, [" M a.py", "?? b.py"], brief="/x/brief.md", safety_note="참고")
    lines = text.splitlines()
    assert lines[0].startswith("[hctrl] 먼저 /x/brief.md")
    assert C.RESTART_NOTICE in text and "이전 대화 내용은 없습니다" in text and "반복하지 마세요" in text
    assert "작업을 하세요" in text and f"쓰세요: {out}" in text and str(prev) in text
    assert " M a.py" in text and "?? b.py" in text and "부분 결과" not in text
    out.write_text("half a result that must not be copied")
    text = C.new_conversation_prompt("작업", out, None, [])
    assert "부분 결과" in text and str(out) in text and "half a result" not in text and "읽지 못했습니다" in text


def test_git_status_is_capped(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git이 없습니다")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for i in range(45):
        (tmp_path / f"f{i}.txt").write_text("x")
    lines = C.git_status_lines(tmp_path)
    assert len(lines) == 41 and lines[-1].startswith("... (외 5줄")
    assert C.git_status_lines(tmp_path / "nowhere") == []


# ------------------------------------------------------------------ the runner
def exits(ctx, name, cb):
    """`/exit` (what a restart types) ends the fake agent; everything else goes to `cb`."""
    def wrapper(agent, text):
        if text == "/exit":
            ctx.h.agents.pop(name, None)
            return "idle"
        return cb(agent, text)
    return wrapper


def broken_then_ok(ctx, n_broken=1, final=True, major=1):
    """o1: the first `n_broken` inputs end with the conversation broken by the context limit (the plugin's final marker, no
    result); the next one (the first instruction of the new conversation) writes the result."""
    seen = []

    def cb(agent, text):
        seen.append(text)
        if len(seen) <= n_broken:
            now = time.time()
            if major == 2:  # the bridge's final error (execution.failed)
                write_record(ctx, [{"type": "error", "ts": now, "name": "provider.invalid-request", "statusCode": 400, "isRetryable": False,
                                    "final": True, "message": "prompt is too long: 6858 tokens > 5000 maximum"}])
            else:
                write_record(ctx, [ov(now, final=final, compaction=True)])
            return "done"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = exits(ctx, "o1", cb)
    return seen


@pytest.mark.parametrize("major", [1, 2])
def test_runner_restarts_in_a_new_conversation_once_and_goes_on(tmp_path, monkeypatch, fake_opencode, major):  # noqa: F811
    ctx, svc = make(tmp_path, monkeypatch, fake_opencode, major)
    seen = broken_then_ok(ctx, major=major)
    calls = []
    import herdr_ctl.watch as W
    real = W.restart

    def spy(c, name, **kw):
        calls.append((name, kw, dict(lock_holder(c.project, name) or {})))
        if major == 2:  # the fake service cannot create a session; the restart itself is the 1.x case's
            return f"{name}: 재시작 완료"
        return real(c, name, **kw)
    monkeypatch.setattr(W, "restart", spy)
    rec = run_one(ctx)
    assert rec["status"] == "done", json.dumps(rec["steps"], ensure_ascii=False)[:1500]
    step = rec["steps"][0]
    assert step["ctx_restarts"] == 1 and "context 한도" in step["ctx_restart_log"][0]["reason"]
    # restart went the --no-handoff way, told nobody, and the run kept the lock (it was the holder during the restart)
    (name, kw, holder), = calls
    assert name == "o1" and kw["handoff"] is False and kw["resume"] is False and kw["tell"] is False
    assert kw["lock_owner"] == rec["id"] and holder["owner"] == rec["id"] and holder["pid"] == os.getpid()
    assert lock_holder(ctx.project, "o1") is None  # released at the end of the step as usual
    # the new conversation's first instruction: notice + the step's own text + the result file
    assert len(seen) == 2 and C.RESTART_NOTICE in seen[1] and "작업." in seen[1] and "git" in seen[1]
    assert seen[1].count("[hctrl] 작업이 끝나면 결과 요약을 이 파일에 쓰세요") == 1
    kinds = [a["event"] for a in audit(ctx) if a.get("event", "").startswith("ctx_")]
    assert kinds == ["ctx_restart"], audit(ctx)
    assert not any("재시작됐습니다" in str(c) for c in ctx.h.calls if c[0] == "agent_prompt" and c[1] != "o1")  # no notice to the orchestrator


def test_runner_gives_up_when_the_new_conversation_overflows_too(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)
    seen = broken_then_ok(ctx, n_broken=5)
    rec = run_one(ctx)
    step = rec["steps"][0]
    assert rec["status"] == "failed" and C.GIVEUP_MSG in step["error"]
    assert step["ctx_restarts"] == 1 and len(seen) == 2  # one restart, then it stopped (no retry of the step either)
    assert [a["event"] for a in audit(ctx) if a.get("event", "").startswith("ctx_")] == ["ctx_restart", "ctx_giveup"]
    assert any("context 한도" in str(n) for n in ctx.h.notifications)
    assert lock_holder(ctx.project, "o1") is None


def test_policy_off_does_not_restart(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)
    ctx.cfg.tab_of("o1").policy["llm_context_restart"] = False
    seen = broken_then_ok(ctx)
    rec = run_one(ctx)
    step = rec["steps"][0]
    assert rec["status"] == "failed" and C.OFF_MSG in step["error"] and "ctx_restarts" not in step
    assert len(seen) == 1
    assert [a["event"] for a in audit(ctx) if a.get("event", "").startswith("ctx_")] == ["ctx_giveup"]


def test_a_recovered_overflow_is_no_restart(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    """opencode reported the overflow and recovered by itself (a `done` follows): the step just ends as ever."""
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)

    def cb(agent, text):
        now = time.time()
        write_record(ctx, [ov(now), ov(now), {"type": "done", "ts": now}])
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = cb
    rec = run_one(ctx)
    assert rec["status"] == "done" and "ctx_restarts" not in rec["steps"][0]


def test_an_unsettled_overflow_waits_and_then_restarts(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    """No final marker: the newest record is an overflow and the agent stays idle for CTX_SETTLE_S -> restart."""
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)
    seen = []

    def cb(agent, text):
        seen.append(text)
        if len(seen) == 1:
            write_record(ctx, [ov(time.time())])
            return "done"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = exits(ctx, "o1", cb)
    t0 = time.time()
    rec = run_one(ctx)
    assert rec["status"] == "done" and rec["steps"][0]["ctx_restarts"] == 1 and len(seen) == 2
    assert time.time() - t0 >= C.settle_s() - 0.1


def test_claude_agent_is_restarted_too(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)
    ctx.cfg.flows["one"].steps[0].agent = "c1"
    seen = []

    def cb(agent, text):
        seen.append(text)
        if len(seen) == 1:
            t = time.time()
            transcript(ctx, [row("user", t - 1, "x"), row("assistant", t, "Prompt is too long", isApiErrorMessage=True)])
            return "done"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["c1"] = exits(ctx, "c1", cb)
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    assert rec["steps"][0]["ctx_restarts"] == 1 and len(seen) == 2 and C.RESTART_NOTICE in seen[1]


def test_restart_with_lock_owner_needs_that_lock(tmp_path, fake_opencode):  # noqa: F811
    from herdr_ctl.watch import restart
    ctx = live(tmp_path)
    with pytest.raises(RuntimeError, match="잠금"):
        restart(ctx, "o1", handoff=False, lock_owner="j9999")


# ------------------------------------------------------------------ the 1.x plugin
def plugin_events(tmp_path, ctx, script):
    if shutil.which("node") is None:
        pytest.skip("node가 없습니다")
    path = oa.OpenCodeV1().record_plugin_path(ctx.project, ctx.cfg.member("o1"))
    js = """
    const hooks = await (await import(process.argv[1])).default.server({ client: { session: { abort: async (a) => { globalThis.aborted = (globalThis.aborted || 0) + 1; } } } });
    const ev = (type, properties) => hooks.event({ event: { type, properties } });
    const s = "ses_1";
    const overflow = () => ev("session.error", { sessionID: s, error: { name: "ContextOverflowError", data: { message: "prompt is too long: 9 tokens" } } });
    const answer = (extra) => ev("message.updated", { info: { id: "m" + Math.random(), role: "assistant", sessionID: s, ...extra } });
    """ + script + "\nawait new Promise((r) => setTimeout(r, 50)); console.log(JSON.stringify({ aborted: globalThis.aborted || 0 }));"
    r = subprocess.run(["node", "--input-type=module", "-e", js, str(path)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def records(ctx):
    p = oa.OpenCodeV1().llm_path(ctx.project, "o1")
    return json.loads(p.read_text())["events"] if p.exists() else []


def plain_ctx(tmp_path):
    from test_interrupted import plain
    return plain(tmp_path)


def test_plugin_marks_a_compaction_that_overflowed(tmp_path, fake_opencode):  # noqa: F811
    ctx = plain_ctx(tmp_path)
    err = "{ name: 'ContextOverflowError', data: { message: 'Session too large to compact' } }"
    out = plugin_events(tmp_path, ctx, f"await overflow(); await answer({{ id: 'c1', mode: 'compaction', summary: true, finish: 'error', error: {err} }}); "
                                       f"await answer({{ id: 'c1', mode: 'compaction', summary: true, finish: 'error', error: {err} }});")
    marks = [e for e in records(ctx) if e.get("final")]
    assert len(marks) == 1  # message.updated comes more than once
    assert marks[0]["name"] == "ContextOverflowError" and marks[0]["compaction"] is True and "too large" in marks[0]["message"]
    assert out["aborted"] == 0


def test_plugin_cuts_an_endless_overflow_loop_and_writes_the_end(tmp_path, fake_opencode):  # noqa: F811
    ctx = plain_ctx(tmp_path)
    out = plugin_events(tmp_path, ctx, "for (let i = 0; i < 5; i++) await overflow();")
    ev = records(ctx)
    assert sum(1 for e in ev if e["type"] == "error") == 6 and ev[-1]["final"] and ev[-1]["loop"]
    assert out["aborted"] == 1
    # hctrl's own abort is not the user's Esc
    p = oa.OpenCodeV1()
    assert p.own_abort(ctx.project, "o1", 0)


@pytest.mark.parametrize("script", [
    "for (let i = 0; i < 4; i++) await overflow();",  # below the limit
    "for (let i = 0; i < 4; i++) await overflow(); await answer({ finish: 'stop' }); for (let i = 0; i < 4; i++) await overflow();",  # a normal answer in between
])
def test_plugin_does_not_cut_a_recovering_agent(tmp_path, fake_opencode, script):  # noqa: F811
    ctx = plain_ctx(tmp_path)
    out = plugin_events(tmp_path, ctx, script)
    assert out["aborted"] == 0 and not any(e.get("final") for e in records(ctx))


# ------------------------------------------------------------------ the policy key
def test_policy_key(tmp_path):
    from conftest import make_project
    from herdr_ctl.config import DEFAULT_POLICY, check_file
    assert DEFAULT_POLICY["llm_context_restart"] is True
    text = """
session: s
tabs:
  X:
    unattended_policy: { llm_context_restart: @V@ }
    agents:
      a1: { kind: claude }
"""
    for v, ok in (("false", True), ("true", True), ("0", False), ("\"x\"", False)):
        p = make_project(tmp_path, text.replace("@V@", v), name=f"p{v}")
        cfg, issues = check_file(p.config_path, which=lambda n: "/x/" + n)
        assert (cfg is not None) is ok, (v, issues)
        if ok:
            assert cfg.tab("X").policy["llm_context_restart"] is (v == "true")


def test_a_new_conversation_that_overflows_at_once_is_a_giveup_not_a_silent_prompt(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    """Measured live (claude 2.1.316): the second overflow fails in under a second, herdr never sees the agent `working`, and the
    prompt call reports no reaction. The step must end as the context giveup (message, audit, notification)."""
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)
    seen = []

    def cb(agent, text):
        seen.append(text)
        write_record(ctx, [ov(time.time(), final=True, compaction=True)])
        return "done" if len(seen) == 1 else "stalled"  # the first turn ran; in the new conversation herdr sees nothing
    ctx.h.on_prompt["o1"] = exits(ctx, "o1", cb)
    monkeypatch.setenv("HC_STALL_WATCH_S", "0.2")
    rec = run_one(ctx)
    step = rec["steps"][0]
    assert rec["status"] == "failed" and C.GIVEUP_MSG in step["error"] and step["ctx_restarts"] == 1
    assert [a["event"] for a in audit(ctx) if a.get("event", "").startswith("ctx_")] == ["ctx_restart", "ctx_giveup"]
    assert any("context 한도" in str(n) for n in ctx.h.notifications)


def test_restart_waits_out_the_moment_herdr_still_says_blocked(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    """Measured live (1.x): the plugin's final marker is on disk while herdr still shows `blocked` for about a second; restart
    refuses a blocked agent ("승인 대기 중"), so the context restart must let that moment pass first."""
    import threading
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1)
    seen = []

    def cb(agent, text):
        seen.append(text)
        if len(seen) == 1:
            write_record(ctx, [ov(time.time(), final=True, compaction=True)])
            threading.Timer(1.0, lambda: setattr(ctx.h.agents["o1"], "status", "idle")).start()
            return "blocked"
        Path(result_path(text)).write_text("결과\n")
        return "done"
    ctx.h.on_prompt["o1"] = exits(ctx, "o1", cb)
    rec = run_one(ctx)
    assert rec["status"] == "done", json.dumps(rec["steps"], ensure_ascii=False)[:800]
    assert rec["steps"][0]["ctx_restarts"] == 1 and len(seen) == 2
