"""LLM retry wait shown to the user (llmwait): shared state, the writers (runner, orchresume, progress) and the readers
(hc tab pane names and header, `hctrl status`). Display only: nothing here changes when or how often a retry happens."""
import os
import subprocess
import time

import pytest

from herdr_ctl import llmwait
from herdr_ctl import orchresume as O
from herdr_ctl import progress
from herdr_ctl import watch as W
from herdr_ctl.up import status
from conftest import make_project
from test_llm_progress import erring, run_one, screen  # noqa: F401
from test_orch_resume import ERR, ORCH, TAIL, lv, show  # noqa: F401
from test_unattended import actx  # noqa: F401


@pytest.fixture
def proj(tmp_path):
    return make_project(tmp_path)


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


# ------------------------------------------------------------------ shared state
def test_set_load_clear(proj):
    t = time.time()
    llmwait.set_wait(proj, "a", llmwait.HCTRL, t + 40, 3, 10, "529 Overloaded " + "x" * 200)
    e = llmwait.load(proj, t)["a"]
    assert e["source"] == "hctrl" and e["n"] == 3 and e["max"] == 10 and e["pid"] == os.getpid()
    assert len(e["reason"]) == llmwait.REASON_MAX and e["until"] == t + 40
    llmwait.clear(proj, "a")
    assert llmwait.load(proj) == {}
    llmwait.clear(proj, "never-there")  # no error


def test_entry_expires_30s_after_its_wait_ended(proj):
    t = time.time()
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 5, 1, 10)
    assert "a" in llmwait.load(proj, t + 5 + 29)
    assert "a" not in llmwait.load(proj, t + 5 + 31)


def test_dead_hctrl_process_entry_is_ignored_but_claude_has_no_pid(proj):
    t = time.time()
    llmwait.set_wait(proj, "a", llmwait.HCTRL, t + 60, 1, 10, pid=dead_pid())
    llmwait.set_wait(proj, "b", llmwait.CLAUDE, t + 60, 1, 10)
    assert set(llmwait.load(proj, t)) == {"b"}


def test_clear_only_touches_the_given_source_and_hctrl_wins(proj):
    t = time.time()
    llmwait.set_wait(proj, "a", llmwait.HCTRL, t + 60, 1, 10)
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 5, 2, 10)  # does not replace hctrl's
    assert llmwait.load(proj)["a"]["source"] == "hctrl"
    llmwait.clear(proj, "a", llmwait.CLAUDE)
    assert "a" in llmwait.load(proj)
    llmwait.clear(proj, "a", llmwait.HCTRL)
    assert llmwait.load(proj) == {}


def test_describe_and_pane_label():
    e = {"source": "hctrl", "until": 1000.0, "n": 3, "max": 10}
    assert llmwait.describe(e, 958.0) == "LLM 재시도 42초 후 (3/10)"
    assert llmwait.describe(e, 1000.0) == "LLM 재시도 중 (3/10)"
    assert llmwait.pane_label("x1", e, 958.0) == "hctrl:x1 ⏳ LLM 재시도 42초 후 (3/10)"
    c = {"source": "claude", "until": 1000.0, "n": 4, "max": 10}
    assert llmwait.pane_label("x1", c, 996.0) == "hctrl:x1 ⏳ Claude 자체 재시도 4초 후 (4/10)"
    assert llmwait.pane_label("x1", c, 1005.0) == "hctrl:x1 ⏳ Claude 자체 재시도 중 (4/10)"
    assert llmwait.pane_label("x1", None) == "hctrl:x1"


# ------------------------------------------------------------------ runner (work agents)
def watch_sets(monkeypatch, project):
    seen = []
    orig = llmwait.safe_set

    def spy(*a, **k):
        orig(*a, **k)
        seen.append(llmwait.load(project).get(a[1]))
    monkeypatch.setattr(llmwait, "safe_set", spy)
    return seen


def test_runner_publishes_the_wait_and_removes_it_after(actx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.2")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    seen = watch_sets(monkeypatch, actx.project)
    erring(actx)
    rec = run_one(actx)
    assert rec["status"] == "done"
    assert len(seen) == 1 and seen[0]["source"] == "hctrl" and seen[0]["n"] == 1 and seen[0]["max"] == 10
    assert seen[0]["pid"] == os.getpid() and "529" in seen[0]["reason"] and seen[0]["until"] > time.time() - 5
    assert llmwait.load(actx.project) == {}


def test_runner_removes_the_wait_when_the_agent_got_going_by_itself(actx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_LLM_RETRY_S", "5")
    from herdr_ctl.runner import Runner, create_run
    r = Runner(actx, create_run(actx.project, actx.cfg.flows["one"]))
    screen(actx).output += "● API Error: 529 Overloaded\n✻ Worked for 1s\n"
    seen = watch_sets(monkeypatch, actx.project)
    states = iter(["idle", "idle", "working"])  # after a moment someone (the user) gets it going again
    monkeypatch.setattr(r, "_status", lambda name: next(states))
    res = r._llm_recover({"sent_at": time.time()}, "x1", actx.project.flow_dir / "o.md", time.time() + 60)
    assert res == ("busy", False) and len(seen) == 1 and seen[0]["n"] == 1 and llmwait.load(actx.project) == {}


def test_runner_removes_the_wait_when_the_wait_raises(actx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_LLM_RETRY_S", "5")
    from herdr_ctl.runner import Runner, create_run
    r = Runner(actx, create_run(actx.project, actx.cfg.flows["one"]))
    screen(actx).output += "● API Error: 529 Overloaded\n✻ Worked for 1s\n"

    def boom(name):
        raise KeyboardInterrupt
    monkeypatch.setattr(r, "_status", boom)
    with pytest.raises(KeyboardInterrupt):
        r._llm_recover({"sent_at": time.time()}, "x1", actx.project.flow_dir / "o.md", time.time() + 60)
    assert llmwait.load(actx.project) == {}


def llm_notes(ctx):
    return [n for n in ctx.h.notifications if "LLM 오류 —" in n[0]]


def test_only_the_first_wait_of_a_run_of_errors_notifies(actx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    erring(actx, then_ok_on=4)  # three errors in a row, then the result
    rec = run_one(actx)
    assert rec["status"] == "done" and len(rec["steps"][0]["llm_resumes"]) == 3
    notes = llm_notes(actx)
    assert len(notes) == 1 and notes[0][0] == "hctrl: x1 LLM 오류 — 0.05초 후 재시도" and "529" in notes[0][1]


# ------------------------------------------------------------------ orchestrator
def test_orch_pending_wait_is_published_and_removed_when_the_resume_is_sent(lv):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    r.tick(lv, now=100)
    assert llmwait.load(lv.project, 100) == {}  # still settling: no wait yet
    r.tick(lv, now=104)
    e = llmwait.load(lv.project, 104)[ORCH]
    assert e["source"] == "hctrl" and e["until"] == 110 and e["n"] == 1 and e["max"] == 10 and "529" in e["reason"]
    assert e["pid"] == os.getpid()
    r.tick(lv, now=107)
    assert ORCH in llmwait.load(lv.project, 107)
    notes = [n for n in lv.h.notifications if n[0].startswith(f"hctrl: {ORCH} LLM 오류")]
    assert len(notes) == 1 and notes[0][0] == f"hctrl: {ORCH} LLM 오류 — 10초 후 재시도"  # ticks 104 and 107: once
    r.tick(lv, now=110)  # resume sent
    assert len([p for p in lv.h.agents[ORCH].prompts if p == O.ORCH_RESUME_TEXT]) == 1
    assert llmwait.load(lv.project, 110) == {}


def test_orch_second_wait_shows_n2_and_does_not_notify_again(lv):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    for t in (100, 104, 110):
        r.tick(lv, now=t)
    lv.h.agents[ORCH].status = "done"  # the resumed turn failed again, same screen
    for t in (112, 116):
        r.tick(lv, now=t)
    assert llmwait.load(lv.project, 116)[ORCH]["n"] == 2
    assert len([n for n in lv.h.notifications if "LLM 오류 —" in n[0]]) == 1


def test_orch_wait_is_removed_when_the_user_gets_in_the_way(lv):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    r.tick(lv, now=100)
    r.tick(lv, now=104)
    assert ORCH in llmwait.load(lv.project, 104)
    show(lv, ERR + TAIL.replace("❯ ", "❯ 직접 쓰는 중"))  # a draft in the input box: consumed
    r.tick(lv, now=106)
    assert llmwait.load(lv.project, 106) == {}


def test_orch_wait_is_removed_when_it_starts_working(lv):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    r.tick(lv, now=100)
    r.tick(lv, now=104)
    lv.h.agents[ORCH].status = "working"
    r.tick(lv, now=106)
    assert llmwait.load(lv.project, 106) == {}


# ------------------------------------------------------------------ progress: Claude Code's own retry line
RETRY = "● 작업 중\n✻ 529 Overloaded · Retrying in 7s · attempt 4/10\n"


def test_claude_retry_line_parsing():
    assert progress.claude_retry(RETRY) == (7, 4, 10, "529 Overloaded")
    assert progress.claude_retry("  ⎿ API Error: 529 overloaded\n✻ Retrying in 12s · attempt 2/10\n") == (12, 2, 10, "API Error: 529 overloaded")
    assert progress.claude_retry("● Retrying in 4s · attempt 1/3 is what the docs say\n" + "x\n" * 30) is None  # not near the end
    assert progress.claude_retry("● 정상 작업\n") is None


def test_progress_sets_a_claude_entry_and_clears_it_when_the_line_is_gone(actx):  # noqa: F811
    actx.h.agents["x1"].status = "working"
    screen(actx).output = RETRY
    now = time.time()
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=now)
    e = llmwait.load(actx.project)["x1"]
    assert e["source"] == "claude" and e["n"] == 4 and e["max"] == 10 and abs(e["until"] - (now + 7)) < 1
    assert e["reason"] == "529 Overloaded" and "pid" not in e
    screen(actx).output = "● 계속 작업합니다\n"
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=now + 10)
    assert llmwait.load(actx.project) == {}


def test_progress_clears_the_claude_entry_when_the_agent_stops_working(actx):  # noqa: F811
    actx.h.agents["x1"].status = "working"
    screen(actx).output = RETRY
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=time.time())
    assert "x1" in llmwait.load(actx.project)
    actx.h.agents["x1"].status = "idle"
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=time.time() + 10)
    assert llmwait.load(actx.project) == {}


def test_progress_leaves_hctrl_entries_alone_and_notifies_nothing(actx):  # noqa: F811
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, time.time() + 60, 2, 10, "529")
    actx.h.agents["x1"].status = "working"
    screen(actx).output = RETRY
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=time.time())
    assert llmwait.load(actx.project)["x1"]["source"] == "hctrl"
    screen(actx).output = "● 계속\n"
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=time.time() + 10)
    assert llmwait.load(actx.project)["x1"]["source"] == "hctrl"
    assert not [n for n in actx.h.notifications if "LLM" in n[0]]


# ------------------------------------------------------------------ the hc tab: pane names
def label(ctx, name):
    return ctx.h._pane(ctx.state.member(name)["pane_id"]).label


def counting(h):
    calls = []
    orig = h.pane_rename
    h.pane_rename = lambda pane, text: (calls.append((pane, text)), orig(pane, text))[1]
    return calls


def test_pane_names_follow_the_wait_and_rename_only_on_change(actx):  # noqa: F811
    last, now = {}, time.time()
    W.sync_wait_labels(actx.project, actx.h, last, now)
    assert label(actx, "x1") == "hctrl:x1" and label(actx, "x2") == "hctrl:x2"
    calls = counting(actx.h)
    W.sync_wait_labels(actx.project, actx.h, last, now)
    assert calls == []  # nothing changed: herdr is not called
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, now + 42, 3, 10, "529")
    W.sync_wait_labels(actx.project, actx.h, last, now)
    assert label(actx, "x1") == "hctrl:x1 ⏳ LLM 재시도 42초 후 (3/10)" and label(actx, "x2") == "hctrl:x2"
    assert len(calls) == 1
    W.sync_wait_labels(actx.project, actx.h, last, now + 2)
    assert label(actx, "x1") == "hctrl:x1 ⏳ LLM 재시도 40초 후 (3/10)"
    W.sync_wait_labels(actx.project, actx.h, last, now + 2)
    assert len(calls) == 2
    llmwait.clear(actx.project, "x1")
    W.sync_wait_labels(actx.project, actx.h, last, now + 3)
    assert label(actx, "x1") == "hctrl:x1" and len(calls) == 3
    W.sync_wait_labels(actx.project, actx.h, last, now + 4)
    assert len(calls) == 3


def test_claude_own_retry_label_and_hctrl_wins(actx):  # noqa: F811
    now = time.time()
    llmwait.set_wait(actx.project, "x1", llmwait.CLAUDE, now + 8, 4, 10)
    last = {}
    W.sync_wait_labels(actx.project, actx.h, last, now)
    assert label(actx, "x1") == "hctrl:x1 ⏳ Claude 자체 재시도 8초 후 (4/10)"
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, now + 30, 1, 10)
    W.sync_wait_labels(actx.project, actx.h, last, now)
    assert label(actx, "x1") == "hctrl:x1 ⏳ LLM 재시도 30초 후 (1/10)"


def test_watcher_start_restores_a_decorated_name_left_behind(actx):  # noqa: F811
    pane = actx.state.member("x1")["pane_id"]
    actx.h.pane_rename(pane, "hctrl:x1 ⏳ LLM 재시도 5초 후 (1/10)")  # an earlier watcher died mid-wait
    W.sync_wait_labels(actx.project, actx.h, {}, time.time())
    assert label(actx, "x1") == "hctrl:x1"


def test_watch_loop_syncs_labels_each_tick(actx, monkeypatch):  # noqa: F811
    monkeypatch.setattr(W, "watch_once", lambda *a, **k: ("sig", None, None))
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, time.time() + 90, 2, 10)
    W.watch_loop(actx.project, actx.h, interval=0.01, iterations=1)
    assert label(actx, "x1").startswith("hctrl:x1 ⏳ LLM 재시도 ") and "(2/10)" in label(actx, "x1")


# ------------------------------------------------------------------ the hc tab: header, and hctrl status
def test_header_has_a_line_only_while_something_waits(actx):  # noqa: F811
    menu = W.Menu(actx.project)
    menu.target = None
    base = menu.header_lines()
    assert not [ln for ln in base if "⏳" in ln]
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, time.time() + 42, 3, 10, "529 Overloaded " + "z" * 100)
    lines = menu.header_lines()
    assert lines[:-1] == base and lines[-1].startswith("⏳ X/x1  LLM 재시도 4") and "초 후 (3/10) · 529 Overloaded" in lines[-1]
    assert len(lines[-1].split(" · ", 1)[1]) == 60  # reason cut to 60
    menu.target = "X"
    assert menu.header_lines()[-1].startswith("⏳ X/x1")
    menu.target = "Y"  # another tab's agent is not mine to show
    assert not [ln for ln in menu.header_lines() if "⏳" in ln]
    llmwait.clear(actx.project, "x1")
    menu.target = None
    assert menu.header_lines() == base


def test_status_shows_the_wait_next_to_the_agent(actx):  # noqa: F811
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, time.time() + 42, 3, 10, "529")
    lines = status(actx)
    x1 = next(ln for ln in lines if ln.lstrip().startswith("x1 "))
    x2 = next(ln for ln in lines if ln.lstrip().startswith("x2 "))
    assert "⏳ LLM 재시도 4" in x1 and "초 후 (3/10)" in x1 and "⏳" not in x2
