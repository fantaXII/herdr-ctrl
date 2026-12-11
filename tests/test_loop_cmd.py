"""`hctrl loop`: which flow, task.md, the test baseline, what may run at the same time, `--continue`, progress."""
import json
import subprocess
import sys
import textwrap
import time
from collections import Counter
from pathlib import Path

import pytest
from conftest import OUT_RE, make_ctx, make_project

from herdr_ctl import cli, loopcmd
from herdr_ctl import loop as loops
from herdr_ctl import runner as R
from herdr_ctl.orchestrator import Actor, _budget_path, start_ask
from herdr_ctl.state import read_json
from herdr_ctl.up import status, up

CONFIG = """
session: projA
tabs:
  Dev:
    orchestrator: { kind: claude, model: opus, goal: "개발" }
    limits: { max_steps_per_ask: 3, max_minutes_per_ask: 60, max_retries_per_agent: 2 }
    agents:
      coder: { kind: claude, model: sonnet }
      tester: { kind: claude, model: sonnet }
    shells:
      build: {}
  Docs:
    orchestrator: none
    agents:
      writer: { kind: claude, model: sonnet }
      checker: { kind: claude, model: sonnet }
  Plain:
    orchestrator: none
    agents:
      solo: { kind: claude, model: sonnet }
flows:
  dev-loop:
    rounds: 2
    steps:
      - { agent: coder, prompt: "구현" }
      - { agent: tester, fail_to: coder, prompt: "테스트" }
  sh-loop:
    steps:
      - { agent: coder, prompt: "구현 {round}" }
      - { shell: build, run: "PY fake_tests.py {junit}", fail_to: coder }
  doc-loop:
    steps:
      - { agent: writer, prompt: "작성" }
      - { agent: checker, fail_to: writer, prompt: "검토" }
  plain-flow:
    steps:
      - { agent: solo, prompt: "일" }
""".replace("PY", sys.executable)

# a test command whose outcome the test sets in plan.json: {"exit": n, "fail": [names], "xml": "junit" | "none" | raw text}
FAKE_TESTS = """
import json, sys
plan = json.load(open("plan.json"))
xml = plan.get("xml", "junit")
for line in plan.get("say", []):
    print(line)
if xml != "none" and len(sys.argv) > 1:
    if xml == "junit":
        cases = "".join(f'<testcase classname="t" name="{n}"><failure message="x"/></testcase>' for n in plan.get("fail", []))
        cases += "".join(f'<testcase classname="" name="{n}"><error message="collection failure"/></testcase>'
                         for n in plan.get("collect", []))
        xml = f'<testsuites><testsuite><testcase classname="t" name="ok"/>{cases}</testsuite></testsuites>'
    open(sys.argv[1], "w").write(xml)
sys.exit(plan.get("exit", 0))
"""
TASK = "## 목표\n로그인\n\n## 완료 기준\n- 테스트 통과\n"
PASS, FAIL = "확인\n판정: PASS", "깨짐\n판정: FAIL"


@pytest.fixture
def cx(tmp_path, monkeypatch):
    ctx = make_ctx(make_project(tmp_path, CONFIG))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
        a.prompts.clear()
    ctx.h.default_on_prompt = says("결과")
    (ctx.project.root / "fake_tests.py").write_text(textwrap.dedent(FAKE_TESTS))
    plan(ctx, exit=0)
    for tab in ("Dev", "Docs"):
        task(ctx, tab, TASK)
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: ctx)
    return ctx


def plan(ctx, **kw):
    (ctx.project.root / "plan.json").write_text(json.dumps(kw))


def task(ctx, tab, text, root=None) -> Path:
    path = Path(root or ctx.project.root) / ".herdr-flow" / "work" / tab / "task.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def says(*answers, then=None):
    left = list(answers)

    def cb(agent, text):
        a = left.pop(0) if len(left) > 1 else left[0]
        if then:
            then(text)
        if a is not None:
            Path(OUT_RE.search(text).group(1)).write_text(a + "\n")
        return "done"
    return cb


@pytest.fixture
def hctrl(cx, capsys):
    def run(*argv):
        capsys.readouterr()
        code = cli.main(list(argv))
        got = capsys.readouterr()
        return code, got.out, got.err
    return run


def runs(ctx):
    return R.list_runs(ctx.project)


def last(ctx):
    return runs(ctx)[-1]


def prompts(ctx, name):
    return ctx.h.agents[name].prompts


def running(ctx, flow="doc-loop", tab="Docs"):
    """A run some live process is working on (this one)."""
    rec = R.create_run(ctx.project, ctx.cfg.flows[flow], tab=tab)
    loopcmd.claim(ctx.project, rec)
    return rec


def commands(ctx):
    return [c[2] for c in ctx.h.calls if c[0] == "pane_run" and "__HC_DONE_" in c[2]]


# ----------------------------------------------------------------- which flow
def test_one_loop_flow_is_chosen(cx, hctrl):
    cx.h.on_prompt["checker"] = says(PASS)
    code, out, err = hctrl("loop", "Docs")
    assert code == 0, err
    rec = last(cx)
    assert rec["flow"] == "doc-loop" and rec["tab"] == "Docs" and rec["status"] == "done"
    assert (R.run_dir(cx.project, rec["id"]) / "task.md").read_text() == TASK
    assert "1/3회차" in out and "종료 사유: 모든 판정 PASS" in out


def test_no_loop_flow(cx, hctrl):
    code, _, err = hctrl("loop", "Plain")
    assert code == 1 and "loop flow가 없습니다" in err and "fail_to" in err and not runs(cx)


def test_several_loop_flows_are_never_guessed(cx, hctrl, monkeypatch):
    code, _, err = hctrl("loop", "Dev")
    assert code == 1 and "1) dev-loop" in err and "2) sh-loop" in err and "--flow" in err and not runs(cx)
    cx.h.on_prompt["tester"] = says(PASS)
    assert hctrl("loop", "Dev", "--flow", "dev-loop")[0] == 0 and last(cx)["flow"] == "dev-loop"
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda q: "2")
    assert hctrl("loop", "Dev")[0] == 0 and last(cx)["flow"] == "sh-loop"
    monkeypatch.setattr(cli, "_ask", lambda q: "")
    n = len(runs(cx))
    assert hctrl("loop", "Dev")[0] == 1 and len(runs(cx)) == n


def test_command_words(cx, hctrl):
    for argv, word in ((("loop", "add"), "탭을 지정"), (("loop", "--tab", "add"), "탭 'add'이 설정에 없습니다"),
                       (("loop",), "탭을 지정"), (("loop", "Dev", "--flow", "doc-loop"), "loop flow가 아닙니다"),
                       (("loop", "Dev", "Docs"), "하나만")):
        code, _, err = hctrl(*argv)
        assert code == 1 and word in err, (argv, err)
    assert not runs(cx)


def test_ended_tab_is_refused(cx, hctrl):
    cx.cfg.tab("Docs").closed = True
    for argv in (("loop", "Docs"), ("run", "doc-loop")):
        code, _, err = hctrl(*argv)
        assert code == 1 and "hctrl tab reopen Docs" in err
    assert not runs(cx)


def test_a_loop_flow_must_belong_to_one_tab(cx, hctrl):
    cx.cfg.flows["doc-loop"].steps[1].agent = "solo"
    cx.cfg.raw["flows"]["doc-loop"]["steps"][1]["agent"] = "solo"
    code, _, err = hctrl("run", "doc-loop")
    assert code == 1 and "어느 탭의 것인지" in err and not runs(cx)


# ----------------------------------------------------------------- task.md
@pytest.mark.parametrize("text, ok", [
    ("# 완료 기준\n- 통과", True), ("#### 완료 기준:\n\n통과", True), ("## 완료기준 (필수)\n### 테스트\n- 통과", True),
    ("## 완료 기준\n```\npytest\n```", True),
    ("## 완료 기준\n\n## 다음\n- x", False), ("## 완료 기준\n<!-- 여기에\n적기 -->\n", False), ("## 완료 기준\n### 소제목\n", False),
    ("완료 기준: 통과", False), ("## 목표\n- 통과", False), ("## 완료 기준을 정하자\n- x", False), ("", False),
])
def test_done_criteria(text, ok):
    assert loopcmd.has_done_criteria(text) is ok


@pytest.mark.parametrize("text", [None, "## 목표\nx\n\n## 완료 기준\n<!-- -->\n"])
def test_start_needs_a_task_with_done_criteria(cx, hctrl, text):
    path = cx.project.root.resolve() / ".herdr-flow" / "work" / "Docs" / "task.md"
    path.unlink() if text is None else path.write_text(text)
    for argv in (("loop", "Docs"), ("run", "doc-loop")):  # `run` is no way around it
        code, _, err = hctrl(*argv)
        assert code == 1 and str(path) in err and "## 완료 기준" in err, err
    assert not runs(cx) and not prompts(cx, "writer")


def test_worktree_tab_reads_the_task_in_its_worktree(cx, tmp_path):
    tab = cx.cfg.tab("Docs")
    tab.worktree = {"branch": "b"}
    with pytest.raises(loopcmd.Refused, match="hctrl up"):
        loopcmd.read_task(cx, tab, ["writer"])
    wt = tmp_path / "wt"
    cx.state["worktrees"]["Docs"] = {"branch": "b", "cwd": str(wt)}
    with pytest.raises(loopcmd.Refused, match="task.md가 없습니다"):  # the project's own task.md does not count
        loopcmd.read_task(cx, tab, ["writer"])
    want = task(cx, "Docs", TASK, root=wt)
    assert loopcmd.read_task(cx, tab, ["writer"])[0] == want.resolve()


# ----------------------------------------------------------------- junit
def report(tmp_path, text) -> Counter | None:
    p = tmp_path / "r.xml"
    p.write_text(text)
    return loops.junit_failures(p)


def test_junit_failures(tmp_path):
    text = ('<testsuites><testsuite><testcase classname="a" name="t[1]"><failure/></testcase>'
            '<testcase classname="a" name="t[2]"/><testcase classname="a" name="s"><skipped/></testcase></testsuite>'
            '<testsuite><testcase classname="" name="mod"><error>boom</error></testcase>'
            '<testcase classname="a" name="t[1]"><error/><failure/></testcase>'
            '<testcase classname="b" name="out"><system-out>&lt;failure/&gt;</system-out></testcase></testsuite></testsuites>')
    assert report(tmp_path, text) == Counter({"a::t[1]": 2, "mod": 1})
    assert report(tmp_path, '<testsuite><testcase name="x"/></testsuite>') == Counter()


@pytest.mark.parametrize("text", [
    '<!DOCTYPE testsuites [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><testsuites>&b;</testsuites>',
    '<!DOCTYPE testsuites SYSTEM "file:///etc/passwd"><testsuites/>',
    '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><testsuite>&e;</testsuite>',
    "<html><body/></html>", "<testsuites><testcase>", "",
])
def test_junit_refuses(tmp_path, text):
    assert report(tmp_path, text) is None


def test_junit_size_cap_and_missing_file(tmp_path, monkeypatch):
    assert loops.junit_failures(tmp_path / "none.xml") is None
    monkeypatch.setattr(loops, "MAX_JUNIT_BYTES", 10)
    assert report(tmp_path, "<testsuites></testsuites>") is None


# ----------------------------------------------------------------- baseline
def test_passing_baseline_judges_by_exit_code(cx, hctrl):
    seen = []
    cx.h.on_prompt["coder"] = says("구현함", then=lambda t: seen.append(len(commands(cx))))
    code, _out, err = hctrl("loop", "Dev", "--flow", "sh-loop")
    assert code == 0, err
    rec = last(cx)
    assert seen == [1]  # the baseline ran before the first instruction
    assert rec["baseline"]["status"] == "done" and rec["baseline"]["steps"]["1"]["exit"] == 0
    d = R.run_dir(cx.project, rec["id"]).resolve()
    assert (d / "baseline" / "step-2.log").exists()
    assert str(d / "baseline" / "step-2.xml") in commands(cx)[0] and str(d / "round-1" / "step-2.xml") in commands(cx)[1]


def test_known_failures_pass_and_new_ones_fail(cx, hctrl):
    plan(cx, exit=1, fail=["old"])
    steps = [{"exit": 1, "fail": ["old", "new"]}, {"exit": 1, "fail": ["old"]}]
    cx.h.on_prompt["coder"] = says("구현함", then=lambda t: plan(cx, **steps.pop(0)))
    code, out, err = hctrl("loop", "Dev", "--flow", "sh-loop")
    assert code == 0, (out, err)
    rec = last(cx)
    assert rec["baseline"]["steps"]["1"]["failures"] == {"t::old": 1}
    assert [(v["round"], v["verdict"]) for v in rec["verdicts"]] == [(1, "FAIL"), (2, "PASS")]
    d = R.run_dir(cx.project, rec["id"]).resolve()
    new = d / "round-1" / "step-2.new-failures.txt"
    assert new.read_text() == "t::new\n"
    assert f"새로 생긴 실패 목록: {new}" in prompts(cx, "coder")[1]
    assert rec["steps"][1]["exit_code"] == 1 and rec["steps"][1]["status"] == "ok"
    assert "기준선에 있던 실패 1건뿐이라 PASS (exit 1)" in out
    assert rec["verdicts"][1]["note"].startswith("기준선")


@pytest.mark.parametrize("later, word", [
    ({"exit": 1, "xml": "none"}, "읽지 못했습니다"), ({"exit": 2, "fail": []}, "실패한 테스트가 없습니다"),
    ({"exit": 1, "xml": '<!DOCTYPE a [<!ENTITY b "c">]><testsuites/>'}, "읽지 못했습니다"),
    ({"exit": 1, "fail": ["old", "old"]}, "t::old"),
])
def test_unreadable_or_worse_report_is_fail(cx, hctrl, later, word):
    plan(cx, exit=1, fail=["old"])
    cx.cfg.flows["sh-loop"].rounds = 1
    cx.h.on_prompt["coder"] = says("구현함", then=lambda t: plan(cx, **later))
    code, _, _ = hctrl("loop", "Dev", "--flow", "sh-loop")
    rec = last(cx)
    assert code == 1 and rec["end_reason"] == "rounds_exceeded", R.summary(rec)
    assert word in (R.run_dir(cx.project, rec["id"]) / "round-1" / "step-2.new-failures.txt").read_text()


@pytest.mark.parametrize("bad, run", [
    ({"exit": 1, "xml": "none"}, None), ({"exit": 1, "fail": []}, None),
    ({"exit": 1, "xml": '<!DOCTYPE a [<!ENTITY b "c">]><testsuites/>'}, None),
    ({"exit": 1, "fail": ["old"]}, f"{sys.executable} fake_tests.py"),  # no {{junit}} in the command
])
def test_unusable_baseline_sends_nothing(cx, hctrl, bad, run):
    plan(cx, **bad)
    if run:
        cx.cfg.flows["sh-loop"].steps[1].run = run
    code, out, _ = hctrl("loop", "Dev", "--flow", "sh-loop")
    rec = last(cx)
    assert code == 1 and rec["status"] == "failed" and rec["end_reason"] == "baseline_unusable"
    assert not prompts(cx, "coder") and rec["steps"][0]["status"] == "pending"
    if run or bad.get("fail") == []:  # no report to ask for / a readable report with nothing in it: the way to set one up
        assert "--junitxml={junit}" in out and "--deselect" in out and "스크립트" in out
    else:  # `{junit}` is in the command and no report came: what happened, not how to add the option
        assert f"명령이 exit {bad['exit']}로 끝났고 JUnit XML(" in out and "읽을 수 없습니다" in out and "도구 미설치" in out
        assert "--junitxml={junit}" not in out and "--deselect" not in out
    assert "테스트 기준선을 쓸 수 없음" in (R.run_dir(cx.project, rec["id"]) / "summary.md").read_text()


def test_baseline_without_report_shows_the_last_log_line(cx, hctrl):
    plan(cx, exit=127, xml="none", say=["첫 줄", "No module named pytest " + "x" * 300, "", "   "])
    code, _, _ = hctrl("loop", "Dev", "--flow", "sh-loop")
    err = last(cx)["error"]
    assert code == 1 and "exit 127로 끝났고 JUnit XML(" in err and "baseline/step-2.xml" in err
    tail = err.split("로그의 마지막 줄: ", 1)[1].split(" agent에게", 1)[0]
    assert tail.startswith("No module named pytest xxx") and tail.endswith("…") and len(tail) == 200  # last non-empty line, cut
    assert "첫 줄" not in err and not prompts(cx, "coder")
    plan(cx, exit=1, xml="none")  # nothing printed: no last-line part
    hctrl("loop", "Dev", "--flow", "sh-loop")
    assert "로그의 마지막 줄" not in last(cx)["error"]


def test_verdict_without_report_says_the_same(cx, hctrl):
    plan(cx, exit=1, fail=["old"])
    cx.cfg.flows["sh-loop"].rounds = 1
    cx.h.on_prompt["coder"] = says("구현함", then=lambda t: plan(cx, exit=2, xml="none", say=["테스트 도구가 없습니다"]))
    hctrl("loop", "Dev", "--flow", "sh-loop")
    rec = last(cx)
    text = (R.run_dir(cx.project, rec["id"]) / "round-1" / "step-2.new-failures.txt").read_text()
    assert "exit 2로 끝났고 JUnit XML(" in text and "도구 미설치" in text and "로그의 마지막 줄: 테스트 도구가 없습니다" in text
    assert rec["end_reason"] == "rounds_exceeded"


def test_progress_line_separates_the_last_verdict_from_the_step(cx):
    rec = {"round": 2, "rounds": 3, "status": "running", "current": 0, "baseline": {},
           "steps": [{"agent": "coder"}, {"agent": "tester", "fail_to": "coder"}],
           "verdicts": [{"round": 1, "step": 1, "verdict": "FAIL"}]}
    assert R.loop_progress(rec) == "2/3회차 · 지난 판정: tester FAIL · 지금: coder 진행 중"
    assert R.loop_progress({**rec, "status": "question"}) == "2/3회차 · 지난 판정: tester FAIL · 지금: coder 질문 대기"
    assert R.loop_progress({**rec, "round": 1, "verdicts": []}) == "1/3회차 · 지금: coder 진행 중"
    assert "→" not in R.loop_progress(rec)


@pytest.mark.parametrize("bad", [{"exit": 2, "collect": ["test_b"]}, {"exit": 1, "fail": ["old"], "collect": ["test_b"]}])
def test_baseline_with_collection_errors_is_unusable(cx, hctrl, bad):
    plan(cx, **bad)
    code, out, _ = hctrl("loop", "Dev", "--flow", "sh-loop")
    rec = last(cx)
    assert code == 1 and rec["end_reason"] == "baseline_unusable" and not prompts(cx, "coder")
    assert "수집 오류가 있습니다 (test_b)" in out and "--ignore" in out


def test_junit_collection_errors(tmp_path):
    p = tmp_path / "r.xml"
    p.write_text('<testsuite><testcase classname="" name="mod"><error/></testcase>'
                 '<testcase classname="" name="odd"><failure/></testcase><testcase name="bare"><error/></testcase>'
                 '<testcase classname="a" name="fixture"><error/></testcase></testsuite>')
    assert loops.junit_collection_errors(p) == ["mod"]
    assert loops.junit_collection_errors(tmp_path / "none.xml") == []


@pytest.mark.parametrize("base, later, passes", [(1, 2, False), (1, 137, False), (1, 1, True), (3, 2, True)])
def test_a_higher_exit_code_than_the_baseline_is_fail(cx, hctrl, base, later, passes):
    plan(cx, exit=base, fail=["old"])
    cx.cfg.flows["sh-loop"].rounds = 1
    cx.h.on_prompt["coder"] = says("구현함", then=lambda t: plan(cx, exit=later, fail=["old"]))
    code, _, _ = hctrl("loop", "Dev", "--flow", "sh-loop")
    rec = last(cx)
    assert rec["verdicts"][0]["verdict"] == ("PASS" if passes else "FAIL") and code == (0 if passes else 1)
    why = R.run_dir(cx.project, rec["id"]) / "round-1" / "step-2.new-failures.txt"
    if passes:
        assert not why.exists()
    else:
        assert f"exit {later}가 기준선의 exit {base}보다 큽니다" in why.read_text()


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True,
                   capture_output=True)


def test_a_worktree_inside_the_project_is_another_folder(cx):
    root = cx.project.root.resolve()
    git(root, "init", "-q")
    git(root, "commit", "-q", "--allow-empty", "-m", "x")
    git(root, "worktree", "add", "-q", "wt", "-b", "other")
    (root / "sub").mkdir()
    assert loopcmd._same_files(root, root)
    assert loopcmd._same_files(root, root / "sub") and loopcmd._same_files(root / "sub", root)  # one working tree
    assert not loopcmd._same_files(root, root / "wt") and not loopcmd._same_files(root / "wt", root)
    assert loopcmd._same_files(root / "wt", root / "wt")
    running(cx, "dev-loop", "Dev")
    docs = cx.cfg.tab("Docs")
    assert loopcmd.overlaps(cx, docs)
    docs.worktree = {"branch": "other"}
    cx.state["worktrees"]["Docs"] = {"branch": "other", "cwd": str(root / "wt")}
    assert not loopcmd.overlaps(cx, docs)


def test_nested_folders_outside_git_overlap(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    assert loopcmd._same_files(tmp_path / "a", tmp_path / "a" / "b")
    assert not loopcmd._same_files(tmp_path / "a" / "b", tmp_path / "c")


def test_baseline_that_cannot_run_is_an_execution_failure_and_resumes(cx, hctrl):
    pane = cx.h.panes[cx.state.member("build")["pane_id"]]
    pane.busy = True
    code, _, _ = hctrl("loop", "Dev", "--flow", "sh-loop")
    rec = last(cx)
    assert code == 1 and rec["status"] == "failed" and rec["end_reason"] is None and not prompts(cx, "coder")
    assert "기준선을 잡지 못했습니다" in rec["error"] and rec["baseline"]["status"] == "pending"
    pane.busy = False
    code, out, err = hctrl("resume", rec["id"])
    assert code == 0, (out, err)
    assert last(cx)["baseline"]["status"] == "done" and len(commands(cx)) == 2


def test_baseline_is_not_taken_again_after_the_first_instruction(cx, hctrl):
    cx.h.on_prompt["coder"] = says(None, "구현함")
    assert hctrl("loop", "Dev", "--flow", "sh-loop")[0] == 1
    plan(cx, exit=1, xml="none")  # a new baseline would end the run as unusable
    cx.cfg.flows["sh-loop"].rounds = 1
    _code, _, _ = hctrl("resume", last(cx)["id"], "--resend")
    rec = last(cx)
    assert rec["end_reason"] != "baseline_unusable" and rec["verdicts"][0]["verdict"] == "FAIL"
    assert sum("/baseline/" in c for c in commands(cx)) == 1


def test_killed_during_the_baseline_runs_that_command_again_on_resume(cx, hctrl, monkeypatch):
    pane_run = cx.h.pane_run

    def dies(pane_id, command):  # the worker is killed while the baseline command runs
        if "/baseline/" in command:
            raise KeyboardInterrupt
        return pane_run(pane_id, command)
    monkeypatch.setattr(cx.h, "pane_run", dies)
    code, _, _ = hctrl("loop", "Dev", "--flow", "sh-loop")
    assert code == 130
    rec = last(cx)
    assert rec["baseline"]["status"] == "running" and rec["baseline"]["current"] == 1 and rec["baseline"]["steps"] == {}
    assert not prompts(cx, "coder") and [s["status"] for s in rec["steps"]] == ["pending", "pending"]  # nothing was sent
    assert rec["status"] == "failed" and "테스트 기준선 (build) 실행 중에 예기치 않은 오류: KeyboardInterrupt" in rec["error"]
    assert any(rec["error"] in line for line in R.summary(rec))
    monkeypatch.setattr(cx.h, "pane_run", pane_run)
    before = len([c for c in commands(cx) if "/baseline/" in c])
    code, out, err = hctrl("resume", rec["id"])
    assert code == 0, (out, err)
    now = last(cx)
    assert now["id"] == rec["id"] and now["status"] == "done" and now["baseline"]["status"] == "done"
    assert len([c for c in commands(cx) if "/baseline/" in c]) == before + 1  # the killed command, once more
    assert len(prompts(cx, "coder")) == 1 and now["verdicts"][0]["verdict"] == "PASS"


def test_stop_during_the_baseline(cx, hctrl, monkeypatch):
    real = cx.h.pane_run

    def stop_while_running(pane_id, command):
        real(pane_id, command)
        if "__HC_DONE_" in command:
            assert "기준선 실행 중 (build)" in "\n".join(status(cx))
            (R.run_dir(cx.project, last(cx)["id"]) / "stop").touch()
    monkeypatch.setattr(cx.h, "pane_run", stop_while_running)
    hctrl("loop", "Dev", "--flow", "sh-loop")
    rec = last(cx)
    assert rec["status"] == "stopped" and not prompts(cx, "coder") and not rec["verdicts"]
    assert rec["baseline"]["status"] != "done" and {s["status"] for s in rec["steps"]} == {"pending"}
    assert rec["error"] == "테스트 기준선 (build) 실행 중에 중지했습니다"


# ----------------------------------------------------------------- permissions and budget
def used(ctx):
    return (read_json(_budget_path(ctx, ctx.cfg.tab("Dev"))) or {}).get("steps", 0)


def as_actor(monkeypatch, actor):
    monkeypatch.setattr(cli, "current_actor", lambda ctx: actor)


ORCH = Actor("orch", "dev-orch", "Dev")


def test_scope_is_that_of_run(cx, hctrl, monkeypatch):
    as_actor(monkeypatch, Actor("agent", "coder", "Dev"))
    code, _, err = hctrl("loop", "Dev", "--flow", "dev-loop")
    assert code == 1 and "작업 agent" in err
    as_actor(monkeypatch, ORCH)
    code, _, err = hctrl("loop", "Docs")
    assert code == 1 and "다른 탭" in err and not runs(cx)


def test_a_loop_is_one_instruction_and_a_refused_start_none(cx, hctrl, monkeypatch):
    as_actor(monkeypatch, ORCH)
    start_ask(cx, cx.cfg.tab("Dev"))
    path = task(cx, "Dev", "비어 있음")
    for argv in (("loop", "Dev", "--flow", "dev-loop"), ("run", "dev-loop"), ("loop", "Dev"), ("loop", "--continue", "x")):
        assert hctrl(*argv)[0] == 1
    task(cx, "Dev", TASK)
    old = R.create_job(cx.project, "coder", "일", None)
    R.save_run(cx.project, {**old, "status": "failed"})
    other = running(cx, "dev-loop", "Dev")
    for argv in (("loop", "Dev", "--flow", "dev-loop"), ("send", "coder", "일"), ("resume", old["id"])):
        assert hctrl(*argv)[0] == 1
    assert used(cx) == 0 and path.exists()
    R.save_run(cx.project, {**other, "status": "done"})
    cx.h.on_prompt["tester"] = says(FAIL)
    assert hctrl("loop", "Dev", "--flow", "dev-loop")[0] == 1  # two rounds, one instruction
    assert used(cx) == 1
    assert hctrl("resume", last(cx)["id"])[0] == 1 and used(cx) == 1  # rounds used up: refused for free
    cx.h.on_prompt["tester"] = says(PASS)
    assert hctrl("loop", "--continue", "다시")[0] == 0 and used(cx) == 2  # an orchestrator's own tab


# ----------------------------------------------------------------- at the same time
def test_nothing_else_goes_to_a_tab_whose_loop_runs(cx, hctrl):
    loop = running(cx, "dev-loop", "Dev")
    old = R.create_job(cx.project, "coder", "일", None)
    R.save_run(cx.project, {**old, "status": "failed"})
    for argv in (("send", "coder", "일"), ("send", "tester", "일"), ("resume", old["id"]), ("loop", "Dev", "--flow", "dev-loop")):
        code, _, err = hctrl(*argv)
        assert code == 1 and loop["id"] in err and f"hctrl wait {loop['id']}" in err and f"hctrl stop {loop['id']}" in err, argv
    cx.cfg.flows["plain-flow"].steps[0].agent = "coder"
    assert hctrl("run", "plain-flow")[0] == 1
    assert not prompts(cx, "coder")
    assert hctrl("send", "writer", "일")[0] == 0  # another tab
    assert hctrl("send", "dev-orch", "일")[0] == 0  # the orchestrator is no part of a loop
    assert hctrl("stop", loop["id"])[0] == 0
    assert hctrl("send", "coder", "일")[0] == 0


def test_leftovers_of_dead_workers_do_not_block(cx, hctrl):
    loop = running(cx, "dev-loop", "Dev")
    R.save_run(cx.project, {**loop, "status": "running", "pid": 999999999, "pid_start": "1"})
    assert hctrl("send", "coder", "일")[0] == 0
    R.save_run(cx.project, {**loop, "status": "pending", "pid": None, "created": time.time()})
    assert hctrl("send", "coder", "일")[0] == 1  # just made, no worker yet
    R.save_run(cx.project, {**loop, "status": "pending", "pid": None, "created": time.time() - 3600})
    assert hctrl("send", "coder", "일")[0] == 0


def test_any_running_run_of_the_tab_blocks_a_loop(cx, hctrl):
    job = R.create_job(cx.project, "writer", "일", None)
    loopcmd.claim(cx.project, job)
    code, _, err = hctrl("loop", "Docs")
    assert code == 1 and job["id"] in err


def test_simultaneous_starts_on_one_tab_start_one_loop(cx):
    """Four starts at the same moment, each with its own file handle on the start lock (flock): one runs, three are refused."""
    import threading
    flow, actor = cx.cfg.flows["doc-loop"], Actor("user")
    barrier = threading.Barrier(4)
    results = []

    def start_now():
        barrier.wait()
        try:
            results.append(("ok", loopcmd.start(cx, actor, flow)["id"]))
        except loopcmd.Refused as e:
            results.append(("refused", str(e)))
    threads = [threading.Thread(target=start_now) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    started = [r for r in results if r[0] == "ok"]
    assert len(results) == 4 and len(started) == 1, results
    assert len(runs(cx)) == 1 and runs(cx)[0]["id"] == started[0][1]
    assert all(started[0][1] in msg for kind, msg in results if kind == "refused"), results


def test_its_own_resume_is_allowed(cx, hctrl):
    cx.h.on_prompt["writer"] = says(None, "작성")
    cx.h.on_prompt["checker"] = says(PASS)
    assert hctrl("loop", "Docs")[0] == 1
    assert hctrl("resume", last(cx)["id"], "--resend")[0] == 0


def test_detach_returns_the_id_and_counts_as_running(cx, hctrl, monkeypatch):
    monkeypatch.setattr(R, "spawn_worker", lambda *a, **k: 0)
    code, out, _ = hctrl("loop", "Docs", "--detach")
    assert code == 0 and out.strip() == last(cx)["id"]
    assert hctrl("send", "writer", "일")[0] == 1


def test_same_folder_needs_a_yes(cx, hctrl, monkeypatch, tmp_path):
    other = running(cx, "dev-loop", "Dev")
    code, _, err = hctrl("loop", "Docs")
    assert code == 1 and "--same-folder" in err and other["id"] in err and "worktree" in err
    monkeypatch.setattr(R, "spawn_worker", lambda *a, **k: 0)

    def finish():
        R.save_run(cx.project, {**last(cx), "status": "done"})
    assert hctrl("loop", "Docs", "--same-folder", "--detach")[0] == 0
    finish()
    monkeypatch.setattr(cli, "tty", lambda: True)
    asked = []
    monkeypatch.setattr(cli, "_ask", lambda q: asked.append(q) or "n")
    assert hctrl("loop", "Docs", "--detach")[0] == 1 and "[y/N]" in asked[0]
    monkeypatch.setattr(cli, "_ask", lambda q: "y")
    assert hctrl("loop", "Docs", "--detach")[0] == 0
    finish()
    as_actor(monkeypatch, Actor("orch", "docs-orch", "Docs"))  # an agent is never asked
    assert loopcmd.overlaps(cx, cx.cfg.tab("Docs"))
    assert cli._confirm_for(Actor("orch", "docs-orch", "Docs")) is None
    cx.cfg.tab("Docs").worktree = {"branch": "b"}
    cx.state["worktrees"]["Docs"] = {"branch": "b", "cwd": str(tmp_path / "wt")}
    assert not loopcmd.overlaps(cx, cx.cfg.tab("Docs"))


# ----------------------------------------------------------------- --continue
def exceed(cx, hctrl):
    cx.h.on_prompt["tester"] = says(FAIL)
    assert hctrl("loop", "Dev", "--flow", "dev-loop")[0] == 1
    rec = last(cx)
    assert rec["end_reason"] == "rounds_exceeded" and 'hctrl loop Dev --continue "의견"' in rec["error"]
    return rec


def test_continue_adds_rounds_with_the_opinion(cx, hctrl):
    rec = exceed(cx, hctrl)
    assert 'hctrl loop Dev --continue' in hctrl("resume", rec["id"])[2]
    failed = rec["feedback"]
    cx.h.on_prompt["tester"] = says(FAIL, PASS)
    prompts(cx, "coder").clear()
    code, out, err = hctrl("loop", "Dev", "--continue", "세션 만료를 먼저 {out}")
    assert code == 0, (out, err)
    now = last(cx)
    assert now["id"] == rec["id"] and now["round"] == 4 and now["rounds"] == 4 and now["status"] == "done"
    assert [v["round"] for v in now["verdicts"]] == [1, 2, 3, 4]
    first, second = prompts(cx, "coder")
    assert f"3회차입니다. 이전 판정 실패 결과: {failed} — {R.SAFETY_NOTE}" in first
    tail = first.split("지시이므로 따르세요:\n")[1]
    assert tail == "세션 만료를 먼저 {out}"  # as written, last, and not marked as reference material
    assert "세션 만료" not in second
    d = R.run_dir(cx.project, rec["id"])
    assert (d / "opinion-round-3.md").read_text() == "세션 만료를 먼저 {out}\n"
    assert "3회차 의견" in (d / "summary.md").read_text() and "task.md가" not in err


def test_continue_twice_and_task_change(cx, hctrl):
    rec = exceed(cx, hctrl)
    path = task(cx, "Dev", TASK + "- 하나 더\n")
    code, _, err = hctrl("loop", "--continue", "첫째")
    assert code == 1 and "task.md가 지난 실행 뒤에 바뀌었습니다" in err
    code, _, err = hctrl("loop", "--continue", "둘째")
    now = last(cx)
    assert "task.md가" not in err and now["round"] == 6 and now["rounds"] == 6 and now["end_reason"] == "rounds_exceeded"
    d = R.run_dir(cx.project, rec["id"])
    assert (d / "task.md").read_text() == TASK and (d / "task-round-3.md").read_text() == path.read_text()
    assert [o["round"] for o in now["opinions"]] == [3, 5] and (d / "opinion-round-5.md").exists()


def test_continue_only_after_rounds_ran_out(cx, hctrl, monkeypatch):
    code, _, err = hctrl("loop", "Dev", "--continue", "x")
    assert code == 1 and "실행한 loop가 없습니다" in err
    cx.h.on_prompt["tester"] = says(PASS)
    hctrl("loop", "Dev", "--flow", "dev-loop")
    rec = last(cx)
    assert "hctrl loop Dev" in hctrl("loop", "Dev", "--continue", "x")[2]
    for state, word in (("blocked", f"hctrl resume {rec['id']}"), ("stopped", f"hctrl resume {rec['id']}")):
        R.save_run(cx.project, {**rec, "status": state})
        assert word in hctrl("loop", "Dev", "--continue", "x")[2]
    loopcmd.claim(cx.project, rec)
    assert f"hctrl wait {rec['id']}" in hctrl("loop", "Dev", "--continue", "x")[2]
    R.save_run(cx.project, {**rec, "status": "question"})
    assert "hctrl answer" in hctrl("loop", "Dev", "--continue", "x")[2]


def test_continue_refusals(cx, hctrl):
    rec = exceed(cx, hctrl)
    assert "의견이 필요" in hctrl("loop", "Dev", "--continue", "  ")[2]
    task(cx, "Dev", "없음")
    assert "완료 기준" in hctrl("loop", "Dev", "--continue", "x")[2]
    task(cx, "Dev", TASK)
    busy = R.create_job(cx.project, "coder", "일", None)
    loopcmd.claim(cx.project, busy)
    assert busy["id"] in hctrl("loop", "Dev", "--continue", "x")[2]
    R.save_run(cx.project, {**busy, "status": "done"})
    rec["steps"][0]["agent"] = "ghost"
    R.save_run(cx.project, rec)
    assert "ghost" in hctrl("loop", "Dev", "--continue", "x")[2]
    assert R.load_run(cx.project, rec["id"])["round"] == 2


def test_continue_without_a_tab(cx, hctrl):
    assert "이어 할 loop가 없습니다" in hctrl("loop", "--continue", "x")[2]
    exceed(cx, hctrl)
    cx.h.on_prompt["checker"] = says(FAIL)
    hctrl("loop", "Docs")
    code, _, err = hctrl("loop", "--continue", "x")
    assert code == 1 and "hctrl loop Dev --continue" in err and "hctrl loop Docs --continue" in err


def test_tab_rename_keeps_ended_loops_continuable(cx, hctrl):
    rec = exceed(cx, hctrl)
    from herdr_ctl.tabrename import _migrate
    _migrate(cx, "Dev", "Core")
    assert R.load_run(cx.project, rec["id"])["tab"] == "Core"


def test_killed_after_continue_does_not_add_twice(cx, hctrl, monkeypatch):
    rec = exceed(cx, hctrl)

    def dies(*a, **k):
        raise KeyboardInterrupt  # right after the one save, before any worker
    finish = cli._finish
    monkeypatch.setattr(cli, "_finish", dies)
    assert hctrl("loop", "Dev", "--continue", "x")[0] == 130
    saved = last(cx)
    assert saved["round"] == 3 and saved["rounds"] == 4 and saved["status"] == "pending"
    monkeypatch.setattr(cli, "_finish", finish)
    R.save_run(cx.project, {**saved, "pid": 999999999, "pid_start": "1"})  # that process is gone
    assert f"hctrl resume {rec['id']}" in hctrl("loop", "Dev", "--continue", "x")[2]
    cx.h.on_prompt["tester"] = says(PASS)
    assert hctrl("resume", rec["id"])[0] == 0
    now = last(cx)
    assert now["round"] == 3 and now["rounds"] == 4


# ----------------------------------------------------------------- progress
def test_status_line(cx, hctrl):
    lines = []
    cx.h.on_prompt["coder"] = says("구현함", then=lambda t: lines.append(status(cx)[-1]))
    cx.h.on_prompt["tester"] = says(FAIL, PASS)
    assert hctrl("loop", "Dev", "--flow", "dev-loop")[0] == 0
    rid = last(cx)["id"]
    assert lines == [f"실행 중: {rid} (dev-loop) 1/2회차 · 지금: coder 진행 중",
                     f"실행 중: {rid} (dev-loop) 2/2회차 · 지난 판정: tester FAIL · 지금: coder 진행 중"]
    job = R.create_job(cx.project, "solo", "일", None)
    loopcmd.claim(cx.project, job)
    assert status(cx)[-1] == f"실행 중: {job['id']} (send:solo) 단계 1/1"


def test_summary_and_summary_file(cx, hctrl):
    cx.h.on_prompt["tester"] = says(FAIL, PASS)
    code, out, _ = hctrl("loop", "Dev", "--flow", "dev-loop")
    assert code == 0 and "판정: 1회차 tester FAIL · 2회차 tester PASS" in out and "2/2회차" in out
    rec = last(cx)
    text = (R.run_dir(cx.project, rec["id"]) / "summary.md").read_text()
    assert "종료 사유: 모든 판정 PASS" in text and "| 1 | 2 | tester | FAIL |" in text and rec["feedback"] in text
    assert rec["steps"][1]["out"] in text


def test_summary_file_is_rewritten_after_resume_and_may_fail(cx, hctrl, monkeypatch):
    cx.h.on_prompt["writer"] = says(None, "작성")
    cx.h.on_prompt["checker"] = says(PASS)
    hctrl("loop", "Docs")
    path = R.run_dir(cx.project, last(cx)["id"]) / "summary.md"
    assert "failed" in path.read_text()
    hctrl("resume", last(cx)["id"], "--resend")
    assert "모든 판정 PASS" in path.read_text()
    path.unlink()
    path.mkdir()  # cannot be written
    code, _, _err = hctrl("loop", "Docs")
    path2 = R.run_dir(cx.project, last(cx)["id"]) / "summary.md"
    assert code == 0 and path2.exists()
    rec = last(cx)
    monkeypatch.setattr(Path, "write_text", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    R.write_summary(cx.project, rec)  # no exception


# ----------------------------------------------------------------- other runs are as before
def test_plain_run_and_send_are_unchanged(cx, hctrl):
    assert hctrl("run", "plain-flow")[0] == 0
    flow = last(cx)
    assert hctrl("send", "solo", "일 {junit}")[0] == 0
    job = last(cx)
    for rec in (flow, job):
        assert rec["status"] == "done" and not {"round", "tab", "baseline", "task"} & set(rec)
        d = R.run_dir(cx.project, rec["id"])
        assert not (d / "summary.md").exists() and not (d / "task.md").exists()
    assert "{junit}" in prompts(cx, "solo")[1]
    assert R.summary(flow)[0] == f"{flow['id']} plain-flow: done"
