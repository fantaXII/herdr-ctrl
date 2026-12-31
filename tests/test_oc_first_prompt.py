"""A freshly started opencode reads no key for a while: the first instruction is neither lost nor sent twice."""
import pytest

from herdr_ctl import runner, up
from herdr_ctl.herdr import HerdrError

STATUS = "  ┃\n  ┃  Build · m1 fake\n  ╹" + "▀" * 40


def box(text: str) -> str:
    return f"\n  ┃\n  ┃  {text}\n  ┃\n{STATUS}\n"


class FakeTui:
    """opencode's pane: ignores keys for the first `deaf` of them; `eat_enter` Enters are lost."""

    def __init__(self, deaf=0, person="", status="idle", shown=True):
        self.deaf, self.box, self.status, self.shown = deaf, person, status, shown
        self.sent, self.keys, self.person_types_after_mark = [], [], ""

    def pane_read(self, pane_id, **kw):
        if not self.shown:
            return "$ opencode -m fake/m1\n"
        return box(self.box or 'Ask anything... "Fix broken tests"')

    def pane_send_text(self, pane_id, text):
        self.sent.append(text)
        if self.person_types_after_mark:
            self.box, self.person_types_after_mark = self.person_types_after_mark + text, ""
        elif self.deaf:
            self.deaf -= 1
        else:
            self.box += text

    def pane_send_keys(self, pane_id, *keys):
        self.keys.append(keys)
        for k in keys:
            if k == "backspace":
                self.box = self.box[:-1]
            elif k == "Enter":
                self.box = ""

    def agent_get(self, name):
        return {"agent_status": self.status}


class Ctx:
    def __init__(self, h):
        self.h = h


class M:
    name, kind, type = "x1", "opencode", "agent"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(up.time, "sleep", lambda s: None)
    monkeypatch.setenv("HC_OC_INPUT_WAIT_S", "0.2")
    monkeypatch.setattr("herdr_ctl.herdr.agent_status", lambda h, name: h.status if hasattr(h, "status") else h.agent_get(name)["agent_status"])


def test_marks_are_typed_until_one_shows_and_are_taken_back():
    h = FakeTui(deaf=3)
    assert up.wait_oc_input(Ctx(h), M, "p") is False
    assert len(h.sent) == 4 and h.box == ""


def test_a_persons_text_gets_no_mark_and_is_not_erased():
    h = FakeTui(person="내가 쓰던 글")
    assert up.wait_oc_input(Ctx(h), M, "p") is True
    assert h.sent == [] and h.keys == [] and h.box == "내가 쓰던 글"


def test_a_person_who_starts_typing_during_the_check_keeps_the_text():
    h = FakeTui()
    h.person_types_after_mark = "hello"
    assert up.wait_oc_input(Ctx(h), M, "p") is True
    assert h.box == "hello"  # only the marks behind it went


@pytest.mark.parametrize("tui", [FakeTui(status="blocked"), FakeTui(shown=False)])
def test_no_key_goes_to_a_dialog_or_to_a_screen_without_the_box(tui):
    assert up.wait_oc_input(Ctx(tui), M, "p") is False
    assert tui.sent == [] and tui.keys == []


class Sticky(FakeTui):
    """backspaces are dropped `lose` times; `late` marks arrive after the box was already empty once."""

    def __init__(self, lose=0, late=0, **kw):
        super().__init__(**kw)
        self.lose, self.late, self.erased = lose, late, False

    def pane_send_keys(self, pane_id, *keys):
        if self.lose:
            self.lose -= 1
            self.keys.append(keys)
        else:
            super().pane_send_keys(pane_id, *keys)
            self.erased = True

    def pane_read(self, pane_id, **kw):
        screen = super().pane_read(pane_id, **kw)
        if self.erased and self.late and not self.box:
            self.box, self.late = "~" * self.late, 0  # shows on the next look
        return screen


@pytest.mark.parametrize("tui", [{"lose": 8}, {"late": 4}])
def test_marks_are_taken_back_though_backspaces_drop_or_marks_come_late(tui):
    h = Sticky(**tui)
    assert up.wait_oc_input(Ctx(h), M, "p") is False
    assert h.box == ""


def test_a_mark_that_stays_stops_the_send_and_is_not_called_a_persons_text(monkeypatch):
    h = Sticky(lose=10**9)
    assert up.wait_oc_input(Ctx(h), M, "p") is True and h.box == "~~"
    assert up.oc_only_marks(h, "p")
    r = Stub(h)
    r.rec, r._answering, r._status = {"id": "j1"}, False, lambda name: "idle"
    status, msg = r._draft_refusal("x1")
    assert status == "failed" and "~~" in msg and "보내지 않은 글" not in msg


@pytest.mark.parametrize("pending", [False, True])
def test_a_handoff_note_held_back_by_a_persons_text_is_not_lost_silently(ctx, monkeypatch, tmp_path, pending):
    """1.x: an armed start types only the handoff note. Held back, it is told in `attention` (no pending brief carries it)."""
    from herdr_ctl import runner as runner_mod
    up.up(ctx, start_watch=False)
    m = ctx.cfg.member("x2")
    object.__setattr__(m, "kind", "opencode")
    pane = ctx.state.member("x2")["pane_id"]
    ctx.h.kill_agent("x2")
    monkeypatch.delenv("HC_READY_GRACE_S", raising=False)
    monkeypatch.setattr(up, "arm_pane_shell", lambda *a: not pending)
    monkeypatch.setattr(runner_mod, "wait_plugin_ready", lambda *a: True)
    monkeypatch.setattr(up, "wait_oc_input", lambda *a: True)
    monkeypatch.setattr("herdr_ctl.ocadapter.is_v2", lambda *a, **k: False)
    handoff = tmp_path / "handoff.md"
    handoff.write_text("이어서")
    before = len([c for c in ctx.h.calls if c[0] == "agent_prompt"])
    reason = up.start_agent(ctx, m, pane, handoff=handoff)
    assert len([c for c in ctx.h.calls if c[0] == "agent_prompt"]) == before
    if pending:
        assert reason is None and ctx.state.member("x2")["pending_brief"]
    else:
        assert str(handoff) in reason and ctx.state["attention"]["x2"] == reason


def test_an_agent_at_work_is_not_waited_for(monkeypatch):
    monkeypatch.setenv("HC_OC_INPUT_WAIT_S", "600")
    h = FakeTui(status="working", shown=False)
    assert up.wait_oc_input(Ctx(h), M, "p") is False
    assert h.sent == []


def test_the_wait_is_bounded():
    h = FakeTui(deaf=10**9)
    assert up.wait_oc_input(Ctx(h), M, "p") is False
    assert h.box == ""


TEXT = "[hctrl] 지시:\n할 일\n\n[hctrl] 작업이 끝나면 결과 요약을 이 파일에 쓰세요: /x/step-1.md"


@pytest.mark.parametrize("held", ["[Pasted ~4 lines]", TEXT.replace("\n", " ")])
def test_only_enter_is_pressed_for_our_unsent_text(held):
    h = FakeTui(person=held)
    assert up.press_if_unsent_oc(Ctx(h), M, "p", TEXT) is True
    assert h.keys == [("Enter",)] and h.sent == []


@pytest.mark.parametrize("held", ["[Pasted ~9 lines]", "[Pasted ~4 lines] 그리고 내 글", "내가 쓰던 글", ""])
def test_enter_is_not_pressed_for_anything_else(held):
    h = FakeTui(person=held)
    assert up.press_if_unsent_oc(Ctx(h), M, "p", TEXT) is False
    assert h.keys == []


def test_enter_is_not_pressed_on_a_dialog():
    h = FakeTui(person="[Pasted ~4 lines]", status="blocked")
    assert up.press_if_unsent_oc(Ctx(h), M, "p", TEXT) is False


class Stub(runner.Runner):
    """Runner with only what _may_resend reads."""

    def __init__(self, h, kind="opencode"):
        member = type("Mb", (), {"name": "x1", "kind": kind, "type": "agent"})
        state = type("St", (), {"member": lambda self, n: {"pane_id": "p"}})()
        cfg = type("Cf", (), {"member": lambda self, n: member})()
        self.h, self.ctx = h, type("Cx", (), {"h": h, "cfg": cfg, "state": state})()


@pytest.fixture
def screen_read(monkeypatch):
    monkeypatch.delenv("HC_READY_GRACE_S", raising=False)


def test_a_dropped_prompt_is_typed_again_twice_at_most(screen_read):
    r = Stub(FakeTui())
    assert r._may_resend("x1", TEXT, False, 0)
    assert r._may_resend("x1", TEXT, True, 1)  # dropped twice in a row
    assert not r._may_resend("x1", TEXT, True, 2)


@pytest.mark.parametrize("tui", [{"shown": False}, {"deaf": 10**9}])
def test_nothing_is_typed_again_while_it_is_not_known_that_keys_are_read(screen_read, tui):
    """1.x with its window still blank, or a box that never shows the mark: the first text may still be waiting."""
    h = FakeTui(**tui)
    assert not Stub(h)._may_resend("x1", TEXT, False, 0)


def test_other_agents_keep_their_one_resend(screen_read):
    h = FakeTui(shown=False)
    r = Stub(h, "claude")
    assert r._may_resend("x1", TEXT, False, 0) and not r._may_resend("x1", TEXT, True, 1)


@pytest.mark.parametrize("held", ["[Pasted ~4 lines]", "내가 쓰던 글"])
def test_nothing_is_typed_again_while_the_box_holds_text(screen_read, held):
    h = FakeTui(person=held)
    assert not Stub(h)._may_resend("x1", TEXT, False, 0)
    assert h.sent == []


def test_nothing_is_typed_again_once_the_prompt_is_on_screen(screen_read):
    h = FakeTui()
    h.pane_read = lambda pane_id, **kw: TEXT + box("")
    assert not Stub(h)._may_resend("x1", TEXT, False, 0)


# ------------------------------------- the whole send, with the fake herdr
import test_runner

from herdr_ctl.runner import create_job, execute

ready, quick_stall = test_runner.ready, test_runner.quick_stall  # its fixtures


def oc_x2(ready, monkeypatch, screen):
    """x2 as an opencode whose window shows `screen()`."""
    member = ready.cfg.member("x2")
    object.__setattr__(member, "kind", "opencode")
    pane = ready.state.member("x2")["pane_id"]
    real_read, real_keys, pressed = ready.h.pane_read, ready.h.pane_send_keys, []

    def read(pane_id, *a, **kw):
        return screen() if pane_id == pane else real_read(pane_id, *a, **kw)

    def keys(pane_id, *k):
        if pane_id == pane:
            pressed.append(k)
        else:
            real_keys(pane_id, *k)
    monkeypatch.setattr(ready.h, "pane_read", read)
    monkeypatch.setattr(ready.h, "pane_send_keys", keys)
    return pressed


def send(ready):
    return execute(ready, create_job(ready.project, "x2", "기능 X 구현", None))


def test_an_eaten_enter_is_pressed_again_and_the_text_is_not_typed_twice(ready, quick_stall, monkeypatch):
    state = {"box": "", "pressed": 0}
    pressed = oc_x2(ready, monkeypatch, lambda: box(state["box"]))
    typed = []

    def prompt(target, text, wait=True, timeout_ms=None):
        typed.append(text)
        lines = len(text.strip().split("\n"))
        state.update(box=f"[Pasted ~{lines} lines]", text=text)
        raise HerdrError("agent_prompt_stalled", "no observed working state")

    def keys(pane_id, *k):
        pressed.append(k)
        if k == ("Enter",):
            state["box"] = ""
            ready.h.default_on_prompt(ready.h.agents["x2"], state["text"])
    monkeypatch.setattr(ready.h, "agent_prompt", prompt)
    monkeypatch.setattr(ready.h, "pane_send_keys", keys)
    rec = send(ready)
    assert rec["status"] == "done", rec["steps"][0].get("error")
    assert len(typed) == 1 and pressed == [("Enter",)]


def test_two_drops_in_a_row_are_typed_a_third_time(ready, quick_stall, monkeypatch):
    oc_x2(ready, monkeypatch, lambda: box(""))
    ready.h.drop_prompts = {"x2": 2}
    monkeypatch.delenv("HC_READY_GRACE_S")
    monkeypatch.setattr(runner, "wait_ready_grace", lambda ctx, n: None)
    monkeypatch.setattr(up, "wait_oc_input", lambda ctx, m, p, seen: bool(seen.append(True)))
    rec = send(ready)
    assert rec["status"] == "done", rec["steps"][0].get("error")
    assert len([p for p in ready.h.agents["x2"].prompts if "기능 X" in p]) == 1


def test_three_drops_end_with_the_reason_and_what_to_do(ready, quick_stall, monkeypatch):
    oc_x2(ready, monkeypatch, lambda: box(""))
    ready.h.drop_prompts = {"x2": 9}
    monkeypatch.delenv("HC_READY_GRACE_S")
    monkeypatch.setattr(runner, "wait_ready_grace", lambda ctx, n: None)
    monkeypatch.setattr(up, "wait_oc_input", lambda ctx, m, p, seen: bool(seen.append(True)))
    rec = send(ready)
    assert rec["status"] == "failed" and "--resend" in rec["steps"][0]["error"]
    assert len([c for c in ready.h.calls if c[0] == "agent_prompt_dropped"]) == 3


def test_a_late_marker_is_covered_by_the_input_box(monkeypatch):
    """The plugin marker is late (or missing) and the TUI not drawn yet: the box is waited for."""
    h = FakeTui(shown=False)
    reads = []

    def read(pane_id, **kw):
        reads.append(1)
        h.shown = len(reads) > 3
        return FakeTui.pane_read(h, pane_id)
    h.pane_read = read
    monkeypatch.setenv("HC_OC_INPUT_WAIT_S", "5")
    assert up.wait_oc_input(Ctx(h), M, "p") is False
    assert h.sent and h.box == ""
