"""A failed "apply change" must not vanish: collect_handoff keeps waiting after a prompt error, and the
failure is kept in pending_changes.json, hc.log, `hctrl changes` and the settings UI."""
import json
from pathlib import Path

import pytest

from herdr_ctl import cli
from herdr_ctl import watch as W
from herdr_ctl.herdr import HerdrError
from herdr_ctl.up import up
from conftest import SAMPLE
from test_watch_roles import live, reload  # noqa: F401  (fixtures/helpers)

OPUS = SAMPLE.replace("model: sonnet", "model: opus")


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(W, "_sleep", lambda s: None)


def _hp(ctx):
    return (ctx.project.handoff_dir / "x1.md").resolve()


def _prompt_then_raise(ctx, code, write_after_polls=None):
    """agent_prompt types the prompt in (the agent starts writing the file) and then herdr reports `code`."""
    state = {"n": 0}

    def agent_prompt(target, text, wait=True, timeout_ms=None):
        state["path"] = Path(text.rsplit(": ", 1)[1].strip())
        if write_after_polls is None:
            state["path"].write_text("진행: 로그인")
        raise HerdrError(code, "prompt wait ended")
    ctx.h.agent_prompt = agent_prompt
    if write_after_polls is not None:
        real_list = ctx.h.agent_list

        def agent_list():
            state["n"] += 1
            if state["n"] == write_after_polls and "path" in state:
                state["path"].write_text("진행: 로그인")
            out = real_list()
            for a in out:  # the agent is busy writing until the file is there
                if a["name"] == "x1" and not state["path"].exists():
                    a["agent_status"] = "working"
            return out
        ctx.h.agent_list = agent_list
    return state


# ------------------------------------------------------------ collect_handoff
@pytest.mark.parametrize("code", ["timeout", "cli_failed", "error", "agent_blocked"])
def test_handoff_prompt_error_after_delivery_still_waits_for_the_file(live, no_sleep, code):
    _prompt_then_raise(live, code, write_after_polls=3)
    assert W.collect_handoff(live, "x1", timeout_s=100) == _hp(live)
    assert _hp(live).read_text().strip() == "진행: 로그인"


def test_handoff_file_already_there_after_a_prompt_error(live, no_sleep):
    _prompt_then_raise(live, "cli_failed")
    assert W.collect_handoff(live, "x1", timeout_s=100).read_text() == "진행: 로그인"


@pytest.mark.parametrize("code", sorted(W.PROMPT_NOT_DELIVERED))
def test_handoff_prompt_not_delivered_fails_at_once(live, no_sleep, monkeypatch, code):
    waited = []
    monkeypatch.setattr(W, "_await_handoff", lambda *a, **k: waited.append(1))

    def agent_prompt(*a, **k):
        raise HerdrError(code, "x")
    live.h.agent_prompt = agent_prompt
    with pytest.raises(RuntimeError, match="인수인계 요청 실패"):
        W.collect_handoff(live, "x1")
    assert waited == []


def test_handoff_wait_uses_only_the_time_left(live, no_sleep, monkeypatch):
    got = []
    monkeypatch.setattr(W, "_await_handoff", lambda ctx, n, p, t: got.append(t) or _hp(live).write_text("ok"))
    clock = iter([100.0, 130.0] + [130.0] * 20)
    monkeypatch.setattr(W, "_now", lambda: next(clock))

    def agent_prompt(*a, **k):
        raise HerdrError("timeout", "x")
    live.h.agent_prompt = agent_prompt
    W.collect_handoff(live, "x1", timeout_s=1800)
    assert got == [1770.0]


def test_handoff_prompt_error_and_no_file_reports_missing(live, no_sleep, monkeypatch):
    clock = iter(range(0, 100000))
    monkeypatch.setattr(W, "_now", lambda: float(next(clock)))

    def agent_prompt(*a, **k):
        raise HerdrError("cli_failed", "socket closed")
    live.h.agent_prompt = agent_prompt
    with pytest.raises(RuntimeError, match="인수인계 파일"):
        W.collect_handoff(live, "x1", timeout_s=1800)


# ------------------------------------------------------------ pending error field
def _change(name="x1"):
    return W.Change(name, "restart", "model 'sonnet' → 'opus' (재시작 필요)")


def test_error_is_saved_kept_and_dropped(live):
    p = live.project
    ch = _change()
    W.record_failure(p, ch, "인수인계 요청 실패")
    W.save_pending(p, [ch])
    saved = W.load_pending(p)
    assert saved[0]["error"] == "인수인계 요청 실패" and saved[0]["error_at"] > 0
    # the next detect/save: the same change is still pending, detect() knows nothing of the error
    W.save_pending(p, [_change()])
    assert W.load_pending(p)[0]["error"] == "인수인계 요청 실패"
    # same name but a different change: not the same failure
    W.save_pending(p, [W.Change("x1", "restart", "model 'sonnet' → 'haiku'")])
    assert W.load_pending(p)[0]["error"] is None
    # gone (applied) → gone from the file
    W.save_pending(p, [])
    assert W.load_pending(p) == []


def test_old_pending_files_without_error_fields_still_load(live):
    W.write_json(W.pending_path(live.project), [{"name": "x1", "type": "restart", "detail": "d"}])
    ch = W.with_errors(live.project, [W.Change("x1", "restart", "d")])
    assert ch[0].error is None


def test_watch_once_keeps_the_last_error(live):
    c2 = reload(live, OPUS)
    sig, changes, _ = W.watch_once(c2.project, c2.h, None)
    W.record_failure(c2.project, changes[0], "boom")
    W.save_pending(c2.project, changes)
    c2.project.config_path.write_text(c2.project.config_path.read_text() + "\n# touch\n")
    _, changes, _ = W.watch_once(c2.project, c2.h, sig)
    assert changes[0].error == "boom" and W.load_pending(c2.project)[0]["error"] == "boom"


def test_record_failure_writes_hc_log(live):
    W.record_failure(live.project, _change("tester4"), "승인 대기")
    assert "[hctrl] 변경 반영 실패: tester4 — 승인 대기" in W.log_path(live.project).read_text()


def test_error_line_format():
    assert W.error_line("이유", None) == "지난 반영 실패: 이유"
    import re
    assert re.fullmatch(r"지난 반영 실패 \(\d\d:\d\d\): 이유", W.error_line("이유", 1_700_000_000.0))


# ------------------------------------------------------------ hctrl changes
@pytest.fixture
def cli_env(live, monkeypatch):
    monkeypatch.setattr(cli, "make_herdr", lambda session: live.h)
    return live


def hctrl(ctx, *args):
    return cli.main(["--project", str(ctx.project.root), *args])


def test_hctrl_changes_records_shows_and_clears_the_failure(cli_env, capsys):
    ctx = reload(cli_env, OPUS)
    ctx.h.agents["x1"].status = "blocked"  # restart refuses: waiting for an approval
    assert hctrl(ctx, "changes", "--yes") == 0
    out = capsys.readouterr().out
    assert "✘" in out and "승인 대기" in out
    pend = W.load_pending(ctx.project)
    assert pend[0]["name"] == "x1" and "승인 대기" in pend[0]["error"] and pend[0]["error_at"]
    assert "변경 반영 실패: x1" in W.log_path(ctx.project).read_text()
    # listed later: the last failure is shown under the change
    assert hctrl(ctx, "changes", "--list") == 0
    out = capsys.readouterr().out
    assert "지난 반영 실패" in out and "승인 대기" in out
    assert "승인 대기" in W.load_pending(ctx.project)[0]["error"]  # kept
    # succeeds: the error goes with the change
    ctx.h.agents["x1"].status = "idle"
    ctx.h.on_prompt["x1"] = lambda a, t: (ctx.h.kill_agent(a.name) if t == "/exit" else None) or "idle"
    assert hctrl(ctx, "changes", "--yes", "--no-handoff") == 0
    assert W.load_pending(ctx.project) == []
