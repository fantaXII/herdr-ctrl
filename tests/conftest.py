import atexit
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

from herdr_ctl import orchestrator as orchestrator_mod
from herdr_ctl import project as project_mod

from herdr_ctl.config import check_file
from herdr_ctl.fake import FakeHerdr
from herdr_ctl.project import Project
from herdr_ctl.state import State
from herdr_ctl.up import Ctx

OUT_RE = re.compile(r"이 파일에 쓰세요: (\S+)")

SAMPLE = """
session: projA
tabs:
  X:
    orchestrator: { kind: claude, model: opus, goal: "로그인 모듈" }
    role_update: confirm
    limits: { max_steps_per_ask: 3, max_minutes_per_ask: 60, max_retries_per_agent: 2 }
    agents:
      x1: { kind: claude, model: sonnet, role: "구현" }
      x2: { kind: opencode, model: anthropic/claude-sonnet-5-5, role: "테스트" }
    shells:
      xbuild: {}
  Y:
    orchestrator: none
    agents:
      y1: { kind: claude, model: haiku, permission: auto }
flows:
  build-review-x:
    steps:
      - agent: x1
        prompt: "기능 X 구현. 결과 요약을 {out} 에 써줘"
      - agent: x2
        prompt: "{prev} 를 읽고 테스트 추가"
      - shell: xbuild
        run: "echo building; exit 3"
        on_fail: continue
      - agent: x1
        prompt: "빌드 로그 {prev} 검토"
  shell-only:
    steps:
      - shell: xbuild
        run: "echo hello"
"""


def always_found(_):
    return "/usr/bin/x"


def _real_opencode_service_url() -> str | None:
    """The URL of the opencode service the USER is running (read before any test changes the environment). Tests must
    never reach it: 22 sessions of a test run once ended up in the user's real opencode (titles 'hctrl o1', ...)."""
    import json
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    try:
        url = json.loads((Path(base) / "opencode" / "service.json").read_text()).get("url")
    except (OSError, ValueError, AttributeError):
        return None
    return url.rstrip("/") if isinstance(url, str) and url else None


REAL_OPENCODE_SERVICE = _real_opencode_service_url()


def _same_service(url: str, real: str) -> bool:
    from urllib.parse import urlsplit
    a, b = urlsplit(url), urlsplit(real)
    return a.hostname in ("127.0.0.1", "localhost", "::1") and b.hostname in ("127.0.0.1", "localhost", "::1") \
        and (a.port or 80) == (b.port or 80)


# ---------------------------------------------------------------- the real opencode binary is never run
# `opencode models` alone makes 2.x start its background service, detached: it outlived a test run, kept the fixed port
# and no real opencode agent could start afterwards. The guard is on Popen itself and is installed once, never undone:
# threads that are still running after their test (UIServer's list loaders) are covered too.
class RealOpencodeBlocked(FileNotFoundError):
    """For the code under test it looks like a machine without opencode."""


FAKE_ROOTS = [os.path.realpath(tempfile.gettempdir())]  # an `opencode` under here is a test's own fake
BLOCKED_OPENCODE: list[list] = []  # argv of every refused start


def _is_real_opencode(exe: str, env, cwd) -> bool:
    if os.sep not in exe:
        exe = shutil.which(exe, path=(os.environ if env is None else env).get("PATH")) or ""
    elif cwd is not None:
        exe = os.path.join(os.fsdecode(cwd), exe)
    if not exe:
        return False  # not found: fails by itself
    real = os.path.realpath(exe)
    if not any(os.path.basename(p).startswith("opencode") for p in (exe, real)):
        return False
    return real.startswith(os.path.join(_SHIM_DIR, "")) or not any(real.startswith(os.path.join(r, "")) for r in FAKE_ROOTS)


def _guarded_popen_init(self, args, *a, **k):
    exe = k.get("executable") or (a[1] if len(a) > 1 else None) \
        or (args if isinstance(args, (str, bytes, os.PathLike)) else args[0])
    if _is_real_opencode(os.fsdecode(exe), k.get("env"), k.get("cwd")):
        argv = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
        BLOCKED_OPENCODE.append(argv)
        self._child_created = False  # for Popen.__del__
        raise RealOpencodeBlocked(f"테스트에서는 실제 opencode를 실행하지 않습니다: {argv}")
    _real_popen_init(self, args, *a, **k)


# Child processes of a test (the hctrl CLI, bash) are out of the guard's reach: they find this stand-in first on PATH.
# Only where an opencode is installed, so that a machine without one stays as it was.
_SHIM_DIR = os.path.realpath(tempfile.mkdtemp(prefix="hc-no-opencode-"))
atexit.register(shutil.rmtree, _SHIM_DIR, ignore_errors=True)
for _name in ("opencode", "opencode2"):
    if shutil.which(_name):
        _shim = Path(_SHIM_DIR, _name)
        _shim.write_text("#!/bin/sh\necho 'tests never run the real opencode' >&2\nexit 127\n")
        _shim.chmod(0o755)
_real_popen_init = subprocess.Popen.__init__
subprocess.Popen.__init__ = _guarded_popen_init


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch, request):
    monkeypatch.setenv("HC_CONFIG_HOME", str(tmp_path / "cfghome"))
    monkeypatch.setattr(project_mod, "STATE_HOME_OVERRIDE", tmp_path / "statehome")
    monkeypatch.setenv("HC_HOOK_GRACE_S", "0")
    monkeypatch.setenv("HCTRL_NO_UPDATE_CHECK", "1")  # never reach GitHub from tests
    monkeypatch.setenv("HC_SETTLE_S", "0")
    monkeypatch.setenv("HC_LATE_RESULT_S", "0")  # runner: no extra watch for a result that is late (tests opt in)
    monkeypatch.setenv("HC_NORESULT_MAX", "0")  # runner: no "continue" request after a turn without a result (tests opt in)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))  # never read real transcripts
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path / "agy-home"))  # nor the real agy settings / transcripts
    for var, sub in (("XDG_DATA_HOME", "xdg-data"), ("XDG_STATE_HOME", "xdg-state"), ("XDG_CACHE_HOME", "xdg-cache")):
        monkeypatch.setenv(var, str(tmp_path / sub))  # never read the real opencode db/service.json/cache
    # The live tests start a real herdr (its sockets live under XDG_CONFIG_HOME, which must stay short: sun_path holds ~107
    # bytes) and stop it from a module-scoped fixture after the test's environment is undone, so they keep the real
    # config home (their own session names). Every other test gets an empty one, and the opencode stand-in on PATH
    # (the opt-in live opencode test needs the real PATH).
    if request.node.get_closest_marker("live") is None and "test_live" not in request.node.nodeid:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
        monkeypatch.setenv("PATH", _SHIM_DIR + os.pathsep + os.environ.get("PATH", ""))
    _block_the_real_opencode_service(monkeypatch)
    # actor = own env only: pytest itself may run inside a herdr pane
    monkeypatch.setattr(orchestrator_mod, "_ancestor_envs", lambda max_depth=30: iter(()))
    from herdr_ctl import oc2bridge
    monkeypatch.setattr(oc2bridge, "_spawn_bridge", lambda project: None)  # never leave a real bridge process behind
    from herdr_ctl import ocadapter
    monkeypatch.setattr(ocadapter, "find_binary", lambda: None)  # the real opencode is slow to ask and not what tests are about
    monkeypatch.chdir(tmp_path)  # never resolve THIS repository's own (live) hctrl project from the cwd
    monkeypatch.setenv("HC_READY_GRACE_S", "0")
    monkeypatch.setenv("HC_START_BLOCK_S", "0")  # agy: no wait for a screen that blocks right after a start (tests opt in)
    monkeypatch.setenv("HC_SHELL_READY_S", "0")  # no wait for a new pane's shell (tests opt in)
    monkeypatch.setenv("HC_SUBMIT_CHECK_S", "0")  # agy: no wait before looking whether the first prompt was sent
    monkeypatch.setenv("HC_AGY_INPUT_WAIT_S", "0")  # agy: nor for its input box to be drawn
    monkeypatch.setenv("HC_STALL_WATCH_S", "0")
    monkeypatch.setenv("HC_STALL_ARRIVED_S", "0")  # opencode: extra wait for a prompt that is on screen (tests opt in)
    for k in ("HERDR_ENV", "HERDR_PANE_ID", "HERDR_SOCKET_PATH", "HERDR_SESSION", "HERDR_TAB_ID", "HERDR_WORKSPACE_ID", "HERDR_BIN_PATH", "HC_ACTOR_PANE", "HC_PROJECT"):
        monkeypatch.delenv(k, raising=False)


def _block_the_real_opencode_service(monkeypatch) -> None:
    """No test may start an opencode service or talk to the user's real one. A test of the 2.x paths brings its own fake
    service (own XDG_STATE_HOME + service.json) and, to test the start itself, passes its own `run`."""
    import urllib.request
    from herdr_ctl import oc2
    real_ensure = oc2.ensure_service

    def no_real_start(*a, **k):
        raise oc2.OcError("테스트에서는 실제 opencode service start를 실행하지 않습니다 (fake 서비스를 쓰거나 run을 넘기세요)")

    def guarded_ensure(binary=None, run=None, sleep=time.sleep):
        return real_ensure(binary, run or no_real_start, sleep)
    monkeypatch.setattr(oc2, "ensure_service", guarded_ensure)
    real_urlopen = urllib.request.urlopen

    def guarded_urlopen(req, *a, **k):
        url = getattr(req, "full_url", req)
        if REAL_OPENCODE_SERVICE and isinstance(url, str) and _same_service(url, REAL_OPENCODE_SERVICE):
            raise AssertionError(f"a test reached the user's real opencode service: {url}")
        return real_urlopen(req, *a, **k)
    monkeypatch.setattr(urllib.request, "urlopen", guarded_urlopen)


def make_project(tmp_path: Path, text: str = SAMPLE, name: str = "projA") -> Project:
    root = tmp_path / name
    (root / ".herdr-flow").mkdir(parents=True)
    (root / ".herdr-flow" / "config.yaml").write_text(textwrap.dedent(text))
    return Project(name, root)


def make_ctx(project: Project, h=None) -> Ctx:
    cfg, issues = check_file(project.config_path, which=always_found)
    assert cfg is not None, issues
    return Ctx(project, cfg, h or FakeHerdr("projA"), State(project))


def writes_out(content="결과"):
    def cb(agent, text):
        m = OUT_RE.search(text)
        if m:
            Path(m.group(1)).write_text(content + f" by {agent.name}\n")
        return "done"
    return cb


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


@pytest.fixture
def ctx(project):
    return make_ctx(project)


REAL_ANCESTOR_ENVS = orchestrator_mod._ancestor_envs
