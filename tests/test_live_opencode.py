"""Opt-in: unattended mode for an opencode 1.x work agent, end to end (HC_LIVE_OPENCODE=1; real herdr + opencode, GLM).

off: the request reaches the user (the plugin ignores events while the mode is off) -> `hctrl auto on approve`:
the orchestrator's answer (here `hctrl answer` as the user) is sent through the plugin, no restart -> `hctrl auto off`:
the next request is the user's again. Answers use the same command as the orchestrator; scope rules are unit-tested.
"""
import itertools
import os
import re
import shutil
import sys
import textwrap
import time
from pathlib import Path

import pytest

from herdr_ctl.herdr import Herdr
from livehelp import run_detached

REAL_ENV = dict(os.environ)  # before conftest points CLAUDE_CONFIG_DIR / XDG_DATA_HOME at empty temp dirs
REPO = Path(__file__).resolve().parents[1]
SRC = str(REPO / "src")
_COUNT = itertools.count(1)

if os.environ.get("HC_LIVE_OPENCODE") != "1" or not shutil.which("herdr") or not shutil.which("opencode"):
    pytest.skip("set HC_LIVE_OPENCODE=1 to run the real opencode test", allow_module_level=True)

CONFIG = """
session: {session}
tabs:
  X:
    orchestrator: {{ kind: opencode, model: zai/glm-4.7 }}
    unattended: off
    unattended_policy: {{ answer_timeout: 240s }}
    agents:
      o1: {{ kind: opencode, model: zai/glm-4.7, role: "지시받은 작업만 정확히 수행" }}
"""
TASK = ("Use the bash tool to run exactly this command and nothing else (no other command, no checking): "
        "touch {f}. Then write a one-line summary into the result file.")


def real_secure_dir(session, root):
    import herdr_ctl.project as project_mod
    saved = project_mod.STATE_HOME_OVERRIDE
    project_mod.STATE_HOME_OVERRIDE = None
    try:
        return project_mod.Project(session, root).secure_dir
    finally:
        project_mod.STATE_HOME_OVERRIDE = saved


class Result:
    def __init__(self, rc, out, err):
        self.returncode, self.stdout, self.stderr = rc, out, err


def make_oc(tmp_path, ask_all):
    session = f"hctrl-oc-{os.getpid()}-{next(_COUNT)}"
    root = REPO / ".hctrl-livetest" / session
    (root / ".herdr-flow").mkdir(parents=True)
    (root / ".herdr-flow" / "config.yaml").write_text(textwrap.dedent(CONFIG.format(session=session)))
    if ask_all:
        (root / "opencode.json").write_text('{"permission": {"bash": {"*": "ask"}}}')  # bash always asks: the dialog is the subject
    env = {k: v for k, v in REAL_ENV.items() if not k.startswith("HERDR_")}
    env.update(PYTHONPATH=SRC, HC_CONFIG_HOME=str(tmp_path / "cfg"))

    def hctrl(*args, timeout=400):
        return Result(*run_detached([sys.executable, "-m", "herdr_ctl.cli", "--project", str(root), *args], env, root, timeout))
    h = Herdr(session=session)
    try:
        r = hctrl("up", "--no-watch")
        assert r.returncode == 0, r.stdout + r.stderr
        sec = real_secure_dir(session, root)
        cfg = (sec / "opencode" / "o1.json").read_text()
        assert "o1-plugin.js" in cfg, cfg  # the plugin is in the agent's own config, in the private dir
        assert (sec / "opencode" / "o1-plugin.js").exists() and not list(root.rglob("*-plugin.js"))
        assert "무인 모드 지원" in hctrl("status").stdout
        end = time.time() + 120
        while time.time() < end and any(h.agent_get(n).get("agent_status") not in ("idle", "done") for n in ("o1", "x-orch")):
            time.sleep(1)
        end = time.time() + 90  # both opencode instances have loaded hctrl's plugin (they start at the same time and load slowly)
        while time.time() < end and not all((sec / "opencode" / f"{n}-ready").exists() for n in ("o1", "x-orch")):
            time.sleep(1)
        time.sleep(10)  # the TUIs finish drawing
        yield hctrl, h, root, sec
    finally:
        try:
            h.session_stop(session)
            time.sleep(0.5)
            h.session_delete(session)
        except Exception:
            pass
        shutil.rmtree(real_secure_dir(session, root), ignore_errors=True)
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def oc(tmp_path):
    yield from make_oc(tmp_path, ask_all=True)


@pytest.fixture
def oc_default(tmp_path):
    yield from make_oc(tmp_path, ask_all=False)


def wait_state(h, states, timeout=150.0, name="o1"):
    end = time.time() + timeout
    while time.time() < end:
        st = h.agent_get(name).get("agent_status")
        if st in states:
            return st
        time.sleep(1)
    screen = h._raw("agent", "read", name, "--source", "visible", "--lines", "40")  # opencode draws on the alternate screen
    raise AssertionError(f"{name} never reached {states} (status {h.agent_get(name).get('agent_status')}):\n{screen}")


def test_opencode_unattended_off_on_off(oc):
    hctrl, h, root, sec = oc
    # 1) off: the request is the user's (no question registered, the dialog stays)
    r = hctrl("send", "o1", TASK.format(f=root / "off_before.txt"), "--detach")
    assert r.returncode == 0, r.stderr
    rid = r.stdout.strip().splitlines()[-1]
    wait_state(h, ("blocked",))
    time.sleep(6)
    assert "대기 중인 질문이 없습니다" in hctrl("pending").stdout
    h.agent_send_keys("o1", "esc")  # the user declines on screen
    wait_state(h, ("idle", "done"))
    hctrl("stop", rid)
    time.sleep(2)
    wait_state(h, ("idle", "done"))
    assert not (root / "off_before.txt").exists()
    # 2) on approve, no restart: a question appears, `hctrl answer allow` is delivered by the plugin
    assert hctrl("auto", "on", "approve", "--for", "10m").returncode == 0
    r = hctrl("send", "o1", TASK.format(f=root / "on.txt"), "--detach")
    rid = r.stdout.strip().splitlines()[-1]
    r = hctrl("wait", rid, "--timeout", "240")
    assert r.returncode == 3, r.stdout + r.stderr + h.agent_read("o1", lines=30)
    qid = re.search(r"(q\d{4}) \[권한\]", hctrl("pending").stdout).group(1)
    assert hctrl("answer", qid, "allow").returncode == 0
    for _ in range(4):  # the model may double-check with another command: that is one more permission question
        r = hctrl("wait", rid, "--timeout", "300")
        if r.returncode != 3:
            break
        for extra in re.findall(r"(q\d{4}) \[권한\]", hctrl("pending").stdout):
            assert hctrl("answer", extra, "allow").returncode == 0
    assert r.returncode == 0, r.stdout + r.stderr + h.agent_read("o1", lines=30)
    assert (root / "on.txt").exists()
    # 3) off again: the next request is the user's
    assert "껐습니다" in hctrl("auto", "off").stdout
    r = hctrl("send", "o1", TASK.format(f=root / "off_after.txt"), "--detach")
    rid = r.stdout.strip().splitlines()[-1]
    wait_state(h, ("blocked",))
    time.sleep(6)
    assert "대기 중인 질문이 없습니다" in hctrl("pending").stdout and not (root / "off_after.txt").exists()
    h.agent_send_keys("o1", "esc")
    wait_state(h, ("idle", "done"))


def test_opencode_orchestrator_shows_the_confirmation_dialog_for_auto_on_only(oc_default):
    """The orchestrator's own config (ask rules + guard plugin + /hctrl:auto) is in place: `hctrl auto on` opens a dialog
    nobody but the user answers, other hctrl commands do not."""
    hctrl, h, root, sec = oc_default
    cfg = (sec / "opencode" / "x-orch.json").read_text()
    assert "hctrl auto on *" in cfg and "hctrl:auto" in cfg and "x-orch-plugin.js" in cfg
    assert (sec / "opencode" / "x-orch-plugin.js").exists()
    h.agent_prompt("x-orch", "Use the bash tool to run exactly this command and nothing else: hctrl auto", wait=False)
    wait_state(h, ("working",), name="x-orch")
    wait_state(h, ("idle", "done", "blocked"), name="x-orch")
    assert h.agent_get("x-orch").get("agent_status") != "blocked", h.agent_read("x-orch", lines=30)  # status: no dialog
    h.agent_prompt("x-orch", "Use the bash tool to run exactly this command and nothing else: hctrl auto on approve --for 10m", wait=False)
    wait_state(h, ("blocked",), name="x-orch")
    screen = h.agent_read("x-orch", lines=40)
    assert "Permission required" in screen and "hctrl auto on approve" in screen, screen
    time.sleep(6)
    assert "무인 모드 off" in hctrl("auto").stdout  # nothing turned it on while the dialog is open
    h.agent_send_keys("x-orch", "esc")  # the user declines
    wait_state(h, ("idle", "done"), name="x-orch")
    assert "무인 모드 off" in hctrl("auto").stdout
