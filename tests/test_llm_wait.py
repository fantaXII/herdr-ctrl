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
    llmwait.set_wait(proj, "a", llmwait.HCTRL, t + 5, 1, 10)
    assert "a" in llmwait.load(proj, t + 5 + 29)
    assert "a" not in llmwait.load(proj, t + 5 + 31)


def test_claude_entry_is_held_until_hold_s_after_the_line_was_last_seen(proj):
    t = 1000.0
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 5, 1, 10, now=t)
    assert "a" in llmwait.load(proj, t + 5 + 31)  # the retry itself is on: Claude Code hid its line, the entry stays
    assert "a" in llmwait.load(proj, t + llmwait.HOLD_S + llmwait.GRACE_S)
    assert "a" not in llmwait.load(proj, t + llmwait.HOLD_S + llmwait.GRACE_S + 1)  # (the writer died)


def test_recovered_record_lives_recovered_s_and_a_new_wait_replaces_it(proj):
    t = 1000.0
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 5, 3, 10, "529", now=t)
    llmwait.finish(proj, "a", llmwait.CLAUDE, now=t + 125)
    e = llmwait.load(proj, t + 125)["a"]
    assert e["recovered"] == {"n": 3, "took_s": 125.0, "at": t + 125, "first_at": t} and llmwait.describe(e) == "✓ 복구됨 (3회, 2분 걸림)"
    llmwait.finish(proj, "a", llmwait.CLAUDE, now=t + 130)  # nothing to finish twice
    assert llmwait.load(proj, t + 125 + llmwait.RECOVERED_S)["a"]["recovered"]["at"] == t + 125
    assert "a" not in llmwait.load(proj, t + 125 + llmwait.RECOVERED_S + 1)
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 200, 1, 10, now=t + 190)
    assert "recovered" not in llmwait.load(proj, t + 190)["a"] and llmwait.load(proj, t + 190)["a"]["first_at"] == t + 190


def test_first_at_is_kept_over_one_run_of_retries(proj):
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, 1005, 1, 10, now=1000)
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, 1030, 2, 10, now=1025)
    assert llmwait.load(proj, 1026)["a"]["first_at"] == 1000 and llmwait.load(proj, 1026)["a"]["n"] == 2
    llmwait.set_wait(proj, "b", llmwait.HCTRL, 1070, 1, 10, first_at=900, now=1000)
    assert llmwait.load(proj, 1000)["b"]["first_at"] == 900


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
    assert llmwait.describe(e, 958.0) == "재시도 42초 후 (3/10)"
    assert llmwait.describe(e, 1000.0) == "재시도 중 (3/10)"
    assert llmwait.pane_label("x1", e, 958.0) == "🟡 재시도 42초 후 (3/10) │ hctrl:x1"
    c = {"source": "claude", "until": 1000.0, "n": 4, "max": 10}
    assert llmwait.pane_label("x1", c, 996.0) == "🟡 재시도 4초 후 (4/10) │ hctrl:x1"
    assert llmwait.pane_label("x1", c, 1005.0) == "🟡 재시도 중 (4/10) │ hctrl:x1"
    assert llmwait.pane_label("x1", None) == "hctrl:x1"


def test_pane_label_turns_red_from_attempt_7_whatever_the_max_and_green_when_recovered():
    for n, mx, dot in ((6, 10, "🟡"), (7, 10, "🔴"), (6, 6, "🟡"), (7, 7, "🔴"), (7, 20, "🔴")):
        e = {"source": "claude", "until": 1000.0, "n": n, "max": mx}
        assert llmwait.pane_label("x1", e, 996.0) == f"{dot} 재시도 4초 후 ({n}/{mx}) │ hctrl:x1", (n, mx)
    r = {"source": "claude", "recovered": {"n": 8, "took_s": 90, "at": 1000.0}}
    assert llmwait.pane_label("x1", r, 1001.0) == "🟢 ✓ 복구됨 (8회, 1분 걸림) │ hctrl:x1"
    assert llmwait.describe({"source": "hctrl", "recovered": {"n": 2, "took_s": 40, "at": 1.0}}) == "✓ 복구됨 (2회, 40초 걸림)"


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
    assert seen[0]["first_at"] <= seen[0]["at"]
    e = llmwait.load(actx.project)["x1"]  # the wait is gone; what is left is the record that it got through
    assert "until" not in e and e["recovered"]["n"] == 1 and e["recovered"]["took_s"] >= 0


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
    screen(actx).output = "● 계속 작업합니다\n"  # Claude Code hides the line while it really retries: the entry stays
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=now + 10)
    e = llmwait.load(actx.project, now + 10)["x1"]
    assert e["n"] == 4 and e["first_at"] == now and llmwait.describe(e, now + 10) == "재시도 중 (4/10)"
    screen(actx).output = "✻ 529 Overloaded · Retrying in 30s · attempt 5/10\n"  # ... and the count goes on when it is back
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=now + 20)
    e = llmwait.load(actx.project, now + 20)["x1"]
    assert e["n"] == 5 and e["first_at"] == now
    screen(actx).output = "● 계속 작업합니다\n"
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=now + 20 + llmwait.HOLD_S - 1)
    assert "recovered" not in llmwait.load(actx.project, now + 20 + llmwait.HOLD_S - 1)["x1"]  # (until: its 30s wait still runs)
    late = now + 20 + 30 + llmwait.HOLD_S + 1
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=late)  # the line stayed away longer than HOLD_S
    assert llmwait.load(actx.project, late)["x1"]["recovered"] == {"n": 5, "took_s": late - now, "at": late, "first_at": now}
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=late + 60)  # still working: the record is not touched
    assert llmwait.load(actx.project, late + 60)["x1"]["recovered"]["at"] == late


def test_progress_clears_the_claude_entry_when_the_agent_stops_working(actx):  # noqa: F811
    actx.h.agents["x1"].status = "working"
    screen(actx).output = RETRY
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=time.time())
    assert "x1" in llmwait.load(actx.project)
    actx.h.agents["x1"].status = "idle"
    t = time.time() + 10
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=t)
    e = llmwait.load(actx.project, t)["x1"]  # left the hold at once, with the record of how it went
    assert e["source"] == "claude" and e["recovered"]["n"] == 4 and "until" not in e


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
    assert label(actx, "x1") == "🟡 재시도 42초 후 (3/10) │ hctrl:x1" and label(actx, "x2") == "hctrl:x2"
    assert len(calls) == 1
    W.sync_wait_labels(actx.project, actx.h, last, now + 2)
    assert label(actx, "x1") == "🟡 재시도 40초 후 (3/10) │ hctrl:x1"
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
    assert label(actx, "x1") == "🟡 재시도 8초 후 (4/10) │ hctrl:x1"
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, now + 30, 1, 10)
    W.sync_wait_labels(actx.project, actx.h, last, now)
    assert label(actx, "x1") == "🟡 재시도 30초 후 (1/10) │ hctrl:x1"


def test_watcher_start_restores_a_decorated_name_left_behind(actx):  # noqa: F811
    pane = actx.state.member("x1")["pane_id"]
    actx.h.pane_rename(pane, "🟡 재시도 5초 후 (1/10) │ hctrl:x1")  # an earlier watcher died mid-wait
    W.sync_wait_labels(actx.project, actx.h, {}, time.time())
    assert label(actx, "x1") == "hctrl:x1"


def test_watch_loop_syncs_labels_each_tick(actx, monkeypatch):  # noqa: F811
    monkeypatch.setattr(W, "watch_once", lambda *a, **k: ("sig", None, None))
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, time.time() + 90, 2, 10)
    W.watch_loop(actx.project, actx.h, interval=0.01, iterations=1)
    assert label(actx, "x1").startswith("🟡 재시도 ") and "(2/10) │ hctrl:x1" in label(actx, "x1")


# ------------------------------------------------------------------ the hc tab: header, and hctrl status
YELLOW, RED, GREEN, RESET = "\x1b[30;43m", "\x1b[97;41m", "\x1b[32m", "\x1b[0m"


def test_header_has_a_line_only_while_something_waits(actx, monkeypatch):  # noqa: F811
    monkeypatch.delenv("NO_COLOR", raising=False)
    menu = W.Menu(actx.project)
    menu.target = None
    base = menu.header_lines()
    assert not [ln for ln in base if "⏳" in ln]
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, time.time() + 42, 3, 10, "529 Overloaded " + "z" * 100)
    lines = menu.header_lines()
    plain = W._ANSI.sub("", lines[-1])
    assert lines[:-1] == base and lines[-1].startswith(YELLOW + "⏳ X/x1  재시도 4") and lines[-1].endswith(RESET)
    assert "초 후 (3/10) · 첫 오류 " in plain and " · 529 Overloaded" in plain
    assert len(plain.split(" · ", 2)[2]) == 60  # reason cut to 60
    menu.target = "X"  # a single tab: no tab name in front of the agent
    assert W._ANSI.sub("", menu.header_lines()[-1]).startswith("⏳ x1  재시도 4")
    menu.target = "Y"  # another tab's agent is not mine to show
    assert not [ln for ln in menu.header_lines() if "⏳" in ln]
    llmwait.clear(actx.project, "x1")
    menu.target = None
    assert menu.header_lines() == base


def test_header_colours_by_attempt_and_recovery_and_no_colour(actx, monkeypatch):  # noqa: F811
    monkeypatch.delenv("NO_COLOR", raising=False)
    menu = W.Menu(actx.project)
    menu.target = None
    t = time.time()
    for n, colour in ((1, YELLOW), (6, YELLOW), (7, RED), (10, RED)):
        llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, t + 5, n, 10)
        assert menu.header_lines()[-1].startswith(colour + "⏳"), n
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, t + 5, 7, 7)  # max does not matter
    assert menu.header_lines()[-1].startswith(RED)
    llmwait.finish(actx.project, "x1", llmwait.HCTRL, now=t + 130)
    line = menu.header_lines()[-1]
    assert line == f"{GREEN}✓ X/x1  ✓ 복구됨 (7회, 2분 걸림){RESET}"
    monkeypatch.setenv("NO_COLOR", "1")
    assert menu.header_lines()[-1] == "✓ X/x1  ✓ 복구됨 (7회, 2분 걸림)"
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, t + 5, 7, 10)
    assert "\x1b" not in menu.header_lines()[-1] and menu.header_lines()[-1].startswith("⏳ X/x1  재시도 ")


def test_clip_does_not_count_colour_codes():
    text = f"{YELLOW}⏳ ab한글cd{RESET}"
    assert W._clip(text, 100) == text
    assert W._clip(text, 5) == f"{YELLOW}⏳ ab{RESET}"  # ⏳ is 2 columns: 5 columns end after "ab"
    assert W._clip("plain 한글", 8) == "plain 한"
    assert W._clip(f"{RED}x{RESET}yz", 2) == f"{RED}x{RESET}y"  # closed colour: no second reset


def test_status_shows_the_wait_next_to_the_agent(actx):  # noqa: F811
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, time.time() + 42, 3, 10, "529")
    lines = status(actx)
    x1 = next(ln for ln in lines if ln.lstrip().startswith("x1 "))
    x2 = next(ln for ln in lines if ln.lstrip().startswith("x2 "))
    assert "⏳ 재시도 4" in x1 and "초 후 (3/10)" in x1 and "⏳" not in x2


# ------------------------------------------------------------------ review fixes (r0001): false "recovered", long requests, orchestrator
def _working_claude(actx, now):  # noqa: F811
    actx.h.agents["x1"].status = "working"
    screen(actx).output = RETRY
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=now)


@pytest.mark.parametrize("status, text, recovered", [
    ("idle", "● 끝냈습니다\n", True),
    ("done", "● 끝냈습니다\n", True),
    ("idle", "● API Error: 529 Overloaded\n✻ Worked for 1s\n", False),  # stopped because of the error: no 🟢
    ("blocked", "● 끝냈습니다\n", False),
    ("idle", None, False),  # screen unreadable
])
def test_leaving_working_is_a_recovery_only_when_it_rests_without_an_error(actx, status, text, recovered, monkeypatch):  # noqa: F811
    t = time.time()
    _working_claude(actx, t)
    actx.h.agents["x1"].status = status
    if text is None:
        from herdr_ctl.herdr import HerdrError

        def boom(*a, **k):
            raise HerdrError("x", "gone")
        monkeypatch.setattr(actx.h, "pane_read", boom)
    else:
        screen(actx).output = text
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=t + 10)
    e = llmwait.load(actx.project, t + 10).get("x1")
    if recovered:
        assert e["recovered"]["n"] == 4 and e["recovered"]["first_at"] == t
    else:
        assert e is None


def test_hold_lasts_90s_so_a_long_request_is_no_recovery(actx):  # noqa: F811
    assert llmwait.HOLD_S == 90.0
    t = 5000.0
    _working_claude(actx, t)
    screen(actx).output = "● 계속\n"
    progress.sample(actx.project, actx.cfg, actx.h, actx.state, now=t + 7 + 80)  # 80s since the line, request still running
    assert "recovered" not in llmwait.load(actx.project, t + 87)["x1"]


def test_a_retry_line_after_a_recovery_continues_the_same_run_when_n_does_not_go_back(proj):
    t = 1000.0
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 5, 4, 10, now=t)
    llmwait.finish(proj, "a", llmwait.CLAUDE, now=t + 100)
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 140, 5, 10, now=t + 130)  # within RECOVERED_S, n >= 4
    e = llmwait.load(proj, t + 130)["a"]
    assert "recovered" not in e and e["first_at"] == t and e["n"] == 5
    llmwait.finish(proj, "a", llmwait.CLAUDE, now=t + 200)
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 230, 1, 10, now=t + 220)  # n went back: a new run
    assert llmwait.load(proj, t + 220)["a"]["first_at"] == t + 220
    llmwait.finish(proj, "a", llmwait.CLAUDE, now=t + 300)
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, t + 600, 3, 10, now=t + 300 + llmwait.RECOVERED_S + 1)  # too late
    assert llmwait.load(proj, t + 600)["a"]["first_at"] == t + 300 + llmwait.RECOVERED_S + 1
    llmwait.set_wait(proj, "b", llmwait.HCTRL, t + 5, 2, 10, now=t)
    llmwait.finish(proj, "b", llmwait.HCTRL, now=t + 50)
    llmwait.set_wait(proj, "b", llmwait.CLAUDE, t + 90, 3, 10, now=t + 60)  # another source: not the same run
    assert llmwait.load(proj, t + 60)["b"]["first_at"] == t + 60


def test_orch_recovery_is_recorded_when_a_turn_ended_normally_without_waiting_for_the_next_error(lv, monkeypatch):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    for t in (100, 104, 110):
        r.tick(lv, now=t)  # resume sent
    assert r.st[ORCH]["streak"] == 1
    show(lv, "● 続き 정상 응답\n" + TAIL)  # the resumed turn went well: no error on screen
    monkeypatch.setattr(r, "_turn_succeeded", lambda *a: True)
    r.tick(lv, now=125)
    e = llmwait.load(lv.project, 125)[ORCH]
    assert e["recovered"]["n"] == 1 and e["recovered"]["first_at"] == 100 and e["recovered"]["at"] == 125
    assert r.st[ORCH]["streak"] == r.st[ORCH]["think_streak"] == 0
    r.tick(lv, now=130)  # nothing is recorded twice
    assert llmwait.load(lv.project, 130)[ORCH]["recovered"]["at"] == 125


def test_orch_no_recovery_without_proof_of_a_normal_turn(lv, monkeypatch):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    for t in (100, 104, 110):
        r.tick(lv, now=t)
    show(lv, "● 何か\n" + TAIL)
    monkeypatch.setattr(r, "_turn_succeeded", lambda *a: False)
    r.tick(lv, now=125)
    assert r.st[ORCH]["streak"] == 1 and llmwait.load(lv.project, 125).get(ORCH) is None


# ------------------------------------------------------------------ think turns (task.md 추가)
def drive(lv, r, monkeypatch, kinds, t=100.0):  # noqa: F811
    """Feed one error of each kind in turn (new ts each), ticking until it was resumed (or given up on). Returns the resumes sent."""
    show(lv, "● x\n" + TAIL)
    state = {}
    monkeypatch.setattr(r, "_hit", lambda *a: (state["kind"], "reason " + state["kind"], "● x\n" + TAIL, state["ts"]))
    for i, kind in enumerate(kinds):
        state["kind"], state["ts"] = kind, t * 10 + i
        for dt in (0, 4, 10):
            r.tick(lv, now=t + dt)
        t += 20
    return [p for p in lv.h.agents[ORCH].prompts if p in (O.ORCH_RESUME_TEXT, O.THINK_RESUME_TEXT)]


def test_think_turn_resets_the_error_count_and_counts_on_its_own(lv, monkeypatch):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    sent = drive(lv, r, monkeypatch, ["retry", "retry", "think"])
    s = r.st[ORCH]
    assert s["streak"] == 0 and s["think_streak"] == 1 and sent[-1] == O.THINK_RESUME_TEXT
    assert llmwait.load(lv.project, 160).get(ORCH, {}).get("recovered") is None  # a think turn is no recovery
    sent = drive(lv, r, monkeypatch, ["retry"], t=200.0)  # ... and the next API error counts from 1 again, think_streak untouched
    assert s["streak"] == 1 and s["think_streak"] == 1


def test_think_display_goes_on_with_the_think_count_from_the_first_error(lv, monkeypatch):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    drive(lv, r, monkeypatch, ["retry", "retry"])
    first = r.st[ORCH]["first_at"]  # the first error of the run (the entry itself is gone between waits)
    assert first == 100
    state = {"kind": "think", "ts": 2000.0}
    monkeypatch.setattr(r, "_hit", lambda *a: (state["kind"], "think", "● x\n" + TAIL, state["ts"]))
    r.tick(lv, now=300)
    r.tick(lv, now=304)  # pending: shown
    e = llmwait.load(lv.project, 304)[ORCH]
    assert e["n"] == 1 and e["max"] == O.THINK_MAX and e["first_at"] == first and "recovered" not in e


def test_think_turns_beyond_think_max_give_up(lv, monkeypatch):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    sent = drive(lv, r, monkeypatch, ["think"] * (O.THINK_MAX + 2))
    assert len(sent) == O.THINK_MAX and r.st[ORCH]["gave_up"] and r.st[ORCH]["think_streak"] == O.THINK_MAX


def test_alternating_errors_and_think_turns_still_end_by_the_think_cap(lv, monkeypatch):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    sent = drive(lv, r, monkeypatch, ["retry", "think"] * 6)
    s = r.st[ORCH]
    assert s["gave_up"] and s["think_streak"] == O.THINK_MAX
    assert len([p for p in sent if p == O.THINK_RESUME_TEXT]) == O.THINK_MAX and len(sent) <= 2 * O.THINK_MAX + 1
