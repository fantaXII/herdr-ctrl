"""Audit fixes: actor identity, budget/lock concurrency, runner robustness."""
import json
import os
import threading
import time
from pathlib import Path

import pytest

from herdr_ctl import cli
from herdr_ctl import orchestrator as O
from herdr_ctl import unattended as ua
from herdr_ctl.herdr import HerdrError
from herdr_ctl.orchestrator import Actor, LimitExceeded, ScopeError, current_actor, enforce, start_ask
from herdr_ctl.runner import QUESTION, create_run, execute, load_run, save_run, wait
from herdr_ctl.state import acquire, lock_holder, lock_path, release, LockBusy
from herdr_ctl.up import up
from conftest import OUT_RE, make_ctx, make_project, writes_out

TWO = """
session: {s}
tabs:
  X:
    orchestrator: {{ kind: claude }}
    unattended: approve
    agents:
      x1: {{ kind: claude }}
    shells:
      xs: {{}}
flows:
  one:
    steps:
      - agent: x1
        prompt: "작업 {{out}}"
"""


@pytest.fixture
def two(tmp_path):
    out = []
    for name in ("pa", "pb"):
        ctx = make_ctx(make_project(tmp_path, TWO.format(s=name), name=name))
        up(ctx, start_watch=False)
        for a in ctx.h.agents.values():
            a.status = "idle"
        out.append(ctx)
    return out


def test_registry_lives_outside_projects(two):
    a, _ = two
    reg = json.loads(O.registry_path().read_text())
    assert reg and all(a.project.root not in O.registry_path().parents for _ in [0])
    assert any(v["member"] == "x1" and v["root"] == str(a.project.root.resolve()) for v in reg.values())


def test_actor_from_registry_not_state(two, monkeypatch):
    a, _ = two
    pane = a.state.member("x1")["pane_id"]
    monkeypatch.setenv("HERDR_PANE_ID", pane)
    assert current_actor(a).kind == "agent"
    # a work agent rewriting state.json (auto-approved edit inside its cwd) gains nothing
    a.state["members"]["x1"]["pane_id"] = "w9:p99"
    a.state.save()
    a2 = make_ctx(a.project, a.h)
    assert current_actor(a2).kind == "agent"
    monkeypatch.setenv("HERDR_PANE_ID", a.state.member("xs")["pane_id"])
    assert current_actor(a).kind == "user"  # shell pane = a person
    monkeypatch.setenv("HERDR_PANE_ID", "w77:p77")
    assert current_actor(a).kind == "user"  # unmanaged pane


def test_other_projects_pane_is_foreign(two, monkeypatch):
    a, b = two
    monkeypatch.setenv("HERDR_SESSION", "pa")
    monkeypatch.setenv("HERDR_PANE_ID", a.state.member("x-orch")["pane_id"])
    actor = current_actor(b)  # orchestrator of A running `hctrl --project B ...`
    assert actor.kind == "foreign"
    with pytest.raises(ScopeError):
        enforce(b, actor, ["x1"], "hi")
    with pytest.raises(ScopeError):
        O.guard(b, actor, "stop", ["x1"])
    q = ua.create(b.project, "text", "x1", "X", question="?")
    with pytest.raises(ScopeError):
        ua.answer(b, actor, q["id"], "답")


def test_session_disambiguates_same_pane_ids(two, monkeypatch):
    a, b = two
    pid = a.state.member("x-orch")["pane_id"]
    monkeypatch.setenv("HERDR_PANE_ID", pid)
    monkeypatch.setenv("HERDR_SESSION", "pb")  # same pane id in another session
    hit = O.registered_member("pb", pid)
    assert current_actor(b).kind == ("orch" if hit and hit["member"] == "x-orch" else "user")


def test_ancestor_env_cannot_be_dropped(two, monkeypatch):
    a, _ = two
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    pane = a.state.member("x1")["pane_id"]
    monkeypatch.setattr(O, "_ancestor_envs", lambda max_depth=30: iter([{"PATH": "/bin"},
                                                                          {"HERDR_PANE_ID": pane, "HERDR_SESSION": "pa"}]))
    assert O.pane_identity() == ("pa", pane)
    assert current_actor(a).kind == "agent"  # `env -u HERDR_PANE_ID hctrl ...` does not make it the user


def test_real_ancestry_reader_runs():
    from conftest import REAL_ANCESTOR_ENVS
    envs = list(REAL_ANCESTOR_ENVS(3))
    assert envs and isinstance(envs[0], dict)


def test_down_and_reup_refresh_registry(two):
    a, _ = two
    from herdr_ctl.up import down
    down(a)
    reg = json.loads(O.registry_path().read_text())
    assert not any(v["root"] == str(a.project.root.resolve()) for v in reg.values())


def test_init_refused_in_agent_pane(two, monkeypatch, capsys):
    a, _ = two
    monkeypatch.setenv("HERDR_SESSION", "pa")
    monkeypatch.setenv("HERDR_PANE_ID", a.state.member("x-orch")["pane_id"])
    assert cli.main(["--project", str(a.project.root), "init"]) == 1
    assert "사용자 전용" in capsys.readouterr().err


def test_cli_bad_duration_is_message_not_traceback(two, monkeypatch, capsys):
    a, _ = two
    monkeypatch.setattr(cli, "make_herdr", lambda s: a.h)
    assert cli.main(["--project", str(a.project.root), "send", "x1", "hi", "--timeout", "abc"]) == 1
    assert "시간 형식" in capsys.readouterr().err


# --------------------------------------------------------------- concurrency
def test_budget_is_atomic_under_parallel_calls(two):
    a, _ = two
    tab = a.cfg.tab("X")
    tab.limits["max_steps_per_ask"] = 5
    start_ask(a, tab)
    orch = Actor("orch", "x-orch", "X")
    ok, refused = [], []

    def go(i):
        try:
            enforce(a, orch, ["x1"], f"지시 {i}")
            ok.append(i)
        except LimitExceeded:
            refused.append(i)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(ok) == 5 and len(refused) == 7


def test_lock_survives_pid_reuse(two):
    a, _ = two
    p = lock_path(a.project, "x1")
    p.parent.mkdir(parents=True, exist_ok=True)
    # stale lock whose pid now belongs to an unrelated live process (ourselves, other start time)
    p.write_text(json.dumps({"owner": "r0001", "pid": os.getpid(), "start": "1"}))
    assert lock_holder(a.project, "x1") is None
    acquire(a.project, "x1", "r0002")
    assert lock_holder(a.project, "x1")["owner"] == "r0002"
    with pytest.raises(LockBusy):
        acquire(a.project, "x1", "r0003")
    release(a.project, "x1", "r0002")


def test_lock_reclaim_is_exclusive(two):
    a, _ = two
    p = lock_path(a.project, "x1")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"owner": "dead", "pid": 999999999}))
    won, lost = [], []

    def go(i):
        try:
            acquire(a.project, "x1", f"r{i}")
            won.append(i)
        except LockBusy:
            lost.append(i)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(won) == 1 and len(lost) == 7


def test_answer_at_hook_deadline_is_still_delivered(two, monkeypatch):
    a, _ = two
    a.cfg.tab("X").policy["answer_timeout"] = 0.3
    a.h.agents["x1"].status = "blocked"
    calls = {"n": 0}

    def sleep(_):
        calls["n"] += 1
        if calls["n"] == 3:  # answer lands during the last sleep before the deadline
            time.sleep(0.35)
            q = ua.pending(a.project)[0]
            ua.answer(a, Actor("user"), q["id"], "allow")
    out = ua.run_hook(a, "x1", json.dumps({"hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                           "tool_input": {"command": "ls"}}), sleep=sleep)
    assert json.loads(out)["hookSpecificOutput"]["decision"]["behavior"] == "allow"


# ------------------------------------------------------------------- runner
@pytest.fixture
def rx(two, monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    a, _ = two
    for ag in a.h.agents.values():
        ag.prompts.clear()
    return a


def test_unexpected_error_marks_run_failed(rx):
    def boom(agent, text):
        raise HerdrError("cli_failed", "socket gone")
    rx.h.on_prompt["x1"] = boom
    rec = create_run(rx.project, rx.cfg.flows["one"])
    rec_id = rec["id"]
    out = execute(rx, rec)
    assert out["status"] == "failed"  # unknown herdr error from prompt: handled as a failed step
    rx.h.agent_list = lambda: (_ for _ in ()).throw(HerdrError("cli_failed", "socket gone"))
    with pytest.raises(HerdrError):
        execute(rx, create_run(rx.project, rx.cfg.flows["one"]))
    last = sorted(rx.project.runs_dir.iterdir())[-1].name
    rec = load_run(rx.project, last)
    assert rec["status"] == "failed" and "예기치 않은 오류" in rec["steps"][0]["error"]
    assert rec_id != last


def test_wait_does_not_overwrite_finished_run(rx, monkeypatch):
    rec = create_run(rx.project, rx.cfg.flows["one"])
    rec.update(status="running", pid=999999999, pid_start="1")
    save_run(rx.project, rec)
    import herdr_ctl.runner as R
    real = R.load_run
    n = {"i": 0}

    def racing(project, rid):
        n["i"] += 1
        r = real(project, rid)
        if n["i"] == 1:  # worker saves `done` right after our first read
            done = dict(r, status="done")
            save_run(project, done)
        return r
    monkeypatch.setattr(R, "load_run", racing)
    assert wait(rx.project, rec["id"], timeout_s=1)["status"] == "done"


def test_question_cap_creates_no_orphan(rx):
    rx.h.on_prompt["x1"] = lambda a, t: (Path(OUT_RE.search(t).group(1)).write_text("## QUESTION\n또?\n"), "done")[1]

    def answer_all():
        for _ in range(5):
            end = time.time() + 5
            while time.time() < end and not ua.pending(rx.project):
                time.sleep(0.01)
            q = ua.pending(rx.project)[0]
            ua.answer(rx, Actor("user"), q["id"], "응")
    threading.Thread(target=answer_all, daemon=True).start()
    rec = execute(rx, create_run(rx.project, rx.cfg.flows["one"]))
    assert rec["status"] == "failed"
    assert len(ua.all_questions(rx.project)) == 5 and not ua.pending(rx.project)


def test_failed_delivery_keeps_answer_for_resume(rx):
    calls = {"n": 0}

    def cb(agent, text):
        calls["n"] += 1
        out = Path(OUT_RE.search(text).group(1))
        if calls["n"] == 1:
            out.write_text("## QUESTION\nDB?\n")
            return "done"
        if calls["n"] == 2:
            return "stalled"  # delivery of the answer did not observably start
        out.write_text("결과 " + text.splitlines()[1] + "\n")
        return "done"
    rx.h.on_prompt["x1"] = cb
    rec = create_run(rx.project, rx.cfg.flows["one"])
    def answer_when_asked():
        end = time.time() + 10
        while time.time() < end and not ua.pending(rx.project):
            time.sleep(0.01)
        ua.answer(rx, Actor("user"), "q0001", "postgres")
    threading.Thread(target=answer_when_asked, daemon=True).start()
    rec = execute(rx, rec)
    assert rec["status"] == "blocked", rec["steps"][0]["error"]
    assert "hctrl resume" in rec["steps"][0]["error"]
    assert ua.load(rx.project, "q0001")["status"] == "answered"  # not lost
    from herdr_ctl.runner import prepare_resume
    rec = execute(rx, prepare_resume(rx.project, rec["id"]), resume=True)  # the real resume path
    assert rec["status"] == "done", rec
    assert "postgres" in Path(rec["steps"][0]["out"]).read_text()


def test_second_worker_on_same_run_refused(rx):
    rec = create_run(rx.project, rx.cfg.flows["one"])
    acquire(rx.project, f"run-{rec['id']}", "other-worker")
    with pytest.raises(RuntimeError, match="다른 프로세스"):
        execute(rx, rec)
    assert load_run(rx.project, rec["id"])["status"] == "pending"  # untouched


# --------------------------------------------------------------- ask budget follows the user's own turns
def _transcript(tmp_path, monkeypatch, a, rows):
    """Give the fake orchestrator a claude session whose transcript holds `rows`."""
    import json
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    d = tmp_path / "claude" / "projects" / "-proj"
    d.mkdir(parents=True, exist_ok=True)
    (d / "sess-0001-abcd.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    real = a.h.agent_get
    a.h.agent_get = lambda t: {**real(t), "agent_session": {"agent": "claude", "kind": "id", "value": "sess-0001-abcd"}}


def _user(ts, text):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": text}}


def test_typing_to_the_orchestrator_starts_a_fresh_budget(two, tmp_path, monkeypatch):
    """Seen live: the user talked to the orchestrator directly for hours; the budget still dated from
    the last `hctrl ask` (the day before) and every hctrl send hit the 120-minute limit."""
    import time as _t
    a, _ = two
    tab = a.cfg.tab("X")
    orch = Actor("orch", "x-orch", "X")
    start_ask(a, tab)
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import read_json, write_json
    b = read_json(_budget_path(a, tab))
    b["started"] = _t.time() - 26 * 3600  # yesterday
    write_json(_budget_path(a, tab), b)
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, orch, ["x1"], "a")
    now = _t.strftime("%Y-%m-%dT%H:%M:%S.000Z", _t.gmtime(_t.time() - 60))
    old = _t.strftime("%Y-%m-%dT%H:%M:%S.000Z", _t.gmtime(_t.time() - 27 * 3600))
    _transcript(tmp_path, monkeypatch, a, [
        _user(old, "어제 지시"),
        _user(now, "진행해줘."),
        {"type": "user", "timestamp": now, "message": {"content": [{"type": "tool_result", "content": "x"}]}},
        _user(now, "[hctrl] 'coder'가 재시작됐습니다"),
    ])
    enforce(a, orch, ["x1"], "b")  # the typed "진행해줘." 1 minute ago started a new budget
    assert read_json(_budget_path(a, tab))["steps"] == 1


def test_hctrl_and_tool_turns_do_not_reset_the_budget(two, tmp_path, monkeypatch):
    import time as _t
    a, _ = two
    tab = a.cfg.tab("X")
    tab.limits["max_steps_per_ask"] = 2
    orch = Actor("orch", "x-orch", "X")
    start_ask(a, tab)
    enforce(a, orch, ["x1"], "a")
    enforce(a, orch, ["x1"], "b")
    soon = _t.strftime("%Y-%m-%dT%H:%M:%S.000Z", _t.gmtime(_t.time() + 5))
    _transcript(tmp_path, monkeypatch, a, [
        _user(soon, "[hctrl] 역할이 변경됐습니다"),
        _user(soon, "<command-name>/clear</command-name>"),
        {"type": "user", "timestamp": soon, "isMeta": True, "message": {"content": "meta"}},
        {"type": "user", "timestamp": soon, "message": {"content": [{"type": "tool_result", "content": "결과"}]}},
    ])
    with pytest.raises(LimitExceeded, match="지시 상한"):
        enforce(a, orch, ["x1"], "c")


def _queued(ts, text, kind="human", mode="prompt"):
    """A message claude queued while busy and absorbed mid-turn (never written as a "user" row)."""
    return {"type": "attachment", "timestamp": ts,
            "attachment": {"type": "queued_command", "prompt": text, "commandMode": mode, "origin": {"kind": kind}}}


def _stale_budget(two):
    import time as _t
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import read_json, write_json
    a, _ = two
    tab = a.cfg.tab("X")
    start_ask(a, tab)
    b = read_json(_budget_path(a, tab))
    b["started"] = _t.time() - 3 * 3600  # older than max_minutes_per_ask
    write_json(_budget_path(a, tab), b)
    return a, tab


@pytest.mark.parametrize("row", [
    lambda ts: _queued(ts, "완료하면 commit하고 release까지 진행해줘."),  # typed while the orchestrator worked
    lambda ts: _user(ts, "\n\n<pasted_content id=\"ab12\">\n붙여 넣은 지시\n</pasted_content>"),
])
def test_queued_and_pasted_messages_start_a_fresh_budget(two, tmp_path, monkeypatch, row):
    """Seen live: a message typed while the orchestrator was busy (or a pasted one) did not reset the
    2-hour budget, so the next hctrl send was refused with the time limit."""
    import time as _t
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import read_json
    a, tab = _stale_budget(two)
    orch = Actor("orch", "x-orch", "X")
    now = _t.strftime("%Y-%m-%dT%H:%M:%S.000Z", _t.gmtime(_t.time() - 60))
    _transcript(tmp_path, monkeypatch, a, [row(now)])
    enforce(a, orch, ["x1"], "a")
    assert read_json(_budget_path(a, tab))["steps"] == 1


def test_queued_notifications_do_not_reset_the_budget(two, tmp_path, monkeypatch):
    import time as _t
    a, _ = _stale_budget(two)
    orch = Actor("orch", "x-orch", "X")
    now = _t.strftime("%Y-%m-%dT%H:%M:%S.000Z", _t.gmtime(_t.time() - 60))
    _transcript(tmp_path, monkeypatch, a, [
        _queued(now, "<task-notification>done</task-notification>", kind="task-notification", mode="task-notification"),
        _queued(now, "[hctrl] 'coder'가 재시작됐습니다"),
        _user(now, "<task-notification>x</task-notification>"),
    ])
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, orch, ["x1"], "a")


# --------------------------------------------------------------- the same for an opencode orchestrator
def _opencode_db(tmp_path, monkeypatch, a, messages, session="ses_test0001abcd"):
    """Give the fake orchestrator an opencode session; `messages` = [(epoch, [part dict, ...]), ...]
    written in opencode 1.x's SQLite layout (message + part, role in message.data)."""
    import json
    import sqlite3
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    d = tmp_path / "xdg" / "opencode"
    d.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(d / "opencode.db")
    con.execute("CREATE TABLE message (id text PRIMARY KEY, session_id text, time_created integer, "
                "time_updated integer, data text)")
    con.execute("CREATE TABLE part (id text PRIMARY KEY, message_id text, session_id text, "
                "time_created integer, time_updated integer, data text)")
    for i, msg in enumerate(messages):  # (epoch, parts[, session_id[, role]])
        ts, parts, sid, role = list(msg) + [session, "user"][len(msg) - 2:]
        ms = int(ts * 1000)
        con.execute("INSERT INTO message VALUES (?,?,?,?,?)",
                    (f"msg_{i:04d}", sid, ms, ms, json.dumps({"role": role, "time": {"created": ms}})))
        for j, p in enumerate(parts):
            con.execute("INSERT INTO part VALUES (?,?,?,?,?,?)",
                        (f"prt_{i:04d}_{j}", f"msg_{i:04d}", sid, ms, ms, json.dumps(p, ensure_ascii=False)))
    con.commit()
    con.close()
    real = a.h.agent_get
    a.h.agent_get = lambda t: {**real(t), "agent_session": {"agent": "opencode", "kind": "id", "value": session}}


def _text(t, **kw):
    return {"type": "text", "text": t, **kw}


def test_typing_to_an_opencode_orchestrator_starts_a_fresh_budget(two, tmp_path, monkeypatch):
    """Seen live: with an opencode orchestrator, typing into it never reset the 2-hour budget
    (only claude transcripts were read), so every hctrl send hit the time limit."""
    import time as _t
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import read_json
    a, tab = _stale_budget(two)
    orch = Actor("orch", "x-orch", "X")
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, orch, ["x1"], "a")
    now = _t.time() - 60
    _opencode_db(tmp_path, monkeypatch, a, [
        (now - 27 * 3600, [_text("어제 지시")]),
        (now, [_text("진행해줘."), _text("<system-reminder>열린 파일</system-reminder>", synthetic=True)]),
        (now + 1, [_text("[hctrl] 'coder'가 재시작됐습니다")]),
        (now + 2, [_text("답변입니다")], "ses_test0001abcd", "assistant"),
    ])
    enforce(a, orch, ["x1"], "b")
    assert read_json(_budget_path(a, tab))["steps"] == 1


def test_opencode_injected_turns_do_not_reset_the_budget(two, tmp_path, monkeypatch):
    """Plugin loops (e.g. oh-my-opencode's "[SYSTEM DIRECTIVE: ...]") write unmarked user-role text, and
    the orchestrator could start one itself: only plain typed text counts."""
    import time as _t
    a, _ = _stale_budget(two)
    orch = Actor("orch", "x-orch", "X")
    now = _t.time() - 60
    _opencode_db(tmp_path, monkeypatch, a, [
        (now, [_text("Continue if you have next steps", synthetic=True)]),
        (now, [_text("[SYSTEM DIRECTIVE: OH-MY-OPENCODE - RALPH LOOP 2/100] Continue")]),
        (now, [_text("<system-reminder>[ALL BACKGROUND TASKS FINISHED]</system-reminder>")]),
        (now, [_text("[hctrl] 역할이 변경됐습니다")]),
        (now, [{"type": "file", "url": "file:///x"}]),
        (now, [_text("다른 세션에서 입력")], "ses_other0001abcd"),
    ])
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, orch, ["x1"], "a")


def _opencode2_db(tmp_path, monkeypatch, a, messages, session="ses_test0001abcd", with_v1=False):
    """Same, in opencode 2.x's layout: session_message(type, data JSON with "text"). `messages` =
    [(epoch, type, text[, session_id]), ...]. with_v1 also creates the (empty) 1.x tables, as a real
    user DB has both."""
    import json
    import sqlite3
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    d = tmp_path / "xdg" / "opencode"
    d.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(d / "opencode.db")
    if with_v1:
        con.execute("CREATE TABLE message (id text PRIMARY KEY, session_id text, time_created integer, "
                    "time_updated integer, data text)")
        con.execute("CREATE TABLE part (id text PRIMARY KEY, message_id text, session_id text, "
                    "time_created integer, time_updated integer, data text)")
    con.execute("CREATE TABLE session_message (id text PRIMARY KEY, session_id text, type text, "
                "seq integer, time_created integer, time_updated integer, data text)")
    for i, msg in enumerate(messages):
        ts, typ, text, sid = list(msg) + [session][len(msg) - 3:]
        ms = int(ts * 1000)
        con.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                    (f"msg_{i:04d}", sid, typ, i, ms, ms,
                     json.dumps({"time": {"created": ms}, "text": text, "files": [], "agents": []},
                                ensure_ascii=False)))
    con.commit()
    con.close()
    real = a.h.agent_get
    a.h.agent_get = lambda t: {**real(t), "agent_session": {"agent": "opencode", "kind": "id", "value": session}}


@pytest.mark.parametrize("with_v1", [False, True])
def test_typing_to_an_opencode2_orchestrator_starts_a_fresh_budget(two, tmp_path, monkeypatch, with_v1):
    """opencode 2.x stores messages in session_message, not message/part (1.x tables may sit empty
    next to it in the same file)."""
    import time as _t
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import read_json
    a, tab = _stale_budget(two)
    orch = Actor("orch", "x-orch", "X")
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, orch, ["x1"], "a")
    now = _t.time() - 60
    _opencode2_db(tmp_path, monkeypatch, a, [
        (now - 27 * 3600, "user", "어제 지시"),
        (now, "user", "진행해줘."),
        (now + 1, "synthetic", "서버가 재시작됐습니다"),
        (now + 2, "user", "[hctrl] 'coder'가 재시작됐습니다"),
        (now + 3, "assistant", "답변입니다"),
    ], with_v1=with_v1)
    enforce(a, orch, ["x1"], "b")
    assert read_json(_budget_path(a, tab))["steps"] == 1


def test_opencode2_injected_turns_do_not_reset_the_budget(two, tmp_path, monkeypatch):
    import time as _t
    a, _ = _stale_budget(two)
    orch = Actor("orch", "x-orch", "X")
    now = _t.time() - 60
    _opencode2_db(tmp_path, monkeypatch, a, [
        (now, "synthetic", "Server restarted"),
        (now, "user", "[SYSTEM DIRECTIVE: OH-MY-OPENCODE - RALPH LOOP 2/100] Continue"),
        (now, "user", "<system-reminder>[ALL BACKGROUND TASKS FINISHED]</system-reminder>"),
        (now, "user", "[hctrl] 역할이 변경됐습니다"),
        (now, "assistant", "답변입니다"),
        (now, "system", "시스템"),
        (now, "idle", "x"),
        (now, "compaction", "요약"),
        (now, "user", "다른 세션에서 입력", "ses_other0001abcd"),
    ], with_v1=True)
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, orch, ["x1"], "a")


def test_opencode_last_prompt_takes_the_newer_of_both_layouts(tmp_path, monkeypatch):
    """No adapter-version check: whichever table has the later typed text wins; a missing table is fine."""
    from herdr_ctl.orchestrator import opencode_last_user_prompt
    class _A:  # only .h.agent_get is touched by the helper
        class h:
            agent_get = staticmethod(lambda t: {})
    _opencode2_db(tmp_path, monkeypatch, _A, [(1000.0, "user", "hi")], with_v1=True)
    assert opencode_last_user_prompt("ses_test0001abcd") == 1000.0
    assert opencode_last_user_prompt("ses_other0001abcd") is None


@pytest.mark.parametrize("v1_at, v2_at, expected", [(2000.0, 1000.0, 2000.0), (1000.0, 2000.0, 2000.0)])
def test_opencode_last_prompt_max_when_both_layouts_hold_the_same_session(tmp_path, monkeypatch, v1_at, v2_at, expected):
    """Both tables have typed rows for one session: the later epoch wins regardless of layout order."""
    import json
    import sqlite3
    from herdr_ctl.orchestrator import opencode_last_user_prompt
    class _A:
        class h:
            agent_get = staticmethod(lambda t: {})
    _opencode_db(tmp_path, monkeypatch, _A, [(v1_at, [{"type": "text", "text": "1.x 입력"}])])
    con = sqlite3.connect(tmp_path / "xdg" / "opencode" / "opencode.db")
    con.execute("CREATE TABLE session_message (id text PRIMARY KEY, session_id text, type text, "
                "seq integer, time_created integer, time_updated integer, data text)")
    ms = int(v2_at * 1000)
    con.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                ("msg_2x", "ses_test0001abcd", "user", 0, ms, ms, json.dumps({"text": "2.x 입력"})))
    con.commit()
    con.close()
    assert opencode_last_user_prompt("ses_test0001abcd") == expected


def test_opencode2_skips_unusable_rows_and_falls_back_to_an_older_typed_one(tmp_path, monkeypatch):
    """Failure/boundary path: a row whose data is not JSON, has no text, or is blank-only is not an
    input; the newest usable typed row is used instead."""
    import json
    import sqlite3
    from herdr_ctl.orchestrator import opencode_last_user_prompt
    class _A:
        class h:
            agent_get = staticmethod(lambda t: {})
    _opencode2_db(tmp_path, monkeypatch, _A, [(1000.0, "user", "옛날 입력")])
    con = sqlite3.connect(tmp_path / "xdg" / "opencode" / "opencode.db")
    rows = [
        ("msg_bad1", 5000, "not-json{"),
        ("msg_bad2", 4000, json.dumps({"files": []})),
        ("msg_bad3", 3000, json.dumps({"text": "   "})),
    ]
    for mid, ms, data in rows:
        con.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                    (mid, "ses_test0001abcd", "user", 9, ms, ms, data))
    con.commit()
    con.close()
    assert opencode_last_user_prompt("ses_test0001abcd") == 1000.0


def test_opencode_without_a_database_keeps_the_budget(two, tmp_path, monkeypatch):
    a, _ = _stale_budget(two)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "nothing"))
    real = a.h.agent_get
    a.h.agent_get = lambda t: {**real(t), "agent_session": {"agent": "opencode", "kind": "id",
                                                            "value": "ses_test0001abcd"}}
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, Actor("orch", "x-orch", "X"), ["x1"], "a")



def _orch_job(a, agent, created, ended, actor="x-orch", pid=None, pid_start=None):
    """An orchestrator job as hctrl records it in the private ledger (not the agent-writable run.json)."""
    from herdr_ctl.orchestrator import _ledger_path
    from herdr_ctl.state import read_json, write_json
    path = _ledger_path(a.project)
    jobs = read_json(path) or {}
    span = {"start": created, "end": ended, "pid": pid, "pid_start": pid_start}
    jobs[f"j{len(jobs) + 1:04d}"] = {"orch": actor, "created": created, "spans": [span]}
    write_json(path, jobs)


def test_time_a_work_agent_spends_does_not_use_up_the_orchestrator_budget(two):
    """Seen live: a work agent ran for over 2 hours on one `hctrl send`, and when it finished the
    orchestrator's next hctrl send was refused with the 120-minute limit."""
    import time as _t
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import read_json
    a, tab = _stale_budget(two)  # ask started 3 hours ago
    started = read_json(_budget_path(a, tab))["started"]
    orch = Actor("orch", "x-orch", "X")
    now = _t.time()
    _orch_job(a, "x1", started + 300, now - 600)      # the long job: 5 min in, until 10 min ago
    _orch_job(a, "x2", started + 600, now - 1200)     # a parallel one inside it counts once
    enforce(a, orch, ["x1"], "next")
    assert read_json(_budget_path(a, tab))["steps"] == 1


def test_orchestrator_own_time_still_hits_the_limit(two):
    import time as _t
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import read_json
    a, tab = _stale_budget(two)
    started = read_json(_budget_path(a, tab))["started"]
    orch = Actor("orch", "x-orch", "X")
    now = _t.time()
    _orch_job(a, "x1", started + 60, started + 600)               # only 9 minutes of agent work
    _orch_job(a, "x1", started - 7200, now - 60, actor="y-orch")  # another orchestrator's job
    _orch_job(a, "x2", started - 3600, started + 30)              # before this ask: clipped
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, orch, ["x1"], "a")


def test_a_running_job_pauses_the_orchestrator_clock(two):
    import os
    import time as _t
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import proc_start, read_json
    a, tab = _stale_budget(two)
    started = read_json(_budget_path(a, tab))["started"]
    orch = Actor("orch", "x-orch", "X")
    _orch_job(a, "x1", started + 120, None, pid=os.getpid(), pid_start=proc_start(os.getpid()))
    enforce(a, orch, ["x1"], "parallel")  # still working: the orchestrator is only waiting
    assert _t.time() - started > 2 * 3600


def test_a_job_whose_worker_died_does_not_pause_the_clock(two):
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.state import read_json
    a, tab = _stale_budget(two)
    started = read_json(_budget_path(a, tab))["started"]
    _orch_job(a, "x1", started + 60, None, pid=2 ** 22 + 7, pid_start="1")  # no such process
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, Actor("orch", "x-orch", "X"), ["x1"], "a")


def test_a_forged_run_record_does_not_pause_the_clock(two):
    """runs/ is under .herdr-flow, which a work agent can edit: a run.json claiming a long-running
    orchestrator job must not stop the time limit."""
    from herdr_ctl.orchestrator import _budget_path
    from herdr_ctl.runner import _new_id, save_run
    from herdr_ctl.state import read_json
    a, tab = _stale_budget(two)
    started = read_json(_budget_path(a, tab))["started"]
    rid = _new_id(a.project, "j")
    save_run(a.project, {"id": rid, "kind": "job", "flow": "send:x1", "status": "running", "current": 0,
                         "steps": [], "created": started, "actor": "x-orch", "pid": None})
    with pytest.raises(LimitExceeded, match="시간 상한"):
        enforce(a, Actor("orch", "x-orch", "X"), ["x1"], "a")


def test_the_ledger_records_when_an_orchestrator_job_ran(two):
    from herdr_ctl.orchestrator import _ledger_path, record_orch_job
    from herdr_ctl.runner import create_job, execute
    from herdr_ctl.state import read_json
    a, _ = two
    user_job = create_job(a.project, "x1", "사용자 지시", None)
    record_orch_job(a, Actor("user"), user_job)
    rec = create_job(a.project, "x1", "구현해줘", None, actor="x-orch")
    record_orch_job(a, Actor("orch", "x-orch", "X"), rec)
    execute(a, rec)
    jobs = read_json(_ledger_path(a.project))
    assert set(jobs) == {rec["id"]}
    (span,) = jobs[rec["id"]]["spans"]
    assert span["end"] >= span["start"] >= rec["created"]
