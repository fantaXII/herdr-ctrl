"""A start that fails is recorded and exits non-zero; a new pane's shell is waited for; agy's first-screen notice is closed
before the first prompt (herdr 0.9.5 / agy 1.5.30 measured in r0012)."""
import textwrap

import pytest

from conftest import make_ctx, make_project
from herdr_ctl import cli
from herdr_ctl.herdr import HerdrError
from herdr_ctl.up import up
from herdr_ctl import agy

CFG = textwrap.dedent("""\
    session: s
    tabs:
      T:
        orchestrator: none
        agents:
          a1: { kind: agy, permission: auto }
""")

NOTICE = """\
 ┃ Auto is now the default agent mode
 ┃ Press Shift+Tab to switch agent modes, or change Agent Mode in /config.
 ┃ esc to dismiss
""" + "─" * 100 + "\n> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n" + "─" * 100 + "\nfooter\n"


@pytest.fixture
def ctx(tmp_path):
    return make_ctx(make_project(tmp_path, CFG, name="sfP"))


def a1(ctx):
    return ctx.cfg.member("a1")


def log_text(ctx):
    from herdr_ctl.watch import log_path
    p = log_path(ctx.project)
    return p.read_text() if p.exists() else ""


# ------------------------------------------------------------------ 1. failures are recorded, exit code 1
def test_start_failure_is_recorded_in_state_log_and_report(ctx, monkeypatch):
    def boom(*a, **k):
        raise HerdrError("agent_start_failed", "kaput")
    monkeypatch.setattr(ctx.h, "agent_start", boom)
    rep = up(ctx, start_watch=False)
    assert rep.failed == ["a1"] and "시작 실패" in rep.attention["a1"]
    assert "kaput" in ctx.state["attention"]["a1"]
    assert "agent a1: 시작 실패" in log_text(ctx)
    assert any("⚠ a1" in ln for ln in rep.lines())  # still shown


def test_foreign_program_in_the_pane_is_a_failure(ctx, monkeypatch):
    up(ctx, start_watch=False)
    ctx.h.pane_close  # (the first up started the agent; take it away and keep the pane busy)
    pane = ctx.state.member("a1")["pane_id"]
    ctx.h.agents.pop("a1")
    monkeypatch.setattr(ctx.h, "pane_shell_idle", lambda p: False)
    rep = up(ctx, start_watch=False)
    assert rep.failed == ["a1"] and "다른 프로그램" in ctx.state["attention"]["a1"]
    assert "다른 프로그램" in log_text(ctx) and pane


def test_blocked_start_is_not_a_failure(ctx, monkeypatch):
    ctx.h.start_status["a1"] = "blocked"
    monkeypatch.setattr(ctx.h, "pane_read", lambda *a, **k: "Some other question?")
    rep = up(ctx, start_watch=False)
    assert rep.attention["a1"] and rep.failed == []


def test_cmd_up_exit_code(ctx, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: ctx)
    monkeypatch.setattr(cli, "guard", lambda *a, **k: None)
    monkeypatch.setattr(ctx.h, "session_running", lambda s: True, raising=False)
    real = ctx.h.agent_start

    def boom(*a, **k):
        raise HerdrError("agent_start_failed", "kaput")
    monkeypatch.setattr(ctx.h, "agent_start", boom)
    assert cli.main(["up", "--no-watch"]) == 1
    assert "⚠ a1" in capsys.readouterr().out
    monkeypatch.setattr(ctx.h, "agent_start", real)
    assert cli.main(["up", "--no-watch"]) == 0


def test_tab_reopen_exit_code(ctx, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: ctx)
    monkeypatch.setattr(cli, "guard", lambda *a, **k: None)
    def boom(*a, **k):
        raise HerdrError("agent_start_failed", "kaput")
    monkeypatch.setattr(ctx.h, "agent_start", boom)
    assert cli.main(["tab", "reopen", "T", "--fresh"]) == 1
    assert "⚠ a1" in capsys.readouterr().out


def test_tab_reopen_blocked_exits_0(ctx, monkeypatch):
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: ctx)
    monkeypatch.setattr(cli, "guard", lambda *a, **k: None)
    ctx.h.start_status["a1"] = "blocked"
    monkeypatch.setattr(ctx.h, "pane_read", lambda *a, **k: "Some other question?")
    assert cli.main(["tab", "reopen", "T", "--fresh"]) == 0


# ------------------------------------------------------------------ 2. the shell is waited for, "not an available shell" is retried
def test_busy_shell_error_is_retried_until_it_starts(ctx, monkeypatch):
    monkeypatch.setenv("HC_SHELL_READY_S", "15")
    ctx.h.busy_starts = {"a1": 2}
    rep = up(ctx, start_watch=False)
    assert rep.failed == [] and "a1" in ctx.h.agents
    assert [c for c in ctx.h.calls if c[0] == "agent_start_busy"] == [("agent_start_busy", "a1")] * 2


def test_busy_shell_error_past_the_deadline_fails(ctx, monkeypatch):
    monkeypatch.setenv("HC_SHELL_READY_S", "0.5")
    ctx.h.busy_starts = {"a1": 10_000}
    rep = up(ctx, start_watch=False)
    assert rep.failed == ["a1"] and "agent_pane_busy" in ctx.state["attention"]["a1"]
    assert "a1" not in ctx.h.agents


def test_other_start_errors_are_not_retried(ctx, monkeypatch):
    monkeypatch.setenv("HC_SHELL_READY_S", "5")
    n = []

    def boom(*a, **k):
        n.append(1)
        raise HerdrError("agent_start_failed", "kaput")
    monkeypatch.setattr(ctx.h, "agent_start", boom)
    up(ctx, start_watch=False)
    assert len(n) == 1


def test_start_waits_for_the_shell_to_become_idle(ctx, monkeypatch):
    monkeypatch.setenv("HC_SHELL_READY_S", "5")
    real = ctx.h.pane_shell_idle
    seen = {"n": 0}

    def idle(pane):
        seen["n"] += 1
        return seen["n"] > 3 and real(pane)
    monkeypatch.setattr(ctx.h, "pane_shell_idle", idle)
    rep = up(ctx, start_watch=False)
    assert rep.failed == [] and "a1" in ctx.h.agents and seen["n"] > 3


def test_shell_never_ready_is_a_failure_without_calling_agent_start(ctx, monkeypatch):
    monkeypatch.setenv("HC_SHELL_READY_S", "0.5")
    up(ctx, start_watch=False)
    ctx.h.agents.pop("a1")
    ctx.h.calls.clear()
    monkeypatch.setattr(ctx.h, "pane_shell_idle", lambda p: False)
    from herdr_ctl.up import start_agent
    why = start_agent(ctx, a1(ctx), ctx.state.member("a1")["pane_id"])
    assert why.startswith("시작 실패") and "셸" in why
    assert not [c for c in ctx.h.calls if c[0] == "agent_start"]


# ------------------------------------------------------------------ 3. agy notice
def test_notice_detector():
    assert agy.dismissable_notice(NOTICE)
    assert not agy.dismissable_notice("> hello\n" + "─" * 30 + "\n")
    assert not agy.dismissable_notice("")


def test_first_prompt_waits_for_the_notice_to_be_dismissed(ctx, monkeypatch):
    h = ctx.h
    screen = {"text": NOTICE}
    monkeypatch.setattr(h, "pane_read", lambda *a, **k: screen["text"])
    real_keys = h.pane_send_keys

    def keys(pane, *k):
        real_keys(pane, *k)
        if "Escape" in k:
            screen["text"] = "> \n"
    monkeypatch.setattr(h, "pane_send_keys", keys)
    order = []
    real_prompt = h.agent_prompt
    monkeypatch.setattr(h, "agent_prompt", lambda *a, **k: (order.append(("prompt", screen["text"])), real_prompt(*a, **k))[1])
    rep = up(ctx, start_watch=False)
    assert rep.failed == []
    assert ("pane_send_keys", ctx.state.member("a1")["pane_id"], ("Escape",)) in h.calls
    assert order and agy.dismissable_notice(order[0][1]) is False  # the prompt went out after the notice was gone
    assert h.agents["a1"].prompts


def test_unsent_prompt_gets_one_more_enter(ctx, monkeypatch):
    h = ctx.h
    box = "─" * 100 + "\n> [hctrl] /tmp/pytest-of-x/briefs/a1.md 파일을 읽고\n" + "─" * 100 + "\nfooter\n"
    monkeypatch.setattr(h, "pane_read", lambda *a, **k: box)
    up(ctx, start_watch=False)
    pane = ctx.state.member("a1")["pane_id"]
    assert ("pane_send_keys", pane, ("Enter",)) in h.calls


def test_sent_prompt_gets_no_extra_enter(ctx, monkeypatch):
    up(ctx, start_watch=False)
    pane = ctx.state.member("a1")["pane_id"]
    assert ("pane_send_keys", pane, ("Enter",)) not in ctx.h.calls
    assert ("pane_send_keys", pane, ("Escape",)) not in ctx.h.calls


def test_unsent_prompt_cut_and_wrapped_in_the_box_gets_one_more_enter(ctx, monkeypatch):
    """The screen of the r0012 incident: the box shows the end of the path (the start is cut) and wraps the rest."""
    h = ctx.h
    box = ("─" * 100 + "\n> BackEnd/herdr-ctrl/.herdr-flow/var/briefs/tester-.md\n"
           "파일을 읽고 그 역할과 규칙을 따르세요. 확인했으면\n'준비됨'이라고만 답하세요.\n" + "─" * 100 + "\nfooter\n")
    monkeypatch.setattr(h, "pane_read", lambda *a, **k: box)
    up(ctx, start_watch=False)
    pane = ctx.state.member("a1")["pane_id"]
    assert [c for c in h.calls if c == ("pane_send_keys", pane, ("Enter",))] == [("pane_send_keys", pane, ("Enter",))]
