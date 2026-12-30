"""An agy work agent's requests in the orchestrator's window: the hooks' record of each call says what a dialog asks."""
import io
import json
import shlex
import sys

import pytest

from conftest import make_ctx, make_project
from herdr_ctl import agy, agyresp, agywork, cli, relay
from herdr_ctl import unattended as ua
from herdr_ctl.up import up
from test_agy_unattended import Proc, fx, out, responder, screen

CFG = """
session: agyW
tabs:
  T:
    orchestrator: { kind: claude, model: opus }
    agents:
      a1: { kind: agy, permission: edit }
  Y:
    orchestrator: none
    agents:
      a2: { kind: agy }
"""
RULE = "─" * 60


def shell(command_lines):
    return ("Command\n" + RULE + "\nRequesting permission for:\n" + "".join(f"   {x}\n" for x in command_lines)
            + "Run this command?\n> 1. Yes, run command\n  2. Yes, and always allow in this conversation\n"
              "  3. Yes, and always allow (Persist to settings.json)\n  4. No, cancel\n  ↑/↓ Navigate · tab Amend\nesc to cancel\n")


def multi(boxes=("[ ]", "[ ]", "[ ]")):
    return ("Question\n" + RULE + "\nQuestion 2/2: fruit?\n" + "".join(
        f"  {n}. {b} {t}\n" for n, (b, t) in enumerate(zip(boxes, ("apple", "banana", "cherry")), 1))
        + "  4. Write-in...\n  ↑/↓ Navigate · ← Back · space Toggle · enter Submit All · esc Skip\nesc to cancel\n")


QUESTIONS = [{"question": "color?", "options": ["red", "green"], "is_multi_select": False},
             {"question": "fruit?", "options": ["apple", "banana", "cherry"], "is_multi_select": True}]
FIRST = ("Question\n" + RULE + "\nQuestion 1/2: color?\n> 1. red\n  2. green\n  3. Write-in...\n"
         "  ↑/↓ Navigate · → Next · enter Select · esc Skip\nesc to cancel\n")


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_START_BLOCK_S", "0")
    monkeypatch.setattr(relay, "window", lambda c, tab: bool(tab and tab.orchestrator))  # the orchestrator's side is up
    ctx = make_ctx(make_project(tmp_path, CFG, name="agyW"))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    return ctx


def call(ctx, cid, tool, event="PreToolUse", agent="a1", **args):
    return agywork.hook(ctx.project, agent, json.dumps(
        {"hookEventName": event, "toolCall": {"id": cid, "name": tool, "args": args}}))


def test_the_agent_starts_with_the_hooks_and_the_window_takes_its_requests(ctx):
    argv = ctx.h.agents["a1"].argv if hasattr(ctx.h.agents["a1"], "argv") else None
    assert (agywork.hooks_folder(ctx.project, "a1") / ".agents" / "hooks.json").exists()
    assert argv is None or "--add-dir" in argv
    m = ctx.cfg.member("a1")
    assert relay.active(ctx, ctx.cfg.tab("T"), m)
    assert not relay.active(ctx, ctx.cfg.tab("Y"), ctx.cfg.member("a2"))  # no window: as before


def test_the_hook_keeps_each_call_word_for_word_until_it_has_run(ctx):
    assert call(ctx, "c1", "run_command", CommandLine="printf 'a  b'\nls") == {}
    d = agy.parse_dialog(shell(["printf 'a  b'", "ls"]))
    assert agywork.match(ctx.project, "a1", d, 1200) == ("c1", "Bash", {"command": "printf 'a  b'\nls"})
    call(ctx, "c1", "run_command", event="PostToolUse", CommandLine="printf 'a  b'\nls")
    assert agywork.match(ctx.project, "a1", d, 1200) is None
    hooks = agywork.hooks_folder(ctx.project, "a1") / ".agents" / "hooks.json"
    assert call(ctx, "c2", "write_file", Path=str(hooks))["decision"] == "deny"
    assert call(ctx, "c3", "write_file", Path="/tmp/x") == {}


def test_a_dialog_the_record_cannot_vouch_for_is_not_matched(ctx):
    long = "echo " + "x" * 100
    call(ctx, "c1", "run_command", CommandLine=long)
    wrapped = agy.parse_dialog(shell([long[:40], long[40:]]))
    assert agywork.match(ctx.project, "a1", wrapped, 1200)[2] == {"command": long}
    assert agywork.match(ctx.project, "a1", agy.parse_dialog(shell([long[:60] + "…"])), 1200) is None  # clipped
    assert agywork.match(ctx.project, "a1", wrapped, 50) is None  # too long to be shown whole
    call(ctx, "c2", "run_command", CommandLine="rm -r a b")
    call(ctx, "c3", "run_command", CommandLine="rm -r ab")
    assert agywork.match(ctx.project, "a1", agy.parse_dialog(shell(["rm -r ab"])), 1200) is None  # two that read alike


def test_a_long_file_change_is_named_but_not_shown(ctx):
    d = {"kind": "permission", "tool_name": "Write", "tool_input": {"file_path": "/w/a.txt"}}
    call(ctx, "c1", "write_file", Path="/w/a.txt", Content="y" * 2000)
    got = agywork.match(ctx.project, "a1", d, 1200)[2]
    assert got["file_path"] == "/w/a.txt" and "보이지 않습니다" in got["content"] and "yyy" not in got["content"]


def test_the_request_carries_the_calls_own_words_and_the_same_words_again_are_another(ctx):
    r, procs = responder(ctx)
    call(ctx, "c1", "run_command", CommandLine="echo  two   spaces")
    screen(ctx, "a1", shell(["echo  two   spaces"]))
    r.tick(ctx)
    assert json.loads(procs[0].payload)["tool_input"] == {"command": "echo  two   spaces"}
    call(ctx, "c2", "run_command", CommandLine="echo  two   spaces")  # asked again, the screen looks the same
    procs[0].finish(out("allow"))
    r.tick(ctx)
    assert list(ctx.h.agents["a1"].keys) == [] and len(procs) == 2  # the first answer is not the second dialog's
    procs[1].finish(out("allow"))
    r.tick(ctx)
    assert list(ctx.h.agents["a1"].keys) == ["1"]


def test_no_record_means_no_request_in_the_window(ctx):
    r, procs = responder(ctx)
    screen(ctx, "a1", shell(["ls"]))
    r.tick(ctx)
    r.tick(ctx)
    assert procs == [] and list(ctx.h.agents["a1"].keys) == []
    assert relay._agy_waits(ctx, "a1")  # the window names the agent instead


def test_the_persons_answer_at_the_agy_window_closes_the_request(ctx):
    r, procs = responder(ctx)
    call(ctx, "c1", "run_command", CommandLine="ls")
    screen(ctx, "a1", shell(["ls"]))
    r.tick(ctx)
    screen(ctx, "a1", "> \n")
    r.tick(ctx)
    assert procs[0].killed


@pytest.mark.parametrize("tells", [True, False])
def test_a_refusal_with_a_reason(ctx, monkeypatch, tells):
    r, procs = responder(ctx)
    call(ctx, "c1", "run_command", CommandLine="ls")
    screen(ctx, "a1", shell(["ls"]))
    typed = []
    monkeypatch.setattr(ctx.h, "pane_send_text", lambda pane, text: typed.append(text), raising=False)
    send = ctx.h.agent_send_keys

    def press(name, *k):
        send(name, *k)
        if k == ("tab",) and tells:
            screen(ctx, "a1", shell(["ls"]) + "> 4. No, and tell Antigravity CLI what to do differently\nesc to cancel\n")

    monkeypatch.setattr(ctx.h, "agent_send_keys", press)
    ua.create(ctx.project, "permission", "a1", "T", question="q", to="user")
    r.tick(ctx)
    procs[0].finish(out("deny", message="[hctrl user] 하지 마\n그건"))
    r.tick(ctx)
    keys = list(ctx.h.agents["a1"].keys)
    told = [q.get("closed_reason") for q in ua.all_questions(ctx.project) if q.get("at_window")]
    if tells:
        assert keys == ["down", "down", "down", "tab", "enter"] and typed == ["[hctrl 거절 사유] 하지 마 그건"] and not told
    else:
        assert keys == ["down", "down", "down", "tab", "4"] and typed == [] and told == [agyresp.NO_REASON]


def test_the_answers_of_a_set_of_questions_are_keyed_one_by_one(ctx, monkeypatch):
    r, procs = responder(ctx)
    call(ctx, "c1", "ask_question", questions=QUESTIONS)
    screen(ctx, "a1", FIRST)
    r.tick(ctx)
    asked = json.loads(procs[0].payload)
    assert asked["tool_name"] == "AskUserQuestion" and [q["multiSelect"] for q in asked["tool_input"]["questions"]] == [False, True]
    send = ctx.h.agent_send_keys

    def press(name, *k):
        send(name, *k)
        if k == ("2",) and "1/2" in ctx.h._pane(ctx.h.agents["a1"].pane_id).output:
            screen(ctx, "a1", multi())

    monkeypatch.setattr(ctx.h, "agent_send_keys", press)
    monkeypatch.setattr(agyresp.time, "sleep", lambda s: None)
    procs[0].finish(json.dumps({"hookSpecificOutput": {"decision": {"behavior": "allow", "updatedInput": {
        "answers": {"color?": "green", "fruit?": "apple, cherry"}}}}}))
    r.tick(ctx)
    assert list(ctx.h.agents["a1"].keys) == ["2", "1", "3", "enter"]


def test_a_question_the_person_has_begun_is_left_to_them(ctx):
    assert agy.parse_dialog(multi(("[x]", "[ ]", "[ ]")))["touched"]
    assert agy.parse_dialog(multi())["options"] == ["apple", "banana", "cherry"]
    r, procs = responder(ctx)
    call(ctx, "c1", "ask_question", questions=QUESTIONS)
    screen(ctx, "a1", multi())  # already at the second question
    r.tick(ctx)
    assert procs == []


STATUS = "⚿ Tokens 1k\n1 CLAUDE.md\n  " + RULE + "\n  Google 5h [██]\n  Google week [██]\n  Budget\n  Est\n"


def test_a_dialog_is_read_above_a_status_line_with_rules_of_its_own():
    d = agy.parse_dialog(shell(["ls"]).replace("esc to cancel\n", "") + STATUS)
    assert d and d["tool_input"] == {"command": "ls"}
    assert agy.parse_dialog(shell(["ls"]) + RULE + "\n> \n" + RULE + "\n" + STATUS) is None


def test_the_command_the_hooks_name_records_the_call(ctx, monkeypatch, capsys):
    hooks = agywork.hooks_folder(ctx.project, "a1") / ".agents" / "hooks.json"
    command = json.loads(hooks.read_text())["hctrl-calls"]["PreToolUse"][0]["hooks"][0]["command"]
    argv = shlex.split(command)
    argv = argv[argv.index("--project"):]  # in-process: the test's own state folder
    payload = {"hookEventName": "PreToolUse", "toolCall": {"id": "c9", "name": "run_command", "args": {"CommandLine": "ls"}}}
    monkeypatch.setattr(cli, "load_ctx", lambda args: ctx)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    capsys.readouterr()
    assert cli.main(argv) == 0 and json.loads(capsys.readouterr().out) == {}
    assert agywork.match(ctx.project, "a1", agy.parse_dialog(shell(["ls"])), 1200)[0] == "c9"


def test_after_a_watcher_restart_one_request_is_open(ctx):
    r, _ = responder(ctx)
    call(ctx, "c1", "run_command", CommandLine="ls")
    screen(ctx, "a1", shell(["ls"]))
    old = ua.create(ctx.project, "permission", "a1", "T", question="Bash: ls", to="user", hook_pid=2 ** 22 + 1,
                    hook_start="1")  # asked by the child of a watcher that is gone, which left it open
    assert ua.pending(ctx.project, "T") == []
    assert next(q for q in ua.all_questions(ctx.project) if q["id"] == old["id"])["status"] != "pending"
    r2, procs = responder(ctx)
    r2.tick(ctx)
    r2.tick(ctx)
    assert len(procs) == 1


def test_a_dialog_is_read_when_nothing_is_drawn_below_its_footer():
    assert agy.parse_dialog(shell(["ls"]).replace("esc to cancel\n", ""))["tool_input"] == {"command": "ls"}
