"""agy unattended mode (step 2): dialogs on agy's screen are read, judged by the claude hook's own function (run_hook) and answered
with the number key of the decided option. Fixtures are real screens (agy 1.5.25, paths made generic)."""
import json
import threading
import time
from pathlib import Path

import pytest

from conftest import make_ctx, make_project
from herdr_ctl import agy, agyresp
from herdr_ctl import unattended as ua
from herdr_ctl.up import up

FX = Path(__file__).parent / "fixtures_agy"


def fx(name):
    return (FX / f"{name}.txt").read_text()


# ------------------------------------------------------------------ parsing
def test_shell_dialog_gives_the_command_and_the_keys():
    d = agy.parse_dialog(fx("shell_dialog"))
    assert d["kind"] == "permission" and d["tool_name"] == "Bash" and d["tool_input"] == {"command": "ls /tmp | head -2"}
    assert d["allow"] == "1" and d["deny"] == "4"  # never 2 / 3 (always allow / Persist to settings.json)


def test_the_same_dialog_in_a_narrow_pane_where_options_wrap():
    d = agy.parse_dialog(fx("shell_dialog_wrapped"))
    assert d["kind"] == "permission" and d["tool_input"] == {"command": "ls /tmp | head -2"} and (d["allow"], d["deny"]) == ("1", "4")
    assert d["key"] == agy.parse_dialog(fx("shell_dialog"))["key"]  # same request = same digest


@pytest.mark.parametrize("name,tool,deny", [("create_dialog", "Write", "2"), ("edit_dialog", "Edit", "2")])
def test_file_dialogs_give_tool_and_path_and_their_own_deny_key(name, tool, deny):
    d = agy.parse_dialog(fx(name))
    assert d["kind"] == "permission" and d["tool_name"] == tool and d["tool_input"] == {"file_path": "/work/proj/.env"}
    assert (d["allow"], d["deny"]) == ("1", deny)  # the number differs from the shell dialog's: read from the labels


def test_a_clipped_path_leaves_the_decision_to_the_person():
    screen = fx("create_dialog").replace("/work/proj/.env  +1", "/work/pro")  # a narrow pane clips the path and the +N after it
    d = agy.parse_dialog(screen)
    assert d["kind"] == "unknown" and "tool_name" not in d


def test_question_dialog_gives_question_labels_and_number_keys():
    d = agy.parse_dialog(fx("question1"))
    assert d["kind"] == "choice" and d["step"] == "1/2" and d["question"] == "Which color?"
    assert d["options"] == ["Red", "Green", "Blue"] and d["keys"] == {"Red": "1", "Green": "2", "Blue": "3"}  # the write-in is no choice


def test_other_dialogs_are_unknown_and_non_dialogs_are_none():
    other = "Some tool\nAllow calling this tool?\n> 1. Yes\n  2. No\n  ↑/↓ Navigate · enter Select\nesc to cancel   accept-edits · M · low\n"
    d = agy.parse_dialog(other)
    assert d["kind"] == "unknown" and d["allow"] == "1" and d["deny"] == "2"
    assert agy.parse_dialog("> \n─────────\n? for shortcuts   accept-edits") is None
    assert agy.parse_dialog("") is None
    trust = "Do you trust the contents of this project?\n> Yes, I trust this folder\n  No, exit\n  ↑/↓ Navigate · enter Confirm\n"
    assert agy.parse_dialog(trust) is None  # the trust screen is not an approval (it has its own handling)


def test_forbidden_options_are_never_the_allow_key():
    screen = ("Requesting permission for:\n   rm x\nRun this command?\n"
              "> 1. Yes, and always allow for commands that start with 'rm' (Persist to settings.json)\n"
              "  2. Yes, and always allow in this conversation for 'rm'\n  3. No, cancel\n"
              "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command\nesc to cancel   accept-edits · M · low\n")
    d = agy.parse_dialog(screen)
    assert d["kind"] == "unknown" and d["allow"] is None  # no plain "Yes": nothing is pressed for it


# ------------------------------------------------------------------ the request and the key
def test_payload_is_the_claude_hook_input():
    d = agy.parse_dialog(fx("shell_dialog"))
    p = json.loads(agyresp.payload_for(d, "/work"))
    assert p == {"hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": "ls /tmp | head -2"}, "cwd": "/work"}
    q = json.loads(agyresp.payload_for(agy.parse_dialog(fx("question1")), None))
    assert q["tool_name"] == "AskUserQuestion" and q["tool_input"]["questions"][0]["question"] == "Which color?"
    assert [o["label"] for o in q["tool_input"]["questions"][0]["options"]] == ["Red", "Green", "Blue"]


def out(behavior, **kw):
    dec = {"behavior": behavior, **kw}
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": dec}})


def test_keys_for_decisions():
    shell, create, ask = (agy.parse_dialog(fx(n)) for n in ("shell_dialog", "create_dialog", "question1"))
    assert agyresp.key_for(shell, out("allow")) == "1" and agyresp.key_for(shell, out("deny")) == "4"
    assert agyresp.key_for(create, out("allow")) == "1" and agyresp.key_for(create, out("deny")) == "2"
    assert agyresp.key_for(ask, out("allow", updatedInput={"answers": {"Which color?": "Blue"}})) == "3"
    assert agyresp.key_for(ask, out("allow", updatedInput={"answers": {"Which color?": "Purple"}})) is None  # not an option
    assert agyresp.key_for(ask, out("allow", updatedInput={"answers": {"Which color?": "Write-in..."}})) is None
    assert agyresp.key_for(ask, out("deny")) is None
    for bad in ("", "{}", "not json", json.dumps({"hookSpecificOutput": {}})):
        assert agyresp.key_for(shell, bad) is None


@pytest.mark.parametrize("name", ["shell_dialog", "create_dialog", "edit_dialog"])
def test_no_decision_ever_maps_to_a_persistent_option(name):
    d = agy.parse_dialog(fx(name))
    for behavior in ("allow", "deny"):
        key = agyresp.key_for(d, out(behavior))
        assert key in (d["allow"], d["deny"]) and key not in ("3",) and not (name == "shell_dialog" and key == "2")


# ------------------------------------------------------------------ the responder
CFG = """
session: agyU
tabs:
  T:
    orchestrator: { kind: claude, model: opus }
    unattended: @MODE@
    unattended_policy: { answer_timeout: 30s, deny: ["git push"] }
    agents:
      a1: { kind: agy, permission: edit }
  Y:
    orchestrator: none
    agents:
      a2: { kind: agy }
"""


class Proc:
    """A stand-in for the `hctrl _agy-hook` child."""
    _n = 70000

    def __init__(self):
        Proc._n += 1
        self.pid, self.rc, self.killed = Proc._n, None, False
        self.stdout = type("O", (), {"read": lambda s: self.output})()
        self.output = ""

    def poll(self):
        return self.rc

    def kill(self):
        self.killed, self.rc = True, -9

    def wait(self, timeout=None):
        return self.rc

    def finish(self, output):
        self.output, self.rc = output, 0


@pytest.fixture(params=["approve"])
def rctx(tmp_path, monkeypatch, request):
    monkeypatch.setenv("HC_START_BLOCK_S", "0")
    ctx = make_ctx(make_project(tmp_path, CFG.replace("@MODE@", request.param), name="agyU"))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    return ctx


def screen(ctx, name, text):
    ctx.h._pane(ctx.h.agents[name].pane_id).output = text


def responder(ctx):
    procs = []

    def spawn(project, name, payload):
        p = Proc()
        p.payload = payload
        procs.append(p)
        return p
    return agyresp.AgyResponder(ctx.project, ctx.h, spawn=spawn), procs


def keys(ctx, name="a1"):
    return list(ctx.h.agents[name].keys)


def test_one_hook_per_dialog_and_the_key_after_the_answer(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", fx("shell_dialog"))
    rctx.h.agents["a1"].status = "blocked"
    assert r.tick(rctx) == [] and len(procs) == 1
    assert json.loads(procs[0].payload)["tool_input"] == {"command": "ls /tmp | head -2"}
    for _ in range(3):
        r.tick(rctx)
    assert len(procs) == 1 and keys(rctx) == []  # still waiting: no second request for the same screen
    procs[0].finish(out("allow"))
    said = r.tick(rctx)
    assert keys(rctx) == ["1"] and said and "키 1" in said[0]
    r.tick(rctx)
    assert keys(rctx) == ["1"] and len(procs) == 1  # not pressed twice, not asked again
    ev = [json.loads(ln) for ln in ua.audit_path(rctx.project).read_text().splitlines()]
    assert ev[-1]["event"] == "agy_key" and ev[-1]["key"] == "1" and ev[-1]["agent"] == "a1"


def test_a_refusal_presses_the_deny_key_of_that_dialog(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", fx("create_dialog"))  # herdr says idle here: the screen alone is enough
    r.tick(rctx)
    procs[0].finish(out("deny", message="no"))
    r.tick(rctx)
    assert keys(rctx) == ["2"]


def test_nothing_is_pressed_when_the_hook_leaves_it_to_the_person(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", fx("shell_dialog"))
    r.tick(rctx)
    procs[0].finish("")  # escalated (policy / outside the work folder) or timed out
    r.tick(rctx)
    assert keys(rctx) == [] and len(procs) == 1


def test_the_screen_is_read_again_before_a_key_goes_in(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", fx("shell_dialog"))
    r.tick(rctx)
    screen(rctx, "a1", "● ok\n" + "─" * 30 + "\n>\n" + "─" * 30 + "\n? for shortcuts\n")  # a person answered meanwhile
    procs[0].finish(out("allow"))
    r.tick(rctx)
    assert keys(rctx) == []


def test_a_different_dialog_at_the_moment_of_the_key_gets_no_key(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", fx("shell_dialog"))
    r.tick(rctx)
    screen(rctx, "a1", fx("edit_dialog"))  # another request replaced it
    procs[0].finish(out("allow"))
    r.tick(rctx)
    assert keys(rctx) == []
    assert procs[0].killed is False and len(procs) >= 1


def test_when_a_person_answers_on_screen_the_hook_is_stopped_and_its_question_closed(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", fx("shell_dialog"))
    r.tick(rctx)
    q = ua.create(rctx.project, "permission", "a1", "T", tool_name="Bash", tool_input={"command": "ls"}, question="Bash: ls",
                  hook_pid=procs[0].pid)
    screen(rctx, "a1", "no dialog any more")
    r.tick(rctx)
    assert procs[0].killed and ua.load(rctx.project, q["id"])["status"] == "expired" and keys(rctx) == []


def test_a_working_agent_has_no_dialog(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", fx("shell_dialog"))
    rctx.h.agents["a1"].status = "working"
    r.tick(rctx)
    assert procs == []


def test_answer_mode_leaves_approvals_to_the_person_but_answers_questions(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_START_BLOCK_S", "0")
    ctx = make_ctx(make_project(tmp_path, CFG.replace("@MODE@", "questions"), name="agyU"))
    up(ctx, start_watch=False)
    ctx.h.agents["a1"].status = "idle"
    r, procs = responder(ctx)
    screen(ctx, "a1", fx("shell_dialog"))
    r.tick(ctx)
    assert procs == []  # the claude hook returns at once in this mode too
    screen(ctx, "a1", fx("question1"))
    r.tick(ctx)
    assert len(procs) == 1 and json.loads(procs[0].payload)["tool_name"] == "AskUserQuestion"
    procs[0].finish(out("allow", updatedInput={"answers": {"Which color?": "Green"}}))
    r.tick(ctx)
    assert keys(ctx) == ["2"]


def test_a_tab_without_unattended_mode_and_an_agent_in_it_are_not_touched(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_START_BLOCK_S", "0")
    ctx = make_ctx(make_project(tmp_path, CFG.replace("@MODE@", "off"), name="agyU"))
    up(ctx, start_watch=False)
    for n in ("a1", "a2"):
        ctx.h.agents[n].status = "blocked"
        screen(ctx, n, fx("shell_dialog"))
    r, procs = responder(ctx)
    r.tick(ctx)
    assert procs == [] and keys(ctx) == [] and keys(ctx, "a2") == []


def test_unknown_dialog_is_told_once_and_left_alone(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", "Allow calling this tool?\n> 1. Yes\n  2. No\n  ↑/↓ Navigate · enter Select\nesc to cancel   accept-edits · M · low\n")
    for _ in range(3):
        r.tick(rctx)
    assert procs == [] and keys(rctx) == []
    assert len([n for n in rctx.h.notifications if "승인 요청" in n[0]]) == 1


def test_a_choice_is_one_question_per_screen(rctx):
    r, procs = responder(rctx)
    screen(rctx, "a1", fx("question1"))
    r.tick(rctx)
    procs[0].finish(out("allow", updatedInput={"answers": {"Which color?": "Blue"}}))
    r.tick(rctx)
    assert keys(rctx) == ["3"]
    q2 = fx("question1").replace("Question 1/2: Which color?", "Question 2/2: Which size?").replace("Red", "Small").replace("Green", "Large").replace("3. Blue", "3. Write-in...").replace("4. Write-in...", "")
    screen(rctx, "a1", q2)
    r.tick(rctx)
    assert len(procs) == 2 and "Which size?" in procs[1].payload


# ------------------------------------------------------------------ the shared judgement (unattended.run_hook, kinds=("agy",))
def hook_in_thread(ctx, payload):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("out", ua.run_hook(ctx, "a1", payload, kinds=("agy",))), daemon=True)
    t.start()
    return t, box


def wait_pending(ctx):
    end = time.time() + 5
    while time.time() < end:
        p = ua.pending(ctx.project)
        if p:
            return p[0]
        time.sleep(0.01)
    raise AssertionError("no question")


def test_the_orchestrators_answer_comes_back_as_the_hook_output_and_maps_to_a_key(rctx, monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    d = agy.parse_dialog(fx("shell_dialog"))
    t, box = hook_in_thread(rctx, agyresp.payload_for(d, str(rctx.project.root)))
    q = wait_pending(rctx)
    assert q["kind"] == "permission" and q["agent"] == "a1" and "ls /tmp" in q["question"]
    ua.answer(rctx, _orch(rctx), q["id"], "allow")
    t.join(5)
    assert agyresp.key_for(d, box["out"]) == "1"


def _orch(ctx):
    from herdr_ctl.orchestrator import Actor
    return Actor("orch", next(m.name for m in ctx.cfg.tab("T").members if m.type == "orch"), "T")


def test_the_policy_deny_list_and_folders_outside_go_to_the_person(rctx):
    for tool, ti in (("Bash", {"command": "git push origin main"}), ("Write", {"file_path": "/etc/hosts"})):
        payload = json.dumps({"hook_event_name": "PermissionRequest", "tool_name": tool, "tool_input": ti, "cwd": str(rctx.project.root)})
        assert ua.run_hook(rctx, "a1", payload, kinds=("agy",)) == ""  # no question, nothing to press
    assert ua.pending(rctx.project) == []
    reasons = [json.loads(ln).get("reason") for ln in ua.audit_path(rctx.project).read_text().splitlines() if '"escalated"' in ln]
    assert any("deny" in (r or "") for r in reasons) and any("작업 폴더 밖" in (r or "") for r in reasons)


def test_a_kind_that_is_not_agy_cannot_use_the_agy_hook(rctx):
    payload = json.dumps({"hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": "ls"}})
    assert ua.run_hook(rctx, "a1", payload, kinds=("claude",)) == ""  # a1 is agy: the claude hook ignores it


# ------------------------------------------------------------------ the runner sees agy's dialogs
def test_unattended_capable_covers_agy_work_agents_only(rctx):
    from herdr_ctl.ocadapter import unattended_capable
    assert unattended_capable(rctx, rctx.cfg.member("a1"))
    orch = next(m for m in rctx.cfg.tab("T").members if m.type == "orch")
    assert not unattended_capable(rctx, orch)  # an orchestrator is no work agent


def test_runner_status_says_blocked_for_a_dialog_herdr_calls_idle(rctx):
    import herdr_ctl.runner as rn
    r = rn.Runner.__new__(rn.Runner)  # only its status reading is used
    r.ctx, r.h = rctx, rctx.h
    screen(rctx, "a1", fx("create_dialog"))  # herdr: idle
    rctx.h.agents["a1"].status = "idle"
    assert r._status("a1") == "blocked"
    screen(rctx, "a1", "● ok\n" + "─" * 30 + "\n>\n" + "─" * 30 + "\n? for shortcuts\n")
    assert r._status("a1") == "idle"


def test_parse_dialog_with_custom_hud_replaces_esc_to_cancel():
    # Case A: 3-line custom HUD replaces `esc to cancel` below `↑/↓ Navigate`
    base = fx("shell_dialog").replace("esc to cancel\n", "")
    screen_text = base + "[HUD] model: gemini-4 | ctx: 12%\n[HUD] branch: main | git: clean\n[HUD] tokens: 1.2k\n"
    d = agy.parse_dialog(screen_text)
    assert d is not None
    assert d["kind"] == "permission"
    assert d["tool_name"] == "Bash"
    assert d["tool_input"]["command"]


def test_parse_dialog_with_custom_hud_stacked_below_esc():
    # Case B: `esc to cancel` + 3-line custom HUD below it
    screen_text = fx("shell_dialog") + "[HUD] model: gemini-4 | ctx: 12%\n[HUD] branch: main | git: clean\n[HUD] tokens: 1.2k\n"
    d = agy.parse_dialog(screen_text)
    assert d is not None
    assert d["kind"] == "permission"
    assert d["tool_name"] == "Bash"
    assert d["tool_input"]["command"]


def test_parse_dialog_question_with_custom_hud():
    base = fx("question1").replace("esc to cancel\n", "")
    screen_text = base + "[HUD] line 1\n[HUD] line 2\n[HUD] line 3\n"
    d = agy.parse_dialog(screen_text)
    assert d is not None
    assert d["kind"] == "choice"
    assert d["options"]


def test_parse_dialog_ignores_stale_dialog_above_prompt_border_with_hud():
    screen_text = (
        "Run command: echo old\n"
        "1. Allow once\n"
        "2. Deny\n"
        "↑/↓ Navigate · Enter Confirm\n"
        "● Done\n"
        + "─" * 30 + "\n"
        + "> \n"
        + "─" * 30 + "\n"
        "[HUD] line 1\n"
        "[HUD] line 2\n"
        "[HUD] line 3\n"
    )
    assert agy.parse_dialog(screen_text) is None
