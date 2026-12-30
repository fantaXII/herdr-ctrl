"""An orchestrator cannot turn unattended mode on without the user's confirmation, however the command is spelled:
opencode 2.x needs the bridge's one-time ticket, a claude orchestrator of any permission only gets the spelling its
ask rule sees."""
import json
import subprocess

import pytest

from herdr_ctl import autoticket, explicit, oc2bridge, safety
from herdr_ctl import ocadapter as oa
from herdr_ctl import unattended as ua
from herdr_ctl.oc2bridge import Bridge
from herdr_ctl.up import update_sessions
from conftest import make_ctx, make_project

CFG = """
session: projT
tabs:
  X:
    orchestrator: { kind: opencode, model: zai/glm-4.7, permission: @PERM@ }
    agents:
      w1: { kind: claude, model: sonnet }
"""
GOOD = ["auto", "on", "approve", "--for", "1h"]
CMD = "hctrl auto on approve --for 1h"


@pytest.fixture(params=["readonly", "edit", "ask"])
def env(request, tmp_path, monkeypatch):
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x/opencode", "version": "2.6.4", "major": 2})
    project = make_project(tmp_path, CFG.replace("@PERM@", request.param), name="projT")
    ctx = make_ctx(project)
    update_sessions(project, lambda r: r.update({"x-orch": {"agent": "opencode", "id": "ses_o"}}))
    monkeypatch.setattr(oc2bridge, "bridge_info", lambda p: {"pid": 1})
    monkeypatch.setattr(oc2bridge, "ensure_or_alert", lambda ctx: None)
    monkeypatch.setattr(autoticket, "opencode_shell", lambda: {"ses_o"})
    monkeypatch.setattr(autoticket, "WAIT_S", 0.2)
    bridge = Bridge(project)
    bridge.command = CMD
    bridge._tool_input = lambda props: (bridge.command, None)
    bridge.project_ctx = ctx
    return bridge


def turn_on(bridge, argv=GOOD, actor="orch"):
    ctx = bridge.project_ctx
    ua.auto_on(ctx, ctx.cfg.tab("X"), "x-orch", "approve", for_text="1h", actor_kind=actor, argv=argv)
    return True


def dialog(bridge, reply="once", rid="per_1", sid="ses_o", command=CMD):
    bridge.command = command
    bridge._note_auto_on({"id": rid, "sessionID": sid, "action": "shell"}, bridge.load())
    if reply:
        bridge._grant_auto_on({"requestID": rid, "sessionID": sid, "reply": reply})


def refused(bridge, argv=GOOD, actor="orch"):
    with pytest.raises(Exception) as e:
        turn_on(bridge, argv, actor)
    assert ua.effective_mode(bridge.project_ctx, bridge.project_ctx.cfg.tab("X")) == "off"
    return str(e.value)


@pytest.mark.parametrize("reply", ["once", "always"])
def test_the_allowed_dialog_turns_it_on_once(env, reply):
    dialog(env, reply)
    assert turn_on(env)
    ua.auto_off(env.project_ctx, env.project_ctx.cfg.tab("X"), "x-orch", "orchestrator")
    assert "Always allow" in refused(env)  # the ticket is spent: the guidance fits someone who chose Always


@pytest.mark.parametrize("actor", ["orch", "user"])  # the service's pane variables may call it the user (measured)
def test_no_dialog_no_mode(env, actor):
    assert "허용한 기록이 없어" in refused(env, actor=actor)


@pytest.mark.parametrize("reply", ["reject", None])
def test_rejected_or_unanswered(env, reply):
    dialog(env, reply)
    refused(env)


def test_the_bridges_own_reply_is_not_the_users(env):
    env.replied.append("per_1")
    dialog(env)
    refused(env)


def test_an_always_that_resolves_other_dialogs_does_not_count(env):
    env._grant_auto_on({"requestID": "per_0", "sessionID": "ses_o", "reply": "always"})
    dialog(env, "always")
    refused(env)


def test_expired(env, monkeypatch):
    dialog(env)
    monkeypatch.setattr(autoticket, "TTL_S", -1)
    refused(env)


@pytest.mark.parametrize("argv", [["auto", "on", "approve", "--for", "24h"], ["auto", "on", "answer", "--for", "1h"], None])
def test_other_arguments_than_allowed(env, argv):
    dialog(env)
    refused(env, argv)


def test_another_tab_or_session_or_a_stopped_bridge(env, monkeypatch):
    autoticket.grant(env.project, "x-orch", "Y", "ses_o", GOOD)
    refused(env)
    autoticket.grant(env.project, "x-orch", "X", "ses_old", GOOD)
    refused(env)
    for ids in ({"ses_sub"}, set(), {"ses_o", "ses_sub"}):
        dialog(env)
        monkeypatch.setattr(autoticket, "opencode_shell", lambda ids=ids: ids)
        refused(env)
    monkeypatch.setattr(autoticket, "opencode_shell", lambda: {"ses_o"})
    dialog(env)
    monkeypatch.setattr(oc2bridge, "bridge_info", lambda p: None)
    refused(env)


def test_a_dialog_of_another_session_or_a_mixed_line_leaves_no_ticket(env):
    dialog(env, sid="ses_w1")
    refused(env)
    for command in (f"{CMD} && rm x", f"FOO=1 {CMD}", "hctrl --project . auto on approve", "hctrl status"):
        dialog(env, command=command)
        refused(env)


def test_outside_opencode_the_user_needs_no_ticket(env, monkeypatch):
    monkeypatch.setattr(autoticket, "opencode_shell", lambda: None)
    assert turn_on(env, argv=None, actor="user")


@pytest.mark.parametrize("environ,above,tty,expected", [
    ({}, [("bash", {})], False, None),
    ({"OPENCODE_SESSION_ID": "s"}, [], False, {"s"}),
    ({"OPENCODE_SESSION_ID": "s"}, [], True, None),  # a person's terminal that only inherited it
    ({}, [("bash", {"OPENCODE_SESSION_ID": "s"}), ("/o/bin/opencode", {})], True, {"s"}),  # `env -u`
    ({}, [("/o/bin/opencode", {})], False, set()),
    ({"OPENCODE_SESSION_ID": "fake"}, [("bash", {"OPENCODE_SESSION_ID": "s"})], False, {"s", "fake"}),
])
def test_who_counts_as_an_opencode_shell(environ, above, tty, expected):
    assert autoticket.opencode_shell(above, environ, tty) == expected


# ------------------------------------------------------------------ claude orchestrators that are not readonly
OTHER_SPELLINGS = [
    'hctrl "auto" on approve', "hctrl 'auto' 'on' approve", "hctrl auto  on approve", "hctrl  auto on approve",
    "hctrl a\\uto on approve", "hctrl auto \\\non approve", "hctrl $'auto' on approve", "hctrl {auto,on} approve",
    "hctrl au?o on approve", "hctrl $UNSET auto on approve", "hctrl $(echo auto) on approve", "H=hctrl; $H auto on approve",
    "FOO=1 hctrl auto on approve", "/usr/bin/hctrl auto on approve", "env hctrl auto on approve",
    "bash -c 'hctrl auto on approve'", "true && hctrl auto on approve", "'hctrl' auto on approve",
]


@pytest.mark.parametrize("command", OTHER_SPELLINGS)
def test_claude_refuses_every_other_spelling(command):
    assert safety.claude_auto_on("Bash", command).kind == safety.REFUSE


@pytest.mark.parametrize("command", [CMD, "hctrl status", "hctrl auto off", "hctrl send w1 'why $X? see *.py'",
                                     "hctrl answer $q allow", "echo 'hctrl auto on'"])
def test_claude_leaves_the_rest(command):
    assert safety.claude_auto_on("Bash", command) is None


@pytest.mark.parametrize("perm", ["auto", "edit", "ask", "bypass"])
def test_the_claude_orchestrators_hook_judges_spellings_without_a_candidate_word(tmp_path, perm):
    project = make_project(tmp_path, CFG.replace("kind: opencode, model: zai/glm-4.7", "kind: claude").replace("@PERM@", perm),
                           name="projC")
    ctx = make_ctx(project)
    m = ctx.cfg.member("x-orch")
    explicit.write_deploy_commands(project)
    line = ua.pre_hook_command(ctx, m)
    for command, denied in (("hctrl {auto,on} approve", True), (CMD, False), ("ls", False)):
        payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                              "cwd": str(project.root)})
        r = subprocess.run(["sh", "-c", line], check=False, input=payload, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and ('"deny"' in r.stdout) == denied, (command, r.stdout, r.stderr)


def test_agy_orchestrator_stays_refused(tmp_path):
    project = make_project(tmp_path, CFG.replace("kind: opencode, model: zai/glm-4.7, permission: @PERM@", "kind: agy"),
                           name="projA")
    ctx = make_ctx(project)
    assert "확인창을 띄울 수 없습니다" in ua.orch_permission_refusal(ctx, ctx.cfg.tab("X"), "orch")


# ------------------------------------------------------------------ plan approval
def test_allowing_a_plan_passes_its_input_back():
    plan = {"plan": "1. x"}
    q = {"tool_name": "ExitPlanMode", "tool_input": plan, "kind": "permission", "answer": {"decision": "allow"}}
    assert json.loads(ua._output(q))["hookSpecificOutput"]["decision"] == {"behavior": "allow", "updatedInput": plan}
    q["tool_name"] = "Bash"
    assert "updatedInput" not in ua._output(q)


# ------------------------------------------------------------------ opencode 1.x: its own TUI is the shell's parent
def v1(tmp_path, monkeypatch, major, above, kind="opencode"):
    """A 1.x orchestrator pane whose `auto on` runs below `above` processes."""
    from herdr_ctl.up import up
    found = {"path": "/x/opencode", "version": f"{major}.19.4", "major": major} if major else {}
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: found)
    monkeypatch.setattr(oc2bridge, "ensure_or_alert", lambda ctx: None)
    text = CFG.replace("kind: opencode, model: zai/glm-4.7, permission: @PERM@", f"kind: {kind}" + (
        ", model: zai/glm-4.7" if kind == "opencode" else ""))
    ctx = make_ctx(make_project(tmp_path, text, name="projV"))
    up(ctx, start_watch=False)
    real = autoticket.opencode_shell
    monkeypatch.setattr(autoticket, "_ancestors", lambda: iter(above))
    monkeypatch.setattr(autoticket, "opencode_shell", lambda: real(tty=False))
    return ctx


def v1_on(ctx):
    ua.auto_on(ctx, ctx.cfg.tab("X"), "x-orch", "approve", for_text="1h", actor_kind="orch", argv=GOOD)


@pytest.mark.parametrize("env", [{}, {"OPENCODE_SESSION_ID": "ses_v1"}])
def test_a_1x_orchestrator_turns_it_on_as_before(tmp_path, monkeypatch, env):
    ctx = v1(tmp_path, monkeypatch, 1, [("bash", env), ("/o/bin/opencode", {})])
    v1_on(ctx)
    assert ua.effective_mode(ctx, ctx.cfg.tab("X")) == "approve"


def test_an_unknown_version_stays_off_and_says_so(tmp_path, monkeypatch):
    ctx = v1(tmp_path, monkeypatch, 1, [("/o/bin/opencode", {})])
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {})
    with pytest.raises(Exception, match="버전을 확인하지 못"):
        v1_on(ctx)
    assert ua.effective_mode(ctx, ctx.cfg.tab("X")) == "off"


def test_a_shell_of_the_2x_service_is_not_taken_for_1x(tmp_path, monkeypatch):
    # an `opencode` put on PATH that claims 1.x must not lift the ticket rule
    ctx = v1(tmp_path, monkeypatch, 1, [("bash", {}), ("opencode\0serve\0--service", {})])
    with pytest.raises(Exception, match="2.x가 아닌데|허용한 기록이 없어"):
        v1_on(ctx)
    assert ua.effective_mode(ctx, ctx.cfg.tab("X")) == "off"


@pytest.mark.parametrize("kind", ["claude", "agy"])
def test_another_clis_orchestrator_stays_refused_from_an_opencode_shell(tmp_path, monkeypatch, kind):
    ctx = v1(tmp_path, monkeypatch, 1, [("/o/bin/opencode", {})], kind=kind)
    with pytest.raises(Exception, match="opencode 셸|확인창을 띄울 수 없"):
        v1_on(ctx)
    assert ua.effective_mode(ctx, ctx.cfg.tab("X")) == "off"
