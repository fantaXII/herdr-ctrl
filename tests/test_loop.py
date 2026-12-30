"""Loop flows (a step with `fail_to`): settings, verdicts, going back, round folders, `결정 필요:` and name changes."""
import copy
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
import yaml
from conftest import OUT_RE, SAMPLE, always_found, make_ctx, make_project

from herdr_ctl import loop as loops
from herdr_ctl import runner as R
from herdr_ctl import tabops
from herdr_ctl import unattended as ua
from herdr_ctl.config import check_data, drop_fail_to
from herdr_ctl.orchestrator import Actor
from herdr_ctl.tabrename import rename_in_data
from herdr_ctl.up import up

FLOWS = """
flows:
  dev-loop:
    steps:
      - { agent: x1, prompt: "구현 {round} [{feedback}] [{prev}] {out}" }
      - { agent: x2, fail_to: x1, prompt: "테스트 {prev}" }
      - { agent: x1, prompt: "마무리 {prev}" }
  sh-loop:
    rounds: 3
    steps:
      - { agent: x1, prompt: "구현" }
      - { agent: x2, prompt: "테스트 작성 {prev}" }
      - { shell: xbuild, run: "echo run {round}; test -f pass.flag", fail_to: x2, max_retries: 2 }
  two:
    rounds: 3
    steps:
      - { agent: x1, prompt: "구현" }
      - { agent: x2, fail_to: x1, prompt: "테스트" }
      - { agent: x2, fail_to: x1, prompt: "리뷰" }
  solo:
    steps:
      - { agent: y1, prompt: "작성" }
      - { agent: y1, fail_to: y1, prompt: "검토" }
  solo-plain:
    steps:
      - { agent: y1, prompt: "작성" }
  plain:
    steps:
      - { agent: x1, prompt: "구현 {round} {feedback} {out}" }
      - { agent: x2, prompt: "{prev} 확인" }
"""
CONFIG = SAMPLE.split("flows:")[0] + FLOWS


@pytest.fixture
def lx(tmp_path):
    ctx = make_ctx(make_project(tmp_path, CONFIG))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
        a.prompts.clear()
    return ctx


def out_of(text: str) -> Path:
    m = OUT_RE.search(text) or re.search(r"(\S+/step-\d+\.md) 의 기존 내용", text)
    return Path(m.group(1))


def says(*answers, status="done"):
    """One entry per prompt: the text to write to the result file (None: write nothing; "+x": append x)."""
    left = list(answers)

    def cb(agent, text):
        a = left.pop(0) if len(left) > 1 else left[0]
        if a is not None:
            out = out_of(text)
            if a.startswith("+"):
                out.write_text(out.read_text() + a[1:] + "\n")
            else:
                out.write_text(a + "\n")
        return status
    return cb


PASS, FAIL = "확인함\n판정: PASS", "깨짐\n판정: FAIL"


def run(ctx, name):
    return R.execute(ctx, R.create_run(ctx.project, ctx.cfg.flows[name]))


def resume(ctx, rid, **kw):
    return R.execute(ctx, R.prepare_resume(ctx.project, rid), resume=True, **kw)


def rel(ctx, rec, path) -> str:
    return str(Path(path).relative_to(R.run_dir(ctx.project, rec["id"]).resolve()))


def history(rec):
    return [(v["round"], v["step"], v["verdict"]) for v in rec["verdicts"]]


def answer_soon(ctx, *texts):
    def go():
        for t in texts:
            end = time.time() + 20
            while time.time() < end and not ua.pending(ctx.project):
                time.sleep(0.01)
            if ua.pending(ctx.project):
                ua.answer(ctx, Actor("user"), ua.pending(ctx.project)[0]["id"], t)
    th = threading.Thread(target=go, daemon=True)
    th.start()
    return th


# ----------------------------------------------------------------- settings
def issues(flow):
    data = yaml.safe_load(textwrap.dedent(SAMPLE.split("flows:")[0]))
    data["flows"] = {"f": flow}
    cfg, found = check_data(data, which=always_found)
    return cfg, [(i.level, i.path, i.message) for i in found if i.path.startswith("flows.")]


A1 = {"agent": "x1", "prompt": "p"}


def A2(**kw):
    return {"agent": "x2", "prompt": "p", **kw}


def test_rounds_default_and_value():
    cfg, found = issues({"steps": [A1, A2(fail_to="x1")]})
    assert not found and cfg.flows["f"].rounds == 3 and cfg.flows["f"].steps[1].fail_to == "x1"
    assert issues({"rounds": 10, "steps": [A1, A2(fail_to="x1")]})[0].flows["f"].rounds == 10


@pytest.mark.parametrize("flow, where, word", [
    ({"steps": [A2(fail_to="x1"), A1]}, "flows.f.steps[0].fail_to", "앞에"),
    ({"steps": [A1, A2(fail_to="x2")]}, "flows.f.steps[1].fail_to", "앞에"),
    ({"steps": [A1, A2(fail_to="x1", on_fail="continue")]}, "flows.f.steps[1].fail_to", "on_fail"),
    ({"steps": [A1, A2(fail_to=["x1"])]}, "flows.f.steps[1].fail_to", "문자열"),
    ({"steps": [A1, A2(fail_to="x1"), {"agent": "x-orch", "prompt": "p"}]}, "flows.f.steps[2]", "판정 단계여야"),
    ({"rounds": 0, "steps": [A1, A2(fail_to="x1")]}, "flows.f.rounds", "1 이상"),
    ({"rounds": 11, "steps": [A1, A2(fail_to="x1")]}, "flows.f.rounds", "10 이하"),
    ({"rounds": True, "steps": [A1, A2(fail_to="x1")]}, "flows.f.rounds", "정수"),
])
def test_setting_errors(flow, where, word):
    cfg, found = issues(flow)
    assert cfg is None
    assert any(lv == "error" and p == where and word in m for lv, p, m in found), found


def test_rounds_without_fail_to_warns():
    cfg, found = issues({"rounds": 2, "steps": [A1]})
    assert cfg is not None and [(lv, p) for lv, p, _ in found] == [("warning", "flows.f.rounds")]


def test_orchestrator_step_stays_allowed_without_a_loop():
    assert issues({"steps": [{"agent": "x-orch", "prompt": "p"}]})[0] is not None


# ----------------------------------------------------------------- parsers
@pytest.mark.parametrize("line, want", [
    ("판정: PASS", "PASS"), ("**판정: FAIL**", "FAIL"), ("  판정 ： pass  ", "PASS"), ("**판정**: Fail", "FAIL"),
    ("판정: **PASS**", "PASS"), ("판정: 거의 PASS", None), ("판정: PASS/FAIL 중", None), ("판정: PASS.", None),
    ("최종 판정: PASS", None), ("PASS", None),
])
def test_verdict_line(line, want):
    assert loops.parse_verdict(f"본문\n\n{line}\n\n  \n") == want


def test_verdict_only_on_the_last_line():
    assert loops.parse_verdict("판정: PASS\n역할 조정 제안: 없음\n") is None


@pytest.mark.parametrize("text, want", [
    ("결정 필요: DB를 고르세요", "DB를 고르세요"),
    ("결정 필요: 없음으로 둘지 정해 주세요", "없음으로 둘지 정해 주세요"),
    ("결정 필요: (A안 / B안)", "(A안 / B안)"),
    ("## 결정 필요:\n- A안\n- B안\n\n## 다음\n내용", "- A안\n- B안"),
    ("- **결정 필요**: A or B\n  A는 빠름\n\n남은 일 없음", "A or B\n  A는 빠름"),
    ("**결정 필요:**\n\n1. 하나\n2. 둘\n\n판정: FAIL", "1. 하나\n2. 둘"),
])
def test_decision_found(text, want):
    assert loops.decision_request("요약\n\n" + text) == want


@pytest.mark.parametrize("text", [
    "결정 필요: 없음", "결정 필요: 없음.", "**결정 필요**: 없음 (이번에는)", "결정 필요: 없음. 모두 정해졌습니다",
    "결정 필요: 없음 - 이유", "결정 필요: 없음, 지시대로 했습니다", "결정 필요: 없음 — 이유", "결정 필요: (없음)", "결정 필요: **없음**: 이유", "## 결정 필요:\n- 없음\n", "결정 필요:\n\n판정: PASS",
    "이 항목은 `결정 필요:`에 적습니다", "```\n결정 필요: 예시\n```", "~~~~\n```\n결정 필요: 예시\n~~~~\n", "요약뿐",
])
def test_decision_ignored(text):
    assert loops.decision_request(text) is None


# ----------------------------------------------------------------- agent verdicts
def test_pass_goes_on_in_round_folders(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(PASS)
    rec = run(lx, "dev-loop")
    assert rec["status"] == "done", R.summary(rec)
    assert [rel(lx, rec, s["out"]) for s in rec["steps"]] == [f"round-1/step-{n}.md" for n in (1, 2, 3)]
    assert rec["round"] == 1 and history(rec) == [(1, 1, "PASS")] and rec["end_reason"] is None
    first, judge, last = lx.h.agents["x1"].prompts[0], lx.h.agents["x2"].prompts[0], lx.h.agents["x1"].prompts[1]
    assert first.startswith("[hctrl] 지시:\n구현 1 [] [] ") and "판정" not in first and "회차" not in first
    assert judge.endswith(loops.VERDICT_NOTE) and f"이전 단계 결과: {rec['steps'][0]['out']}" in judge
    assert "판정" not in last and f"이전 단계 결과: {rec['steps'][1]['out']}" in last
    assert "round-1/step-1.md" in "\n".join(R.summary(rec))


def test_fail_goes_back_and_passes_the_failure(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(FAIL, PASS)
    rec = run(lx, "dev-loop")
    assert rec["status"] == "done" and rec["round"] == 2, R.summary(rec)
    failed = rec["feedback"]
    assert rel(lx, rec, failed) == "round-1/step-2.md" and history(rec) == [(1, 1, "FAIL"), (2, 1, "PASS")]
    assert rec["verdicts"][0]["out"] == failed
    assert [rel(lx, rec, s["out"]) for s in rec["steps"]] == [f"round-2/step-{n}.md" for n in (1, 2, 3)]
    again = lx.h.agents["x1"].prompts[1]
    assert again.startswith(f"[hctrl] 지시:\n구현 2 [{failed}] [{failed}] ")
    assert f"[hctrl] 2회차입니다. 이전 판정 실패 결과: {failed} — {R.SAFETY_NOTE}" in again
    assert "이전 단계 결과" not in again and "바로 앞 단계" not in again  # it went back to the first step
    assert "회차입니다" not in lx.h.agents["x2"].prompts[1]


def test_rounds_exceeded_fails_and_resume_is_refused(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(FAIL)
    rec = run(lx, "dev-loop")
    assert rec["status"] == "failed" and rec["end_reason"] == "rounds_exceeded" and rec["round"] == 3
    assert rel(lx, rec, rec["feedback"]) == "round-3/step-2.md" and rec["feedback"] in rec["error"]
    assert [s["status"] for s in rec["steps"]] == ["ok", "failed", "pending"]  # the step after the loop never ran
    assert history(rec) == [(1, 1, "FAIL"), (2, 1, "FAIL"), (3, 1, "FAIL")]
    assert len(lx.h.agents["x1"].prompts) == 3
    assert any("회차 초과" in n[0] and rec["feedback"] in n[1] for n in lx.h.notifications)
    with pytest.raises(RuntimeError, match="회차를 다 써서"):
        R.prepare_resume(lx.project, rec["id"])
    assert R.load_run(lx.project, rec["id"])["round"] == 3


def test_missing_verdict_is_asked_once(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("판정 줄 없음", "+판정: PASS")
    rec = run(lx, "dev-loop")
    assert rec["status"] == "done" and rec["round"] == 1, R.summary(rec)
    assert len(lx.h.agents["x2"].prompts) == 2
    assert "맨 끝에" in lx.h.agents["x2"].prompts[1]
    assert rec["steps"][1]["attempts"] == 1 and rec["steps"][1]["verdict_asked"] is True


@pytest.mark.parametrize("second", [None, "+거의 PASS"])
def test_still_no_verdict_is_fail(lx, second):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("판정 줄 없음", second, PASS)
    rec = run(lx, "dev-loop")
    assert rec["status"] == "done" and rec["round"] == 2, R.summary(rec)
    assert history(rec) == [(1, 1, "FAIL"), (2, 1, "PASS")]
    assert len(lx.h.agents["x2"].prompts) == 3  # round 1: instruction + one question; round 2: instruction
    assert len(lx.h.agents["x1"].prompts) == 3


def test_asking_again_waits_for_the_file_to_change(lx, monkeypatch):
    """herdr can report idle before the line is written: the old file alone is no answer."""
    monkeypatch.setenv("HC_SETTLE_S", "3")
    lx.h.on_prompt["x1"] = says("구현함")
    timers = []

    def judge(agent, text):
        out = out_of(text)
        if "판정 줄이 없습니다" not in text:
            out.write_text("판정 줄 없음\n")
        else:
            timers.append(threading.Timer(0.4, lambda: out.write_text("늦게\n판정: PASS\n")))
            timers[-1].start()
        return "done"
    lx.h.on_prompt["x2"] = judge
    rec = run(lx, "dev-loop")
    assert rec["status"] == "done" and history(rec) == [(1, 1, "PASS")], R.summary(rec)


@pytest.mark.parametrize("status", ["timeout", None])
def test_execution_failure_does_not_go_back(lx, status):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(None, status=status or "done")  # timeout, or a turn without a result file
    rec = run(lx, "dev-loop")
    assert rec["status"] == (status or "failed") and rec["round"] == 1 and not rec["verdicts"]
    assert rec["end_reason"] is None and len(lx.h.agents["x1"].prompts) == 1


def test_execution_failure_of_a_judge_is_retried(lx):
    lx.cfg.flows["dev-loop"].steps[1].max_retries = 1
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(None, PASS)
    rec = run(lx, "dev-loop")
    assert rec["status"] == "done" and rec["round"] == 1 and rec["steps"][1]["attempts"] == 2


# ----------------------------------------------------------------- shell verdicts
def test_shell_fail_goes_back_without_retries(lx):
    flag = lx.project.root / "pass.flag"
    lx.h.on_prompt["x1"] = says("구현함")
    seen = []

    def writer(agent, text):
        seen.append(text)
        if len(seen) == 2:
            flag.write_text("")
        return says("테스트 작성")(agent, text)
    lx.h.on_prompt["x2"] = writer
    rec = run(lx, "sh-loop")
    assert rec["status"] == "done" and rec["round"] == 2, R.summary(rec)
    assert history(rec) == [(1, 2, "FAIL"), (2, 2, "PASS")]
    assert rec["steps"][2]["attempts"] == 1 and rec["steps"][2]["exit_code"] == 0
    assert rel(lx, rec, rec["feedback"]) == "round-1/step-3.log"
    assert Path(rec["feedback"]).read_text() == "run 1\n"
    runs = [c for c in lx.h.calls if c[0] == "pane_run" and "__HC_DONE_" in c[2]]
    assert len(runs) == 2
    # back to the second step: the failure is its {prev}, and the result of the step before it is named too
    first_step = rec["steps"][0]["out"]
    assert rel(lx, rec, first_step) == "round-1/step-1.md"
    again = seen[1]
    assert again.startswith(f"[hctrl] 지시:\n테스트 작성 {rec['feedback']}")
    assert f"2회차입니다. 이전 판정 실패 결과: {rec['feedback']}" in again
    assert f"바로 앞 단계가 마지막으로 낸 결과: {first_step}" in again
    assert len(lx.h.agents["x1"].prompts) == 1 and rec["steps"][0]["status"] == "ok"


def test_shell_pane_missing_is_not_a_verdict(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("테스트 작성")
    lx.h.panes[lx.state.member("xbuild")["pane_id"]].busy = True
    rec = run(lx, "sh-loop")
    assert rec["status"] == "failed" and rec["round"] == 1 and not rec["verdicts"]


def test_interrupted_command_is_not_a_verdict(lx):
    lx.cfg.flows["sh-loop"].steps[2].run = "exit 130"
    lx.cfg.flows["sh-loop"].steps[2].max_retries = 1
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("테스트 작성")
    rec = run(lx, "sh-loop")
    assert rec["status"] == "failed" and rec["round"] == 1 and rec["steps"][2]["attempts"] == 2


def test_several_fail_to_share_the_rounds(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(FAIL, PASS, FAIL, PASS, PASS)  # test F · test P, review F · test P, review P
    rec = run(lx, "two")
    assert rec["status"] == "done" and rec["round"] == 3, R.summary(rec)
    assert history(rec) == [(1, 1, "FAIL"), (2, 1, "PASS"), (2, 2, "FAIL"), (3, 1, "PASS"), (3, 2, "PASS")]


# ----------------------------------------------------------------- resume
def snapshots(monkeypatch):
    saved = []
    real = R.save_run
    monkeypatch.setattr(R, "save_run", lambda p, rec: (saved.append(copy.deepcopy(rec)), real(p, rec))[1])
    return saved, real


def killed_at(ctx, rec, real):
    """run.json as a worker killed right after that save left it."""
    rec = copy.deepcopy(rec)
    rec["pid"] = None
    real(ctx.project, rec)
    for n in range(rec["round"] + 1, 4):
        shutil.rmtree(R.run_dir(ctx.project, rec["id"]) / f"round-{n}", ignore_errors=True)


@pytest.mark.parametrize("name", ["dev-loop", "sh-loop"])
@pytest.mark.parametrize("moment", ["judge step done", "gone back"])
def test_killed_around_going_back_counts_the_round_once(lx, monkeypatch, name, moment):
    flag = lx.project.root / "pass.flag"
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(FAIL, PASS) if name == "dev-loop" else says("테스트 작성")
    judge = 1 if name == "dev-loop" else 2
    saved, real = snapshots(monkeypatch)
    lx.cfg.flows[name].rounds = 2
    run(lx, name)
    if moment == "judge step done":
        want = next(r for r in saved if r["round"] == 1 and r["current"] == judge
                    and r["steps"][judge]["status"] == ("ok" if name == "dev-loop" else "failed"))
    else:
        want = next(r for r in saved if r["round"] == 2)
        assert want["steps"][want["restart_at"]]["status"] == "pending" and want["current"] == want["restart_at"]
    killed_at(lx, want, real)
    if name == "dev-loop":
        lx.h.on_prompt["x2"] = says(PASS)
    else:
        flag.write_text("")
    before = len([c for c in lx.h.calls if c[0] == "pane_run" and "__HC_DONE_" in c[2]])
    rec = resume(lx, want["id"])
    assert rec["status"] == "done" and rec["round"] == 2, R.summary(rec)
    assert history(rec) == [(1, judge, "FAIL"), (2, judge, "PASS")]
    if name == "sh-loop":  # the saved FAIL was not run again: one command, round 2's
        assert len([c for c in lx.h.calls if c[0] == "pane_run" and "__HC_DONE_" in c[2]]) == before + 1


def test_old_round_file_is_no_success_on_resume(lx, monkeypatch):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(FAIL, PASS)
    saved, real = snapshots(monkeypatch)
    run(lx, "dev-loop")
    mid = next(r for r in saved if r["round"] == 2 and r["steps"][0]["status"] == "running")
    killed_at(lx, mid, real)
    shutil.rmtree(R.run_dir(lx.project, mid["id"]) / "round-2")
    rec = resume(lx, mid["id"])
    assert rec["status"] == "failed" and rec["steps"][0]["status"] == "failed", R.summary(rec)
    assert "결과 파일" in rec["steps"][0]["error"] and rec["round"] == 2


def test_prev_is_the_same_on_resume(lx):
    lx.h.on_prompt["x1"] = says("구현함", None, "구현함")
    lx.h.on_prompt["x2"] = says(FAIL, PASS)
    rec = run(lx, "dev-loop")
    assert rec["status"] == "failed" and rec["round"] == 2
    failed = rec["feedback"]
    rec = resume(lx, rec["id"], resend=True)
    assert rec["status"] == "done", R.summary(rec)
    first_try, second_try = lx.h.agents["x1"].prompts[1], lx.h.agents["x1"].prompts[2]
    assert first_try == second_try and f"[{failed}] [{failed}]" in second_try


def test_asked_once_survives_a_resume(lx, monkeypatch):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("판정 줄 없음", status="done")
    saved, real = snapshots(monkeypatch)
    lx.cfg.flows["dev-loop"].rounds = 1
    run(lx, "dev-loop")
    asked = next(r for r in saved if r["steps"][1].get("verdict_asked"))
    killed_at(lx, asked, real)
    n = len(lx.h.agents["x2"].prompts)
    rec = resume(lx, asked["id"])
    assert len(lx.h.agents["x2"].prompts) == n
    assert rec["end_reason"] == "rounds_exceeded", R.summary(rec)


def test_failed_verdict_question_is_not_counted(lx):
    """Asking for the verdict line failed to start a turn: an execution failure, not a FAIL, and not counted as asked."""
    lx.h.on_prompt["x1"] = says("구현함")
    calls = []

    def judge(agent, text):
        calls.append(text)
        if len(calls) == 1:
            out_of(text).write_text("판정 줄 없음\n")
            return "done"
        return "stalled"
    lx.h.on_prompt["x2"] = judge
    rec = run(lx, "dev-loop")
    assert rec["status"] == "failed" and not rec["verdicts"], R.summary(rec)
    assert "verdict_asked" not in rec["steps"][1]


# ----------------------------------------------------------------- `결정 필요:`
def test_decision_pauses_and_goes_on_after_the_answer(lx):
    lx.h.on_prompt["x1"] = says("구현 반\n\n결정 필요:\n- A안\n- B안", "A로 구현", "마무리")
    lx.h.on_prompt["x2"] = says(PASS)
    th = answer_soon(lx, "A안으로")
    rec = run(lx, "dev-loop")
    th.join(5)
    assert rec["status"] == "done", R.summary(rec)
    q = ua.load(lx.project, "q0001")
    assert "A안\n- B안" in q["question"] and q["status"] == "resolved"
    delivered = lx.h.agents["x1"].prompts[1]
    assert "A안으로" in delivered and rec["steps"][0]["out"] in delivered and q["file"] in delivered
    assert "처음부터 다시 쓰고" in delivered
    assert Path(rec["steps"][0]["out"]).read_text() == "A로 구현\n"
    assert rel(lx, rec, q["file"]) == "round-1/step-1.q1.md"
    assert len(ua.all_questions(lx.project)) == 1


def test_decision_of_a_judge_comes_before_its_verdict(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("결정 필요: 기준은?\n판정: PASS", FAIL, PASS)
    th = answer_soon(lx, "엄격하게")
    rec = run(lx, "dev-loop")
    th.join(5)
    assert rec["status"] == "done" and history(rec) == [(1, 1, "FAIL"), (2, 1, "PASS")], R.summary(rec)
    assert loops.VERDICT_NOTE in lx.h.agents["x2"].prompts[1]


def test_unanswered_decision_blocks_then_resumes(lx):
    lx.cfg.tab("X").policy["answer_timeout"] = 0.05
    lx.cfg.tab("X").orchestrator = None  # with one, a question stays open for the user instead of blocking the run
    lx.h.on_prompt["x1"] = says("결정 필요: DB는?", "정함", "마무리")
    lx.h.on_prompt["x2"] = says(PASS)
    rec = run(lx, "dev-loop")
    assert rec["status"] == "blocked" and rec["steps"][0]["question"] == "q0001", R.summary(rec)
    ua.answer(lx, Actor("user"), "q0001", "postgres")
    rec = resume(lx, rec["id"])
    assert rec["status"] == "done" and rec["round"] == 1, R.summary(rec)
    assert "postgres" in lx.h.agents["x1"].prompts[1]


def test_resume_reads_a_finished_result_for_decisions(lx, monkeypatch):
    lx.cfg.tab("X").policy["answer_timeout"] = 0.05
    lx.cfg.tab("X").orchestrator = None  # with one, a question stays open for the user instead of blocking the run
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("결정 필요: 범위는?", status="timeout")
    rec = run(lx, "dev-loop")
    assert rec["status"] == "timeout"
    rec = resume(lx, rec["id"])
    assert rec["status"] == "blocked" and ua.load(lx.project, "q0001")["decision"], R.summary(rec)
    assert not rec["verdicts"]


def test_decision_is_not_read_outside_a_loop(lx):
    lx.h.on_prompt["x1"] = says("결정 필요: DB는?")
    lx.h.on_prompt["x2"] = says("확인")
    rec = run(lx, "plain")
    assert rec["status"] == "done" and not ua.all_questions(lx.project)
    job = R.execute(lx, R.create_job(lx.project, "x1", "일", None))
    assert job["status"] == "done" and not ua.all_questions(lx.project)


def test_decision_note_only_for_a_loop_in_a_tab_without_orchestrator(lx):
    lx.h.on_prompt["y1"] = says("초안", PASS)
    assert run(lx, "solo")["status"] == "done"
    write, judge = lx.h.agents["y1"].prompts
    assert write.endswith(loops.DECISION_NOTE)
    assert judge.endswith(f"{loops.DECISION_NOTE}\n{loops.VERDICT_NOTE}")
    lx.h.agents["y1"].prompts.clear()
    lx.h.on_prompt["y1"] = says("초안")
    run(lx, "solo-plain")
    assert loops.DECISION_NOTE not in lx.h.agents["y1"].prompts[0]
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says(PASS)
    run(lx, "dev-loop")  # tab X has an orchestrator: its agents already have the rule
    assert not any(loops.DECISION_NOTE in p for n in ("x1", "x2") for p in lx.h.agents[n].prompts)


# ----------------------------------------------------------------- stopping a verdict command
def interrupted_pane(lx, monkeypatch, stop_flag: bool):
    """The shell pane runs for real and gets ctrl+c (SIGINT to the process group) once the command has started."""
    started = lx.project.root / "started"
    (lx.project.root / "slow.py").write_text(  # like pytest: catches the interrupt and exits with its own code
        "import signal, sys, time\nsignal.signal(signal.SIGINT, lambda *a: sys.exit(2))\n"
        "open('started', 'w').close()\ntime.sleep(30)\n")
    lx.cfg.flows["sh-loop"].steps[2].run = f"{sys.executable} slow.py"
    lx.cfg.flows["sh-loop"].steps[2].max_retries = 0
    pane_run = lx.h.pane_run

    def real(pane_id, command):
        if "__HC_DONE_" not in command:
            return pane_run(pane_id, command)
        lx.h.calls.append(("pane_run", pane_id, command))
        # an ignored SIGINT (pytest run in the background) would be inherited and bash could not trap it
        old = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            proc = subprocess.Popen(["bash", "-c", command], cwd=lx.project.root, stdout=subprocess.PIPE, text=True,
                                    start_new_session=True)
        finally:
            signal.signal(signal.SIGINT, old)
        end = time.time() + 20
        while not started.exists() and time.time() < end:
            time.sleep(0.02)
        if stop_flag:
            (R.run_dir(lx.project, R.list_runs(lx.project)[-1]["id"]) / "stop").touch()
        os.killpg(proc.pid, signal.SIGINT)
        lx.h.panes[pane_id].output += proc.communicate(timeout=20)[0]
    monkeypatch.setattr(lx.h, "pane_run", real)
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("테스트 작성")


@pytest.mark.parametrize("stop_flag", [False, True])
def test_interrupted_verdict_command_is_no_fail(lx, monkeypatch, stop_flag):
    interrupted_pane(lx, monkeypatch, stop_flag)
    rec = run(lx, "sh-loop")
    output = lx.h.panes[lx.state.member("xbuild")["pane_id"]].output
    assert re.findall(r"__HC_DONE_\w+?_(\d+)__\n", output) == ["130"], output  # no second marker with the command's code
    assert rec["status"] == ("stopped" if stop_flag else "failed"), R.summary(rec)
    assert rec["round"] == 1 and not rec["verdicts"] and "verdict" not in rec["steps"][2]


@pytest.mark.parametrize("code", [0, 2])
def test_stopped_verdict_step_has_no_verdict_whatever_the_code(lx, monkeypatch, code):
    lx.cfg.flows["sh-loop"].steps[2].run = f"exit {code}"
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("테스트 작성")
    pane_run = lx.h.pane_run

    def stop_while_running(pane_id, command):
        pane_run(pane_id, command)
        if "__HC_DONE_" in command:
            (R.run_dir(lx.project, R.list_runs(lx.project)[-1]["id"]) / "stop").touch()
    monkeypatch.setattr(lx.h, "pane_run", stop_while_running)
    rec = run(lx, "sh-loop")
    assert rec["status"] == "stopped" and rec["steps"][2]["status"] == "stopped", R.summary(rec)
    assert rec["round"] == 1 and not rec["verdicts"] and "verdict" not in rec["steps"][2]


def test_other_shell_commands_are_the_same_to_the_letter(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("테스트 작성")
    lx.cfg.flows["sh-loop"].steps[2].fail_to = None
    lx.cfg.flows["sh-loop"].steps[2].run = "true"
    rec = run(lx, "sh-loop")
    line = next(c[2] for c in lx.h.calls if c[0] == "pane_run" and "__HC_DONE_" in c[2])
    script = shlex.split(line)[2]
    marker = re.search(r"__HC_DONE_\w+?_\d+_\d+_", script).group(0)
    out = shlex.quote(rec["steps"][2]["out"])
    assert script == (f"trap 'echo {marker}$((128+2))__' INT; set -o pipefail; "
                      f"{{ true ; }} 2>&1 | tee {out}; echo {marker}$?__")


# ----------------------------------------------------------------- other flows are as before
def test_plain_flow_text_paths_and_record_unchanged(lx):
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("판정 줄 없음")
    rec = run(lx, "plain")
    assert rec["status"] == "done"
    d = R.run_dir(lx.project, rec["id"]).resolve()
    a, b = d / "step-1.md", d / "step-2.md"
    assert [s["out"] for s in rec["steps"]] == [str(a), str(b)] and not list(d.glob("round-*"))
    first = lx.h.agents["x1"].prompts[0]  # (a pending role brief line may come first)
    assert first.endswith(f"구현 {{round}} {{feedback}} {a}\n\n[hctrl] 작업이 끝나면 결과 요약을 이 파일에 쓰세요: {a}")
    assert lx.h.agents["x2"].prompts[0].endswith(f"[hctrl] 이전 단계 결과: {a} — {R.SAFETY_NOTE}")
    assert not {"round", "rounds", "feedback", "verdicts", "end_reason", "restart_at"} & set(rec)
    assert all("fail_to" not in s for s in rec["steps"])


def test_old_run_json_without_new_keys_resumes(lx, monkeypatch):
    """A run.json saved before loops existed (no round/rounds/feedback/verdicts keys), killed after step 1."""
    lx.h.on_prompt["x1"] = says("구현함")
    lx.h.on_prompt["x2"] = says("확인")
    saved, real = snapshots(monkeypatch)
    run(lx, "plain")
    mid = copy.deepcopy(next(r for r in saved if r["steps"][1]["status"] == "running"))
    mid["pid"] = None
    real(lx.project, mid)  # the record as the killed worker left it
    stored = json.loads((R.run_dir(lx.project, mid["id"]) / "run.json").read_text())
    assert not {"round", "rounds", "feedback", "verdicts", "end_reason", "restart_at"} & set(stored)
    n1, n2 = len(lx.h.agents["x1"].prompts), len(lx.h.agents["x2"].prompts)
    rec = resume(lx, mid["id"], resend=True)  # a running step is only sent again with --resend
    assert rec["status"] == "done", R.summary(rec)
    assert not {"round", "rounds", "feedback", "verdicts", "end_reason"} & set(rec)
    assert not list(R.run_dir(lx.project, rec["id"]).resolve().glob("round-*"))
    assert len(lx.h.agents["x1"].prompts) == n1  # step 1 was finished before the kill: not run again
    assert len(lx.h.agents["x2"].prompts) == n2 + 1  # the killed step runs once more


def test_loop_result_files_are_the_agents_own(lx):
    runs = lx.project.runs_dir.resolve()
    assert ua._is_result_file(lx, runs / "r0001" / "round-2" / "step-1.md")
    assert ua._is_result_file(lx, runs / "r0001" / "step-1.log")
    assert not ua._is_result_file(lx, runs / "r0001" / "round-2" / "run.json")
    assert not ua._is_result_file(lx, runs / "r0001" / "other" / "step-1.md")
    assert not ua._is_result_file(lx, runs / "round-1" / "step-1.md" / "x")


# ----------------------------------------------------------------- renames and deletes
def test_tab_rename_moves_fail_to():
    data = {"tabs": {"X": {}}, "flows": {"f": {"tab": "X", "steps": [
        {"agent": "x-orch"}, {"agent": "a", "fail_to": "x-orch"}]}}}
    steps = rename_in_data(data, "X", "Z")["flows"]["f"]["steps"]
    assert steps[0]["agent"] == "z-orch" and steps[1]["fail_to"] == "z-orch"


def test_drop_fail_to():
    f = {"rounds": 4, "steps": [{"agent": "a"}, {"agent": "b"}, {"agent": "c", "fail_to": "a"}, {"agent": "d", "fail_to": "b"}]}
    assert drop_fail_to(f, [f["steps"][1], f["steps"][2], f["steps"][3]]) == [2]
    assert f["rounds"] == 4 and "fail_to" not in f["steps"][2] and f["steps"][3]["fail_to"] == "b"
    f = {"rounds": 4, "steps": [{"agent": "a"}, {"agent": "b", "fail_to": "a"}]}
    assert drop_fail_to(f, [f["steps"][1]]) == [1] and "rounds" not in f
    f = {"rounds": 4, "steps": [{"agent": "a"}, {"agent": "a"}, {"agent": "b", "fail_to": "a"}]}
    keep = f["steps"][1:]
    assert drop_fail_to(f, keep) == [] and keep[1]["fail_to"] == "a" and f["rounds"] == 4  # another `a` step remains


def test_tab_delete_keeps_the_config_valid(tmp_path):
    text = textwrap.dedent(SAMPLE.split("flows:")[0]) + textwrap.dedent("""\
        flows:
          mixed:
            rounds: 2
            steps:
              - { agent: x1, prompt: p }
              - { agent: y1, prompt: p, fail_to: x1 }
        """)
    ctx = make_ctx(make_project(tmp_path, text))
    assert "fail_to도 해제" in " ".join(tabops.delete_plan(ctx, ctx.cfg.tab("X")))
    assert "fail_to: x1" in ctx.project.config_path.read_text()  # the plan changed nothing
    told = tabops.remove_from_config(ctx, ctx.cfg.tab("X"))
    assert any("fail_to" in line and "mixed" in line for line in told), told
    data = yaml.safe_load(ctx.project.config_path.read_text())
    assert data["flows"]["mixed"] == {"steps": [{"agent": "y1", "prompt": "p"}]}
    assert check_data(data, which=always_found)[0] is not None


PAGE = Path(R.__file__).with_name("ui_page.html").read_text()
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node가 없습니다")


def piece(name):
    m = re.search(rf"^(?:async )?function {name}\(.*?^}}\n", PAGE, re.DOTALL | re.MULTILINE) or re.search(rf"^const {name} = .*?;\n", PAGE, re.MULTILINE | re.DOTALL)
    assert m, name
    return m.group(0)


def node(js):
    return json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)


def flows_of(*steps):
    return {"f": {"rounds": 2, "steps": list(steps)}}


@needs_node
def test_ui_template_editor_rename_and_remove_follow_fail_to():
    o = {"tab": {"agents": {"coder": {}, "tester": {}}, "shells": {}}, "roles": {}, "err": "",
         "flows": flows_of({"agent": "coder"}, {"agent": "tester", "fail_to": "coder"})}
    js = "".join(piece(n) for n in ("renameKey", "renameRefs", "hasOrch", "editTplMembers", "editTplRename", "removeSteps",
                                    "editTplRemove")) + \
        "const TPL_MEMBER_RE = /^[a-z][a-z0-9_-]{0,31}$/; const confirm = () => true; const editTplBody = () => {};" + \
        f"const o = {json.dumps(o)}; editTplRename(o, 'coder', 'dev', false); const renamed = JSON.parse(JSON.stringify(o.flows));" + \
        "editTplRemove(o, 'dev', false); console.log(JSON.stringify({renamed, flows: o.flows, err: o.err}));"
    r = node(js)
    assert r["renamed"]["f"]["steps"][1]["fail_to"] == "dev"
    assert r["flows"] == {"f": {"steps": [{"agent": "tester"}]}} and "fail_to" in r["err"]


@needs_node
def test_ui_member_rename_and_delete_follow_fail_to():
    data = {"tabs": {}, "flows": flows_of({"agent": "coder"}, {"agent": "tester", "fail_to": "coder"})}
    js = "".join(piece(n) for n in ("renameMember", "stepHits", "stepsNote", "removeSteps", "dropSteps")) + \
        "const told = []; const toast = (m) => told.push(m); const confirm = () => true;" + \
        f"const S = {{data: {json.dumps(data)}, copies: {{}}, roleTexts: {{}}}};" + \
        "renameMember('coder', 'dev'); const renamed = JSON.parse(JSON.stringify(S.data.flows));" + \
        "dropSteps(['dev']); console.log(JSON.stringify({renamed, flows: S.data.flows, told}));"
    r = node(js)
    assert r["renamed"]["f"]["steps"][1]["fail_to"] == "dev"
    assert r["flows"] == {"f": {"steps": [{"agent": "tester"}]}} and "fail_to" in r["told"][0]


def test_ui_other_fail_to_places():
    assert "if (st.fail_to in map) st.fail_to = map[st.fail_to];" in piece("copyTab")  # a copied tab renames members
    assert "s.fail_to = st.fail_to" in piece("renderStep")  # changing the step's kind keeps it
    assert "removeSteps(fname, f" in piece("renderStep")
