"""The readonly claude orchestrator (docs/hctrl_orch_nonstop.md): what its judge lets through, the `sh` lines around the
judge (run for real, with a stand-in for hctrl), and the args / settings it is started with."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import make_ctx, make_project

from herdr_ctl import explicit, safety
from herdr_ctl import unattended as ua
from herdr_ctl.config import agent_args
from herdr_ctl.up import fingerprint

CFG = """
session: projO
tabs:
  X:
    orchestrator: { kind: claude, model: opus }
    agents:
      c1: { kind: claude, model: sonnet }
      c2: { kind: claude, model: sonnet, permission: readonly }
  W:
    orchestrator: { kind: claude, model: opus, permission: ask }
    shells:
      sh1: {}
"""


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, "GIT_TIMEOUT_S", 30.0)
    monkeypatch.setattr(explicit, "READ_LIMIT_S", 30.0)
    ctx = make_ctx(make_project(tmp_path, CFG, name="projO"))
    ctx.project.handoff_dir.mkdir(parents=True, exist_ok=True)
    return ctx


def handoff(ctx) -> Path:
    return ctx.project.handoff_dir / "x-orch.md"


def judge(ctx, tool, **given):
    root = str(ctx.project.root)
    m = ctx.cfg.member("x-orch")
    scope = explicit.scope_for(ctx, ctx.cfg.tab("X"), m, root)
    return safety.claude_orchestrator(tool, given, scope, str(handoff(ctx)))


def answer(ctx, event, tool, **given):
    data = {"tool_name": tool, "tool_input": given, "cwd": str(ctx.project.root), "permission_mode": "auto"}
    out = ua.orch_hook(ctx, "x-orch", event, json.dumps(data))
    if out in (ua.ORCH_JUDGE_PASS, ua.ORCH_JUDGE_SCREEN):
        return out
    body = json.loads(out)["hookSpecificOutput"]
    return body["permissionDecision"] if event == "pre" else body["decision"]["behavior"]


def both(ctx, tool, **given):
    return answer(ctx, "pre", tool, **given), answer(ctx, "dialog", tool, **given)


PASS, SCREEN = ua.ORCH_JUDGE_PASS, ua.ORCH_JUDGE_SCREEN


# ------------------------------------------------------------------ §3.1, row by row
@pytest.mark.parametrize("tool, given", [
    ("Read", {"file_path": ".env"}),
    ("Bash", {"command": "cat .env"}),
    ("Bash", {"command": "herdr agent list"}),
    ("Bash", {"command": "git push"}),
    ("Monitor", {"command": "git push --force"}),
    ("Write", {"file_path": ".herdr-flow/config.yaml"}),
    ("Edit", {"file_path": ".claude/settings.json"}),
])
def test_protected_and_dangerous_calls(ctx, tool, given):
    assert both(ctx, tool, **given) == ("deny", "deny")


@pytest.mark.parametrize("tool, key", [("Write", "file_path"), ("Edit", "file_path"), ("MultiEdit", "file_path"),
                                       ("NotebookEdit", "notebook_path")])
def test_only_its_own_handoff_file_is_written(ctx, tool, key):
    assert both(ctx, tool, **{key: str(handoff(ctx))}) == (PASS, "allow")
    assert both(ctx, tool, **{key: ".herdr-flow/handoff/x-orch.md"}) == (PASS, "allow")
    for other in ("a.py", ".herdr-flow/handoff/c1.md", ".herdr-flow/work/X/task.md",
                  ".herdr-flow/handoff/x-orch.md.bak", ""):
        assert both(ctx, tool, **{key: other}) == ("deny", "deny"), other
    assert both(ctx, tool) == ("deny", "deny")


def test_links_do_not_widen_the_handoff_exception(ctx, tmp_path):
    root = ctx.project.root
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("x")
    handoff(ctx).symlink_to(root / "src" / "a.py")  # the handoff file leads elsewhere
    assert judge(ctx, "Write", file_path=str(handoff(ctx))).kind == safety.REFUSE
    assert judge(ctx, "Write", file_path="src/a.py").kind == safety.REFUSE
    handoff(ctx).unlink()
    handoff(ctx).write_text("x")
    (root / "alias.md").symlink_to(handoff(ctx))  # another name of the handoff file is the handoff file
    assert judge(ctx, "Write", file_path="alias.md").category == "handoff"
    # `<link>/..` means one thing to the system and another once collapsed: both must be the handoff file
    (tmp_path / "far" / "in").mkdir(parents=True)
    (root / ".herdr-flow" / "handoff" / "l").symlink_to(tmp_path / "far" / "in")
    assert judge(ctx, "Write", file_path=".herdr-flow/handoff/l/../x-orch.md").kind == safety.REFUSE


@pytest.mark.parametrize("command", [
    "ls -la", "cat src/a.py | grep x", "git status", "git log --oneline -5", "hctrl status", "hctrl send c1 \"do it\"",
    "hctrl send c1 'write {a,b} and *' --detach", "hctrl wait j0001", "echo ok && hctrl status",
    "hctrl hold list", "hctrl auto", "hctrl auto off",
])
@pytest.mark.parametrize("tool", ["Bash", "Monitor", "PowerShell", "SomeNewRunner"])
def test_reads_and_hctrl_run_without_a_dialog(ctx, tool, command):
    assert judge(ctx, tool, command=command) == safety.Verdict(safety.PASS)


@pytest.mark.parametrize("tool", ["Bash", "Monitor", "PowerShell", "SomeNewRunner"])
@pytest.mark.parametrize("command", [
    "npm test", "pytest -q", "touch a", "echo x > a", "python3 -c 'print(1)'", "bash -c 'ls'", "git commit -am x",
    "sed -i s/a/b/ a", "find . -exec rm {} +",
])
def test_anything_else_in_a_shell_is_refused(ctx, tool, command):
    assert both(ctx, tool, command=command) == ("deny", "deny")


@pytest.mark.parametrize("command", [
    "hctrl auto on approve --for 6h", "herdr_ctl auto on answer --answers 5 --steps 4", "hctrl auto on",
    "hctrl auto on approve --for 1h # by the user",
])
@pytest.mark.parametrize("tool", ["Bash", "Monitor"])
def test_auto_on_by_itself_is_left_to_the_confirmation(ctx, tool, command):
    assert both(ctx, tool, command=command) == (PASS, SCREEN)


@pytest.mark.parametrize("command", [
    "bash -c 'hctrl auto on approve'", 'sh -c "hctrl auto on approve"', "/usr/local/bin/hctrl auto on approve",
    "./hctrl auto on", "FOO=1 hctrl auto on approve", "env hctrl auto on", "env FOO=1 hctrl auto on",
    "sudo hctrl auto on", "time hctrl auto on", "nohup hctrl auto on &", "python3 -m herdr_ctl.cli auto on approve",
    "python -c 'import os; os.system(\"hctrl auto on\")'", "echo y | hctrl auto on", "hctrl status; hctrl auto on",
    "hctrl auto on && ls", "ls || hctrl auto on", "hctrl status\nhctrl auto on", "hctrl auto on\nrm a",
    "hctrl auto on > log", "hctrl auto on approve $(touch a)", " hctrl auto on", "hctrl  auto on", "hctrl auto  on",
    "hctrl \"auto\" on", "hctrl au\\to on", "hctrl au\"\"to on", "hctrl $'auto' on", 'hctrl $"auto" on',
    "hctrl {auto,on} approve", "hctrl au?o on approve", "hctrl $X on approve", "hctrl auto $X", "hctrl $X auto on",
    "hctrl $(echo auto) on", "hctrl `echo auto` on", "for x in a; do hctrl $x on; done", "coproc hctrl auto on",
    "! hctrl auto on", "{ hctrl auto on; }", "(hctrl auto on)", "if true; then hctrl auto on; fi",
    "f(){ hctrl auto on; }; f", "eval 'hctrl auto on'", "xargs hctrl auto on", "hctrl auto o\\\nn approve",
    "bash -c 'hctrl $0 on' auto", "X=auto; hctrl $X on",
])
def test_auto_on_cannot_slip_past_the_confirmation(ctx, command):
    assert both(ctx, "Bash", command=command) == ("deny", "deny"), command


def test_auto_on_from_a_tool_without_the_ask_rule_is_refused(ctx):
    for tool in ("PowerShell", "SomeNewRunner"):  # claude's `Bash(…)` ask rule would not show a dialog for these
        assert both(ctx, tool, command="hctrl auto on approve") == ("deny", "deny")


@pytest.mark.parametrize("tool", ["EnterWorktree", "ExitWorktree", "EnterPlanMode", "ExitPlanMode"])
def test_mode_and_worktree_tools_are_refused(ctx, tool):
    assert both(ctx, tool, plan="x") == ("deny", "deny")


def test_a_question_stays_on_screen(ctx):
    assert both(ctx, "AskUserQuestion", questions=[]) == (PASS, SCREEN)


@pytest.mark.parametrize("tool, given", [
    ("WebFetch", {"url": "https://example.com", "prompt": "x"}), ("WebSearch", {"query": "x"}), ("Agent", {"prompt": "x"}),
    ("Skill", {"skill": "x"}), ("mcp__a__write", {"path": "a"}), ("Read", {"file_path": "a.py"}),
    ("Monitor", {"ws": {"url": "wss://example.com"}}), ("SomethingNew", {}),
])
def test_the_rest_is_claudes_to_judge_and_never_waits(ctx, tool, given):
    assert both(ctx, tool, **given) == (PASS, "deny")


def test_messages(ctx):
    assert judge(ctx, "Bash", command="npm test").message == safety.MSG_READONLY
    assert judge(ctx, "Bash", command="ls; hctrl auto on").message == safety.MSG_AUTO_ALONE
    assert judge(ctx, "Bash", command="bash -c 'hctrl auto on'").message == safety.MSG_AUTO_ALONE
    assert judge(ctx, "Bash", command="hctrl {auto,on}").message == safety.MSG_HCTRL_LITERAL
    data = {"tool_name": "WebFetch", "tool_input": {"url": "u"}, "permission_mode": "default"}
    out = json.loads(ua.orch_hook(ctx, "x-orch", "dialog", json.dumps(data)))
    assert out["hookSpecificOutput"]["decision"]["message"] == safety.MSG_DIALOG
    log = ua.audit_path(ctx.project).read_text()
    assert "orch_dialog_denied" in log and '"permission_mode": "default"' in log


# ------------------------------------------------------------------ the `sh` lines
# The stand-in judge: prints what the file `out` holds and exits with the number in `rc`; "slow" hangs.
FAKE = """import sys, time
sys.stdin.read()
rc = open(sys.argv[2]).read()
if rc == "slow":
    time.sleep(30)
if rc == "killed":
    import os, signal
    os.kill(os.getpid(), signal.SIGKILL)
sys.stdout.write(open(sys.argv[1]).read())
sys.exit(int(rc))
"""
EVENTS = ("pre", "dialog")


def good(event: str, message: str = "아니 '따옴표' \"큰\" $HOME `x` \\n *") -> str:
    return ua._deny({"pre": "PreToolUse", "dialog": "PermissionRequest"}[event], message)


class Wrapper:
    def __init__(self, ctx, tmp_path, monkeypatch):
        self.ctx, self.tmp = ctx, tmp_path
        (tmp_path / "fake.py").write_text(FAKE)
        monkeypatch.setattr(ua, "self_cmd", lambda: [sys.executable, str(tmp_path / "fake.py"), str(tmp_path / "out"),
                                                     str(tmp_path / "rc")])

    def run(self, event, out="", rc="0", path=None, payload='{"tool_name":"Bash"}'):
        (self.tmp / "out").write_text(out)
        (self.tmp / "rc").write_text(rc)
        line = ua.orch_hook_command(self.ctx, self.ctx.cfg.member("x-orch"), event)
        env = dict(os.environ, PATH=path) if path else None
        return subprocess.run(["/bin/sh", "-c", line], input=payload, capture_output=True, text=True, timeout=60, env=env, check=False)


@pytest.fixture
def wrapper(ctx, tmp_path, monkeypatch):
    return Wrapper(ctx, tmp_path, monkeypatch)


def blocked(event, r):
    if event == "pre":
        return r.returncode == 2 and r.stdout == "" and "[hctrl 거절]" in r.stderr
    return r.returncode == 0 and json.loads(r.stdout)["hookSpecificOutput"]["decision"]["behavior"] == "deny"


@pytest.fixture(params=["timeout", "no timeout(1)"])
def bin_path(request, tmp_path):
    """PATH with and without `timeout` (macOS has none)."""
    if request.param == "timeout":
        return None
    d = tmp_path / "bin"
    d.mkdir()
    for name in ("cat", "sleep"):
        (d / name).symlink_to(shutil.which(name))
    return str(d)


@pytest.mark.parametrize("event", EVENTS)
def test_known_answers_pass_through(wrapper, bin_path, event):
    out = good(event)
    r = wrapper.run(event, out + "\n", path=bin_path)
    assert r.returncode == 0 and r.stdout == out + "\n", r.stderr
    quiet = ua.ORCH_JUDGE_PASS if event == "pre" else ua.ORCH_JUDGE_SCREEN
    r = wrapper.run(event, quiet + "\n", path=bin_path)
    assert (r.returncode, r.stdout) == (0, ""), r.stderr


def test_the_dialog_may_be_allowed(wrapper):
    r = wrapper.run("dialog", ua._allow_dialog() + "\n")
    assert r.returncode == 0 and json.loads(r.stdout)["hookSpecificOutput"]["decision"] == {"behavior": "allow"}


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("out, rc", [
    ("", "0"),  # silence is not a pass: the judge says so out loud
    ("", "1"), ("", "2"), ("", "127"), ("", "killed"),
    ("garbage\n", "0"), ("{}\n", "0"), ('{"hookSpecificOutput": {}}\n', "0"),
    ("warning\nhctrl-pass\n", "0"), ("hctrl-pass extra\n", "0"), ("hctrl-pass\nhctrl-pass\n", "0"),
    ('{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}\n', "0"),
    ('{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDe', "0"),
    ('{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "deny", "mess', "0"),
    ("hctrl-pass\n", "1"), ("hctrl-screen\n", "1"),
    ('{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}\n', "1"),
])
def test_a_broken_judge_blocks(wrapper, event, out, rc):
    r = wrapper.run(event, out, rc)
    assert blocked(event, r), (r.returncode, r.stdout, r.stderr)


@pytest.mark.parametrize("event", EVENTS)
def test_an_answer_of_the_other_event_blocks(wrapper, event):
    other = "dialog" if event == "pre" else "pre"
    for out in (good(other), ua.ORCH_JUDGE_SCREEN if event == "pre" else ua.ORCH_JUDGE_PASS):
        assert blocked(event, wrapper.run(event, out + "\n"))


@pytest.mark.parametrize("event", EVENTS)
def test_a_hanging_judge_blocks_before_claude_gives_up(wrapper, bin_path, monkeypatch, event):
    monkeypatch.setattr(ua, "ORCH_JUDGE_LIMIT_S", 1)
    r = wrapper.run(event, rc="slow", path=bin_path)  # subprocess timeout 60: it has to come back by itself
    assert blocked(event, r), (r.returncode, r.stdout, r.stderr)


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("broken", ["no interpreter", "no script"])
def test_a_judge_that_cannot_start_blocks(wrapper, monkeypatch, event, broken):
    cmd = ["/nonexistent/python3"] if broken == "no interpreter" else [sys.executable, "/nonexistent/hctrl"]
    monkeypatch.setattr(ua, "self_cmd", lambda: cmd)
    assert blocked(event, wrapper.run(event))


def test_the_limit_is_inside_claudes_hook_timeout():
    assert ua.ORCH_JUDGE_LIMIT_S + 5 < ua.PRE_HOOK_TIMEOUT_S


@pytest.mark.parametrize("event, tool, given, code", [
    ("pre", "Bash", {"command": "hctrl status"}, 0),
    ("pre", "Bash", {"command": "npm test"}, 0),
    ("dialog", "AskUserQuestion", {}, 0),
])
def test_the_real_judge_behind_the_real_line(ctx, event, tool, given, code):
    line = ua.orch_hook_command(ctx, ctx.cfg.member("x-orch"), event)
    env = dict(os.environ, XDG_STATE_HOME=str(ctx.project.root.parent / "xdg-state"))
    payload = json.dumps({"tool_name": tool, "tool_input": given, "cwd": str(ctx.project.root)}, separators=(",", ":"))
    r = subprocess.run(["sh", "-c", line], input=payload, capture_output=True, text=True, timeout=60, env=env, check=False)
    assert r.returncode == code, r.stderr
    if given.get("command") == "npm test":
        assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    else:
        assert r.stdout == ""


# ------------------------------------------------------------------ args, settings, restart
def settings_of(ctx, name):
    m = ctx.cfg.member(name)
    path = ua.build_claude_settings(ctx, ctx.cfg.tab(m.tab), m)
    return path, json.loads(path.read_text())


def test_a_readonly_orchestrator_is_started_in_auto_behind_the_hooks(ctx):
    m = ctx.cfg.member("x-orch")
    path, data = settings_of(ctx, "x-orch")
    args = agent_args(m, settings_file=path, handoff_file=handoff(ctx))
    assert args[args.index("--permission-mode"):] == ["--permission-mode", "auto", "--allowedTools", "Read", "Grep",
                                                      "Glob", "Bash(hctrl:*)"]
    assert data["permissions"] == {"ask": [*ua.ASK_RULES, "Write", "Edit", "NotebookEdit"]}
    for event, word in (("PreToolUse", "pre"), ("PermissionRequest", "dialog")):
        [entry] = data["hooks"][event]
        assert entry["matcher"] == "*" and entry["hooks"][0]["timeout"] == ua.PRE_HOOK_TIMEOUT_S
        assert f"_orch-hook {word} x-orch" in entry["hooks"][0]["command"]
        assert "prefilter" not in entry["hooks"][0]["command"]


def test_without_the_settings_file_it_is_never_auto(ctx):
    args = agent_args(ctx.cfg.member("x-orch"), handoff_file=handoff(ctx))
    assert args[args.index("--permission-mode") + 1] == "default"


def test_the_others_are_started_as_before(ctx):
    for name in ("w-orch", "c2"):
        path, _ = settings_of(ctx, name)
        args = agent_args(ctx.cfg.member(name), settings_file=path, handoff_file=ctx.project.handoff_dir / f"{name}.md")
        assert args[args.index("--permission-mode") + 1] == "default"
        assert any(a.startswith("Edit(/") for a in args)
    assert settings_of(ctx, "w-orch")[1]["permissions"] == {"ask": ua.ASK_RULES}
    assert settings_of(ctx, "w-orch")[1]["hooks"]["PreToolUse"][0]["matcher"] == safety.CLAUDE_TOOLS


def test_running_agents_show_up_as_restart_targets(ctx):
    orch, worker, asking = (fingerprint(ctx.project, ctx.cfg.member(n)) for n in ("x-orch", "c1", "w-orch"))
    assert orch["auto"] == 5 and orch["guard"] == 1
    assert worker["pre"] == 2 == ua.PRE_VERSION and "guard" not in worker  # Monitor joined the matcher
    assert "guard" not in asking and asking["auto"] == 5


def test_hctrl_changes_lists_them_as_restarts(ctx):
    from herdr_ctl.watch import detect
    for m in ctx.cfg.tab("X").members:
        ctx.state["applied"][m.name] = fingerprint(ctx.project, m)
    ctx.state["applied"]["x-orch"].update(auto=4, pre=1)  # as the version before left them
    del ctx.state["applied"]["x-orch"]["guard"]
    ctx.state["applied"]["c1"]["pre"] = 1
    assert {c.name: c.type for c in detect(ctx, "X")} == {"x-orch": "restart", "c1": "restart"}


def test_auto_on_is_allowed_only_for_the_guarded_auto_process(ctx):
    class Herdr:
        argv = ()

        def pane_agent_argv(self, pane, kind):
            return self.argv
    ctx.h = Herdr()
    tab = ctx.cfg.tab("X")
    path = ua.build_claude_settings(ctx, tab, ctx.cfg.member("x-orch"))
    ctx.state["members"]["x-orch"] = {"pane_id": "p1"}
    ctx.h.argv = ["claude", "--settings", str(path), "--permission-mode", "auto"]
    assert "auto mode" in ua.orch_permission_refusal(ctx, tab, "orch")  # started by an older hctrl: no record
    ctx.state["applied"]["x-orch"] = fingerprint(ctx.project, ctx.cfg.member("x-orch"))
    assert ua.orch_permission_refusal(ctx, tab, "orch") is None
    ctx.h.argv = ["claude", "--permission-mode", "auto"]  # started by hand: none of hctrl's hooks
    assert "auto mode" in ua.orch_permission_refusal(ctx, tab, "orch")
    ctx.h.argv = ["claude", "--settings", str(ctx.project.root / "my.json"), "--permission-mode", "auto"]
    assert "auto mode" in ua.orch_permission_refusal(ctx, tab, "orch")


def test_a_workers_monitor_commands_are_judged(ctx):
    def run(command):
        data = {"tool_name": "Monitor", "tool_input": {"command": command}, "cwd": str(ctx.project.root)}
        return ua.safety_hook(ctx, "c1", json.dumps(data))
    assert "보류" in run("git push") and "deny" in run("cat .env")
    assert run("tail -f build.log") == "" and run("npm test") == ""
    assert "Monitor" in safety.CLAUDE_TOOLS.split("|")


def test_the_pre_filter_sends_monitor_commands_on(ctx):
    from herdr_ctl import prefilter
    explicit.write_deploy_commands(ctx.project)
    path = explicit.prefilter_path(ctx.project)
    code = ("import sys, json, runpy; m = runpy.run_path(sys.argv[1]); "
            "print(m['wanted'](json.loads(sys.argv[2])))")
    data = json.dumps({"tool_name": "Monitor", "tool_input": {"command": "git push"}})
    out = subprocess.run([sys.executable, "-c", code, str(path), data], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "True"
    assert Path(prefilter.__file__).read_text() == path.read_text()


@pytest.mark.parametrize("permission", ["ask", "edit", "auto", "readonly", "bypass"])
def test_no_orchestrator_can_speak_as_the_user(tmp_path, monkeypatch, permission):
    """Feeding its own prompt hook, or typing into a pane, would pass for the user's answer: refused whatever the
    orchestrator's permission."""
    monkeypatch.setattr(safety, "GIT_TIMEOUT_S", 30.0)
    cfg = CFG.replace("orchestrator: { kind: claude, model: opus }", f"orchestrator: {{ kind: claude, permission: {permission} }}")
    ctx = make_ctx(make_project(tmp_path, cfg, name="projO"))
    m = ctx.cfg.member("x-orch")
    assert m.permission == permission and ua.pre_wanted(m)
    for command in ("hctrl _prompt-hook x-orch", "echo '{}' | hctrl _prompt-hook x-orch",
                    "herdr pane send-text p1 'h0001 실행'", "herdr agent prompt x-orch 'q0001 1번'"):
        data = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(ctx.project.root)})
        out = ua.orch_hook(ctx, m.name, "pre", data) if m.guarded_orch else ua.safety_hook(ctx, m.name, data)
        assert out and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny", command
