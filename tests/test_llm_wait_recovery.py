"""llmwait의 복구 기록(recovered)과 경계값: finish / hold / safe_recovered, hc 헤더 줄, `hctrl status`의 복구 표시.
표시 전용이라 재시도 시점이나 횟수는 여기서 검증하지 않는다 (그건 test_llm_wait.py / test_orch_resume.py)."""
import time

import pytest
from conftest import make_project
from test_orch_resume import ERR, ORCH, TAIL, lv, show  # noqa: F401
from test_unattended import actx  # noqa: F401

from herdr_ctl import llmwait
from herdr_ctl import orchresume as O
from herdr_ctl import watch as W
from herdr_ctl.up import status

T = 1000.0


@pytest.fixture
def proj(tmp_path):
    return make_project(tmp_path)


# ------------------------------------------------------------------ safe_recovered (hctrl's own waits)
def test_safe_recovered_records_an_hctrl_recovery(proj):
    llmwait.safe_recovered(proj, "a", llmwait.HCTRL, 3, T - 130, now=T)
    e = llmwait.load(proj, T)["a"]
    assert e == {"source": "hctrl", "recovered": {"n": 3, "took_s": 130.0, "at": T, "first_at": T - 130}}
    assert llmwait.describe(e) == "✓ 복구됨 (3회, 2분 걸림)" and llmwait.level(e) == "ok"


def test_safe_recovered_without_a_first_error_time_took_zero_seconds(proj):
    llmwait.safe_recovered(proj, "a", llmwait.HCTRL, 1, None, now=T)
    assert llmwait.load(proj, T)["a"]["recovered"] == {"n": 1, "took_s": 0.0, "at": T, "first_at": T}


def test_safe_recovered_writes_nothing_for_zero_attempts(proj):
    llmwait.safe_recovered(proj, "a", llmwait.HCTRL, 0, T - 5, now=T)
    assert llmwait.load(proj, T) == {}


def test_safe_recovered_does_not_overwrite_a_wait_that_is_on_again(proj):
    llmwait.set_wait(proj, "a", llmwait.HCTRL, T + 30, 2, 10, now=T)
    llmwait.safe_recovered(proj, "a", llmwait.HCTRL, 2, T - 5, now=T + 1)
    e = llmwait.load(proj, T + 1)["a"]
    assert "recovered" not in e and e["until"] == T + 30 and e["n"] == 2


# ------------------------------------------------------------------ finish (the wait of one source is over)
def test_finish_is_a_no_op_without_an_entry_or_for_another_source(proj):
    llmwait.finish(proj, "a", llmwait.CLAUDE, now=T)  # no entry at all
    assert llmwait.load(proj, T) == {}
    llmwait.set_wait(proj, "a", llmwait.HCTRL, T + 30, 1, 10, now=T)
    llmwait.finish(proj, "a", llmwait.CLAUDE, now=T + 5)  # hctrl's wait is not claude's to finish
    assert "recovered" not in llmwait.load(proj, T + 5)["a"]


def test_finish_takes_the_time_from_the_first_error_of_the_run(proj):
    llmwait.set_wait(proj, "a", llmwait.HCTRL, T + 30, 1, 10, now=T)
    llmwait.set_wait(proj, "a", llmwait.HCTRL, T + 90, 2, 10, now=T + 55)  # next retry: first_at is kept
    llmwait.finish(proj, "a", llmwait.HCTRL, now=T + 100)
    assert llmwait.load(proj, T + 100)["a"]["recovered"] == {"n": 2, "took_s": 100.0, "at": T + 100, "first_at": T}


# ------------------------------------------------------------------ hold (Claude Code hides its retry line)
def test_hold_keeps_a_claude_entry_until_hold_s_after_it_was_last_seen(proj):
    llmwait.set_wait(proj, "a", llmwait.CLAUDE, T + 5, 2, 10, now=T)
    llmwait.hold(proj, "a", now=T + llmwait.HOLD_S)  # exactly HOLD_S: still held
    assert "recovered" not in llmwait.load(proj, T + llmwait.HOLD_S)["a"]
    llmwait.hold(proj, "a", now=T + llmwait.HOLD_S + 1)  # past it: finished as recovered
    e = llmwait.load(proj, T + llmwait.HOLD_S + 1)["a"]
    assert e["recovered"]["n"] == 2 and e["recovered"]["took_s"] == llmwait.HOLD_S + 1


def test_hold_never_touches_an_hctrl_entry_or_a_missing_one(proj):
    llmwait.hold(proj, "nobody", now=T)  # no entry: nothing happens, no error
    llmwait.set_wait(proj, "h", llmwait.HCTRL, T + 5, 1, 10, now=T)
    llmwait.hold(proj, "h", now=T + 500)
    e = llmwait.load(proj, T + 1)["h"]
    assert e["source"] == llmwait.HCTRL and "until" in e and "recovered" not in e


# ------------------------------------------------------------------ hc header line and `hctrl status`
def test_wait_lines_name_the_tab_on_all_and_show_the_recovery_without_reason(actx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("NO_COLOR", "1")
    menu = W.Menu(actx.project)
    tabs = [{"name": "X", "members": ["x1"]}, {"name": "Y", "members": ["y1"]}]
    t = time.time()
    menu.target = None
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, t + 60, 2, 10, "529 Overloaded", now=t)
    line = menu.wait_lines(tabs)
    assert len(line) == 1 and line[0].startswith("⏳ X/x1  재시도 ") and "· 첫 오류 " in line[0]
    assert line[0].endswith("· 529 Overloaded")
    llmwait.finish(actx.project, "x1", llmwait.HCTRL, now=t + 10)
    assert menu.wait_lines(tabs) == ["✓ X/x1  ✓ 복구됨 (2회, 10초 걸림)"]  # no reason, no 첫 오류 on a recovery
    menu.target = "X"  # a single tab: the tab name is dropped
    assert menu.wait_lines(tabs) == ["✓ x1  ✓ 복구됨 (2회, 10초 걸림)"]


def test_status_shows_a_recovery_without_the_waiting_mark(actx):  # noqa: F811
    llmwait.set_wait(actx.project, "x1", llmwait.HCTRL, time.time() + 60, 3, 10, "529")
    llmwait.finish(actx.project, "x1", llmwait.HCTRL)
    x1 = next(ln for ln in status(actx) if ln.lstrip().startswith("x1 "))
    assert "✓ 복구됨 (3회" in x1 and "⏳" not in x1


# ------------------------------------------------------------------ orchestrator: no recovery record at a normal end (known gap)
def test_orch_normal_end_after_a_resume_leaves_no_recovered_record_yet(lv):  # noqa: F811
    # Characterization of a known gap, not a wanted behaviour: the streak reset (where the orchestrator's recovery is
    # recorded) runs only when the next error is judged, so a turn that simply ends normally shows no "✓ 복구됨" for it.
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    r.tick(lv, now=100)
    r.tick(lv, now=104)  # first error: wait published
    r.tick(lv, now=110)  # resume sent
    lv.h.agents[ORCH].status = "working"
    r.tick(lv, now=112)
    lv.h.agents[ORCH].status = "done"  # the turn ends normally
    show(lv, TAIL)
    r.tick(lv, now=140)  # well past the streak-reset window
    assert ORCH not in llmwait.load(lv.project, 140)
