"""restart of an agent herdr reports as `blocked`: allowed only for opencode with certainly nothing open."""
import pytest

from herdr_ctl.watch import restart
from test_llm_blocked import make, typed
from test_ocadapter import fake_opencode  # noqa: F401

FOOTER = "  tab agents  ctrl+p commands\n"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("HC_STALE_BLOCKED_S", "0.2")


def blocked(tmp_path, monkeypatch, fake_opencode, screen=FOOTER):
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    old = ctx.h.agents["o1"]
    old.status = "blocked"
    ctx.h._pane(old.pane_id).output = screen
    ctx.h.on_prompt["o1"] = lambda a, text: ctx.h.kill_agent(a.name) if text == "/exit" else None
    return ctx, old


def test_nothing_open_is_restarted_by_typing_exit(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, old = blocked(tmp_path, monkeypatch, fake_opencode)
    assert "재시작 완료" in restart(ctx, "o1", handoff=False)
    assert [c[2] for c in typed(ctx)] == ["/exit"] and ctx.h.agents["o1"] is not old


@pytest.mark.parametrize("screen", ["Allow once   Allow always   Reject\n", "화면을 알 수 없음\n"])
def test_an_open_or_uncertain_block_is_refused(tmp_path, monkeypatch, fake_opencode, screen):  # noqa: F811
    ctx, old = blocked(tmp_path, monkeypatch, fake_opencode, screen)
    with pytest.raises(RuntimeError, match="승인 대기"):
        restart(ctx, "o1", handoff=False)
    assert ctx.h.agents["o1"] is old and not typed(ctx)


def test_a_handoff_cannot_be_asked_of_a_stuck_agent(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, old = blocked(tmp_path, monkeypatch, fake_opencode)
    with pytest.raises(RuntimeError, match="--no-handoff"):
        restart(ctx, "o1")
    assert ctx.h.agents["o1"] is old and not typed(ctx)


def test_a_claude_agent_that_is_blocked_is_still_refused(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _ = make(tmp_path, monkeypatch, fake_opencode, 1, "off")
    name = next(n for n in ctx.h.agents if ctx.cfg.member(n) and ctx.cfg.member(n).kind == "claude")
    ctx.h.agents[name].status = "blocked"
    ctx.h._pane(ctx.h.agents[name].pane_id).output = FOOTER
    with pytest.raises(RuntimeError, match="승인 대기"):
        restart(ctx, name, handoff=False)
