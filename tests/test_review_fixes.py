"""Restart / idle / reboot paths (review of v2.30.0): one reproduction per problem, plus the guards of its fix."""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from conftest import always_found, make_ctx, make_project, writes_out

from herdr_ctl import ocadapter as oa
from herdr_ctl import orchresume as O
from herdr_ctl import unattended as ua
from herdr_ctl import up as up_mod
from herdr_ctl import watch as watch_mod
from herdr_ctl.config import check_file
from herdr_ctl.runner import (
    Runner,
    create_job,
    execute,
    prepare_resume,
    save_run,
    stop,
    wait,
)
from herdr_ctl.state import acquire, release
from herdr_ctl.up import status, up

CFG = """
session: projA
tabs:
  X:
    orchestrator: { kind: opencode, model: zai/m }
    agents:
      x1: { kind: claude, model: sonnet }
      o1: { kind: opencode, model: zai/m }
  Y:
    orchestrator: none
    agents:
      y1: { kind: claude, model: haiku, permission: auto }
      y2: { kind: opencode, model: zai/m }
"""
ORCH = "x-orch"
BORDER = "─" * 30
DRAFT = f"{BORDER}\n❯ 쓰던 글\n{BORDER}\n"
OCDRAFT = "  ┃  쓰던 글\n  ┃\n  ┃  Build · m zai\n  tab agents  ctrl+p commands\n"
DEAD = {"pid": 2**22 + 12345, "pid_start": "1"}
REAL_DETECT = oa.detect


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "1.19.6", "major": 1})
    monkeypatch.setattr(up_mod, "RESTORE_IDLE_S", 0.0)
    monkeypatch.setattr(up_mod, "RESTORE_SETTLE_S", 0.3)
    monkeypatch.setattr(up_mod, "RESTORE_READY_S", 0.5)
    monkeypatch.setattr(watch_mod, "START_CHECK_S", 0.0)


@pytest.fixture
def live(tmp_path):
    ctx = make_ctx(make_project(tmp_path, CFG))
    up(ctx, start_watch=False)

    def on_prompt(agent, text):
        if text == "/exit":
            ctx.h.kill_agent(agent.name)
            return "idle"
        return "done"
    ctx.h.default_on_prompt = on_prompt
    for a in ctx.h.agents.values():
        a.status = "idle"
        a.prompts.clear()
    return ctx


def screen(ctx, name, text):
    ctx.h._pane(ctx.h.agents[name].pane_id).output = text


def starts(ctx, name):
    return [c for c in ctx.h.calls if c[0] == "agent_start" and c[1] == name]


def audit(ctx, event):
    p = ua.audit_path(ctx.project)
    rows = [json.loads(ln) for ln in p.read_text().splitlines()] if p.exists() else []
    return [r for r in rows if r.get("event") == event]


def record(ctx, name, *events):
    p = oa.OpenCodeV1().llm_path(ctx.project, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"events": list(events)}))


def err(ts):
    return {"type": "error", "ts": ts, "statusCode": 429, "isRetryable": True, "message": "rate"}


# ------------------------------------------------------------ H2: resume of a run whose worker died
def dead_run(ctx, result=None, agent="x1"):
    rec = create_job(ctx.project, agent, "한 번만 할 일 {out}", None)
    out = (ctx.project.runs_dir / rec["id"] / "step-1.md").resolve()
    if result is not None:
        out.write_text(result)
    rec.update(status="running", **DEAD)
    rec["steps"][0].update(status="running", out=str(out))
    save_run(ctx.project, rec)
    return rec


@pytest.mark.parametrize("seen_by_wait", [True, False])
def test_h2_resume_of_a_dead_run_with_a_result_sends_nothing(live, seen_by_wait):
    rec = dead_run(live, result="이미 끝난 결과\n")
    if seen_by_wait:
        wait(live.project, rec["id"])
    done = execute(live, prepare_resume(live.project, rec["id"]), resume=True)
    assert done["status"] == "done" and live.h.agents["x1"].prompts == []


def test_h2_resume_of_a_dead_run_without_a_result_does_not_send_by_itself(live):
    rec = dead_run(live)
    res = execute(live, prepare_resume(live.project, rec["id"]), resume=True)
    assert res["status"] == "failed" and "--resend" in res["steps"][0]["error"]
    assert live.h.agents["x1"].prompts == []


def test_h2_resend_still_sends(live):
    rec = dead_run(live)
    live.h.on_prompt["x1"] = writes_out()
    res = execute(live, prepare_resume(live.project, rec["id"]), resume=True, resend=True)
    assert res["status"] == "done" and len(live.h.agents["x1"].prompts) == 1


def test_h2_a_stopped_dead_run_is_resumed_as_before(live):
    rec = dead_run(live)
    stop(live, rec["id"])
    live.h.agents["x1"].status = "idle"
    live.h.on_prompt["x1"] = writes_out()
    res = execute(live, prepare_resume(live.project, rec["id"]), resume=True)
    assert res["status"] == "done" and len(live.h.agents["x1"].prompts) == 1


def test_h2_a_question_left_in_the_result_file_is_not_taken_for_a_result(live, monkeypatch):
    rec = dead_run(live, result="## QUESTION\n어느 쪽?\n")
    monkeypatch.setattr(Runner, "_await_text_answer", lambda self, step, q: None)
    res = execute(live, prepare_resume(live.project, rec["id"]), resume=True)
    assert res["status"] == "blocked" and res["steps"][0]["question"]
    assert live.h.agents["x1"].prompts == []


# ------------------------------------------------------------ H3: restored agents that were busy at `up`
def watch(ctx, monkeypatch, rounds=6):
    monkeypatch.setenv("HC_REAPPLY_S", "0.01")
    monkeypatch.setattr(watch_mod, "check_file", lambda path, which=None: check_file(path, which=always_found))
    watch_mod.watch_loop(ctx.project, ctx.h, interval=0.02, iterations=rounds)


def restored(ctx, name, state="idle"):
    d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "p"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"fake-{name}-session.jsonl").write_text("{}\n")
    a = ctx.h.server_restore(name)
    a.status = state
    return a


@pytest.mark.parametrize("name", ["y1", "y2"])
def test_h3_a_restored_agent_busy_at_up_is_restarted_by_the_watcher_once_it_rests(live, monkeypatch, name):
    agent = restored(live, name, "working")
    n = len(starts(live, name))
    rep = up(live, start_watch=False)
    assert name in rep.attention and len(starts(live, name)) == n
    watch(live, monkeypatch)
    assert len(starts(live, name)) == n  # busy: never cut off
    agent.status = "done"
    watch(live, monkeypatch)
    args = list(starts(live, name)[-1][4])
    assert len(starts(live, name)) == n + 1 and f"fake-{name}-session" in args  # same conversation
    assert name not in make_ctx(live.project, live.h).state["attention"]


def test_h3_needs_two_looks_at_rest(live):
    restored(live, "y1")
    n = len(starts(live, "y1"))
    r = up_mod.Reapplier()
    assert r.tick(make_ctx(live.project, live.h)) == [] and len(starts(live, "y1")) == n
    assert r.tick(make_ctx(live.project, live.h)) and len(starts(live, "y1")) == n + 1


def test_h3_a_turn_between_the_looks_starts_over(live, monkeypatch):
    restored(live, "y1")
    seq = {"n": 1}
    real = live.h.agent_list
    monkeypatch.setattr(live.h, "agent_list", lambda: [dict(a, state_change_seq=seq["n"]) for a in real()])
    n = len(starts(live, "y1"))
    r = up_mod.Reapplier()
    r.tick(make_ctx(live.project, live.h))
    seq["n"] = 2
    r.tick(make_ctx(live.project, live.h))
    assert len(starts(live, "y1")) == n


def test_h3_a_locked_agent_and_a_draft_wait(live, monkeypatch):
    restored(live, "y1")
    n = len(starts(live, "y1"))
    acquire(live.project, "y1", "j0001")
    watch(live, monkeypatch)
    assert len(starts(live, "y1")) == n
    release(live.project, "y1", "j0001")
    screen(live, "y1", DRAFT)
    watch(live, monkeypatch)
    assert len(starts(live, "y1")) == n


def test_h3_does_not_apply_a_config_change_nobody_approved(live, monkeypatch):
    restored(live, "y1")
    n = len(starts(live, "y1"))
    live.project.config_path.write_text(CFG.replace("permission: auto", "permission: bypass"))
    watch(live, monkeypatch)
    assert len(starts(live, "y1")) == n
    assert any("y1" in body and "hctrl changes" in body for _, body in live.h.notifications)


def test_h3_tries_once_when_the_restart_does_not_help(live, monkeypatch):
    restored(live, "y1")
    monkeypatch.setattr(up_mod, "launched_without_hctrl", lambda ctx, m, pane: m.name == "y1")
    n = len(starts(live, "y1"))
    watch(live, monkeypatch, rounds=12)
    assert len(starts(live, "y1")) == n + 1


def test_h3_never_trades_the_conversation_for_the_settings(live, monkeypatch):
    restored(live, "y1")
    live.h.no_session = {"y1"}  # herdr does not tell which conversation it is in
    n = len(starts(live, "y1"))
    watch(live, monkeypatch, rounds=10)
    assert len(starts(live, "y1")) == n
    assert len([1 for _, body in live.h.notifications if "y1" in body and "대화" in body]) == 1


# ------------------------------------------------------------ M2: old LLM errors of an orchestrator
def tick(ctx, r, t, *at):
    for k in at:
        r.tick(ctx, now=t + k)


def test_m2_an_error_of_the_previous_conversation_is_not_resumed_into_the_new_one(live, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    t = time.time()
    r = O.OrchResumer(live.project, live.h)
    record(live, ORCH, err(t))
    tick(live, r, t, 1, 2)
    live.h.kill_agent(ORCH)
    tick(live, r, t, 3)
    watch_mod.restart(live, ORCH, handoff=False)
    live.h.agents[ORCH].status = "idle"
    live.h.agents[ORCH].prompts.clear()
    tick(live, r, t, 60, 65, 80)
    assert O.ORCH_RESUME_TEXT not in live.h.agents[ORCH].prompts


def test_m2_the_same_conversation_keeps_its_error(live):
    record(live, ORCH, err(time.time()))
    watch_mod.restart(live, ORCH, handoff=False, resume=True)
    assert oa.OpenCodeV1().llm_path(live.project, ORCH).exists()


def test_m2_an_error_followed_by_a_turn_that_ended_normally_is_over(live, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    t = time.time()
    record(live, ORCH, err(t - 3), {"type": "done", "ts": t})
    tick(live, O.OrchResumer(live.project, live.h), t, 1, 6, 20)
    assert live.h.agents[ORCH].prompts == []
    assert not [r for r in audit(live, "llm_skip") if r.get("reason") == "not_retryable"]


# ------------------------------------------------------------ M3: a failed `opencode --version`
def test_m3_a_failed_version_check_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(oa, "detect", REAL_DETECT)
    monkeypatch.setattr(oa, "VERSION_RETRY_S", 0.0, raising=False)
    exe = tmp_path / "opencode"
    exe.write_text("#!/bin/sh\necho 1.19.6\n")
    exe.chmod(0o755)
    p = make_project(tmp_path, CFG)

    def slow(*a, **kw):
        raise subprocess.TimeoutExpired("opencode", 20)
    assert oa.detect(p, str(exe), run=slow)["version"] is None
    assert oa.detect(p, str(exe))["version"] == "1.19.6"


def test_m3_a_binary_that_keeps_failing_is_not_asked_every_time(tmp_path, monkeypatch):
    monkeypatch.setattr(oa, "detect", REAL_DETECT)
    exe = tmp_path / "opencode"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    p, calls = make_project(tmp_path, CFG), []

    def slow(*a, **kw):
        calls.append(1)
        raise subprocess.TimeoutExpired("opencode", 20)
    oa.detect(p, str(exe), run=slow)
    oa.detect(p, str(exe), run=slow)
    assert len(calls) == 1


# ------------------------------------------------------------ M6 / L4: giving up is told once
def test_m6_a_resume_given_up_over_a_draft_is_told(live, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    t = time.time()
    record(live, ORCH, err(t))
    screen(live, ORCH, OCDRAFT)
    r = O.OrchResumer(live.project, live.h)
    tick(live, r, t, 1, 2, 20, 25, 40)
    told = [body for title, body in live.h.notifications if "보류" in title]
    assert len(told) == 1 and ORCH in told[0] and live.h.agents[ORCH].prompts == []


def test_l4_an_error_too_old_to_resume_is_told_once(live):
    record(live, ORCH, err(time.time() - 3600))
    r = O.OrchResumer(live.project, live.h)
    t = time.time()
    tick(live, r, t, 1, 6, 11)
    tick(live, O.OrchResumer(live.project, live.h), t, 20, 25)  # a restarted watcher is silent about it
    told = [body for title, body in live.h.notifications if "오래된" in title]
    assert len(told) == 1 and ORCH in told[0] and live.h.agents[ORCH].prompts == []


# ------------------------------------------------------------ L1 / L2: nothing is sent over a draft
def test_l1_a_refused_answer_does_not_point_at_resend(live, monkeypatch):
    def asks(agent, text):
        out = text.split("이 파일에 쓰세요: ")[1].split()[0]
        Path(out).write_text("## QUESTION\n어느 쪽?\n")
        screen(live, "x1", DRAFT)
        return "done"
    live.h.on_prompt["x1"] = asks
    monkeypatch.setattr(Runner, "_await_text_answer", lambda self, step, q: "왼쪽")
    res = execute(live, create_job(live.project, "x1", "일", None))
    msg = res["steps"][0]["error"]
    assert res["status"] == "blocked" and "보내지 않은 글" in msg
    assert "--resend" not in msg and f"hctrl resume {res['id']}" in msg


@pytest.mark.parametrize("shown,key,event", [("", "noresult_resumes", "noresult_resume"),
                                             ("● API Error: 529 Overloaded\n", "llm_resumes", "llm_retry")])
def test_l2_a_resume_that_was_not_sent_is_not_counted(live, monkeypatch, shown, key, event):
    monkeypatch.setenv("HC_NORESULT_MAX", "2")
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")

    def stops(agent, text):
        screen(live, "x1", shown + DRAFT)
        return "done"
    live.h.on_prompt["x1"] = stops
    res = execute(live, create_job(live.project, "x1", "일", None))
    assert res["status"] == "failed" and "보내지 않은 글" in res["steps"][0]["error"]
    assert not res["steps"][0].get(key) and audit(live, event) == []


def test_l2_a_stale_resume_that_was_not_sent_is_not_counted(live):
    rec = create_job(live.project, "o1", "일", None)
    r = Runner(live, rec)
    screen(live, "o1", OCDRAFT)
    step = rec["steps"][0]
    out = live.project.runs_dir / rec["id"] / "step-1.md"
    res = r._stale_resume(step, "o1", out, time.time() + 60, {"agent": "o1", "tab": "X"}, 0.0)
    assert res[:2] == ("final", "failed") and not step.get("stale_resumes") and audit(live, "stale_resume") == []


# ------------------------------------------------------------ L3 / L5 / L6
def test_l3_status_does_not_call_a_dead_run_running(live):
    rec = dead_run(live)
    lines = status(live)
    assert not any(ln.startswith(f"실행 중: {rec['id']}") for ln in lines)
    assert any(rec["id"] in ln and "실행 프로세스 없음" in ln for ln in lines)


def test_l5_a_cli_that_did_not_come_up_in_time_is_reported(live, monkeypatch):
    restored(live, "y1")
    pane = live.state.member("y1")["pane_id"]
    monkeypatch.setattr(live.h, "pane_agent_argv", lambda p, kind: None)
    real = live.h.pane_shell_idle
    monkeypatch.setattr(live.h, "pane_shell_idle", lambda p: True if p == pane else real(p))
    rep = up(live, start_watch=False)
    assert "확인" in rep.attention.get("y1", "")


def test_l6_a_plugin_left_from_a_tab_with_an_orchestrator_is_removed(live):
    ad = oa.OpenCodeV1()
    m = live.cfg.member("y2")
    ad.plugin_path(live.project, m).write_text("// old")
    ad.ready_path(live.project, "y2").write_text("1")
    up_mod.opencode_plugin_entries(live, m)
    assert not ad.plugin_path(live.project, m).exists() and not ad.ready_path(live.project, "y2").exists()
    assert not ad.handles(live, m)


# ------------------------------------------------------------ H1: hctrl stop on opencode (measured on 1.19.6 and 2.4.6)
RESTORED = "  ┃\n  ┃  긴 작업\n  ┃\n  ┃  [hctrl] 작업이 끝나면 결과 요약을 이 파일\n  ┃  에 쓰세요: /p/runs/j0001/step-1.md\n  ┃\n  ┃  Build · m zai\n"
EMPTY = "  ┃\n  ┃\n  ┃  Build · m zai\n"


def opencode_tui(ctx, name, after_interrupt=EMPTY, esc_needed=2):
    """The TUI as measured: a turn ends on the second Esc; 2.x then shows `after_interrupt` in its input box."""
    a, pressed = ctx.h.agents[name], []

    def send_keys(target, *keys):
        if target != name:
            return
        a.keys.extend(keys)
        if "esc" in keys and a.status == "working":
            pressed.append(1)
            if len(pressed) >= esc_needed:
                a.status = "done"
                screen(ctx, name, after_interrupt)
        if "ctrl+c" in keys:
            screen(ctx, name, EMPTY)
    ctx.h.agent_send_keys = send_keys
    screen(ctx, name, EMPTY)
    a.status = "working"
    return a


def stopped(ctx, name):
    rec = create_job(ctx.project, name, "긴 작업", None)
    rec.update(status="running", **DEAD)
    rec["steps"][0].update(status="running", sent_at=time.time())
    save_run(ctx.project, rec)
    return stop(ctx, rec["id"])


@pytest.mark.parametrize("name", ["o1", "y2"])
def test_h1_stop_ends_the_turn_of_a_working_opencode_agent(live, name):
    a = opencode_tui(live, name)
    assert stopped(live, name)["status"] == "stopped"
    assert a.status == "done" and a.keys == ["esc", "esc"]


def test_h1_stop_clears_its_own_instruction_put_back_in_the_box(live):
    a = opencode_tui(live, "o1", after_interrupt=RESTORED)
    stopped(live, "o1")
    assert a.keys == ["esc", "esc", "ctrl+c"]
    assert not O.draft_in_pane(live.h, a.pane_id, "opencode")


def test_h1_stop_leaves_what_the_user_typed(live):
    a = opencode_tui(live, "o1", after_interrupt=OCDRAFT)
    stopped(live, "o1")
    assert a.keys == ["esc", "esc"] and O.draft_in_pane(live.h, a.pane_id, "opencode")


def test_h1_one_esc_is_enough_when_it_ended_the_turn(live):
    a = opencode_tui(live, "o1", esc_needed=1)
    stopped(live, "o1")
    assert a.keys == ["esc"]


def test_h1_other_agents_get_one_esc(live):
    a = live.h.agents["x1"]
    a.status = "working"
    stopped(live, "x1")
    assert a.keys == ["esc"]


# ------------------------------------------------------------ M4: a TUI started by hand on opencode 2.x
MINE = "ses_recorded0001"


@pytest.fixture
def v2(live, monkeypatch):
    """o1 on opencode 2.x, quit and started again by hand in its pane; hctrl's conversation for it is MINE."""
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "2.4.6", "major": 2})
    up_mod.update_sessions(live.project, lambda r: r.update({"o1": {"agent": "opencode", "id": MINE, "at": 0}}))
    live.h.kill_agent("o1")
    live.h.no_session = {None}  # measured on 2.4.6: a plain `opencode` reports no conversation before its first message
    return live


def hand(ctx, args):
    pane = ctx.state.member("o1")["pane_id"]
    ctx.h.hand_start(pane, "opencode").args = args
    return pane


def test_m4_a_2x_tui_outside_the_recorded_conversation_is_not_adopted(v2):
    hand(v2, [])  # a new conversation: no role, and 2.x lets it do anything
    assert up_mod.live_agent_status(v2, "o1") is None and "o1" not in v2.h.agents
    row = next(ln for ln in status(v2) if ln.strip().startswith("o1"))
    assert "역할·권한" in row and "hctrl restart o1" in row
    rec = execute(v2, create_job(v2.project, "o1", "작업", None))
    assert rec["status"] == "failed" and "역할·권한" in rec["steps"][0]["error"]
    assert not [c for c in v2.h.calls if c[0] == "agent_prompt" and "작업" in c[2]]
    assert "역할·권한" in up(v2, tab="X", start_watch=False).attention["o1"]


def test_m4_a_2x_tui_attached_to_the_recorded_conversation_is_adopted(v2):
    hand(v2, ["-s", MINE])
    assert up_mod.live_agent_status(v2, "o1") == "idle" and "o1" in v2.h.agents


def test_m4_restart_replaces_it_with_the_recorded_conversation(v2, monkeypatch):
    seen = []
    monkeypatch.setattr(up_mod, "resume_id", lambda ctx, m, sess: (sess or {}).get("id"))
    def start(ctx, m, pane, handoff, resume=None):
        seen.append((m.name, resume))
        ctx.h.agent_start(m.name, "opencode", pane, ["-s", str(resume)])
    monkeypatch.setattr(watch_mod, "start_agent", start)
    pane = hand(v2, [])
    monkeypatch.setattr(watch_mod, "_stop_stray_agent", lambda ctx, p: ctx.h.agents.pop("#" + p))
    watch_mod.restart(v2, "o1", resume=True, wait_working=False)
    assert seen == [("o1", MINE)] and "#" + pane not in v2.h.agents


# ------------------------------------------------------------ M1: the handoff line of a 1.x agent with no hctrl plugin
def test_m1_the_handoff_line_waits_until_opencode_reads_keys(live, monkeypatch, tmp_path):
    """Measured on 1.19.6: a line typed right after the start is dropped. A tab without an orchestrator has no plugin that
    could say it is ready, so the fixed grace is waited."""
    monkeypatch.delenv("HC_READY_GRACE_S", raising=False)
    events = []
    monkeypatch.setattr(up_mod.time, "sleep", lambda s: events.append(("sleep", s)))
    real = live.h.agent_prompt
    monkeypatch.setattr(live.h, "agent_prompt", lambda name, text, **kw: (events.append(("prompt", text)), real(name, text, **kw))[1])
    live.h.kill_agent("y2")
    note = tmp_path / "y2.md"
    note.write_text("하던 일")
    assert up_mod.start_agent(live, live.cfg.member("y2"), live.state.member("y2")["pane_id"], note) is None
    at = next(i for i, (kind, v) in enumerate(events) if kind == "prompt" and str(note) in v)
    assert sum(v for kind, v in events[:at] if kind == "sleep") >= 15.0
