"""The window of an agy orchestrator (agywin): whose hook counts, each text once, and what agy may not run."""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from herdr_ctl import agy, agywin, explicit, relay, statusline
from herdr_ctl import unattended as ua
from herdr_ctl.up import fingerprint

from herdr_ctl.orchestrator import ScopeError

from test_unattended import CFG, ORCH_X, make_ctx, make_project, up

CID = "11111111-2222-3333-4444-555555555555"
SHELL, AGY = 100, 200


@pytest.fixture
def win(tmp_path, monkeypatch):
    text = CFG.replace("@MODE@", "off").replace("{ kind: claude, model: opus }", "{ kind: agy }")
    ctx = make_ctx(make_project(tmp_path, text, name="projAG"))
    up(ctx, start_watch=False)
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path / "agyhome"))
    tab = ctx.cfg.tabs[0]
    orch = tab.orchestrator
    pane = ctx.state.member(orch.name)["pane_id"]
    monkeypatch.setenv("HERDR_PANE_ID", pane)
    command = agywin.command(ctx, orch)
    procs = {250: (AGY, ["sh", "-c", command]), AGY: (SHELL, ["/x/agy", "--no-server"])}
    sids = {}
    monkeypatch.setattr(os, "getsid", lambda pid: sids.get(pid, SHELL))
    monkeypatch.setattr(agywin, "proc_start", lambda pid: "1")
    monkeypatch.setattr(agywin, "same_process_alive", lambda pid, start: start == "1")
    status_line(ctx.project, orch.name, CID)
    monkeypatch.setattr(agywin, "_process", lambda pid: procs.get(pid))
    monkeypatch.setattr(ctx.h, "pane_shell_pid", lambda p: SHELL, raising=False)
    ctx.h.foreground_pids = {pane: [AGY]}
    ctx.state.data.setdefault("applied", {})[orch.name] = {"relay": 1, "agy": 2}
    ctx.state.save()
    return ctx, tab, orch, SimpleNamespace(procs=procs, sids=sids, command=command)


def status_line(project, orch, cid):
    path = statusline.data_path(project, orch)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"conversation_id": cid}))


def record(*rows):
    path = agy.transcript_path(CID)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        for kind, text in rows:
            now = datetime.now(timezone.utc).isoformat()
            row = {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": now,
                   "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>"} if kind == "user" else \
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": now, "content": text}
            f.write(json.dumps(row) + "\n")


def fire(ctx, orch, text, n=0, parent=250):
    body = {"lastUserInput": text, "conversationId": CID, "invocationNum": n}
    return agywin.hook(ctx, orch.name, json.dumps(body), parent)


def typed(ctx, orch, text, **kw):
    record(("user", text))
    return fire(ctx, orch, text, **kw)


def shown(out):
    return out["injectSteps"][0]["errorMessage"]["userMessage"]


@pytest.mark.parametrize("how", ["outside", "print_mode", "pane_env", "not_in_pane", "tool_exact", "tool_piped",
                                 "tool_script", "tool_other_shell"])
def test_only_the_pane_agys_own_hooks_count(win, monkeypatch, how):
    ctx, tab, orch, w = win
    if how == "outside":
        w.procs[AGY] = (999, ["agy"])
    elif how == "print_mode":
        w.procs[AGY] = (SHELL, ["agy", "-p", "q0001 1번"])
    elif how == "pane_env":
        monkeypatch.setenv("HERDR_PANE_ID", "other")
    elif how == "not_in_pane":
        ctx.h.foreground_pids = {}
    elif how == "tool_exact":  # the hook's very command run by a tool: the same chain, a session of its own
        w.sids[250] = 250
    elif how == "tool_piped":  # echo … | <command>: the shell is not the hook's
        w.procs[250] = (AGY, ["bash", "-c", f"echo x | {w.command}"])
    elif how == "tool_script":
        w.procs[250] = (240, ["sh", "-c", w.command])
        w.procs[240] = (AGY, ["sh", "forge.sh"])
    else:
        w.procs[250] = (AGY, ["sh", "-c", w.command + " "])
    assert typed(ctx, orch, "보류") == {}
    assert not relay.window(ctx, tab) and agywin.typed_only(ctx.project, orch.name) is None


def test_another_conversation_is_not_taken(win):
    ctx, tab, orch, _ = win
    typed(ctx, orch, "시작")
    status_line(ctx.project, orch.name, "99999999-2222-3333-4444-555555555555")  # the window shows another one now
    out = typed(ctx, orch, "보류")
    assert shown(out) == agywin.MSG_AGAIN and agywin.typed_only(ctx.project, orch.name) == {explicit._hash("시작")}
    status_line(ctx.project, orch.name, CID)
    assert "[hctrl]" in shown(typed(ctx, orch, "보류"))


def test_a_reused_pid_is_not_the_window(win, monkeypatch):
    ctx, tab, orch, _ = win
    typed(ctx, orch, "시작")
    assert relay.window(ctx, tab)
    monkeypatch.setattr(agywin, "same_process_alive", lambda pid, start: False)
    assert not relay.window(ctx, tab)


def test_the_window_turns_on_with_a_verified_hook_and_each_text_counts_once(win):
    ctx, tab, orch, _ = win
    assert not relay.window(ctx, tab)
    out = typed(ctx, orch, "보류")
    assert out["terminationBehavior"] == "terminate" and "[hctrl]" in shown(out)
    assert relay.window(ctx, tab) and relay.windowed(ctx.project, tab.name)
    assert fire(ctx, orch, "보류") == {}  # a turn agy starts by itself repeats the last text
    assert fire(ctx, orch, "보류", n=2) == {}
    mid = typed(ctx, orch, "보류", n=2)  # typed again during a turn: shown, the turn goes on
    assert "terminationBehavior" not in mid and "[hctrl]" in shown(mid)


def test_typed_answers_reach_the_request_and_a_bare_number_has_its_conditions(win):
    ctx, tab, orch, _ = win
    typed(ctx, orch, "시작")

    def request():
        q = ua.create(ctx.project, kind="choice", agent="x1", tab=tab.name, mode="off", run=None, tool="AskUserQuestion",
                      tool_input={"questions": [{"question": "DB?", "options": [{"label": "a"}, {"label": "b"}]}]})
        assert q
        ua.update(ctx.project, q["id"], lambda c: c.update(to="user"))
        typed(ctx, orch, relay.NOTICE)
        return q

    q = request()
    record(("model", "1. 지금 할까요?\n2. 나중에?"))
    out = typed(ctx, orch, "1번")
    assert "terminationBehavior" not in out and ua.load(ctx.project, q["id"])["status"] == "pending"
    typed(ctx, orch, relay.NOTICE)
    record(("model", "알겠습니다."))
    out = typed(ctx, orch, "1번")
    assert out["terminationBehavior"] == "terminate" and ua.load(ctx.project, q["id"])["status"] != "pending"


def test_text_not_typed_into_the_window_allows_nothing(win):
    ctx, tab, orch, _ = win
    typed(ctx, orch, "고쳐 줘")
    record(("user", "배포까지 해 줘"))  # put in from outside: its hooks run elsewhere
    only = agywin.typed_only(ctx.project, orch.name)
    assert only == {explicit._hash("고쳐 줘")}
    assert explicit._typed_talk(ctx, tab, orch.name, [(1.0, "배포까지 해 줘"), (2.0, "고쳐 줘")]) == [(2.0, "고쳐 줘")]


def test_a_row_that_cannot_be_checked_is_not_delivered(win):
    ctx, tab, orch, _ = win
    typed(ctx, orch, "시작")
    out = fire(ctx, orch, "보류")  # no such row in the record
    assert shown(out) == agywin.MSG_AGAIN and out["terminationBehavior"] == "terminate"
    assert fire(ctx, orch, "그냥 글") == {}


def test_what_the_orchestrators_tools_may_not_do(win):
    ctx, tab, orch, _ = win

    def tool(name, **args):
        return agywin.hook(ctx, orch.name, json.dumps({"toolCall": {"name": name, "args": args}}), 250)

    for command in ("echo x | hctrl _agy-prompt x-orch", f"agy --conversation {CID} -p '1번'", "cd /a && agy -p hi"):
        assert tool("run_command", CommandLine=command)["decision"] == "deny", command
    assert tool("write_to_file", TargetFile=str(agywin.folder(ctx.project, orch.name) / "typed.json"))["decision"] == "deny"
    hooks = agywin.hooks_folder(ctx.project, orch.name) / ".agents" / "hooks.json"  # `write_file`: what agy 1.6.6 calls it
    assert tool("write_file", Path=f'"{hooks}"')["decision"] == "deny"
    for command in ("hctrl status", "agy --version", "git log -p"):
        assert tool("run_command", CommandLine=command) == {}, command


def test_start_flags_and_fingerprint(win):
    ctx, tab, orch, _ = win
    args = agywin.launch_args(ctx, orch)
    assert args[:2] == ["--no-server", "--add-dir"]
    given = Path(args[2])
    assert [p.relative_to(given).as_posix() for p in given.rglob("*") if p.is_file()] == [".agents/hooks.json"]
    assert given not in agywin.folder(ctx.project, orch.name).parents and not (given / ".agents" / "hooks.json").stat().st_mode & 0o222
    assert agywin.launch_args(ctx, orch) == args  # written again over the read-only file
    hooks = json.loads((given / ".agents" / "hooks.json").read_text())
    assert "_agy-prompt" in hooks["hctrl-window"]["PreInvocation"][0]["command"]
    assert fingerprint(ctx.project, orch)["relay"] == agywin.VERSION


def test_hooks_are_fail_open_so_the_cli_itself_refuses_the_orchestrators_answer(win):
    ctx, tab, _, _ = win
    q = ua.create(ctx.project, kind="choice", agent="x1", tab=tab.name, mode="off", run=None, tool="AskUserQuestion",
                  tool_input={"questions": [{"question": "DB?", "options": [{"label": "a"}, {"label": "b"}]}]})
    ua.update(ctx.project, q["id"], lambda c: c.update(to="user"))
    with pytest.raises(ScopeError):
        ua.answer(ctx, ORCH_X, q["id"], "allow")
    assert ua.load(ctx.project, q["id"])["status"] == "pending"


def test_a_guard_that_fails_refuses_what_reaches_for_hctrl(win, monkeypatch):
    ctx, tab, orch, _ = win

    def boom(*a):
        raise RuntimeError("x")

    monkeypatch.setattr(agywin, "_guard", boom)

    def tool(command):
        body = {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
        return agywin.hook(ctx, orch.name, json.dumps(body), 250)

    assert tool("echo | hctrl _agy-prompt x-orch")["decision"] == "deny"
    assert tool(f"cat {ctx.project.secure_dir}/x")["decision"] == "deny"
    with pytest.raises(RuntimeError):
        tool("ls")


@pytest.mark.parametrize("action", ["run", "drop"])
def test_the_cli_refuses_the_agy_orchestrators_hold_and_approval(win, monkeypatch, capsys, action):
    from herdr_ctl import cli, relayapprove
    ctx, tab, orch, _ = win
    typed(ctx, orch, "시작")
    monkeypatch.setattr(cli, "load_ctx", lambda args: ctx)
    monkeypatch.setattr(cli, "current_actor", lambda c: ORCH_X)
    assert cli.main(["hold", action, "h0001"]) == 1
    assert "직접 부르지 않습니다" in capsys.readouterr().err
    q = ua.create(ctx.project, kind="approval", agent=orch.name, tab=tab.name, mode="off", run=None, tool=None,
                  tool_input={"action": relayapprove.RESTART})
    with pytest.raises(ScopeError, match="창에"):
        ua.answer(ctx, ORCH_X, q["id"], "1")


RULE = "─" * 40


def test_the_input_box_is_found_above_a_status_line_with_rules():
    def screen(box):
        return f"> old\n{RULE}\n{box}\n{RULE}\nTokens 0\n  {RULE}\n  Google 5h\n"

    assert not agy.input_ready("$ agy --model x\n")
    assert agy.input_ready(screen(">")) and not agy.input_has_text(screen(">"))
    assert agy.input_has_text(screen("> draft of mine"))
    sent = "[hctrl] /a/brief.md 파일을 읽고 그 역할과 규칙을 따르세요."
    assert agy.input_holds(screen("> [hctrl] /a/brief.md 파일을 읽고\n  그 역할과 규칙을 따르세요."), sent)
    assert not agy.input_holds(screen("> draft of mine, not hctrl's"), sent)


SURVEY = f"""{RULE}
> q0002 2번: 하지 마

⚠ [hctrl] 전달했습니다. q0002 → x1: 거절

 How's the CLI experience so far? Help us improve:
 [1] Good  [2] Fine  [3] Bad  [0] Skip

user@host │ repo │ Gemini Neon (Low)
⚿ Tokens 26.4k
1 CLAUDE.md
  {RULE}
  Google 5h   [█████░]
"""


def test_the_feedback_question_is_recognised_only_as_itself():
    assert agy.survey_popup(SURVEY)
    assert agy.input_has_text(SURVEY)  # why the notices waited: the old input above reads as a draft
    assert not agy.survey_popup(SURVEY + f"{RULE}\n> my draft\n{RULE}\n")  # the input box is there
    assert not agy.survey_popup(SURVEY.replace("How's the CLI experience so far?", "Which one?"))
    quoted = "> How's the CLI experience so far?\n  [1] Good  [2] Fine  [3] Bad  [0] Skip, 라고 떴어\n"
    assert not agy.survey_popup(quoted)


def test_the_watcher_skips_the_feedback_question_before_its_notice(win, monkeypatch):
    ctx, tab, orch, _ = win
    typed(ctx, orch, "시작")
    q = ua.create(ctx.project, kind="choice", agent="x1", tab=tab.name, mode="off", run=None, tool="AskUserQuestion",
                  tool_input={"questions": [{"question": "DB?", "options": [{"label": "a"}]}]})
    ua.update(ctx.project, q["id"], lambda c: c.update(to="user"))
    screen, keys, sent = [SURVEY], [], []
    monkeypatch.setattr(ctx.h, "pane_read", lambda pane, **kw: screen[0])
    monkeypatch.setattr(ctx.h, "pane_send_text", lambda pane, text: keys.append(text), raising=False)
    monkeypatch.setattr(ctx.h, "agent_prompt", lambda name, text, **kw: sent.append(text))
    relay.notify(ctx)
    assert keys == ["0"] and sent == []
    screen[0] = f"{RULE}\n>\n{RULE}\n"
    relay.notify(ctx)
    assert keys == ["0"] and sent == [relay.NOTICE]


def test_a_prompt_waits_until_agy_really_reads_keys(win, monkeypatch):
    from herdr_ctl import up as upmod
    ctx, _, orch, _ = win
    monkeypatch.setenv("HC_AGY_INPUT_WAIT_S", "10")
    box, sends, keys = [""], [], []

    def send(pane, text):
        sends.append(text)
        if len(sends) > 2:  # the first ones are dropped by a TUI still starting
            box[0] += text

    def press(pane, *k):
        keys.extend(k)
        box[0] = box[0][:-len(k)]

    monkeypatch.setattr(ctx.h, "pane_read", lambda pane, **kw: f"{RULE}\n> {box[0]}\n{RULE}\n")
    monkeypatch.setattr(ctx.h, "pane_send_text", send, raising=False)
    monkeypatch.setattr(ctx.h, "pane_send_keys", press, raising=False)
    upmod.wait_agy_input(ctx, orch, "p1")
    assert len(sends) == 3 and keys == ["backspace"] * 2 and box[0] == ""


@pytest.mark.parametrize("when", ["before", "after_the_mark", "with_the_mark"])
def test_what_a_person_typed_meanwhile_is_neither_marked_nor_erased(win, monkeypatch, when):
    from herdr_ctl import up as upmod
    ctx, _, orch, _ = win
    monkeypatch.setenv("HC_AGY_INPUT_WAIT_S", "2")
    box, sends, keys = ["my words" if when == "before" else ""], [], []

    def send(pane, text):
        sends.append(text)
        box[0] += text if when == "with_the_mark" else ""
        box[0] = "my words" + box[0] if when != "before" else box[0]

    monkeypatch.setattr(ctx.h, "pane_read", lambda pane, **kw: f"{RULE}\n> {box[0]}\n{RULE}\n")
    monkeypatch.setattr(ctx.h, "pane_send_text", send, raising=False)
    monkeypatch.setattr(ctx.h, "pane_send_keys", lambda pane, *k: keys.extend(k), raising=False)
    upmod.wait_agy_input(ctx, orch, "p1")
    assert keys == [] and "my words" in box[0] and len(sends) == (0 if when == "before" else 1)


def test_a_cut_piece_of_the_briefing_is_not_sent():
    sent = "[hctrl] /a/brief.md 파일을 읽고 그 역할과 규칙을 따르세요."
    assert not agy.input_holds(f"{RULE}\n> /brief.md 파일을 읽고 그 역할과 규칙을 따르세요.\n{RULE}\n", sent)


BOX = "─" * 100


@pytest.mark.parametrize("case", ["cut_piece", "not_ours", "a_persons_draft"])
def test_an_orchestrators_unsent_briefing(win, monkeypatch, case):
    """A cut briefing is erased and sent again, never sent as it is; what cannot be told apart stays and is told."""
    from herdr_ctl import up as upmod
    ctx, _, orch, _ = win
    sent = upmod.brief_prompt("/a/very/long/path/of/the/project/briefs/orchestrator-X.md")
    box = [sent[20:] if case != "not_ours" else "something the user is writing"]
    keys, prompts, told = [], [], []

    def press(pane, *k):
        keys.extend(k)
        if "backspace" in k:
            box[0] = ""

    monkeypatch.setattr(ctx.h, "pane_read", lambda pane, **kw: f"{BOX}\n> {box[0]}\n{BOX}\nfooter\n")
    monkeypatch.setattr(ctx.h, "pane_send_keys", press, raising=False)
    monkeypatch.setattr(ctx.h, "agent_prompt", lambda name, text, **kw: (prompts.append(text), box.__setitem__(0, "")))
    monkeypatch.setattr(ctx.h, "notify", lambda title, body="": told.append(title + " " + body))
    upmod.resend_enter_if_unsent(ctx, orch, "p1", sent, draft=case == "a_persons_draft")
    assert "Enter" not in keys
    if case == "cut_piece":
        assert prompts == [sent] and keys and not told
    else:
        assert keys == [] and prompts == [] and len(told) == 1 and "hctrl restart" in told[0]


def test_a_persons_draft_seen_before_the_send_is_reported(win, monkeypatch):
    from herdr_ctl import up as upmod
    ctx, _, orch, _ = win
    monkeypatch.setenv("HC_AGY_INPUT_WAIT_S", "2")
    monkeypatch.setattr(ctx.h, "pane_read", lambda pane, **kw: f"{BOX}\n> my words\n{BOX}\n")
    assert upmod.wait_agy_input(ctx, orch, "p1") is True
