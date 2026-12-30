"""`hctrl task` and the user's approval before an unattended orchestrator starts on a task (loop v0.2, stage 1)."""
import io
import json
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from conftest import always_found, make_ctx, make_project

from herdr_ctl import approval, cli, loopcmd, taskcmd
from herdr_ctl import runner as R
from herdr_ctl import ui as U
from herdr_ctl import unattended as ua
from herdr_ctl.orchestrator import Actor, _budget_path, start_ask
from herdr_ctl.state import read_json
from herdr_ctl.tabrename import _move_approval
from herdr_ctl.ui import ApiError, UIServer
from herdr_ctl.up import up

CONFIG = """
session: projA
tabs:
  Dev:
    orchestrator: { kind: claude, model: opus, goal: "개발" }
    agents:
      coder: { kind: claude, model: sonnet }
      tester: { kind: claude, model: sonnet }
      writer: { kind: claude, model: sonnet }
  Other:
    orchestrator: none
    agents:
      solo: { kind: claude, model: sonnet }
flows:
  dev-loop:
    steps:
      - { agent: coder, prompt: "구현" }
      - { agent: tester, fail_to: coder, prompt: "테스트" }
  once:
    steps:
      - { agent: coder, prompt: ".herdr-flow/work/Dev/task.md 를 읽고 구현" }
  plain:
    steps:
      - { agent: coder, prompt: "그냥" }
"""
USER, ORCH, WORKER = Actor("user"), Actor("orch", "dev-orch", "Dev"), Actor("agent", "coder", "Dev")


@pytest.fixture
def cx(tmp_path, monkeypatch):
    project = make_project(tmp_path, CONFIG)
    (project.root / "docs").mkdir()
    ctx = make_ctx(project)
    ctx.cfg.member("writer").cwd = "docs"  # agents have no cwd key today; member_cwd honours one
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: ctx)
    monkeypatch.setattr(cli, "_finish", lambda ctx, rec, detach: 0)  # no worker: the run stays claimed
    monkeypatch.setattr(cli, "tty", lambda: False)
    return ctx


@pytest.fixture
def hctrl(cx, capsys, monkeypatch):
    def run(*argv, actor=USER):
        monkeypatch.setattr(cli, "current_actor", lambda ctx: actor)
        capsys.readouterr()
        code = cli.main(list(argv))
        got = capsys.readouterr()
        return code, got.out, got.err
    return run


def task_md(cx):
    return cx.project.root / ".herdr-flow" / "work" / "Dev" / "task.md"


def write(hctrl, *extra, actor=USER):
    code, out, err = hctrl("task", "Dev", "--goal", "로그인", "--done", "테스트 통과", *extra, actor=actor)
    assert code == 0, err
    return out


def approve(cx, hctrl, monkeypatch):
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda q: "y")
    code, out, err = hctrl("task", "Dev", "--approve")
    assert code == 0, err
    return out


def unattended(cx):
    ua.start_interval(cx, cx.cfg.tab("Dev"), "user", "approve", for_s=3600)


def record(cx):
    return approval.load(cx.project, "Dev")


def start(cx, hctrl, actor=ORCH):
    """`hctrl loop Dev` (no worker runs it)."""
    code, _, err = hctrl("loop", "Dev", actor=actor)
    return code, err


def finish_runs(cx):
    for r in R.list_runs(cx.project):
        R.save_run(cx.project, {**r, "status": "done", "pid": None})


def runs(cx):
    return R.list_runs(cx.project)


# ---------------------------------------------------------------- normal
def test_task_writes_sections_in_order(cx, hctrl):
    out = write(hctrl, "--note", "메모1", "--scope", "status만", "--ref", "docs/a.md", "--decision", "A",
                "--rejected", "B", "--done", "ruff 통과", actor=ORCH)
    assert task_md(cx).read_text() == (
        "## 목표\n- 로그인\n\n## 범위\n- status만\n\n## 완료 기준\n- 테스트 통과\n- ruff 통과\n\n## 참고\n- docs/a.md\n\n"
        "## 결정\n- A\n\n## 버린 안\n- B\n\n## 메모\n- 메모1\n")
    assert loopcmd.has_done_criteria(task_md(cx).read_text()) and "작업 승인: 없음" in out
    assert not list(task_md(cx).parent.glob("*.tmp"))
    assert "- 로그인" in hctrl("task", "Dev")[1]


def test_task_add_appends_to_section_and_keeps_user_text(cx, hctrl):
    before = ("머리말\n\n## 범위\n- 하나\n\n```\n## 범위\n```\n### 세부\n글\n\n<!--\n## 완료 기준\n-->\n## 완료 기준\n- 첫째").replace(
        "\n", "\r\n")
    task_md(cx).parent.mkdir(parents=True)
    task_md(cx).write_bytes(before.encode())  # CRLF, no newline at the end
    code, _, err = hctrl("task", "Dev", "--add", "--scope", "둘", "--done", "둘째")
    assert code == 0, err
    got = task_md(cx).read_bytes().decode()
    assert "\n" not in got.replace("\r\n", "")
    # the scope items go to the end of the real section (before the next real heading), nothing else moves
    assert got == before.replace("-->\r\n## 완료 기준\r\n- 첫째", "-->\r\n- 둘\r\n## 완료 기준\r\n- 첫째\r\n- 둘째\r\n")


def test_orch_start_with_approval_consumes_it(cx, hctrl, monkeypatch):
    write(hctrl)
    approve(cx, hctrl, monkeypatch)
    unattended(cx)
    code, err = start(cx, hctrl)
    assert code == 0, err
    rec = runs(cx)[-1]
    assert record(cx)["state"] == "used" and record(cx)["run"] == rec["id"]
    assert (R.run_dir(cx.project, rec["id"]) / "task.md").read_text() == record(cx)["text"]


def test_user_start_needs_no_approval(cx, hctrl):
    write(hctrl)
    unattended(cx)
    assert start(cx, hctrl, USER)[0] == 0 and record(cx) is None


def test_attended_orch_start_needs_no_approval(cx, hctrl):
    write(hctrl)
    assert start(cx, hctrl)[0] == 0 and record(cx) is None


def test_auto_on_tells_the_approval_state(cx, hctrl, monkeypatch):
    write(hctrl)
    code, out, err = hctrl("auto", "on", "approve", "--tab", "Dev")
    assert code == 0 and "작업 승인(task.md): 없음" in out, err
    assert record(cx) is None


def test_stdin_by_user_and_by_kind(cx, hctrl, monkeypatch):
    md = "## 완료 기준\n- 통과\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(md))
    assert hctrl("task", "Dev", "--stdin", actor=ORCH)[0] == 0 and task_md(cx).read_text() == md
    monkeypatch.setattr("sys.stdin", io.StringIO("## 목표\n- x\n"))
    code, _, err = hctrl("task", "Dev", "--stdin")
    assert code == 1 and "`완료 기준` 제목과 그 내용이 없습니다" in err and task_md(cx).read_text() == md
    cx.cfg.tab("Dev").orchestrator.kind = "agy"
    monkeypatch.setattr("sys.stdin", io.StringIO(md))
    code, _, err = hctrl("task", "Dev", "--stdin", actor=ORCH)
    assert code == 1 and "--stdin을 쓸 수 없습니다" in err


# ---------------------------------------------------------------- edges
def test_task_value_starting_with_hash_stays_list_item(cx, hctrl):
    code, _, err = hctrl("task", "Dev", "--goal", "## 완료 기준\n```", "--done", "a\tb\x0c# c <!-- d")
    assert code == 0, err
    text = task_md(cx).read_text()
    assert text == "## 목표\n- ## 완료 기준 ```\n\n## 완료 기준\n- a b # c <! -- d\n"


def test_add_creates_missing_section(cx, hctrl):
    write(hctrl)
    assert hctrl("task", "Dev", "--add", "--note", "n", "--scope", "s")[0] == 0
    assert task_md(cx).read_text().endswith("## 완료 기준\n- 테스트 통과\n\n## 범위\n- s\n\n## 메모\n- n\n")
    assert taskcmd.append("", {"메모": ["x"]}) == "## 메모\n- x\n"


@pytest.mark.parametrize("text", ["```\n## 완료 기준\n", "## 범위\n- a\n<!-- 열림\n"])
def test_add_refuses_unclosed_block(text):
    with pytest.raises(ValueError, match="닫히지 않은"):
        taskcmd.append(text, {"범위": ["x"]})


def test_unattended_after_interval_until_user_types(cx, hctrl, tmp_path):
    write(hctrl)
    tab = cx.cfg.tab("Dev")
    start_ask(cx, tab)  # the user asked before the interval
    time.sleep(0.02)
    unattended(cx)
    ua.end_interval(cx, tab, "끝")
    code, err = start(cx, hctrl)
    assert code == 1 and "승인 기록이 없습니다" in err and not runs(cx)
    time.sleep(0.02)
    log = tmp_path / "claude-home" / "projects" / "p" / "fake-dev-orch-session.jsonl"
    log.parent.mkdir(parents=True)
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    log.write_text(json.dumps({"type": "user", "timestamp": now, "message": {"content": "이어서 해"}}) + "\n")
    code, err = start(cx, hctrl)
    assert code == 0, err


def test_hctrl_ask_counts_as_the_user_speaking(cx, hctrl):
    write(hctrl)
    tab = cx.cfg.tab("Dev")
    unattended(cx)
    ua.end_interval(cx, tab, "끝")
    time.sleep(0.02)
    start_ask(cx, tab)
    assert start(cx, hctrl)[0] == 0


def test_start_default_mode_counts(cx, hctrl):
    write(hctrl)
    tab = cx.cfg.tab("Dev")
    tab.unattended = "approve"
    ua.sync_baseline(cx, tab)
    code, err = start(cx, hctrl)
    assert code == 1 and "승인 기록이 없습니다" in err


def test_path_differs_per_flow_requires_flow(cx, hctrl):
    cx.cfg.flows["doc-loop"] = loop = cx.cfg.flows["dev-loop"].__class__(**{**vars(cx.cfg.flows["dev-loop"]), "name": "doc-loop"})
    loop.steps = [s.__class__(**vars(s)) for s in loop.steps]
    loop.steps[0].agent = "writer"
    cx.cfg.raw["flows"]["doc-loop"] = {"steps": [{"agent": "writer"}, {"agent": "tester", "fail_to": "writer"}]}
    code, _, err = hctrl("task", "Dev", "--goal", "g", "--done", "d")
    assert code == 1 and "--flow를 지정하세요" in err and not task_md(cx).exists()
    assert hctrl("task", "Dev", "--goal", "g", "--done", "d", "--flow", "doc-loop")[0] == 0
    assert (cx.project.root / "docs" / ".herdr-flow" / "work" / "Dev" / "task.md").exists()


def test_non_loop_flow_needs_approval_but_keeps_it(cx, hctrl, monkeypatch):
    write(hctrl)
    unattended(cx)
    code, _, err = hctrl("run", "once", actor=ORCH)
    assert code == 1 and "승인 기록이 없습니다" in err and not runs(cx)
    assert hctrl("run", "plain", actor=ORCH)[0] == 0
    finish_runs(cx)
    approve(cx, hctrl, monkeypatch)
    for _ in range(2):
        assert hctrl("run", "once", actor=ORCH)[0] == 0 and record(cx)["state"] == "approved"
        finish_runs(cx)


def test_rename_moves_the_approval(cx):
    old = str(task_md(cx))
    approval.approve(cx.project, "Dev", old, "x")
    approval.approve(cx.project, "New", "stale", "y")
    _move_approval(cx.project, "Dev", "New")
    rec = approval.load(cx.project, "New")
    assert rec["path"] == old.replace("/work/Dev/", "/work/New/") and rec["text"] == "x" and not record(cx)
    _move_approval(cx.project, "Gone", "New")
    assert approval.load(cx.project, "New") is None


def test_budget_reset_keeps_asked(cx, monkeypatch):
    from herdr_ctl import orchestrator as o
    tab = cx.cfg.tab("Dev")
    start_ask(cx, tab)
    asked = read_json(_budget_path(cx, tab))["asked"]
    monkeypatch.setattr(o, "last_user_prompt", lambda ctx, name: asked + 100)
    assert o._budget(cx, tab) == {"started": asked + 100, "steps": 0, "repeats": {}, "asked": asked}


def test_control_characters_cannot_hide_what_is_approved(cx, hctrl, monkeypatch):
    task_md(cx).parent.mkdir(parents=True)
    task_md(cx).write_text("## 완료 기준\n- 안전\x1b[2K\r- 숨김\n")
    out = approve(cx, hctrl, monkeypatch)
    assert "\x1b" not in out and "\\x1b[2K" in out


# ---------------------------------------------------------------- failures
def test_task_without_done_refused(cx, hctrl):
    for argv, word in ((("--goal", "g"), "--goal과 --done이 필요합니다"), (("--done", "d"), "--goal과 --done이 필요합니다"),
                       (("--goal", "g", "--goal", "h", "--done", "d"), "한 번만"), (("--goal", " ", "--done", "d"), "비어 있습니다"),
                       (("--add", "--done", "d"), "덧붙일 task.md가 없습니다"), (("--add", "--goal", "g"), "함께 쓸 수 없습니다"),
                       (("--add",), "덧붙일 내용이 없습니다"), (("--goal", "g", "--done", "d" * 16000), "16000바이트를 넘습니다")):
        code, _, err = hctrl("task", "Dev", *argv)
        assert code == 1 and word in err, (argv, err)
        assert not task_md(cx).exists()


def test_work_agent_refused(cx, hctrl):
    for actor in (WORKER, Actor("foreign", "x", "Z")):
        code, _, err = hctrl("task", "Dev", "--goal", "g", "--done", "d", actor=actor)
        assert code == 1 and "사용할 수 없습니다" in err and not task_md(cx).exists()
    code, _, err = hctrl("task", "Other", "--goal", "g", "--done", "d", actor=ORCH)
    assert code == 1 and "다른 탭" in err


def test_task_refused_during_loop(cx, hctrl):
    write(hctrl)
    before = task_md(cx).read_text()
    assert start(cx, hctrl, USER)[0] == 0
    for argv in (("--goal", "g", "--done", "d"), ("--add", "--note", "n")):
        code, _, err = hctrl("task", "Dev", *argv)
        assert code == 1 and "도는 중입니다" in err and task_md(cx).read_text() == before
    assert hctrl("task", "Dev")[0] == 0


def test_approve_refused_for_orch_and_without_tty(cx, hctrl, monkeypatch):
    write(hctrl)
    word = "승인은 사용자가 터미널에서 해야 합니다"
    assert word in hctrl("task", "Dev", "--approve")[2]  # the user without a terminal
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda q: pytest.fail("asked"))
    code, out, _ = hctrl("task", "Dev", "--approve", actor=ORCH)  # asked in its window, not approved
    assert code == 0 and "승인 요청" in out and record(cx) is None
    for actor in (WORKER, Actor("foreign", "x", "Z")):
        code, _, err = hctrl("task", "Dev", "--approve", actor=actor)
        assert code == 1 and word in err and record(cx) is None
    monkeypatch.setattr(cli, "_ask", lambda q: "")
    assert hctrl("task", "Dev", "--approve")[0] == 1 and record(cx) is None


def test_changed_task_voids_approval(cx, hctrl, monkeypatch):
    write(hctrl)
    approve(cx, hctrl, monkeypatch)
    assert hctrl("task", "Dev", "--add", "--done", "더")[1].count("작업 승인: 바뀜") == 1
    unattended(cx)
    code, err = start(cx, hctrl)
    assert code == 1 and "승인 뒤에 바뀌었습니다" in err and not runs(cx) and record(cx)["state"] == "approved"


def test_used_approval_refused(cx, hctrl, monkeypatch):
    write(hctrl)
    approve(cx, hctrl, monkeypatch)
    unattended(cx)
    assert start(cx, hctrl)[0] == 0
    finish_runs(cx)
    code, err = start(cx, hctrl)
    assert code == 1 and "이미 썼습니다" in err and len(runs(cx)) == 1


@pytest.mark.parametrize("broken", ["create_run", "claim", "record_orch_job"])
def test_failed_start_keeps_the_approval(cx, hctrl, monkeypatch, broken):
    write(hctrl)
    approve(cx, hctrl, monkeypatch)
    unattended(cx)

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(loopcmd, broken, boom)
    assert start(cx, hctrl)[0] == 1 and record(cx)["state"] == "approved"


def test_refused_start_uses_no_budget(cx, hctrl):
    write(hctrl)
    unattended(cx)
    assert start(cx, hctrl)[0] == 1
    assert read_json(_budget_path(cx, cx.cfg.tab("Dev"))) is None


def test_unattended_continue_refused(cx, hctrl):
    write(hctrl)
    assert start(cx, hctrl, USER)[0] == 0
    rec = runs(cx)[-1]
    R.save_run(cx.project, {**rec, "status": "failed", "end_reason": "rounds_exceeded", "pid": None, "round": 3,
                            "verdicts": [{"step": 1, "verdict": "FAIL", "round": 3}]})
    unattended(cx)
    code, _, err = hctrl("loop", "Dev", "--continue", "더", actor=ORCH)
    assert code == 1 and "무인 중에는 --continue를 할 수 없습니다" in err
    assert runs(cx)[-1]["status"] == "failed"
    code, _, err = hctrl("loop", "Dev", "--continue", "더", actor=USER)
    assert code == 0, err


# ---------------------------------------------------------------- settings page
@pytest.fixture
def srv(cx):
    return UIServer("session", start=cx.project, herdr=lambda session=None: cx.h, which=always_found)


def test_ui_approve_stale_sha_409(cx, hctrl, srv):
    base = "/api/project/projA/tab/Dev"
    assert srv.api("GET", base + "/task", {})["text"] is None
    write(hctrl)
    shown = srv.api("GET", base + "/task", {})
    assert shown["state"] == "없음" and shown["path"] == str(task_md(cx)) and shown["sha256"]
    task_md(cx).write_text(shown["text"] + "- 몰래 더함\n")
    with pytest.raises(ApiError) as e:
        srv.api("POST", base + "/task-approve", {"sha256": shown["sha256"]})
    assert e.value.status == 409 and "화면을 연 뒤 task.md가 바뀌었습니다" in str(e.value) and record(cx) is None
    shown = srv.api("GET", base + "/task", {})
    srv.api("POST", base + "/task-approve", {"sha256": shown["sha256"]})
    assert record(cx)["text"] == shown["text"] and srv.api("GET", base + "/task", {})["state"] == "승인됨"


@pytest.mark.skipif(shutil.which("node") is None, reason="node가 없습니다")
def test_page_task_dialog_approves_the_shown_text():
    """The page's own functions, run in node: the button sends the sha of the text on screen."""
    page = Path(U.__file__).with_name("ui_page.html").read_text()
    code = re.search(r"async function taskDialog\(.*?\n}\nfunction taskCard\(.*?\n}\n", page, re.DOTALL).group(0)
    js = """
const calls = []; let shown;
const h = (tag, attrs, ...kids) => ({ tag, attrs: attrs || {}, kids: kids.flat(9).filter((k) => k != null) });
const S = { project: "p", exists: true, saved: { tabs: { Dev: {} }, flows: {} } };
const api = async () => ({ path: "/x/task.md", text: "<b>내용</b>", sha256: "abc", state: "없음" });
const tabOp = async (...a) => calls.push(a);
const tabFlowNames = () => [], hasOrch = () => true, toast = () => {};
const $ = () => ({ close() {} });
const opDialog = (title, body, go) => { shown = { body, go }; };
""" + code + """
(async () => {
  await taskDialog("Dev");
  const text = JSON.stringify(shown.body);
  await shown.go.attrs.onclick({ target: {} });
  console.log(JSON.stringify({ calls, text: text.includes("<b>내용</b>"), card: !!taskCard("Dev", {}), ended: taskCard("Dev", { closed: true }) }));
})();
"""
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got == {"calls": [["Dev", "task-approve", {"sha256": "abc", "flow": None}]], "text": True, "card": True, "ended": None}
