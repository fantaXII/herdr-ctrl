"""A project whose dev-loop ends in the orchestrator's review, for the loop v0.2 tests (stage 2)."""
import subprocess

from conftest import make_ctx, make_project

from herdr_ctl import cli
from herdr_ctl.orchestrator import Actor
from herdr_ctl.up import up

CONFIG = """
session: projA
tabs:
  Dev:
    orchestrator: { kind: claude, model: opus, goal: "개발" }
    agents:
      coder: { kind: claude, model: sonnet }
      tester: { kind: claude, model: sonnet }
    shells:
      build: {}
  Other:
    orchestrator: { kind: claude, model: opus, goal: "다른 일" }
    agents:
      solo: { kind: claude, model: sonnet }
flows:
  dev-loop:
    tab: Dev
    steps:
      - { agent: coder, prompt: "구현" }
      - { agent: tester, fail_to: coder, prompt: "테스트" }
      - { agent: dev-orch, fail_to: coder, prompt: "검토" }
"""
USER, ORCH, WORKER = Actor("user"), Actor("orch", "dev-orch", "Dev"), Actor("agent", "coder", "Dev")
TASK = "## 목표\n- 로그인\n\n## 완료 기준\n- 테스트 통과\n"


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=True).stdout


def review_ctx(tmp_path, monkeypatch, config=CONFIG, repo=None):
    """`repo(root)` prepares the git repository before the session is brought up. No worker ever runs a started loop."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    project = make_project(tmp_path, config)
    if repo:
        repo(project.root)
    ctx = make_ctx(project)
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    task = project.root / ".herdr-flow" / "work" / "Dev" / "task.md"
    task.parent.mkdir(parents=True, exist_ok=True)
    task.write_text(TASK)
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: ctx)
    monkeypatch.setattr(cli, "resolve_project", lambda arg: ctx.project)
    monkeypatch.setattr(cli, "_finish", lambda ctx, rec, detach: 0)
    monkeypatch.setattr(cli, "tty", lambda: False)
    return ctx


def runner_of(monkeypatch, capsys):
    def run(*argv, actor=USER):
        monkeypatch.setattr(cli, "current_actor", lambda ctx: actor)
        capsys.readouterr()
        code = cli.main(list(argv))
        got = capsys.readouterr()
        return code, got.out, got.err
    return run
