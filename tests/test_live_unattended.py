"""Opt-in: unattended mode end to end with real herdr + claude haiku (HC_LIVE_AGENT=1).

Covers the three question kinds through the real hctrl CLI: a permission request answered via the
PermissionRequest hook, an AskUserQuestion answered via the hook, and a `## QUESTION` result file
answered by the runner. Answers come from `hctrl answer` as the user (the orchestrator path is the
same command with a scope check, covered by unit tests). The mode itself is runtime state (PLAN 10.7): the
config's `unattended` is only the start default that `hctrl up` copies, and `hctrl auto on/off` switches it
without a restart. Costs a few cheap model calls.
"""
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from herdr_ctl.herdr import Herdr, HerdrError
from livehelp import run_detached, wait_ready

# conftest's autouse fixture points CLAUDE_CONFIG_DIR / XDG_DATA_HOME at empty temp dirs; the real agents here need the
# user's real login, so the environment is taken as it was when this module was collected
REAL_ENV = dict(os.environ)
REPO = Path(__file__).resolve().parents[1]
SRC = str(REPO / "src")

if os.environ.get("HC_LIVE_AGENT") != "1" or not shutil.which("herdr") or not shutil.which("claude"):
    pytest.skip("set HC_LIVE_AGENT=1 to run the real-agent test", allow_module_level=True)

CONFIG = """
session: {session}
tabs:
  X:
    orchestrator: {{ kind: claude, model: haiku }}
    unattended: {mode}
    unattended_policy: {{ answer_timeout: {timeout} }}
    agents:
      x1: {{ kind: claude, model: haiku, role: "지시받은 작업만 정확히 수행" }}
"""


import itertools

_COUNT = itertools.count(1)


def real_secure_dir(session, root):
    """The agent's hook and the child hctrl use the REAL state home; conftest points this process at a temp one."""
    import herdr_ctl.project as project_mod
    saved = project_mod.STATE_HOME_OVERRIDE
    project_mod.STATE_HOME_OVERRIDE = None
    try:
        return project_mod.Project(session, root).secure_dir
    finally:
        project_mod.STATE_HOME_OVERRIDE = saved


def make_live(tmp_path, mode, timeout="240s"):
    session = f"hctrl-un-{os.getpid()}-{next(_COUNT)}"  # one session per test: a slow teardown cannot meet the next test
    root = REPO / ".hctrl-livetest" / session
    (root / ".herdr-flow").mkdir(parents=True)
    (root / ".herdr-flow" / "config.yaml").write_text(textwrap.dedent(CONFIG.format(session=session, mode=mode, timeout=timeout)))
    env = {k: v for k, v in REAL_ENV.items() if not k.startswith("HERDR_")}
    env.update(PYTHONPATH=SRC, HC_CONFIG_HOME=str(tmp_path / "cfg"), HC_READY_GRACE_S="8")

    class Result:
        def __init__(self, rc, out, err):
            self.returncode, self.stdout, self.stderr = rc, out, err

    def hctrl(*args, timeout=400):
        # detached: this pytest may run inside a herdr pane (see livehelp.run_detached); the real state home stays,
        # because the agent's hook subprocess uses it too
        return Result(*run_detached([sys.executable, "-m", "herdr_ctl.cli", "--project", str(root), *args],
                                    env, root, timeout))
    return session, root, hctrl


def teardown_live(h, session, root):
    try:
        h.session_stop(session)
        time.sleep(0.5)
        h.session_delete(session)
    except Exception:
        pass
    shutil.rmtree(real_secure_dir(session, root), ignore_errors=True)
    shutil.rmtree(root, ignore_errors=True)


def start_live(tmp_path, mode):
    session, root, hctrl = make_live(tmp_path, mode)
    h = Herdr(session=session)
    r = hctrl("up", "--no-watch")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not wait_ready(h, ["x1", "x-orch"]), "agents did not become ready"
    return session, root, hctrl, h, r


@pytest.fixture
def live(tmp_path):
    session, root, hctrl = make_live(tmp_path, "approve")
    h = Herdr(session=session)
    try:
        r = hctrl("up", "--no-watch")
        assert r.returncode == 0, r.stdout + r.stderr
        # config says approve and `hctrl up` copies it into the runtime mode, loudly
        assert "⚠⚠ 탭 X 무인 모드 시작값 off → approve (config.yaml)" in r.stdout, r.stdout
        assert not wait_ready(h, ["x1", "x-orch"]), "agents did not become ready"
        r = hctrl("auto")
        assert "무인 모드 approve" in r.stdout and "시작 기본 모드" in r.stdout, r.stdout
        yield hctrl, h, root
    finally:
        teardown_live(h, session, root)


@pytest.fixture
def live_short(tmp_path):
    """answer_timeout 10s (the config minimum): the answer time runs out quickly."""
    session, root, hctrl = make_live(tmp_path, "approve", timeout="10s")
    h = Herdr(session=session)
    try:
        r = hctrl("up", "--no-watch")
        assert r.returncode == 0, r.stdout + r.stderr
        assert not wait_ready(h, ["x1", "x-orch"]), "agents did not become ready"
        yield hctrl, h, root, session
    finally:
        teardown_live(h, session, root)


@pytest.fixture
def live_off(tmp_path):
    session, root, hctrl = make_live(tmp_path, "off")
    h = Herdr(session=session)
    try:
        r = hctrl("up", "--no-watch")
        assert r.returncode == 0, r.stdout + r.stderr
        assert not wait_ready(h, ["x1", "x-orch"]), "agents did not become ready"
        yield hctrl, h, root
    finally:
        teardown_live(h, session, root)


def screen_of(h, name, lines=20):
    """For a failure message: herdr refuses to read far back while a dialog is open."""
    try:
        return h.agent_read(name, lines=lines)
    except HerdrError as e:
        return str(e)


def ask_and_answer(hctrl, h, prompt, kind, answer):
    r = hctrl("send", "x1", prompt, "--detach")
    assert r.returncode == 0, r.stderr
    rid = r.stdout.strip().splitlines()[-1]
    r = hctrl("wait", rid, "--timeout", "240")
    assert r.returncode == 3, r.stdout + r.stderr + "\n--- pane ---\n" + screen_of(h, "x1")
    r = hctrl("pending")
    m = re.search(r"(q\d{4}) \[" + kind + r"\]", r.stdout)
    assert m, r.stdout
    r = hctrl("answer", m.group(1), *answer)
    assert r.returncode == 0, r.stdout + r.stderr
    for _ in range(4):  # the model may double-check with one more command: that is another (permission) question
        r = hctrl("wait", rid, "--timeout", "300")
        if r.returncode != 3:
            break
        for extra in re.findall(r"(q\d{4}) \[권한\]", hctrl("pending").stdout):
            assert hctrl("answer", extra, "allow").returncode == 0
    assert r.returncode == 0, r.stdout + r.stderr + "\n--- pane ---\n" + h.agent_read("x1", lines=40)
    out = re.search(r"(step-1\.md)", r.stdout)
    assert out, r.stdout
    return rid


def test_unattended_three_kinds(live):
    hctrl, h, root = live
    # 1) permission request via hook (acceptEdits still asks for `python3 -c`)
    rid = ask_and_answer(hctrl, h, "Bash 도구로 정확히 이 명령을 실행하세요: "
                                "python3 -c \"open('live_ok.txt','w').write('LIVE')\" . "
                                "다른 방법을 쓰지 말고, 실행 후 결과 요약을 결과 파일에 쓰세요.",
                         "권한", ["allow"])
    assert (root / "live_ok.txt").read_text() == "LIVE"
    # 2) AskUserQuestion via hook
    rid = ask_and_answer(hctrl, h, "AskUserQuestion 도구로 '색을 고르세요' 질문을 하세요 (선택지: 빨강, 파랑). "
                                "받은 답(색 이름)만 결과 파일에 쓰세요.", "선택", ["2"])
    assert "파랑" in (root / ".herdr-flow" / "runs" / rid / "step-1.md").read_text()
    # 3) text question in the result file
    rid = ask_and_answer(hctrl, h, "도구로 아무것도 조사하지 말고, 결과 파일의 첫 줄에 '## QUESTION', 둘째 줄에 "
                                "'좋아하는 숫자는?'이라고만 쓰고 턴을 끝내세요. 답을 받으면 그 숫자만 결과 파일에 쓰세요.",
                         "텍스트", ["7"])
    assert "7" in (root / ".herdr-flow" / "runs" / rid / "step-1.md").read_text()


PERM_TASK = ("Bash 도구로 정확히 이 명령을 실행하세요: python3 -c \"open('{f}','w').write('LIVE')\" . "
             "다른 방법을 쓰지 말고, 다른 명령으로 확인하지도 말고, 실행 후 결과 요약을 결과 파일에 쓰세요.")


def wait_agent(h, name, states, timeout=120.0):
    end = time.time() + timeout
    while time.time() < end:
        st = h.agent_get(name).get("agent_status")
        if st in states:
            return st
        time.sleep(1)
    raise AssertionError(f"{name} did not reach {states}: {h.agent_read(name, lines=30)}")


def blocked_for_the_user(hctrl, h, root, fname):
    """The request reaches the user: the dialog stays, and it is listed as the user's (the orchestrator's window takes
    the answer); nobody but the user decides it."""
    r = hctrl("send", "x1", PERM_TASK.format(f=fname), "--detach")
    assert r.returncode == 0, r.stderr
    rid = r.stdout.strip().splitlines()[-1]
    wait_agent(h, "x1", ("blocked",))
    time.sleep(8)  # longer than the hook grace
    listed = hctrl("pending").stdout
    assert "사용자가 답합니다" in listed, listed
    assert not (root / fname).exists()
    h.agent_send_keys("x1", "esc")  # the user declines on screen
    wait_agent(h, "x1", ("idle", "done"))
    hctrl("stop", rid)
    time.sleep(2)
    wait_agent(h, "x1", ("idle", "done"))
    assert "대기 중인 질문이 없습니다" in hctrl("pending").stdout, hctrl("pending").stdout  # declined on screen: closed


def test_runtime_switch_without_restart(live_off):
    """off (start default) -> `hctrl auto on approve --for 10m` -> a question is handled -> `hctrl auto off` -> the next
    request goes to the user again. The agent is never restarted: the hook was installed at its start."""
    hctrl, h, root = live_off
    assert "무인 모드 off" in hctrl("auto").stdout
    blocked_for_the_user(hctrl, h, root, "off_before.txt")  # the always-on hook passes while off
    r = hctrl("auto", "on", "approve", "--for", "10m")
    assert r.returncode == 0 and "시간 기준" in r.stdout and "무인 모드 approve" in r.stdout, r.stdout + r.stderr
    ask_and_answer(hctrl, h, PERM_TASK.format(f="live_on.txt"), "권한", ["allow"])
    assert (root / "live_on.txt").read_text() == "LIVE"
    r = hctrl("auto", "off")
    assert r.returncode == 0 and "껐습니다" in r.stdout and "무인 구간 요약" in r.stdout, r.stdout + r.stderr
    assert "무인 모드 off" in hctrl("auto").stdout
    blocked_for_the_user(hctrl, h, root, "off_after.txt")


def test_late_answer_after_the_time_is_up_still_continues(live_short):
    """The answer time (10s) runs out: the user is told, the dialog and the hook stay, and an answer that comes
    afterwards (here `hctrl answer` as the orchestrator's stand-in) is delivered — no hand-over to the screen."""
    import json
    hctrl, h, root, session = live_short
    r = hctrl("send", "x1", PERM_TASK.format(f="live_late.txt"), "--detach")
    assert r.returncode == 0, r.stderr
    rid = r.stdout.strip().splitlines()[-1]
    r = hctrl("wait", rid, "--timeout", "240")
    assert r.returncode == 3, r.stdout + r.stderr + h.agent_read("x1", lines=30)
    qid = re.search(r"(q\d{4}) \[권한\]", hctrl("pending").stdout).group(1)
    qfile = real_secure_dir(session, root) / "questions" / f"{qid}.json"
    end = time.time() + 90
    while time.time() < end and not json.loads(qfile.read_text()).get("escalated_at"):
        time.sleep(1)
    q = json.loads(qfile.read_text())
    assert q.get("escalated_at") and q["status"] == "pending", q
    assert h.agent_get("x1").get("agent_status") == "blocked"  # the dialog is still on the screen
    assert not (root / "live_late.txt").exists()
    assert hctrl("answer", qid, "allow").returncode == 0  # late
    for _ in range(4):  # the model may check its work with one more command (a new question): allow that too
        r = hctrl("wait", rid, "--timeout", "300")
        if r.returncode != 3:
            break
        more = re.findall(r"(q\d{4}) \[권한\]", hctrl("pending").stdout)
        assert more, r.stdout
        for extra in more:
            assert hctrl("answer", extra, "allow").returncode == 0
    assert r.returncode == 0, r.stdout + r.stderr + h.agent_read("x1", lines=30)
    assert (root / "live_late.txt").read_text() == "LIVE"
    rows = [json.loads(l) for l in (real_secure_dir(session, root) / "answers.jsonl").read_text().splitlines()]
    assert [r["event"] for r in rows if r["event"] in ("escalated", "late_answer")] == ["escalated", "late_answer"]
