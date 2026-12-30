"""The window of an opencode orchestrator (octui): whose word it takes, the plugin's files, and what agents may not do."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from herdr_ctl import explicit, oc2, octui, relay, safety
from herdr_ctl import unattended as ua
from herdr_ctl.state import proc_start, write_json
from herdr_ctl.up import fingerprint

from test_unattended import CFG, make_ctx, make_project, up

TOKEN = "t" * 64


@pytest.fixture(params=[1, 2])
def oc(tmp_path, monkeypatch, request):
    text = CFG.replace("@MODE@", "off").replace("{ kind: claude, model: opus }", "{ kind: opencode, model: fake/m1, permission: readonly }")
    ctx = make_ctx(make_project(tmp_path, text, name="projOC"))
    up(ctx, start_watch=False)
    monkeypatch.setattr(octui, "_major", lambda p: request.param)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for k in octui.ENV.values():
        monkeypatch.delenv(k, raising=False)
    tab = ctx.cfg.tabs[0]
    orch = tab.orchestrator
    pane = ctx.state.member(orch.name)["pane_id"]
    monkeypatch.setenv("HERDR_PANE_ID", pane)
    ctx.h.foreground_pids = {pane: [os.getpid()]}
    ctx.state.data.setdefault("applied", {})[orch.name] = {"relay": 1, "ocask": 5}
    ctx.state.save()
    return ctx, tab, orch, request.param


def plug(ctx, orch, pid=None, token=TOKEN):
    pid = pid or os.getpid()
    write_json(octui.folder(ctx.project, orch.name) / "ready.json",
               {"pid": pid, "start": proc_start(pid), "token": hashlib.sha256(token.encode()).hexdigest()})


def ask(ctx, orch, text, parent=None, token=TOKEN, fresh=True):
    body = {"text": text, "token": token, "sid": "", "fresh": fresh, "nonce": "n1"}
    return octui.prompt(ctx, orch.name, json.dumps(body), parent or os.getpid())


def test_window_needs_the_running_plugin(oc):
    ctx, tab, orch, _ = oc
    assert not relay.window(ctx, tab) and not relay.windowed(ctx.project, tab.name)
    plug(ctx, orch, pid=999_999_999)
    assert not relay.window(ctx, tab)
    plug(ctx, orch)
    assert relay.window(ctx, tab) and relay.windowed(ctx.project, tab.name)


@pytest.mark.parametrize("how", ["token", "parent", "pane_env", "not_in_pane", "no_ready"])
def test_only_the_pane_plugins_word_is_taken(oc, monkeypatch, how):
    ctx, tab, orch, _ = oc
    if how != "no_ready":
        plug(ctx, orch)
    kw = {}
    if how == "token":
        kw["token"] = "x" * 64
    elif how == "parent":
        kw["parent"] = os.getppid()
    elif how == "pane_env":
        monkeypatch.setenv("HERDR_PANE_ID", "other")
    elif how == "not_in_pane":
        ctx.h.foreground_pids = {}
    assert ask(ctx, orch, "보류", **kw) == {"eat": False}


def test_answers_are_taken_and_ordinary_text_is_only_hashed(oc):
    ctx, tab, orch, major = oc
    plug(ctx, orch)
    got = ask(ctx, orch, "보류")
    assert got["eat"] and got["show"].startswith("> 보류\n[hctrl]")
    assert ask(ctx, orch, "고쳐서 배포해 줘") == {"eat": False}
    assert ask(ctx, orch, "[hctrl] 알림") == {"eat": False}
    stored = (octui.folder(ctx.project, orch.name) / "typed.json").read_text()
    assert "배포" not in stored and len(json.loads(stored)) == 1
    only = octui.typed_only(ctx.project, orch.name)
    assert (only == {explicit._hash("고쳐서 배포해 줘")}) if major == 2 else only is None


def test_text_put_in_over_the_api_allows_nothing(oc):
    ctx, tab, orch, major = oc
    plug(ctx, orch)
    ask(ctx, orch, "테스트만 돌려")
    unverified = []
    talk = [(1.0, "테스트만 돌려"), (2.0, "배포까지 해 줘"), (3.0, "그건 취소")]
    out = explicit._typed_talk(ctx, tab, orch.name, talk, unverified)
    if major == 1:
        assert out == talk and not unverified
    else:
        assert out == [(1.0, "테스트만 돌려"), (3.0, "멈춰")] and unverified == [2.0]


def test_plugin_files_and_the_users_plugins(oc, tmp_path):
    ctx, tab, orch, major = oc
    conf = tmp_path / "xdg" / "opencode"
    conf.mkdir(parents=True)
    (conf / "cli.json").write_text('{"plugins": ["./mine", "pkg@latest"]}')
    name, value = octui.prepare(ctx, orch)
    plugin = octui.folder(ctx.project, orch.name) / "plugin"
    assert sorted(p.name for p in plugin.iterdir()) == ["core.js", "package.json", "tui.js"]
    assert "__CFG__" not in (plugin / "core.js").read_text()
    assert name == octui.ENV[major]
    if major == 2:
        assert json.loads(value) == {"plugins": [str((conf / "mine").resolve()), "pkg@latest", str(plugin)]}
    else:
        assert json.loads(open(value).read()) == {"plugin": [str(plugin / "tui.js")]}


@pytest.mark.parametrize("body", ["{", '{"plugins": [["a", {}]]}', '{"plugins": "a"}', "[]"])
def test_unknown_cli_json_turns_the_window_off_in_2x(oc, tmp_path, body):
    ctx, tab, orch, major = oc
    conf = tmp_path / "xdg" / "opencode"
    conf.mkdir(parents=True)
    (conf / "cli.json").write_text(body)
    assert (octui.prepare(ctx, orch) is None) is (major == 2)


def test_the_users_own_variable_is_left_alone(oc, monkeypatch):
    ctx, tab, orch, major = oc
    monkeypatch.setenv(octui.ENV[major], "/mine.json")
    assert octui.prepare(ctx, orch) is None


@pytest.mark.parametrize("command", [
    "hctrl _oc-prompt {orch}", "echo x | python3 -m herdr_ctl.cli _oc-prompt {orch}",
    "hctrl --project /p _oc-guard {orch}", "echo {{}} > {dir}/ready.json", "cp a {dir}/list.json",
    "tee {dir}/typed.json < a", "rm {dir}/plugin/core.js"])
def test_agents_cannot_speak_for_the_plugin(oc, command):
    ctx, tab, orch, _ = oc
    command = command.format(orch=orch.name, dir=octui.folder(ctx.project, orch.name))
    for member in (orch, tab.agents[0]):
        scope = explicit.scope_for(ctx, tab, member, str(ctx.project.root))
        assert safety.judge(command, scope).kind in (safety.REFUSE, safety.HOLD), command
    got = octui.guard(ctx, orch.name, json.dumps({"tool": "bash", "args": {"command": command}}))
    if command.startswith("rm "):
        return  # a removal is refused or held by the judge; 1.x asks for it below
    assert got.get("refuse"), command


def test_1x_guard_on_edit_tools(oc):
    ctx, tab, orch, _ = oc
    path = str(octui.folder(ctx.project, orch.name) / "ready.json")
    assert octui.guard(ctx, orch.name, json.dumps({"tool": "write", "args": {"filePath": path}})).get("refuse")
    assert octui.guard(ctx, orch.name, json.dumps({"tool": "write", "args": {"filePath": "src/a.py"}})) == {}
    assert octui.guard(ctx, orch.name, json.dumps({"tool": "bash", "args": {"command": "ls"}})) == {}


def waiting_question(ctx, orch, tab):
    """One choice question of x1 the window has shown."""
    ua.save(ctx.project, {"id": "q0001", "tab": tab.name, "agent": "x1", "kind": "choice", "status": "pending", "to": "user",
                          "created": time.time(),
                          "tool_input": {"questions": [{"question": "색?", "options": [{"label": "빨강"}]}]}})
    relay.show(ctx.project, tab.name)


@pytest.mark.parametrize("fresh, reply, delivered", [
    (True, "", True), (True, "다 했습니다.", True), (False, "", False), (True, "어느 쪽? 1번 2번", False), (True, None, False)])
def test_a_number_without_an_id(oc, monkeypatch, fresh, reply, delivered):
    ctx, tab, orch, _ = oc
    plug(ctx, orch)
    waiting_question(ctx, orch, tab)
    monkeypatch.setattr(octui, "_last_reply", lambda c, sid: reply)
    got = ask(ctx, orch, "1번", fresh=fresh)
    assert got["eat"] and (ua.load(ctx.project, "q0001")["status"] == "answered") is delivered, got
    left = json.loads((octui.folder(ctx.project, orch.name) / "answer.json").read_text())
    assert left == {"nonce": "n1", "show": got["show"]}


def test_last_reply_tells_unread_from_none(oc, monkeypatch, tmp_path):
    ctx, tab, orch, major = oc
    sid = "ses_0123456789abcdef"
    assert octui._last_reply(ctx, "") == "" and octui._last_reply(ctx, "nonsense") is None
    if major == 1:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        assert octui._last_reply(ctx, sid) is None  # no database
        (tmp_path / "data" / "opencode").mkdir(parents=True)
        con = sqlite3.connect(tmp_path / "data" / "opencode" / "opencode.db")
        con.executescript("CREATE TABLE session(id TEXT); CREATE TABLE message(id TEXT, session_id TEXT, data TEXT, "
                          "time_created INT); CREATE TABLE part(id TEXT, message_id TEXT, data TEXT);")
        assert octui._last_reply(ctx, sid) is None  # not this database's session
        con.execute("INSERT INTO session VALUES (?)", (sid,))
        con.commit()
        assert octui._last_reply(ctx, sid) == ""
        con.execute("INSERT INTO message VALUES ('m', ?, ?, 1)", (sid, '{"role": "assistant"}'))
        con.execute("INSERT INTO part VALUES ('p', 'm', ?)", ('{"type": "text", "text": "어느 쪽?"}',))
        con.commit()
        con.close()
        assert octui._last_reply(ctx, sid) == "어느 쪽?"
        return
    monkeypatch.setattr(oc2, "current_service", lambda: None)
    assert octui._last_reply(ctx, sid) is None
    box = {}
    monkeypatch.setattr(oc2, "current_service", lambda: SimpleNamespace(request=lambda *a: box["res"]))
    said = {"type": "assistant", "time": {"created": 2}, "content": [{"type": "text", "text": "어느 쪽?"}]}
    tool = {"type": "assistant", "time": {"created": 3}, "content": [{"type": "tool", "name": "shell"}]}
    for res, want in (({"data": [tool, said], "cursor": {}}, "어느 쪽?"), ({"data": [{"type": "user", "text": "a"}]}, ""),
                      ({"data": [{"type": "assistant", "content": "글"}]}, None), ({"messages": []}, None), ([], None),
                      ({"data": [{"type": "user"}] * 20}, None)):
        box["res"] = res
        assert octui._last_reply(ctx, sid) == want, res


# the plugin's own memory and what it does when hctrl is cut off, run in node with stand-ins for Bun and the TUI
NODE = r"""
import cp from "node:child_process"; import fs from "node:fs";
const sent = [], shown = [];
globalThis.Bun = {
  spawn: (cmd, o) => sent.push(JSON.parse(o.stdin)),
  spawnSync: (cmd, o) => { const m = JSON.parse(o.stdin); sent.push(m);
    if (m.text.startsWith("q0009")) { fs.writeFileSync(DIR + "/answer.json", JSON.stringify({ nonce: m.nonce })); return { stdout: "" }; }
    return { stdout: JSON.stringify({ eat: false }) }; },
};
let key, text = "";
const ed = { get plainText() { return text; }, setText: (t) => { text = t; } };
const { install } = await import(DIR + "/core.mjs");
install({ renderer: { currentFocusedEditor: ed, keyInput: { prependListener: (n, f) => { key = f; } } } },
  { sid: () => "ses_x", show: async (s, t) => shown.push(t), toast: () => {} });
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const enter = (t) => { text = t; key({ name: "return", preventDefault() {}, stopPropagation() {} }); };
enter("1번");                                                              // nothing was shown yet
fs.writeFileSync(DIR + "/list.json", JSON.stringify({ seq: 1, text: "L" }));
enter("1번");                                                              // written, not on the screen yet
await wait(900); enter("1번");                                             // on the screen
fs.writeFileSync(DIR + "/list.json", JSON.stringify({ seq: 2, text: "L2" }));
await wait(900); enter("다른 글"); enter("1번");                            // something else came after it
enter("q0009 1번"); await wait(100);
console.log(JSON.stringify({ fresh: sent.filter((m) => m.text === "1번").map((m) => m.fresh), shown, text }));
process.exit(0);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node")
def test_plugin_remembers_what_came_after_the_list(tmp_path):
    cfg = {"cmd": ["x"], "pypath": "", "ready": str(tmp_path / "ready.json"), "list": str(tmp_path / "list.json"),
           "answer": str(tmp_path / "answer.json")}
    core = (Path(octui.__file__).parent / "octui_js" / "core.js").read_text().replace("__CFG__", json.dumps(cfg))
    (tmp_path / "core.mjs").write_text(core)
    (tmp_path / "t.mjs").write_text(f"const DIR = {json.dumps(str(tmp_path))};\n" + NODE)
    r = subprocess.run(["node", str(tmp_path / "t.mjs")], capture_output=True, text=True, timeout=30)
    got = json.loads(r.stdout)
    assert got["fresh"] == [False, False, True, False], r.stderr
    assert got["text"] == "" and got["shown"][:2] == ["L", "L2"] and "시간이 초과" in got["shown"][2]


def test_the_watcher_writes_a_file_and_types_nothing(oc):
    ctx, tab, orch, _ = oc
    plug(ctx, orch)
    ctx.h.agents[orch.name].status = "working"  # no matter: nothing goes into the window
    ctx.h.agents[orch.name].prompts.clear()
    ua.save(ctx.project, {"id": "q0001", "tab": tab.name, "agent": "x1", "kind": "choice", "status": "pending", "to": "user",
                          "created": time.time(), "tool_input": {"questions": [{"question": "색?", "options": [{"label": "빨강"}]}]}})
    said = relay.notify(ctx)
    shown = json.loads((octui.folder(ctx.project, orch.name) / "list.json").read_text())
    assert "q0001" in shown["text"] and said and not ctx.h.agents[orch.name].prompts
    assert relay.notify(ctx) == []  # told once


def test_the_watcher_says_where_to_answer_when_the_plugin_is_gone(oc):
    ctx, tab, orch, _ = oc
    ctx.h.notifications.clear()
    ua.save(ctx.project, {"id": "q0001", "tab": tab.name, "agent": "x1", "kind": "choice", "status": "pending", "to": "user",
                          "created": time.time(), "tool_input": {"questions": [{"question": "색?", "options": [{"label": "빨강"}]}]}})
    ctx.h.agents[orch.name].prompts.clear()
    assert relay.notify(ctx) and ctx.h.notifications and not ctx.h.agents[orch.name].prompts
    assert not (octui.folder(ctx.project, orch.name) / "list.json").exists()


def test_an_opencode_orchestrator_started_without_the_plugin_restarts_once(oc):
    ctx, tab, orch, _ = oc
    assert fingerprint(ctx.project, orch)["relay"] == octui.VERSION


def test_another_approval_goes_to_the_window(oc, monkeypatch):
    from herdr_ctl import relayapprove, watch
    ctx, tab, orch, _ = oc
    assert relayapprove.request(ctx, tab.name, relayapprove.RESTART, {"agent": "x1"}) is None  # no window: as before
    plug(ctx, orch)
    monkeypatch.setattr(watch, "detect", lambda ctx, tab=None: [watch.Change("x1", "restart", "model 변경")])
    assert relayapprove.request(ctx, tab.name, relayapprove.RESTART, {"agent": "x1"})
    qid = ua.pending(ctx.project, tab.name)[-1]["id"]
    assert "model 변경" in relay.show(ctx.project, tab.name)
    assert ask(ctx, orch, f"{qid} 2번")["eat"]
    assert ua.load(ctx.project, qid)["status"] != "pending"
