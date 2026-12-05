"""Restart while claude's exit hooks (SessionEnd: node/MainThread, sh, python ...) are still running: they are waited for
without Ctrl+C; a CLI that simply does not leave still gets the Ctrl+C burst; giving up names the likely cause."""
import pytest

import herdr_ctl.watch as W
from herdr_ctl import cli
from herdr_ctl.watch import restart
from test_tabops import live  # noqa: F401


class Clock:
    """Replaces watch's `time`: sleeping advances a fake clock, so a 20 s wait costs nothing."""

    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s


def slow_exit(ctx, monkeypatch, name, *, leaves_after, hooks=("MainThread",)):
    """/exit on `name`: claude stays in the foreground with `hooks` beside it until `leaves_after` seconds passed, then the
    shell is back. Returns the clock."""
    clock = Clock()
    monkeypatch.setattr(W, "time", clock)
    h = ctx.h
    state = {"sent_at": None}
    pane = ctx.state.member(name)["pane_id"]

    def on_prompt(agent, text):
        if text == "/exit":
            state["sent_at"] = clock.t
        return "idle"
    h.on_prompt[name] = on_prompt

    def gone():
        return state["sent_at"] is not None and clock.t - state["sent_at"] >= leaves_after

    def shell_idle(pane_id):
        if pane_id != pane:
            return True
        if gone():
            h.agents.pop(name, None)
            return True
        return False

    def foreground(pane_id):
        if pane_id == pane and state["sent_at"] is not None and not gone():
            return ["claude", *hooks]
        return []
    monkeypatch.setattr(h, "pane_shell_idle", shell_idle)
    monkeypatch.setattr(h, "pane_foreground_names", foreground)
    return clock, pane


def ctrl_c(ctx, pane):
    return [c for c in ctx.h.calls if c[0] == "pane_send_keys" and c[1] == pane]


def test_exit_hooks_that_take_20_seconds_are_waited_for_without_ctrl_c(live, monkeypatch):  # noqa: F811
    clock, pane = slow_exit(live, monkeypatch, "x1", leaves_after=20)
    msg = restart(live, "x1", handoff=False)
    assert "재시작 완료" in msg and "x1" in live.h.agents
    assert ctrl_c(live, pane) == [] and 20 <= clock.t - 1000 < 40


def test_a_cli_alone_that_does_not_leave_still_gets_ctrl_c(live, monkeypatch):  # noqa: F811
    clock, pane = slow_exit(live, monkeypatch, "x1", leaves_after=10_000, hooks=())
    with pytest.raises(RuntimeError, match="쉘 프롬프트로 돌아오지 않았습니다") as e:
        restart(live, "x1", handoff=False)
    assert len(ctrl_c(live, pane)) >= 2  # the old behaviour: bursts after the first 15 s
    assert 15 <= clock.t - 1000 < 40 and "훅" not in str(e.value) and "claude 실행 중" in str(e.value)


def test_giving_up_after_the_hook_limit_names_the_likely_cause(live, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_EXIT_HOOK_WAIT_S", "45")
    clock, pane = slow_exit(live, monkeypatch, "x1", leaves_after=10_000, hooks=("MainThread", "sh"))
    with pytest.raises(RuntimeError) as e:
        restart(live, "x1", handoff=False)
    assert "(claude 종료 훅 실행 중일 수 있습니다: claude, MainThread, sh)" in str(e.value)
    assert clock.t - 1000 >= 15 + 45  # waited the whole limit before the Ctrl+C burst


def test_hook_wait_limit_can_be_shortened_by_environment(live, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_EXIT_HOOK_WAIT_S", "5")
    clock, pane = slow_exit(live, monkeypatch, "x1", leaves_after=60)  # would leave after 60 s: too late for a 5 s limit
    with pytest.raises(RuntimeError, match="종료 훅"):
        restart(live, "x1", handoff=False)
    assert ctrl_c(live, pane)


# ------------------------------------------------------------- restart --tab: exit code and hc.log
@pytest.fixture
def cli_live(live, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "make_herdr", lambda session: live.h)
    return live


def hc_log(ctx):
    return W.log_path(ctx.project).read_text()


def test_tab_restart_with_a_failed_agent_exits_1_and_logs_the_result_lines(cli_live, capsys):
    code = cli.main(["--project", str(cli_live.project.root), "restart", "--tab", "X", "--fresh"])  # no handoff file ever comes
    out = capsys.readouterr().out
    assert code == 1 and "✘" in out and "인수인계" in out
    log = hc_log(cli_live)
    assert all(line in log for line in out.splitlines() if line.strip())


def test_tab_restart_without_failures_exits_0_and_logs(cli_live, capsys):
    code = cli.main(["--project", str(cli_live.project.root), "restart", "--tab", "X", "--no-handoff"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "재시작 완료" in hc_log(cli_live)


def test_single_agent_restart_failure_is_not_zero(cli_live, capsys):
    assert cli.main(["--project", str(cli_live.project.root), "restart", "x1", "--fresh"]) == 1
    assert "인수인계" in capsys.readouterr().err


def test_hook_gone_while_claude_stays_switches_to_ctrl_c_early(live, monkeypatch):  # noqa: F811
    """The hook finishes after 20 s but claude keeps the foreground: no point waiting the full limit, Ctrl+C follows."""
    clock, pane = slow_exit(live, monkeypatch, "x1", leaves_after=10_000)
    start = clock.t
    monkeypatch.setattr(live.h, "pane_foreground_names",
                        lambda pid: ["claude"] if pid == pane and clock.t - start >= 20 else (
                            ["claude", "MainThread"] if pid == pane else []))
    with pytest.raises(RuntimeError):
        restart(live, "x1", handoff=False)
    assert ctrl_c(live, pane)
    assert clock.t - start < 15 + 45  # gave up on the hook wait once the hook was gone
