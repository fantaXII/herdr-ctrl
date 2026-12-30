"""claude's PreToolUse hook (docs/hctrl_nonstop.md §3.4.3): where it is installed, what `_safety-hook` refuses, and the
pre-filter with the `sh` line around it (run for real, with a stand-in for hctrl's judgement)."""
import json
import shutil
import subprocess
import sys
import zipapp
from pathlib import Path

import pytest
from conftest import make_ctx, make_project
from herdr_ctl import explicit, hold, safety, statusline
from herdr_ctl import unattended as ua
from herdr_ctl.up import fingerprint

CFG = """
session: projH
deploy_commands: ["make ship"]
tabs:
  X:
    orchestrator: { kind: claude, model: opus }
    agents:
      c1: { kind: claude, model: sonnet }
      c2: { kind: claude, model: sonnet, permission: ask }
      c3: { kind: claude, model: sonnet, permission: bypass, fallback_model: haiku }
  Y:
    orchestrator: none
    agents:
      y1: { kind: claude, model: sonnet, permission: auto }
      y2: { kind: claude, model: sonnet, permission: ask }
  Z:
    orchestrator: { kind: claude, model: opus }
    shells:
      sh1: {}
"""


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, "GIT_TIMEOUT_S", 30.0)  # a loaded machine must not turn a git call into "unsure"
    monkeypatch.setattr(explicit, "READ_LIMIT_S", 30.0)
    ctx = make_ctx(make_project(tmp_path, CFG, name="projH"))
    root = ctx.project.root

    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    git("init", "-q")
    (root / "a.txt").write_text("a\n")
    git("add", "a.txt")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return ctx


def settings_of(ctx, name):
    m = ctx.cfg.member(name)
    path = ua.build_claude_settings(ctx, ctx.cfg.tab(m.tab), m)
    return None if path is None else json.loads(path.read_text())


# ------------------------------------------------------------------ settings
RAN = ("PostToolUse", "PostToolUseFailure")  # beside a claude orchestrator (relay.py)
@pytest.mark.parametrize("name, events, asks", [
    ("c1", {"PermissionRequest", "PreToolUse", *RAN}, False),
    ("c2", {"PermissionRequest", *RAN}, False),  # ask: the user's to approve; the unattended hook is unchanged
    ("c3", {"PermissionRequest", "PreToolUse", *RAN}, False),
    ("y1", {"PreToolUse"}, False),
    ("x-orch", {"PermissionRequest", "PreToolUse", "UserPromptSubmit"}, True),  # readonly: both, by its own command (test_orch_guard.py)
])
def test_which_hooks_an_agent_gets(ctx, name, events, asks):
    data = settings_of(ctx, name)
    assert set(data["hooks"]) == events
    assert (data.get("permissions") == {"ask": ua.ASK_RULES + ua.FILE_ASK_RULES}) is asks
    assert ("pre" in fingerprint(ctx.project, ctx.cfg.member(name))) is ("PreToolUse" in events)


def test_an_ask_agent_without_an_orchestrator_gets_no_settings(ctx):
    assert settings_of(ctx, "y2") is None


def test_the_statusline_and_fallback_keys_sit_beside_the_hooks(ctx):
    m = ctx.cfg.member("c3")
    path = ua.build_claude_settings(ctx, ctx.cfg.tab("X"), m)
    data = json.loads(statusline.claude_settings(ctx, m, path, None).read_text())
    assert {"hooks", "statusLine", "fallbackModel"} <= set(data)
    assert set(data["hooks"]) == {"PermissionRequest", "PreToolUse", *RAN}
    [pre] = data["hooks"]["PreToolUse"]
    assert pre["matcher"] == safety.CLAUDE_TOOLS and pre["hooks"][0]["timeout"] == ua.PRE_HOOK_TIMEOUT_S
    assert ua.PRE_LIMIT_S < ua.PRE_OUTER_S < ua.PRE_HOOK_TIMEOUT_S


def test_the_filters_files_are_written_and_rewritten_only_when_they_differ(ctx):
    settings_of(ctx, "c1")
    d = ctx.project.secure_dir / "safety"
    assert "make ship" in json.loads((d / "deploy_commands.json").read_text())
    assert (d / "prefilter.py").read_bytes() == Path(explicit.__file__).with_name("prefilter.py").read_bytes()
    before = {p.name: p.stat().st_mtime_ns for p in d.iterdir()}
    explicit.write_deploy_commands(ctx.project, ctx.cfg.deploy_commands)
    assert {p.name: p.stat().st_mtime_ns for p in d.iterdir()} == before
    explicit.write_deploy_commands(ctx.project, ["fly deploy"])
    assert "fly.*deploy" in json.loads((d / "candidates.json").read_text())


# ------------------------------------------------------------------ judgement
def hook(ctx, agent, tool, **given):
    payload = {"cwd": str(ctx.project.root), "tool_name": tool, "tool_input": given}
    out = ua.safety_hook(ctx, agent, json.dumps(payload))
    if not out:
        return None
    decided = json.loads(out)["hookSpecificOutput"]
    assert decided["hookEventName"] == "PreToolUse" and decided["permissionDecision"] == "deny"  # never "allow"
    return decided["permissionDecisionReason"]


def test_a_workers_push_is_held_and_harmless_calls_print_nothing(ctx):
    reason = hook(ctx, "c1", "Bash", command="git push origin main")
    assert "[hctrl 보류]" in reason and "h0001" in reason
    [item] = hold.items(ctx.project, "X")
    assert (item["agent"], item["command"], item["cwd"]) == ("c1", "git push origin main", str(ctx.project.root))
    for command in ("git status", "rm a.txt", "git log --grep=push", "echo hi"):
        assert hook(ctx, "c1", "Bash", command=command) is None


def test_protected_files(ctx):
    root = ctx.project.root
    assert "`.env`" in hook(ctx, "y1", "Read", file_path=str(root / ".env"))
    assert "`.env`" in hook(ctx, "x-orch", "Grep", pattern="KEY", path=str(root / ".env"))
    for tool in ("Write", "Edit", "MultiEdit"):
        assert hook(ctx, "c1", tool, file_path=str(root / ".herdr-flow/config.yaml"))
    assert hook(ctx, "c1", "NotebookEdit", notebook_path=str(root / ".claude/settings.json"))
    assert hook(ctx, "c1", "Read", file_path=str(root / ".herdr-flow/config.yaml")) is None
    assert hook(ctx, "c1", "Write", file_path=str(root / "a.txt")) is None
    assert hold.items(ctx.project) == []


@pytest.mark.parametrize("command", [
    "git push", "git reset --hard", "rm -rf .git", "make ship", "cd sub && git push origin main",
])
def test_an_orchestrator_with_workers_is_told_to_hand_it_over(ctx, command):
    assert "작업 agent" in hook(ctx, "x-orch", "Bash", command=command)
    assert hold.items(ctx.project) == []  # not its job: nothing to leave for the user


def test_an_orchestrator_without_workers_is_judged_as_a_worker(ctx):
    assert "h0001" in hook(ctx, "z-orch", "Bash", command="git push")
    assert hook(ctx, "z-orch", "Bash", command="rm a.txt") is None


@pytest.mark.parametrize("command", [
    'hctrl send c1 "push 전에 rm 대상과 .env 를 확인하고 git reset --hard 는 쓰지 마"',
    "hctrl send c1 'git push origin main 해줘'",
    "hctrl send c1 \"$(cat <<'EOF'\nrm -rf build 뒤에 npm publish, .env 확인\nEOF\n)\"",
    'hctrl run c1 "make ship 문서를 고쳐"', "hctrl wait j0001", "hctrl status", "hctrl diff c1",
    "hctrl verdict pass", 'hctrl task "push 기능 구현"', "git diff", "git status --short", "git log --oneline -5",
    "cat .herdr-flow/runs/j0001/step-1.md", "cat .herdr-flow/work/X/task.md",
])
def test_an_orchestrators_everyday_commands_pass(ctx, command):
    assert hook(ctx, "x-orch", "Bash", command=command) is None


def test_a_call_that_cannot_be_judged_raises(ctx):
    with pytest.raises(Exception):  # noqa: B017 - whatever it is, the filter blocks on it
        ua.safety_hook(ctx, "nobody", json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push"}}))


# ------------------------------------------------------------------ pre-filter and shell line
FAKE = """import sys, time
data = sys.stdin.read()
open(sys.argv[1], "a").write(data + "\\n")
mode = open(sys.argv[2]).read()
if mode == "fail":
    sys.exit(1)
if mode == "slow":
    time.sleep(20)
if mode == "deny":
    print('{"deny": true}')
"""


class Shell:
    def __init__(self, ctx, tmp_path, monkeypatch):
        self.ctx, self.tmp = ctx, tmp_path
        (tmp_path / "fake.py").write_text(FAKE)
        (tmp_path / "mode").write_text("ok")
        monkeypatch.setattr(ua, "self_cmd", lambda: [sys.executable, str(tmp_path / "fake.py"), str(tmp_path / "calls"),
                                                     str(tmp_path / "mode")])
        explicit.write_deploy_commands(ctx.project, ctx.cfg.deploy_commands)
        self.filter = explicit.prefilter_path(ctx.project)

    def run(self, command=None, mode="ok", tool="Bash", cwd="/work/herdr-ctrl", **given):
        (self.tmp / "mode").write_text(mode)
        payload = json.dumps({"session_id": "s", "cwd": cwd, "hook_event_name": "PreToolUse", "tool_name": tool,
                              "tool_input": given or {"command": command}}, separators=(",", ":"))
        line = ua.pre_hook_command(self.ctx, self.ctx.cfg.member("c1"))
        return subprocess.run(["sh", "-c", line], input=payload, capture_output=True, text=True, timeout=60)

    def calls(self):
        p = self.tmp / "calls"
        return p.read_text().splitlines() if p.exists() else []


@pytest.fixture
def shell(ctx, tmp_path, monkeypatch):
    return Shell(ctx, tmp_path, monkeypatch)


def test_a_call_without_a_candidate_does_not_reach_hctrl(shell):
    r = shell.run("ls -la && echo hi", mode="fail")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "") and shell.calls() == []
    r = shell.run(tool="Read", file_path="/work/herdr-ctrl/rm/push.py", mode="fail")  # only protected paths for files
    assert r.returncode == 0 and shell.calls() == []


def test_a_candidate_is_judged_and_the_answer_passed_on(shell):
    r = shell.run("git push", mode="deny")
    assert r.returncode == 0 and json.loads(r.stdout) == {"deny": True} and len(shell.calls()) == 1
    r = shell.run("git log --grep=push")
    assert (r.returncode, r.stdout) == (0, "")
    assert shell.run(tool="Write", file_path="/p/.claude/settings.json", content="x", mode="deny").stdout


@pytest.mark.parametrize("command", ["git push", "make ship"])  # the user's own deploy command too
def test_a_failed_or_slow_judgement_blocks(shell, monkeypatch, command):
    r = shell.run(command, mode="fail")
    assert r.returncode == 2 and "판정에 실패" in r.stderr
    monkeypatch.setattr(ua, "PRE_LIMIT_S", 0.5)
    r = shell.run(command, mode="slow")
    assert r.returncode == 2 and "제한 시간" in r.stderr and r.stdout == ""


@pytest.mark.parametrize("broken", ["missing", "raises", "hangs", "no interpreter"])
def test_without_a_working_filter_only_candidates_are_blocked(shell, monkeypatch, broken):
    if broken == "missing":
        shell.filter.unlink()
    elif broken == "raises":
        shell.filter.write_text("raise RuntimeError('x')\n")
    elif broken == "hangs":
        shell.filter.write_text("import time\ntime.sleep(20)\n")
        monkeypatch.setattr(ua, "PRE_OUTER_S", 1)
    else:
        monkeypatch.setattr(ua.sys, "executable", "/nonexistent/python3")
    r = shell.run("git push")
    assert r.returncode == 2 and "[hctrl 거절]" in r.stderr
    r = shell.run("echo hi", cwd="/work/push-rm")  # the folder's name is not part of the check
    assert (r.returncode, r.stdout) == (0, "")


def test_a_zipapp_install_copies_the_filter_to_a_real_file(tmp_path):
    src = Path(explicit.__file__).parent
    build = tmp_path / "build"
    shutil.copytree(src, build / "herdr_ctl", ignore=shutil.ignore_patterns("__pycache__"))
    pyz = tmp_path / "hctrl.pyz"
    zipapp.create_archive(build, pyz, main="herdr_ctl.cli:main")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path\n"
            "import herdr_ctl.project as P; P.STATE_HOME_OVERRIDE = Path(sys.argv[2])\n"
            "from herdr_ctl import explicit\n"
            "p = P.Project('z', Path(sys.argv[2]) / 'z'); explicit.write_deploy_commands(p)\n"
            "print(explicit.__file__); print(explicit.prefilter_path(p))\n")
    out = subprocess.run([sys.executable, "-c", code, str(pyz), str(tmp_path / "state")], capture_output=True, text=True,
                         check=True, cwd=tmp_path).stdout.split("\n")
    assert str(pyz) in out[0]  # it really ran from the archive
    assert Path(out[1]).read_bytes() == (src / "prefilter.py").read_bytes()
