"""hctrl never types into an input box that holds unsent text: the two would be sent as one instruction (opencode 2.x puts
the instruction the user stopped with Esc back in its box)."""
import pytest
from test_watch_roles import live  # noqa: F401

from herdr_ctl.orchestrator import ask
from herdr_ctl.orchresume import draft_in_pane, input_has_text, without_dim
from herdr_ctl.runner import create_job, execute
from herdr_ctl.watch import notify_role, restart

BORDER = "─" * 30
EMPTY = f"{BORDER}\n❯ \n{BORDER}\n"
DRAFT = f"{BORDER}\n❯ 멈춘 지시\n{BORDER}\n"
FOLDED = f"{BORDER}\n❯ [Pasted text #1 +3 lines]\n{BORDER}\n"  # cannot be read whole: left alone and refused
ORCH = "x-orch"


def show(ctx, name, screen):
    ctx.h._pane(ctx.h.agents[name].pane_id).output = screen


def quits_on_exit(ctx, name):
    ctx.h.on_prompt[name] = lambda a, text: ctx.h.kill_agent(a.name) if text == "/exit" else None


def prompts(ctx, name):
    return [c[2] for c in ctx.h.calls if c[0] == "agent_prompt" and c[1] == name]


def test_the_orchestrator_is_not_told_over_a_draft(live):  # noqa: F811
    show(live, ORCH, DRAFT)
    before = len(prompts(live, ORCH))
    quits_on_exit(live, "x1")
    restart(live, "x1", handoff=False)
    assert len(prompts(live, ORCH)) == before
    assert any("전달 못 함" in title and "x1" in body for title, body in live.h.notifications)


def test_the_orchestrator_is_told_when_its_box_is_empty(live):  # noqa: F811
    show(live, ORCH, EMPTY)
    quits_on_exit(live, "x1")
    restart(live, "x1", handoff=False)
    assert "x1" in prompts(live, ORCH)[-1]


def test_a_role_change_is_not_typed_over_a_draft(live):  # noqa: F811
    show(live, "x1", DRAFT)
    before = prompts(live, "x1")
    with pytest.raises(RuntimeError, match="보내지 않은 글"):
        notify_role(live, "x1")
    assert prompts(live, "x1") == before and live.h.notifications


def test_ask_is_refused_over_a_draft(live):  # noqa: F811
    show(live, ORCH, DRAFT)
    before = prompts(live, ORCH)
    with pytest.raises(RuntimeError, match="보내지 않은 글"):
        ask(live, "X", "새 지시")
    assert prompts(live, ORCH) == before


def test_restart_quits_with_ctrl_c_instead_of_typing_exit_after_a_draft(live):  # noqa: F811
    old = live.h.agents["x1"]
    show(live, "x1", DRAFT)
    send = live.h.pane_send_keys

    def ctrl_c_quits(pane_id, *keys):
        send(pane_id, *keys)
        if "ctrl+c" in keys:
            live.h.kill_agent("x1")

    live.h.pane_send_keys = ctrl_c_quits
    assert "재시작 완료" in restart(live, "x1", handoff=False)
    assert "/exit" not in prompts(live, "x1") and live.h.agents["x1"] is not old

# What herdr 0.9.5 `pane read --format ansi` shows of claude 2.1.339's input box (measured).
GREY = "\x1b[0m\x1b[38;2;136;136;136m" + "─" * 30 + "\x1b[0m\r\n"
SUGGESTION = GREY + "❯\xa0\x1b[0m\x1b[2mwrite a test for it\x1b[0m\r\n" + GREY
PLACEHOLDER = GREY + '❯\xa0\x1b[0m\x1b[2mTry "fix typecheck errors"\x1b[0m\r\n' + GREY
TYPED = GREY + "❯\xa0write a te\r\n" + GREY


@pytest.mark.parametrize("screen,draft", [(SUGGESTION, False), (PLACEHOLDER, False), (TYPED, True)])
def test_claude_dim_text_is_no_draft(screen, draft):
    assert input_has_text("claude", screen) is draft


def test_a_colour_argument_is_not_the_dim_attribute():
    assert without_dim("\x1b[38;2;2;2;2ma\x1b[48;5;2mb\x1b[2mc\x1b[22md\x1b[1;2me\x1b[mf") == "abdf"


def test_a_claude_pane_is_read_with_its_attributes(live):  # noqa: F811
    show(live, ORCH, SUGGESTION)
    pane = live.h.agents[ORCH].pane_id
    assert not draft_in_pane(live.h, pane, "claude") and input_has_text("claude", live.h.pane_read(pane, source="visible"))
    before = len(prompts(live, ORCH))
    ask(live, "X", "새 지시")
    assert len(prompts(live, ORCH)) == before + 1


def test_a_handoff_is_not_asked_over_a_draft(live):  # noqa: F811
    old = live.h.agents["x1"]
    show(live, "x1", FOLDED)
    with pytest.raises(RuntimeError, match="인수인계를 요청하지 않았습니다"):
        restart(live, "x1", handoff=True, resume=False)
    assert live.h.agents["x1"] is old and not any("인수인계" in p for p in prompts(live, "x1"))


def test_a_job_is_not_typed_over_a_draft(live):  # noqa: F811
    show(live, "x1", DRAFT)
    before = prompts(live, "x1")
    rec = execute(live, create_job(live.project, "x1", "새 작업", 10))
    assert rec["status"] == "failed" and "보내지 않은 글" in rec["steps"][0]["error"] and "--resend" in rec["steps"][0]["error"]
    assert prompts(live, "x1") == before


# ------------------------------------------------ a notice that is only just being sent
def _quick_recheck(monkeypatch):
    import herdr_ctl.watch as W
    monkeypatch.setattr(W, "_sleep", lambda s: None)


def test_a_draft_that_is_sent_a_moment_later_does_not_stop_the_handoff(live, monkeypatch):  # noqa: F811
    from pathlib import Path

    from herdr_ctl.watch import collect_handoff
    _quick_recheck(monkeypatch)
    show(live, "x1", DRAFT)
    real = live.h.pane_read
    reads = []

    def pane_read(pane, **k):
        reads.append(1)
        if len(reads) == 3:  # it was sent in the meantime
            show(live, "x1", EMPTY)
        return real(pane, **k)
    live.h.pane_read = pane_read
    live.h.on_prompt["x1"] = lambda a, t: Path(t.rsplit(": ", 1)[1].strip()).write_text("진행") and None
    assert collect_handoff(live, "x1", timeout_s=10).read_text() == "진행"


def test_a_draft_that_stays_still_refuses_the_handoff_and_stays(live, monkeypatch):  # noqa: F811
    from herdr_ctl.watch import collect_handoff
    _quick_recheck(monkeypatch)
    show(live, "x1", FOLDED)
    before = prompts(live, "x1")
    with pytest.raises(RuntimeError, match="보내지 않은 글이 있어 인수인계를 요청하지 않았습니다"):
        collect_handoff(live, "x1", timeout_s=10)
    assert prompts(live, "x1") == before and live.h._pane(live.h.agents["x1"].pane_id).output == FOLDED
    assert not any(c[0] == "pane_send_text" for c in live.h.calls)


def test_a_draft_gone_while_the_agent_works_waits_until_it_is_ready(live, monkeypatch):  # noqa: F811
    from pathlib import Path

    from herdr_ctl.watch import collect_handoff
    _quick_recheck(monkeypatch)
    show(live, "x1", DRAFT)
    a = live.h.agents["x1"]
    real = live.h.pane_read
    n = []

    def pane_read(pane, **k):
        n.append(1)
        if len(n) == 2:
            show(live, "x1", EMPTY)
            a.status = "working"  # the sent notice started its turn
        return real(pane, **k)
    live.h.pane_read = pane_read
    live.h.on_prompt["x1"] = lambda a_, t: Path(t.rsplit(": ", 1)[1].strip()).write_text("ok") and None
    assert collect_handoff(live, "x1", timeout_s=10).read_text() == "ok"
    assert a.status in ("idle", "done")


def test_a_draft_gone_then_the_agent_blocks_for_approval_refuses_the_handoff(live, monkeypatch):  # noqa: F811
    from herdr_ctl.watch import collect_handoff
    _quick_recheck(monkeypatch)
    show(live, "x1", DRAFT)
    a = live.h.agents["x1"]
    real = live.h.pane_read
    n = []

    def pane_read(pane, **k):
        n.append(1)
        if len(n) == 2:
            show(live, "x1", EMPTY)
            a.status = "working"
        return real(pane, **k)

    def agent_wait(target, until=None, timeout_ms=None):
        a.status = "blocked"  # the sent notice turned into a turn that asks for approval
        return {"agent": {"agent_status": "blocked"}}
    live.h.pane_read = pane_read
    live.h.agent_wait = agent_wait
    before = prompts(live, "x1")
    with pytest.raises(RuntimeError, match="승인 대기 중"):
        collect_handoff(live, "x1", timeout_s=10)
    assert prompts(live, "x1") == before  # no handoff request was typed


def test_a_new_draft_appearing_while_the_agent_works_refuses_the_handoff(live, monkeypatch):  # noqa: F811
    from herdr_ctl.watch import collect_handoff
    _quick_recheck(monkeypatch)
    show(live, "x1", DRAFT)
    a = live.h.agents["x1"]
    real = live.h.pane_read
    n = []

    def pane_read(pane, **k):
        n.append(1)
        if len(n) == 2:
            show(live, "x1", EMPTY)
            a.status = "working"
        return real(pane, **k)

    def agent_wait(target, until=None, timeout_ms=None):
        show(live, "x1", FOLDED)  # the user typed something new while the turn ran
        return {"agent": {"agent_status": "idle"}}
    live.h.pane_read = pane_read
    live.h.agent_wait = agent_wait
    before = prompts(live, "x1")
    with pytest.raises(RuntimeError, match="보내지 않은 글이 있어 인수인계를 요청하지 않았습니다"):
        collect_handoff(live, "x1", timeout_s=10)
    assert prompts(live, "x1") == before
