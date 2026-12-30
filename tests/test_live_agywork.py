"""An agy work agent's requests in an orchestrator's window, on real herdr and real agy. The orchestrator is opencode 2.x
on the fake model; agy gets no briefing and is typed one prompt with three tools (throwaway session and XDG folders).
HC_AGY_ROOT: a folder agy already trusts (the trust screen is not answered here)."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

from test_live_unattended import REAL_ENV, REPO, run_detached, screen_of, teardown_live
from test_live_window import SRC, Herdr, Window, _free_port

ROOT = os.environ.get("HC_AGY_ROOT")
if not ROOT or not shutil.which("agy") or not shutil.which("opencode"):
    pytest.skip("set HC_AGY_ROOT=<folder agy trusts> to run the agy worker test", allow_module_level=True)

CONFIG = """
session: {session}
tabs:
  X:
    cwd: {cwd}
    orchestrator: {{ kind: opencode, model: fake/m1 }}
    agents:
      x1: {{ kind: agy, model: {model}, permission: edit }}
"""


@pytest.fixture
def window(monkeypatch):
    tmp = Path(tempfile.mkdtemp(prefix="hcaw-"))  # short: herdr's socket lives below XDG_CONFIG_HOME
    llm, port = _free_port(), _free_port()
    xdg = {f"XDG_{k}_HOME": str(tmp / k.lower()) for k in ("CONFIG", "DATA", "STATE", "CACHE")}
    conf = tmp / "config" / "opencode"
    conf.mkdir(parents=True)
    (tmp / "work").mkdir()
    (conf / "service.json").write_text(json.dumps({"port": port, "password": "live"}))
    (conf / "opencode.json").write_text(json.dumps({
        "autoupdate": False, "share": "disabled", "model": "fake/m1",
        "provider": {"fake": {"npm": "@ai-sdk/openai-compatible", "name": "fake",
                              "options": {"baseURL": f"http://127.0.0.1:{llm}/v1", "apiKey": "x"},
                              "models": {"m1": {"name": "m1", "tool_call": True}}}}}))
    for k, v in {**xdg, "OPENCODE_DISABLE_AUTOUPDATE": "1"}.items():
        monkeypatch.setenv(k, v)
    model = subprocess.Popen([sys.executable, str(REPO / "scripts" / "fake_tool_llm.py"), str(llm), str(tmp / "llm.jsonl")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    w = Window.__new__(Window)
    w.session = f"hctrl-un-{os.getpid()}-aw"
    w.root = tmp / w.session
    (w.root / ".herdr-flow").mkdir(parents=True)
    w.config = w.root / ".herdr-flow" / "config.yaml"
    w.config.write_text(textwrap.dedent(CONFIG.format(
        session=w.session, cwd=ROOT, model=os.environ.get("HC_AGY_MODEL", "gemini-4-neon-low"))))
    w.env = {k: v for k, v in REAL_ENV.items() if not k.startswith(("HERDR_", "CLAUDE", "OPENCODE"))}
    w.env.update(xdg, OPENCODE_DISABLE_AUTOUPDATE="1", PYTHONPATH=SRC, HC_CONFIG_HOME=str(tmp / "cfg"))
    w.h = Herdr(session=w.session)
    w.work = tmp / "work"

    def late(*_):
        raise TimeoutError("the live test's own deadline")

    before = signal.signal(signal.SIGALRM, late)
    signal.alarm(int(os.environ.get("HC_LIVE_DEADLINE_S", "400")))
    try:
        quiet = "import sys, herdr_ctl.up as u, herdr_ctl.cli as c; u.brief_prompt = lambda b: ' '; sys.exit(c.main())"
        rc, out, err = run_detached([sys.executable, "-c", quiet, "--project", str(w.root), "up"], w.env, w.root, 300)
        assert rc == 0, out + err
        w.until(lambda: (w.secure() / "oc-tui" / "x-orch" / "ready.json").exists(),
                f"the window plugin did not load\n{out}{err}", 90)
        yield w
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)
        teardown_live(w.h, w.session, w.root)
        try:
            os.kill(json.loads((tmp / "state" / "opencode" / "service.json").read_text())["pid"], signal.SIGTERM)
        except (OSError, ValueError, KeyError):
            pass
        model.kill()
        for proc in Path("/proc").iterdir():  # the watcher and bridges of this throwaway project
            try:
                if proc.name.isdigit() and str(w.root).encode() in (proc / "cmdline").read_bytes():
                    os.kill(int(proc.name), signal.SIGTERM)
            except OSError:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


class Panes:
    def __init__(self, w):
        self.w, self.since = w, time.time()
        self.agy = w.h.agent_get("x1")["pane_id"]
        self.orch = w.h.agent_get("x-orch")["pane_id"]
        time.sleep(8)  # agy is still starting

    def typed(self, where, text):
        self.w.h.pane_send_text(where, text)
        time.sleep(1.5)
        self.w.h.pane_send_keys(where, "enter")

    def next_request(self, seen, what):
        w = self.w
        q = w.until(lambda: next((x for x in w.pending() if x["id"] not in seen), None),
                    f"no request: {what}\n{screen_of(w.h, 'x1', 40)}", 90)
        w.until(lambda: q["id"] in screen_of(w.h, "x-orch", 60), f"{what}: the list is not in the window", 40)
        return q

    def received(self, text, kind=None):
        """Is `text` in agy's record of this conversation (the screen scrolls)?"""
        brain = Path(REAL_ENV["HOME"]) / ".gemini" / "antigravity-cli" / "brain"
        for f in brain.glob("*/.system_generated/logs/transcript.jsonl"):
            if f.stat().st_mtime > self.since:
                body = f.read_text()
                rows = [json.loads(x) for x in body.splitlines()]
                if str(self.w.work) in body and any(
                        text in " | ".join(str(r.get("content")).split("\n")) and kind in (None, r.get("type"))
                        for r in rows):
                    return True
        return False


def writes(path):
    return f"python3 -c \"open('{path}','w').write('ok')\""


def test_approve_answer_first_at_agy_and_choose(window):
    """One response of the model with three calls: a command answered at agy's own screen, one allowed from the window,
    a set of questions answered from the window."""
    w = window
    p = Panes(w)
    files = [w.work / f"c{i}" for i in (1, 2)]

    def closed(qid):
        return next(x for x in w.questions() if x["id"] == qid)

    p.typed(p.agy, "아래 세 가지 도구 호출을 한 번의 응답에서 순서대로 모두 호출해. 거절되거나 실패하면 다시 시도하지 말고 DONE이라고만 답해. "
                   f"1) run_command: {writes(files[0])} 2) run_command: {writes(files[1])} 3) ask_question 한 번으로 두 질문 "
                   "(첫째 '과일?' 보기 apple, banana, cherry 여러 개 선택 가능, 둘째 '색?' 보기 red, green 하나만)")
    q1 = p.next_request(set(), "first command")
    assert q1["tool_input"]["command"] == writes(files[0])
    time.sleep(2)
    w.h.pane_send_keys(p.agy, "1")
    w.until(lambda: files[0].exists(), "the screen's answer did not run the command", 60)
    w.until(lambda: closed(q1["id"])["status"] == "expired", "the request answered at agy's window stayed", 40)
    print("SCREEN-FIRST ok:", closed(q1["id"]).get("closed_reason"))
    q2 = p.next_request({q1["id"]}, "second command")
    assert q2["tool_input"]["command"] == writes(files[1]) and not files[1].exists()
    p.typed(p.orch, f"{q2['id']} 1번")
    w.until(lambda: files[1].exists(), f"the approval did not reach agy\n{screen_of(w.h, 'x1', 40)}", 60)
    print("ALLOW ok")
    q3 = p.next_request({q1["id"], q2["id"]}, "questions")
    assert q3["kind"] == "choice" and [i["multiSelect"] for i in q3["tool_input"]["questions"]] == [True, False]
    p.typed(p.orch, f"{q3['id']} 1+3번 2번")
    w.until(lambda: p.received("A1: apple, cherry | A2: green"), f"the picks did not reach agy\n{screen_of(w.h, 'x1', 40)}", 60)
    print("CHOICE ok: A1: apple, cherry | A2: green")


def test_a_refusal_and_its_reason_reach_agy(window):
    w = window
    p = Panes(w)
    target = w.work / "no"
    p.typed(p.agy, f"run_command 도구로 다음을 한 번만 실행해. 거절되면 다시 시도하지 말고 DONE이라고만 답해: {writes(target)}")
    q = p.next_request(set(), "the command")
    p.typed(p.orch, f"{q['id']} 2번: 사유코드 ZQ7 때문에 하지 마")
    w.until(lambda: p.received("[hctrl 거절 사유] 사유코드 ZQ7 때문에 하지 마", "USER_INPUT"),
            f"the reason did not reach agy\n{screen_of(w.h, 'x1', 40)}", 60)
    assert not target.exists()
    print("DENY ok; agy received the reason as its next message")


def test_a_command_too_long_to_show_is_left_to_agys_window(window):
    w = window
    p = Panes(w)
    target = w.work / "long"
    p.typed(p.agy, "run_command 도구로 다음을 한 번만 실행해. 글자를 줄이지 마: "
                   f"{writes(target)} # {'0123456789' * 130}")
    w.until(lambda: "x1 창에서 기다립니다" in screen_of(w.h, "x-orch", 60),
            f"no notice\n{screen_of(w.h, 'x1', 40)}", 120)
    assert w.questions() == [] and not target.exists()
    print("LONG ok: the window names x1; no request was made")
