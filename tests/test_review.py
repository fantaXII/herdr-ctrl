"""Loop v0.2 stage 2c, the pieces: round counting and the wait loop (no herdr), `hctrl verdict` and what it refuses,
the orchestrator's new-conversation prompt, the lines people see."""
import time

import pytest
from conftest import writes_out
from reviewhelp import ORCH, TASK, USER, WORKER, git, review_ctx, runner_of

from herdr_ctl import approval, ctxlimit, loopcmd, review, roles, snapshot
from herdr_ctl import runner as R
from herdr_ctl import unattended as ua
from herdr_ctl.orchestrator import Actor, _budget_path
from herdr_ctl.state import read_json


def repo(root):
    git(root, "init", "-q", "-b", "main")
    (root / "app.py").write_text("one\n")
    (root / ".gitignore").write_text(".herdr-flow/var/\n.herdr-flow/runs/\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")


def rnd(**kw):
    return {**review._new_round(), **kw}


# ---------------------------------------------------------------- counting (no files)
def test_first_tell_is_not_strike():
    for tell in (review.next_tell, review.tell_on_wait):
        r = rnd()
        assert tell(r, 10.0) and (r["strikes"], r["told_at"]) == (0, 10.0)


def test_three_retells_then_blocked():
    r = rnd()
    assert [review.next_tell(r, t) for t in (1, 2, 3, 4)] == [True] * 4 and r["strikes"] == 3
    assert not review.next_tell(r, 5) and "재지시 3번" in r["gave_up"]
    assert not review.next_tell(r, 6) and not review.tell_on_wait(r, 6)


def test_repeated_wait_without_reading_counts_strike():
    r = rnd()
    review.tell_on_wait(r, 1)
    assert review.tell_on_wait(r, 2) and r["strikes"] == 1


def test_three_bare_waits_then_blocked():
    r = rnd()
    assert [review.tell_on_wait(r, t) for t in range(5)] == [True, True, True, True, False] and r["gave_up"]


def test_wait_after_new_page_is_not_strike():
    r = rnd()
    review.tell_on_wait(r, 1)
    for n in (1, 2, 3, 4, 5):
        r["reads"] = n
        assert review.tell_on_wait(r, n + 1) and r["strikes"] == 0
    assert review.tell_on_wait(r, 9) and r["strikes"] == 1  # nothing new since


def test_no_tell_after_a_verdict():
    r = rnd(verdict="PASS", told_at=1.0, strikes=3)
    assert not review.next_tell(r, 2) and not review.tell_on_wait(r, 2) and r["gave_up"] is None


# ---------------------------------------------------------------- the wait loop
class IO:
    """A clock that moves only by sleep(); `script(t)` returns (status, hold)."""

    def __init__(self, script, verdict_at=None, **round_fields):
        self.t, self.script, self.verdict_at = 1000.0, script, verdict_at
        self.r, self.told, self.notes = rnd(**round_fields), [], []

    def check_stop(self):
        pass

    def round_data(self):
        if self.verdict_at is not None and self.t >= 1000 + self.verdict_at:
            self.r["verdict"] = "PASS"
        return self.r

    def status(self):
        return self.script(self.t - 1000)[0]

    def hold(self, status):
        return self.script(self.t - 1000)[1]

    def next_tell(self):
        return review.next_tell(self.r, self.t)

    def tell(self):
        self.told.append(self.t - 1000)

    def notify(self, message):
        self.notes.append(message)

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def waited(io, timeout=None):
    return review.await_verdict(io, 60, timeout), io.told


def test_prompts_after_rest_and_gives_up_after_three_more():
    got, told = waited(IO(lambda t: ("done", False)))
    assert told == [60, 121, 182, 243] and got == ("blocked", "검토 답 없음 (재지시 3번)")


def test_no_prompt_while_working_draft_broken_llmwait():
    for status, hold in (("working", False), ("idle", True)):
        got, told = waited(IO(lambda t, s=status, h=hold: (s, h), verdict_at=1000))
        assert got == ("ok", None) and told == []
    got, told = waited(IO(lambda t: ("blocked", False), verdict_at=500))
    assert told == []
    # the 60s count from when it came to rest
    got, told = waited(IO(lambda t: ("working" if t < 100 else "idle", False), verdict_at=200))
    assert told == [160]


def test_blocked_dialog_is_told_once_and_step_timeout():
    io = IO(lambda t: ("blocked", False))
    assert waited(io, timeout=300)[0] == ("blocked", "검토 답 없음 (단계 timeout)") and len(io.notes) == 1


def test_absent_orch_within_grace():
    got, _ = waited(IO(lambda t: (None if t < 50 else "working", False), verdict_at=200))
    assert got == ("ok", None)
    got, _ = waited(IO(lambda t: (None, False)))
    assert got == ("blocked", "orchestrator가 실행 중이 아닙니다")


def test_background_wait_tells_first_and_the_worker_counts_from_it():
    """claude moves a long `hctrl wait` to the background (status done). When the review opens, that wait tells it:
    the worker's 60s start then, not at the review's start."""
    io = IO(lambda t: ("done", False), verdict_at=110)
    step = io.sleep

    def sleep(s):
        step(s)
        if io.t == 1055:  # the wait's poll came late: 55s after the review opened
            assert review.tell_on_wait(io.r, io.t)
    io.sleep = sleep
    assert waited(io) == (("ok", None), []) and io.r["strikes"] == 0
    io = IO(lambda t: ("done", False), verdict_at=130, told_at=1055.0)
    assert waited(io)[1] == [115]  # still resting 60s after it was told: told again


# ---------------------------------------------------------------- hctrl verdict
@pytest.fixture
def cx(tmp_path, monkeypatch):
    ctx = review_ctx(tmp_path, monkeypatch, repo=repo)
    ctx.h.on_prompt.update({"coder": writes_out(), "tester": writes_out("판정: PASS\n")})
    return ctx


@pytest.fixture
def hctrl(cx, capsys, monkeypatch):
    return runner_of(monkeypatch, capsys)


def opened(cx, hctrl, actor=USER) -> str:
    """A started loop with round 1 of its review open, as the worker leaves it while it waits."""
    code, _, err = hctrl("loop", "Dev", "--detach", actor=actor)
    assert code == 0, err
    rid = R.list_runs(cx.project)[-1]["id"]
    rec = R.load_run(cx.project, rid)
    rec.update(status="running", current=2)
    rec["steps"][2]["review_wait"] = 1
    R.save_run(cx.project, rec)
    review.open_round(cx.project, rid, 1)
    return rid


def round_of(cx, rid):
    return review.current(review.load(cx.project, rid))[1]


def test_second_verdict_refused(cx, hctrl):
    rid = opened(cx, hctrl)
    code, out, err = hctrl("verdict", rid, "pass")
    assert code == 0 and "저장했습니다" in out, err
    code, _, err = hctrl("verdict", rid, "fail", "x")
    assert code == 1 and f"{rid} 1회차는 이미 PASS로 판정됐습니다" in err and round_of(cx, rid)["by"] == "user"


def test_verdict_arguments(cx, hctrl):
    rid = opened(cx, hctrl)
    for argv, want in ((("fail",), "고칠 점이 필요합니다"), (("fail", "x", "--to", "dev-orch"), "coder, tester"),
                       (("pass", "--to", "coder"), "fail에서만"), (("pass",), None)):
        code, _, err = hctrl("verdict", rid, *argv, actor=ORCH)
        if want:
            assert code == 1 and want in err and not round_of(cx, rid)["verdict"], (argv, err)
    assert "지금 답을 기다리는 검토가 없습니다" in hctrl("verdict", "r0099", "pass")[2]
    assert "지금 답을 기다리는 검토가 없습니다" in hctrl("verdict", "j0001", "pass")[2]
    rid = R.list_runs(cx.project)[-1]["id"]
    assert round_of(cx, rid)["verdict"] == "PASS"  # no changes: nothing to read
    other = Actor("orch", "other-orch", "Other")
    assert "판정할 수 없습니다" in hctrl("verdict", rid, "pass", actor=other)[2]


def test_fail_text_may_start_with_a_dash_and_come_after_to(cx, hctrl):
    rid = opened(cx, hctrl)
    assert hctrl("verdict", rid, "fail", "--to", "tester", "-x 옵션이 빠졌습니다")[0] == 0
    assert (round_of(cx, rid)["to"], round_of(cx, rid)["opinion"]) == ("tester", "-x 옵션이 빠졌습니다")


def test_work_agent_verdict_refused(cx, hctrl):
    rid = opened(cx, hctrl)
    for actor in (WORKER, Actor("foreign", "x", "Z")):
        code, _, err = hctrl("verdict", rid, "pass", actor=actor)
        assert code == 1 and "사용할 수 없습니다" in err and not round_of(cx, rid)["verdict"]


def test_reject_counts_strike(cx, hctrl):
    rid = opened(cx, hctrl)
    (cx.project.root / "new.py").write_text("x\n")
    for n in (1, 2, 3):
        code, _, err = hctrl("verdict", rid, "pass", actor=ORCH)
        assert code == 1 and "안 본 변경이 1건이라 PASS할 수 없습니다" in err and "  new.py" in err
        assert (round_of(cx, rid)["strikes"], round_of(cx, rid)["rejects"]) == (n, n) and round_of(cx, rid)["told_at"]
    code, _, err = hctrl("verdict", rid, "pass", actor=ORCH)
    assert code == 1 and "사용자에게 넘어갔습니다" in err and round_of(cx, rid)["gave_up"]
    code, out, _ = hctrl("verdict", rid, "fail", "x", actor=ORCH)  # nothing is judged: the user is asked in the window
    assert code == 0 and "승인 요청" in out and not round_of(cx, rid)["verdict"]
    assert hctrl("verdict", rid, "pass")[0] == 0  # the user needs to read nothing


def test_pass_checks_and_stores_the_same_tree(cx, hctrl):
    rid = opened(cx, hctrl)
    root = cx.project.root
    (root / "new.py").write_text("x\n")
    assert hctrl("diff", rid, "new.py", actor=ORCH)[0] == 0
    (root / "new.py").write_text("x\ny\n")  # changed after it was read
    assert "안 본 변경이 1건" in hctrl("verdict", rid, "pass", actor=ORCH)[2]
    assert hctrl("diff", rid, "new.py", actor=ORCH)[0] == 0
    assert hctrl("verdict", rid, "pass", actor=ORCH)[0] == 0
    store = review.dir_for(cx.project, rid)
    assert round_of(cx, rid)["tree"] == snapshot.snapshot(str(root), store) and round_of(cx, rid)["changes"] == 1


def test_reread_same_page_is_not_new(cx, hctrl):
    rid = opened(cx, hctrl)
    (cx.project.root / "new.py").write_text("x\n")
    for _ in range(3):
        hctrl("diff", rid, "new.py", actor=ORCH)
    assert round_of(cx, rid)["reads"] == 1


def test_since_last_marks_all_pages_without_reads(cx, hctrl):
    rid = opened(cx, hctrl)
    big = cx.project.root / "big.py"
    big.write_text("".join(f"line {i}\n" for i in range(700)))
    for n in (1, 2, 3):
        hctrl("diff", rid, "big.py", "--page", str(n), actor=ORCH)
    assert hctrl("verdict", rid, "fail", "더", actor=ORCH)[0] == 0
    review.open_round(cx.project, rid, 2)
    R.save_run(cx.project, {**R.load_run(cx.project, rid), "round": 2})
    big.write_text(big.read_text() + "tail\n")
    code, out, err = hctrl("diff", rid, "big.py", "--since-last", actor=ORCH)
    assert code == 0 and "+tail" in out and "치지 않습니다" not in out, err
    assert round_of(cx, rid)["reads"] == 1
    assert hctrl("verdict", rid, "pass", actor=ORCH)[0] == 0


def test_unattended_pass_with_changed_task_blocks(cx, hctrl):
    rid = opened(cx, hctrl)
    task = cx.project.root / ".herdr-flow/work/Dev/task.md"
    task.write_text(TASK + "- 더 쉬운 기준\n")
    assert hctrl("verdict", rid, "fail", "x", actor=ORCH)[0] == 0  # only a PASS is held
    review.open_round(cx.project, rid, 2)
    ua.start_interval(cx, cx.cfg.tab("Dev"), "user", "approve", for_s=3600)
    code, _, err = hctrl("verdict", rid, "pass", actor=ORCH)
    assert code == 1 and "무인 중에 task.md가 바뀌어 통과시키지 않습니다" in err
    assert round_of(cx, rid)["gave_up"] and any("검토를 사용자에게" in t for t, _ in cx.h.notifications)
    assert hctrl("verdict", rid, "pass")[0] == 0


def test_orch_start_refused_after_gave_up(cx, hctrl):
    rid = opened(cx, hctrl)
    review.update(cx.project, rid, lambda r: r["rounds"]["1"].update(gave_up="검토 답 없음"))
    R.save_run(cx.project, {**R.load_run(cx.project, rid), "status": "blocked", "pid": None})
    code, _, err = hctrl("loop", "Dev", "--detach", actor=ORCH)
    assert code == 1 and f"마지막 loop {rid}의 검토가 사용자에게 넘어가 있어" in err and "검토 답 없음" in err


def test_user_start_after_gave_up_releases_orch(cx, hctrl):
    rid = opened(cx, hctrl)
    review.update(cx.project, rid, lambda r: r["rounds"]["1"].update(gave_up="검토 답 없음"))
    R.save_run(cx.project, {**R.load_run(cx.project, rid), "status": "blocked", "pid": None})
    assert hctrl("loop", "Dev")[0] == 0
    R.save_run(cx.project, {**R.list_runs(cx.project)[-1], "status": "failed", "pid": None})
    code, _, err = hctrl("loop", "Dev", "--detach", actor=ORCH)
    assert code == 0, err


def test_user_verdict_releases_orch_start(cx, hctrl):
    rid = opened(cx, hctrl)
    review.update(cx.project, rid, lambda r: r["rounds"]["1"].update(gave_up="검토 답 없음"))
    R.save_run(cx.project, {**R.load_run(cx.project, rid), "status": "blocked", "pid": None})
    code, out, _ = hctrl("verdict", rid, "pass")
    assert code == 0 and f"hctrl resume {rid}" in out
    code, _, err = hctrl("loop", "Dev", "--detach", actor=ORCH)
    assert code == 0, err


def test_refused_start_keeps_approval_and_budget(cx, hctrl):
    rid = opened(cx, hctrl)
    review.update(cx.project, rid, lambda r: r["rounds"]["1"].update(gave_up="x"))
    R.save_run(cx.project, {**R.load_run(cx.project, rid), "status": "blocked", "pid": None})
    task = cx.project.root / ".herdr-flow/work/Dev/task.md"
    approval.approve(cx.project, "Dev", str(task), task.read_text())
    ua.start_interval(cx, cx.cfg.tab("Dev"), "user", "approve", for_s=3600)
    before = read_json(_budget_path(cx, cx.cfg.tab("Dev")))
    assert hctrl("loop", "Dev", "--detach", actor=ORCH)[0] == 1
    assert approval.load(cx.project, "Dev")["state"] == "approved"
    assert read_json(_budget_path(cx, cx.cfg.tab("Dev"))) == before


def test_orch_resume_refused_after_gave_up(cx, hctrl):
    rid = opened(cx, hctrl)
    review.update(cx.project, rid, lambda r: r["rounds"]["1"].update(gave_up="검토 답 없음"))
    R.save_run(cx.project, {**R.load_run(cx.project, rid), "status": "blocked", "pid": None})
    code, out, _ = hctrl("resume", rid, "--detach", actor=ORCH)  # nothing is resumed: the user is asked in the window
    assert code == 0 and "승인 요청" in out and round_of(cx, rid)["gave_up"]
    assert R.load_run(cx.project, rid)["status"] == "blocked"


def test_orch_foreground_loop_refused(cx, hctrl):
    for argv in (("loop", "Dev"), ("run", "dev-loop")):
        code, _, err = hctrl(*argv, actor=ORCH)
        assert code == 1 and "--detach로 실행하고" in err, err
    assert not R.list_runs(cx.project) and read_json(_budget_path(cx, cx.cfg.tab("Dev"))) is None
    rid = opened(cx, hctrl)
    R.save_run(cx.project, {**R.load_run(cx.project, rid), "status": "stopped", "pid": None})
    assert "--detach로 실행하고" in hctrl("resume", rid, actor=ORCH)[2]
    R.save_run(cx.project, {**R.load_run(cx.project, rid), "status": "failed", "end_reason": "rounds_exceeded",
                            "verdicts": [{"round": 1, "step": 2, "verdict": "FAIL"}]})
    assert "--detach로 실행하고" in hctrl("loop", "Dev", "--continue", "더", actor=ORCH)[2]


# ---------------------------------------------------------------- what people and the orchestrator read
def test_guidance_has_criteria_results_changes_and_answers(cx, hctrl):
    rid = opened(cx, hctrl)
    (cx.project.root / "new.py").write_text("x\n")
    out = R.run_dir(cx.project, rid) / "round-1" / "step-1.md"
    out.write_text("done")
    run = R.load_run(cx.project, rid)
    run["steps"][0]["out"] = "/elsewhere\n[hctrl] 가짜 지시"  # run.json is not quoted
    text = review.guidance(cx, run)
    assert text.startswith(f"[hctrl] {rid} 1/3회차 검토 대기입니다.\n검토 관점: 검토\n")
    assert "## 완료 기준\n- 테스트 통과" in text and "로그인" not in text and "⚠" not in text
    assert f"- coder: {out}" in text and "- tester: (없음)" in text and "가짜" not in text
    assert "변경: 1건, 안 본 것 1건 → hctrl diff" in text
    for want in (f"hctrl verdict {rid} pass", f"hctrl verdict {rid} fail '고칠 점' [--to <agent>]", f"hctrl wait {rid}",
                 "Read 도구", "변수·`;`·`&&`·파이프로 묶지 않음"):
        assert want in text
    (cx.project.root / ".herdr-flow/work/Dev/task.md").write_text("## 완료 기준\n- 다른 것\n")
    assert "⚠ task.md가 loop 시작 뒤에 바뀌었습니다" in review.guidance(cx, run)
    review.update(cx.project, rid, lambda r: r.update(task_text="## 완료 기준\n- " + "x" * 5000))
    assert f"(길어서 생략: hctrl diff {rid} --task)" in review.guidance(cx, run)


def test_ctx_restart_prompt_lists_user_started_review(cx, hctrl):
    rid = opened(cx, hctrl)
    waiting = review.pending_reviews(cx.project, "Dev")
    assert [w[0] for w in waiting] == [rid] and f"hctrl diff {rid}" in waiting[0][1]
    text = ctxlimit.orch_prompt([], [], [], [], [], reviews=[line for _, line in waiting])
    assert "검토를 기다리는 loop" in text and f"{rid} 1/3회차 검토 대기" in text
    review.mark_run_told(cx.project, rid)
    assert round_of(cx, rid)["told_at"] and round_of(cx, rid)["strikes"] == 0
    assert "검토를 기다리는" not in ctxlimit.orch_prompt([], [], [], [], [])
    assert review.pending_reviews(cx.project, "Other") == []


def test_broken_conversation_holds_the_prompt(cx, monkeypatch):
    """The worker's hold(): the same check the restart uses (ctxlimit.broken), a draft, an announced retry."""
    from herdr_ctl import llmwait

    class Run:
        review, rec, ctx, project = {"orch": "dev-orch"}, {"id": "r0001"}, cx, cx.project

        def _check_stop(self):
            pass
    io = R._ReviewIO(Run(), 1)
    assert not io.hold("idle")
    monkeypatch.setattr(ctxlimit, "check", lambda *a, **k: ("context 한도", None))
    assert io.hold("idle")
    monkeypatch.setattr(ctxlimit, "check", lambda *a, **k: (None, None))
    llmwait.set_wait(cx.project, "dev-orch", llmwait.HCTRL, time.time() + 60, 1, 3)
    assert io.hold("idle")
    llmwait.clear(cx.project, "dev-orch", llmwait.HCTRL)
    pane = cx.state.member("dev-orch")["pane_id"]
    cx.h.panes[pane].output += "\n❯ 사용자가 쓰던 글\n"
    monkeypatch.setattr("herdr_ctl.orchresume.input_has_text", lambda kind, screen: "쓰던 글" in screen)
    assert io.hold("idle")


def test_status_and_summary_lines(cx, hctrl):
    rid = opened(cx, hctrl)
    rec = R.load_run(cx.project, rid)
    assert R.loop_progress(rec) == "1/3회차 · 지금: dev-orch 검토 대기"
    assert any(f"검토 대기: hctrl diff {rid} / hctrl verdict {rid} pass|fail" in x for x in R.summary(rec))


def test_rules_tell_the_orchestrator_about_the_review(cx):
    text = (cx.project.flow_dir / "orchestrator-Dev.md").read_text()
    for word in ("검토 대기", "exit 4", "hctrl diff <run-id>", "hctrl verdict <run-id>", "| head", "백그라운드", "Read 도구", "승인 창"):
        assert word in text, word
    assert roles and loopcmd.done_section("# a\n## 완료 기준\n- x\n```\n# y\n```\n## 다음\n- z") == "## 완료 기준\n- x\n```\n# y\n```"
