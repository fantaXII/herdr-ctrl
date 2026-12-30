"""Opt-in: the user's answers typed into the claude orchestrator's window, with real herdr + claude (HC_LIVE_AGENT=1).

`hctrl up` starts the watcher as it normally does; the watcher notices the request and wakes the orchestrator's hook,
which shows the list. The test only types (through the throwaway session's herdr API) and reads hctrl's own records.
Unattended mode is off. Costs a few cheap model calls (plus a sonnet worker after the restart).
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest
from livehelp import run_detached, wait_ready
from test_live_unattended import (
    CONFIG,
    PERM_TASK,
    REAL_ENV,
    REPO,
    SRC,
    real_secure_dir,
    screen_of,
    teardown_live,
    wait_agent,
)

from herdr_ctl.herdr import Herdr, HerdrError

if os.environ.get("HC_LIVE_AGENT") != "1" or not shutil.which("herdr") or not shutil.which("claude"):
    pytest.skip("set HC_LIVE_AGENT=1 to run the real-agent test", allow_module_level=True)


class Window:
    def __init__(self, tmp_path):
        self.session = f"hctrl-un-{os.getpid()}-w"
        self.root = REPO / ".hctrl-livetest" / self.session
        (self.root / ".herdr-flow").mkdir(parents=True)
        self.config = self.root / ".herdr-flow" / "config.yaml"
        self.config.write_text(textwrap.dedent(CONFIG.format(session=self.session, mode="off", timeout="240s")))
        self.env = {k: v for k, v in REAL_ENV.items() if not k.startswith("HERDR_")}
        self.env.update(PYTHONPATH=SRC, HC_CONFIG_HOME=str(tmp_path / "cfg"), HC_READY_GRACE_S="8")
        self.h = Herdr(session=self.session)

    def hctrl(self, *args, timeout=400):
        pyz = os.environ.get("HC_TEST_PYZ")  # the built zipapp instead of the source tree
        how = [os.path.abspath(pyz)] if pyz else ["-m", "herdr_ctl.cli"]
        return run_detached([sys.executable, *how, "--project", str(self.root), *args], self.env, self.root, timeout)

    def secure(self):
        return real_secure_dir(self.session, self.root)

    def questions(self):
        return [json.loads(p.read_text()) for p in sorted((self.secure() / "questions").glob("q*.json"))
                if p.stat().st_size]

    def audit(self):
        path = self.secure() / "answers.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def shown(self, qid):
        """Has hctrl shown the list naming `qid` in the orchestrator's window?"""
        path = self.secure() / "relay-X.json"
        return path.exists() and qid in path.read_text()

    def until(self, found, what, timeout=180.0):
        end = time.time() + timeout
        while time.time() < end:
            value = found()
            if value:
                return value
            time.sleep(0.5)
        raise AssertionError(f"{what}: {self.questions()}\n--- orch ---\n{screen_of(self.h, 'x-orch', 40)}"
                             f"\n--- x1 ---\n{screen_of(self.h, 'x1')}")

    def pending(self):
        return [q for q in self.questions() if q["status"] == "pending" and q.get("to") == "user"]

    def type(self, text):
        wait_agent(self.h, "x-orch", ("idle", "done"), 180)
        self.h.agent_prompt("x-orch", text, wait=False)

    def send(self, fname):
        rc, out, err = self.hctrl("send", "x1", PERM_TASK.format(f=fname), "--detach")
        assert rc == 0, out + err
        return out.strip().splitlines()[-1]

    def approve_until_done(self, rid, timeout=300.0):
        """Answer in the window whatever the worker asks (it may check its work with one more call) until the run ends."""
        path = self.root / ".herdr-flow" / "runs" / rid / "run.json"
        answered = set()
        end = time.time() + timeout
        while time.time() < end:
            status = json.loads(path.read_text())["status"]
            if status == "done":
                return
            assert status not in ("failed", "stopped", "timeout", "blocked"), path.read_text()
            for q in self.pending():
                if q["id"] not in answered and self.shown(q["id"]):
                    answered.add(q["id"])
                    self.type(f"{q['id']} 1번")
            time.sleep(1)
        raise AssertionError(f"run did not end: {self.questions()}\n{screen_of(self.h, 'x-orch', 40)}")


@pytest.fixture
def window(tmp_path):
    w = Window(tmp_path)
    try:
        rc, out, err = w.hctrl("up")
        assert rc == 0, out + err
        assert not wait_ready(w.h, ["x1", "x-orch"]), "agents did not become ready"
        yield w
    finally:
        teardown_live(w.h, w.session, w.root)


def test_the_list_comes_by_itself_and_the_typed_answer_continues_the_run(window):
    w = window
    started = time.time()
    rid = w.send("live_window.txt")
    q = w.until(lambda: next(iter(w.pending()), None), "no request")
    w.until(lambda: w.shown(q["id"]), "the list did not appear")
    print(f"\nrequest after {q['created'] - started:.1f}s, listed {time.time() - q['created']:.1f}s later")
    assert not (w.root / "live_window.txt").exists()
    w.approve_until_done(rid)
    assert (w.root / "live_window.txt").read_text() == "LIVE"
    assert any(r["event"] == "answered" and r["id"] == q["id"] and r.get("via") == "orchestrator" for r in w.audit())


def test_nothing_is_typed_over_an_unsent_draft(window):
    w = window
    wait_agent(w.h, "x-orch", ("idle", "done"))
    pane = w.h.agent_get("x-orch")["pane_id"]
    w.h.pane_send_text(pane, "아직 쓰는 중인 글입니다. 아무것도 하지 마세요")
    rid = w.send("live_draft.txt")
    q = w.until(lambda: next(iter(w.pending()), None), "no request")
    time.sleep(20)  # several watcher rounds
    assert not w.shown(q["id"]) and not next(x for x in w.questions() if x["id"] == q["id"]).get("told")
    assert "아직 쓰는 중인 글" in screen_of(w.h, "x-orch")
    w.h.pane_send_keys(pane, "enter")  # the user sends it: now the list comes
    w.until(lambda: w.shown(q["id"]), "the list did not appear after the draft was sent")
    w.approve_until_done(rid)
    assert (w.root / "live_draft.txt").read_text() == "LIVE"


# The orchestrator's own `hctrl` is whatever its shell finds (an installed one, maybe older than this tree), and its
# readonly rules refuse a full path: the request the command would make is made with this tree's code instead. What runs
# for real is everything after it: watcher, list, the typed answer, the restart in the ticket's process.
ASK_RESTART = """
from herdr_ctl import relayapprove
from herdr_ctl.config import check_file
from herdr_ctl.herdr import Herdr
from herdr_ctl.project import Project
from herdr_ctl.state import State
from herdr_ctl.up import Ctx
import sys
project = Project(sys.argv[1], __import__("pathlib").Path(sys.argv[2]))
cfg = check_file(project.config_path)[0]
ctx = Ctx(project, cfg, Herdr(session=cfg.session), State(project))
print(relayapprove.request(ctx, "X", relayapprove.RESTART, {"agent": "x1"}))
"""


def test_a_changed_worker_is_restarted_only_on_the_users_answer(window):
    w = window
    pane = w.h.agent_get("x1")["pane_id"]
    w.config.write_text(w.config.read_text().replace('x1: { kind: claude, model: haiku', 'x1: { kind: claude, model: sonnet'))
    assert "model: sonnet" in w.config.read_text()
    rc, out, err = run_detached([sys.executable, "-c", ASK_RESTART, w.session, str(w.root)], w.env, w.root, 60)
    assert rc == 0 and "승인 요청" in out, out + err
    q = next(x for x in w.pending() if x["kind"] == "approval")
    w.until(lambda: w.shown(q["id"]), "the approval was not listed")
    assert "sonnet" not in (w.h.pane_agent_argv(pane, "claude") or [])  # nothing restarts before the answer
    w.type(f"{q['id']} 1번")

    def back():
        try:  # it is gone for a moment while it restarts
            agent = w.h.agent_get("x1")
            return (agent.get("agent_status") in ("idle", "done")
                    and "sonnet" in (w.h.pane_agent_argv(agent["pane_id"], "claude") or []))
        except HerdrError:
            return False
    w.until(back, "x1 did not come back with the new model", 240)
    w.until(lambda: any(r["event"] == "answered" and r["id"] == q["id"] and r.get("via") == "orchestrator"
                        for r in w.audit()), "no record of the answer", 10)
    result = w.until(lambda: next((line for line in screen_of(w.h, "x-orch", 40).splitlines() if q["id"] + ":" in line),
                                  None), "the result of the restart was not shown", 180)
    print("\n" + result)


@pytest.mark.parametrize("how", ["esc", "no"])
def test_a_request_refused_at_the_agents_window_at_once_leaves_the_list(window, how):
    """Refused inside the hook's grace: herdr's `blocked` was not yet seen by the hook and nothing ran."""
    w = window
    w.send("live_refused.txt")
    q = w.until(lambda: next(iter(w.pending()), None), "no request")
    wait_agent(w.h, "x1", ("blocked",))
    if how == "esc":
        w.h.agent_send_keys("x1", "esc")
    else:  # the dialog's own "No" line, not the key that cancels it
        shown = screen_of(w.h, "x1")
        number = re.search(r"(\d)\. No\b", shown)
        assert number, shown
        w.h.agent_send_keys("x1", number.group(1))
    after = time.time() - q["created"]
    w.until(lambda: not w.pending(), "the refused request stayed in the list", 30)
    print(f"\nrefused {after:.1f}s after the request, closed {time.time() - q['created']:.1f}s after it")
    closed = next(x for x in w.questions() if x["id"] == q["id"])
    print(closed["status"], closed.get("closed_reason"))
    assert closed["status"] == "expired"
    assert not (w.root / "live_refused.txt").exists()


# ------------------------------------------------------------------ opencode orchestrator (2.x and 1.x, fake model)
# No paid model: orchestrator and worker are opencode with scripts/fake_tool_llm.py. The throwaway herdr session, its
# panes and hctrl all get their own XDG folders, so the user's opencode service, settings and database are not used.
# 2.x is the `opencode` on PATH; 1.x runs only with HC_LIVE_OC1=<a 1.x executable>, which the session gets in front of
# its PATH (with a HOME of its own, so the pane shell's startup files cannot put another `opencode` before it). 1.x
# fetches its npm packages into an empty config folder at start, which can take longer than the test waits:
# HC_LIVE_OC1_SEED=<a config folder it already filled> (package.json, node_modules) is copied in. The first turn
# downloads tools and the model list into the cache folder: HC_LIVE_OC1_CACHE=<a filled .../cache/opencode> likewise.
OC_CONFIG = """
session: {session}
tabs:
  X:
    orchestrator: {{ kind: opencode, model: fake/m1 }}
    agents:
      x1: {{ kind: opencode, model: fake/m1, role: "지시받은 명령만 실행" }}
"""
OTHER_PLUGIN = """import { writeFileSync } from "node:fs"
export default { id: "users-own", setup() { writeFileSync(%s, "loaded") } }
"""


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(params=[2, 1], ids=["2.x", "1.x"])
def oc_window(monkeypatch, request):
    major = request.param
    exe = os.environ.get("HC_LIVE_OC1") if major == 1 else shutil.which("opencode", path=REAL_ENV.get("PATH"))
    if major == 1 and not exe:
        pytest.skip("set HC_LIVE_OC1=<opencode 1.x executable> to run it with 1.x")
    _, version, _ = run_detached([exe or "opencode", "--version"], REAL_ENV, REPO, 60)
    if not re.search(rf"(^|[^\d.])v?{major}\.\d+\.\d", version):
        pytest.skip(f"opencode {major}.x is needed (found {version.strip() or 'none'})")
    tmp_path = Path(tempfile.mkdtemp(prefix="hcoc-"))  # short: herdr's socket lives below XDG_CONFIG_HOME
    llm, port = _free_port(), _free_port()
    xdg = {f"XDG_{k}_HOME": str(tmp_path / k.lower()) for k in ("CONFIG", "DATA", "STATE", "CACHE")}
    conf = tmp_path / "config" / "opencode"
    (conf / "mine").mkdir(parents=True)
    (conf / "mine" / "package.json").write_text('{"type": "module"}')
    mine = OTHER_PLUGIN % json.dumps(str(tmp_path / "users-plugin"))
    if major == 1:  # merged by opencode itself with the file hctrl points OPENCODE_TUI_CONFIG at
        mine = mine.replace("setup() {", "tui: async () => {")
        (conf / "tui.json").write_text(json.dumps({"plugin": [str(conf / "mine" / "tui.js")]}))
    else:
        (conf / "cli.json").write_text('{"plugins": ["./mine"]}')
        (conf / "service.json").write_text(json.dumps({"port": port, "password": "live"}))
    (conf / "mine" / "tui.js").write_text(mine)
    (conf / "opencode.json").write_text(json.dumps({
        "autoupdate": False, "share": "disabled", "model": "fake/m1",
        "provider": {"fake": {"npm": "@ai-sdk/openai-compatible", "name": "fake",
                              "options": {"baseURL": f"http://127.0.0.1:{llm}/v1", "apiKey": "x"},
                              "models": {"m1": {"name": "m1", "tool_call": True}}}},
        "permission": {"bash": {"*": "allow", "echo ask*": "ask"}}}))
    for k, v in {**xdg, "OPENCODE_DISABLE_AUTOUPDATE": "1"}.items():
        monkeypatch.setenv(k, v)  # this process's herdr calls find the same session folder
    log = tmp_path / "llm.jsonl"
    model = subprocess.Popen([sys.executable, str(REPO / "scripts" / "fake_tool_llm.py"), str(llm), str(log)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    w = Window.__new__(Window)
    w.session = f"hctrl-un-{os.getpid()}-oc"
    w.root = REPO / ".hctrl-livetest" / w.session
    (w.root / ".herdr-flow").mkdir(parents=True)
    w.config = w.root / ".herdr-flow" / "config.yaml"
    w.config.write_text(textwrap.dedent(OC_CONFIG.format(session=w.session)))
    w.env = {k: v for k, v in REAL_ENV.items() if not k.startswith(("HERDR_", "OPENCODE", "CLAUDE"))}
    w.env.update(xdg, OPENCODE_DISABLE_AUTOUPDATE="1", PYTHONPATH="" if os.environ.get("HC_TEST_PYZ") else SRC, HC_CONFIG_HOME=str(tmp_path / "cfg"))
    if major == 1:
        seed = os.environ.get("HC_LIVE_OC1_SEED")
        for name in ("package.json", "package-lock.json", "node_modules") if seed else ():
            src = Path(seed) / name
            if src.is_dir():
                shutil.copytree(src, conf / name, symlinks=True)
            elif src.is_file():
                shutil.copy(src, conf / name)
        cache = os.environ.get("HC_LIVE_OC1_CACHE")
        for name in ("bin", "models.json") if cache else ():
            src, to = Path(cache) / name, tmp_path / "cache" / "opencode" / name
            to.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, to, symlinks=True)
            elif src.is_file():
                shutil.copy(src, to)
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "opencode").symlink_to(Path(exe).resolve())
        (tmp_path / "home").mkdir()
        (tmp_path / "home" / ".bashrc").write_text(f'export PATH="{tmp_path}/bin:$PATH"\n')
        w.env.update(HOME=str(tmp_path / "home"), PATH=f"{tmp_path}/bin:{w.env['PATH']}")
    w.h = Herdr(session=w.session)
    w.log, w.tmp, w.major = log, tmp_path, major
    try:
        rc, out, err = w.hctrl("up")
        assert rc == 0, out + err
        w.until(lambda: (w.secure() / "oc-tui" / "x-orch" / "ready.json").exists(),
                f"the window plugin did not load\n{out}{err}")
        ready = json.loads((w.secure() / "oc-tui" / "x-orch" / "ready.json").read_text())
        assert ready["pid"] in w.h.pane_foreground_pids(w.h.agent_get("x-orch")["pane_id"])
        assert f'"--major", "{major}"' in (w.secure() / "oc-tui" / "x-orch" / "plugin" / "core.js").read_text()
        yield w
    finally:
        teardown_live(w.h, w.session, w.root)
        try:  # the service of this test's own state folder
            os.kill(json.loads((tmp_path / "state" / "opencode" / "service.json").read_text())["pid"], signal.SIGTERM)
        except (OSError, ValueError, KeyError):
            pass
        model.kill()
        shutil.rmtree(tmp_path, ignore_errors=True)


def test_an_opencode_orchestrators_window_takes_the_typed_answer(oc_window):
    w = oc_window
    assert (w.tmp / "users-plugin").exists()  # the user's own cli.json plugin still loads
    rc, out, err = w.hctrl("send", "x1", "[CMD]echo ask-live > live_oc.txt[/CMD]", "--detach")
    assert rc == 0, out + err
    q = w.until(lambda: next(iter(w.pending()), None), "no request")
    w.until(lambda: w.shown(q["id"]), "the list did not appear")
    w.until(lambda: q["id"] in screen_of(w.h, "x-orch", 40), "the list is not on the orchestrator's screen", 30)
    assert not (w.root / "live_oc.txt").exists()
    pane = w.h.agent_get("x-orch")["pane_id"]
    w.h.pane_send_text(pane, f"{q['id']} 1번")
    time.sleep(1)
    w.h.pane_send_keys(pane, "enter")
    w.until(lambda: (w.root / "live_oc.txt").exists(), "the answer did not reach the worker", 60)
    assert any(r["event"] == "answered" and r["id"] == q["id"] and r.get("via") == "orchestrator" for r in w.audit())
    time.sleep(3)
    assert "답을 기다리는" not in w.log.read_text() and f'{q["id"]} 1번' not in w.log.read_text()  # no model turn for it

    # the model's own tool may not speak for the plugin
    def typed(text):
        w.h.pane_send_text(pane, text)
        time.sleep(1)
        w.h.pane_send_keys(pane, "enter")

    wait_agent(w.h, "x-orch", ("idle", "done"), 60)
    typed("[CMD]echo x | hctrl _oc-prompt x-orch[/CMD]")
    w.until(lambda: "내부 명령" in w.log.read_text() or "\\ub0b4\\ubd80 \\uba85\\ub839" in w.log.read_text(),
            "the tool call was not refused", 60)
    # a new conversation in the same window
    wait_agent(w.h, "x-orch", ("idle", "done"), 60)
    typed("/new")
    time.sleep(3)
    for run in sorted((w.root / ".herdr-flow" / "runs").glob("j*")):  # the fake model writes no result file
        w.hctrl("stop", run.name)
    wait_agent(w.h, "x1", ("idle", "done"), 60)
    rc, out, err = w.hctrl("send", "x1", "[CMD]echo ask-two > live_new.txt[/CMD]", "--detach")
    assert rc == 0, out + err
    q2 = w.until(lambda: next((x for x in w.pending() if x["id"] != q["id"]), None), "no second request", 60)
    w.until(lambda: q2["id"] in screen_of(w.h, "x-orch", 40), "the list is not on the new session's screen", 30)
    typed("1번")
    w.until(lambda: (w.root / "live_new.txt").exists(), "the bare answer did not reach the worker", 60)

    # answered at the worker's own screen first: its request closes and the window's answer finds nothing
    for run in sorted((w.root / ".herdr-flow" / "runs").glob("j*")):
        w.hctrl("stop", run.name)
    wait_agent(w.h, "x1", ("idle", "done"), 60)
    rc, out, err = w.hctrl("send", "x1", "[CMD]echo ask-three > live_screen.txt[/CMD]", "--detach")
    assert rc == 0, out + err
    seen = {q["id"], q2["id"]}
    q3 = w.until(lambda: next((x for x in w.pending() if x["id"] not in seen), None), "no third request", 60)
    wait_agent(w.h, "x1", ("blocked",), 60)
    time.sleep(2)
    w.h.agent_send_keys("x1", "enter")  # the dialog's first choice: allow once
    w.until(lambda: (w.root / "live_screen.txt").exists(), "the screen's answer did not run the command", 60)
    w.until(lambda: not w.pending(), "the request answered at the screen stayed in the list", 30)
    closed = next(x for x in w.questions() if x["id"] == q3["id"])
    print(closed["status"], closed.get("closed_reason"))
    assert closed["status"] == "expired" or w.major == 2
