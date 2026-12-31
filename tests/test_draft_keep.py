"""Unsent text in an input box across a restart: saved, box emptied, typed back without Enter (draft.py)."""
import stat
from pathlib import Path

import pytest
from test_watch_roles import live  # noqa: F401

from herdr_ctl import draft
from herdr_ctl.watch import collect_handoff, restart

B = "─" * 40
ORCH = "x-orch"


def box(*rows, glyph="❯"):
    body = [f"{glyph} {rows[0] if rows else ''}"] + [f"  {r}" for r in rows[1:]]
    return "\n".join([B, *body, B, "  ⏵⏵ auto mode on (shift+tab to cycle)"]) + "\n"


class Tui:
    """A claude-like box in x1's pane: Ctrl+C empties it (quits when empty), typed text shows, Enter is recorded."""

    def __init__(self, ctx, monkeypatch, text="", name="x1"):
        import herdr_ctl.watch as W
        monkeypatch.setattr(W, "_sleep", lambda s: None)
        monkeypatch.setattr(draft, "_sleep", lambda s: None)
        monkeypatch.setattr(draft, "BOX_WAIT_S", 1.0)
        self.ctx, self.name, self.text, self.glyph = ctx, name, text, "❯"
        self.clearable, self.enters, self.typed, self.events = True, 0, [], []
        h = ctx.h
        self.pane = h.agents[name].pane_id
        read, send_text, send_keys, start = h.pane_read, h.pane_send_text, h.pane_send_keys, h.agent_start

        def pane_read(pane, **k):
            if pane == self.pane:
                self.draw()
            return read(pane, **k)

        def pane_send_text(pane, t):
            if pane != self.pane:
                return send_text(pane, t)
            self.typed.append(t)
            self.text += t

        def pane_send_keys(pane, *keys):
            if pane != self.pane:
                return send_keys(pane, *keys)
            self.events.append(keys[0])
            if "Enter" in keys or "enter" in keys:
                self.enters += 1
            elif "ctrl+c" in keys:
                if not self.text:
                    h.kill_agent(name)
                elif self.clearable:
                    self.text = ""

        def agent_start(n, *a, **k):
            if n == name:
                self.text = ""
            return start(n, *a, **k)
        h.pane_read, h.pane_send_text, h.pane_send_keys, h.agent_start = pane_read, pane_send_text, pane_send_keys, agent_start
        h.on_prompt[name] = self.on_prompt

    def on_prompt(self, agent, text):
        assert not self.text, "a prompt was typed over unsent text"
        self.events.append("prompt:" + text)
        if text == "/exit":
            self.ctx.h.kill_agent(agent.name)
        elif "이 파일에 요약해" in text:
            Path(text.rsplit(": ", 1)[1].strip()).write_text("진행 중")

    def draw(self):
        rows = self.text.split("\n")
        self.ctx.h._pane(self.pane).output = box(*rows, glyph=self.glyph)


def saved(ctx):
    return sorted((ctx.project.flow_dir / "drafts").glob("*.txt"))


@pytest.mark.parametrize("text", ["멈춘 지시", "first line\nsecond line", "한글 여러 줄\n  들여쓴 둘째\n\n넷째"])
def test_a_persons_text_survives_a_handoff_restart_and_is_not_sent(live, monkeypatch, text):  # noqa: F811
    t = Tui(live, monkeypatch, text)
    old = live.h.agents["x1"]
    out = restart(live, "x1", handoff=True, resume=False)
    assert "다시 넣었습니다" in out and live.h.agents["x1"] is not old
    assert t.text == text and t.enters == 0
    assert not any(e.startswith("prompt:") and text.split("\n")[0] in e for e in t.events)
    assert saved(live) == []  # back in the box as it was: no copy stays
    assert (live.project.flow_dir / "drafts" / ".gitignore").read_text() == "*\n"
    handoff = next(i for i, e in enumerate(t.events) if e.startswith("prompt:") and "이 파일에 요약해" in e)
    assert t.events.index("ctrl+c") < handoff and t.events.count("ctrl+c") == 1


@pytest.mark.parametrize("how", [{"handoff": False, "resume": False}, {"handoff": True, "resume": True}])
def test_a_restart_that_quits_with_ctrl_c_types_the_text_back(live, monkeypatch, how):  # noqa: F811
    import herdr_ctl.up as U
    monkeypatch.setattr(U, "resume_id", lambda ctx, m, sess: "sess-1" if how["resume"] else None)
    t = Tui(live, monkeypatch, "지우면 안 되는 글")
    assert "다시 넣었습니다" in restart(live, "x1", **how)
    assert t.text == "지우면 안 되는 글" and t.enters == 0


def test_hctrls_own_text_is_not_typed_back(live, monkeypatch):  # noqa: F811
    draft.remember_sent(live.h.session, "[hctrl] 'x2'가 새 설정으로 재시작됐습니다.")
    t = Tui(live, monkeypatch, "[hctrl] 'x2'가 새 설정으로 재시작됐습니다.")
    out = restart(live, "x1", handoff=True, resume=False)
    assert "hctrl의 글은 다시 넣지 않았습니다" in out and str(saved(live)[0]) in out
    assert t.text == "" and t.typed == []


@pytest.mark.parametrize("text", ["[hctrl] 알림입니다. 그리고 내 말", "내 말 [hctrl] 알림입니다.", "[hctrl] 내가 직접 친 글"])
def test_text_that_is_not_certainly_hctrls_is_a_persons(live, monkeypatch, text):  # noqa: F811
    draft.remember_sent(live.h.session, "[hctrl] 알림입니다.")
    t = Tui(live, monkeypatch, text)
    restart(live, "x1", handoff=True, resume=False)
    assert t.text == text and t.enters == 0


def test_only_the_input_check_mark_is_just_cleared(live, monkeypatch):  # noqa: F811
    t = Tui(live, monkeypatch, "~~")
    out = restart(live, "x1", handoff=True, resume=False)
    assert "재시작 완료" in out and t.text == "" and t.typed == [] and not (live.project.flow_dir / "drafts").exists()


@pytest.mark.parametrize("screen", [box("[Pasted text #1 +3 lines]"), box("앞 [Image #1] 뒤"),
                                    "  윗부분이 잘린 글\n  둘째\n" + B + "\n  ⏵⏵ auto mode on (shift+tab to cycle)\n"])
def test_text_that_cannot_be_read_whole_is_refused_and_left(live, monkeypatch, screen):  # noqa: F811
    t = Tui(live, monkeypatch)
    t.draw = lambda: setattr(live.h._pane(t.pane), "output", screen)
    old = live.h.agents["x1"]
    with pytest.raises(RuntimeError, match="인수인계를 요청하지 않았습니다"):
        restart(live, "x1", handoff=True, resume=False)
    assert live.h.agents["x1"] is old and t.events == [] and t.typed == []


def test_a_box_that_does_not_empty_refuses(live, monkeypatch):  # noqa: F811
    t = Tui(live, monkeypatch, "글")
    t.clearable = False
    with pytest.raises(RuntimeError, match="비워지지 않았습니다"):
        collect_handoff(live, "x1", timeout_s=10)
    assert t.events == ["ctrl+c", "ctrl+c"] and t.text == "글"  # pressed again only as the text is still there


def test_nothing_is_cleared_when_it_cannot_be_saved(live, monkeypatch):  # noqa: F811
    t = Tui(live, monkeypatch, "글")

    def fail(*a):
        raise OSError("disk full")
    monkeypatch.setattr(draft, "save", fail)
    with pytest.raises(RuntimeError, match="저장하지 못했습니다"):
        collect_handoff(live, "x1", timeout_s=10)
    with pytest.raises(RuntimeError, match="저장하지 못해"):
        restart(live, "x1", handoff=False)
    assert t.events == [] and t.text == "글"


def test_a_failed_handoff_types_the_text_back(live, monkeypatch):  # noqa: F811
    t = Tui(live, monkeypatch, "내 글")
    live.h.on_prompt["x1"] = lambda a, text: None  # no handoff file is written
    old = live.h.agents["x1"]
    with pytest.raises(RuntimeError, match="다시 넣었습니다"):
        restart(live, "x1", handoff=True, resume=False)
    assert live.h.agents["x1"] is old and t.text == "내 글" and t.enters == 0


def test_a_failed_start_names_the_file(live, monkeypatch):  # noqa: F811
    import herdr_ctl.watch as W
    Tui(live, monkeypatch, "내 글")
    monkeypatch.setattr(W, "start_agent", lambda *a, **k: "시작 실패: 안 됨")
    with pytest.raises(RuntimeError, match="입력창의 글: .*drafts"):
        restart(live, "x1", handoff=False, resume=False)


@pytest.mark.parametrize("case", ["blocked", "typing"])
def test_the_new_box_is_left_alone_when_a_person_is_needed_or_typing(live, monkeypatch, case):  # noqa: F811
    t = Tui(live, monkeypatch, "내 글")
    start = live.h.agent_start

    def agent_start(n, *a, **k):
        r = start(n, *a, **k)
        if n == "x1" and case == "blocked":
            live.h.agents["x1"].status = "blocked"
        elif n == "x1":
            t.text = "새로 치는 중"
        return r
    live.h.agent_start = agent_start
    out = restart(live, "x1", handoff=False, resume=False)
    assert "다시 넣지 못했습니다" in out and str(saved(live)[0]) in out
    assert t.typed == [] and t.enters == 0


def test_a_new_topic_does_not_type_the_text_back(live, monkeypatch):  # noqa: F811
    t = Tui(live, monkeypatch, "옛 주제의 글")
    out = restart(live, "x1", handoff=False, resume=False, keep_draft=False)
    assert "재시작 완료" in out and t.typed == [] and not (live.project.flow_dir / "drafts").exists()


def test_a_tab_restart_types_each_text_back(live, monkeypatch):  # noqa: F811
    from herdr_ctl.tabops import restart_tab
    t = Tui(live, monkeypatch, "탭 재시작 전의 글")
    for n in [m.name for m in live.cfg.tab("X").agents if m.name != "x1"] + [ORCH]:
        live.h.on_prompt[n] = lambda a, text: live.h.kill_agent(a.name) if text == "/exit" else None
    lines = restart_tab(live, "X", resume=False, handoff=False)
    assert any("x1" in ln and "다시 넣었습니다" in ln for ln in lines) and t.text == "탭 재시작 전의 글" and t.enters == 0


def test_a_move_takes_the_text_and_types_it_into_the_new_window(live, monkeypatch):  # noqa: F811
    from herdr_ctl import relocate
    t = Tui(live, monkeypatch, "옮기기 전의 글")
    tab, drafts = live.cfg.tab("X"), {}
    for n in [m.name for m in tab.agents if m.name != "x1"] + [ORCH]:
        live.h.on_prompt[n] = lambda a, text: Path(text.rsplit(": ", 1)[1].strip()).write_text("ok") and None
    relocate._handoffs(live, tab, 10, drafts)
    assert list(drafts) == ["x1"] and t.text == ""
    job = {"drafts": {n: [d.kind, str(d.path), d.why] for n, d in drafts.items()}}
    assert any("다시 넣었습니다" in ln for ln in relocate._type_back(live, job))
    assert t.text == "옮기기 전의 글" and t.enters == 0 and "drafts" not in job


@pytest.mark.parametrize("rows,text", [
    (["aaaa bbbb cccc", "dddd"], "aaaa bbbb cccc\ndddd"),  # would have fitted: a real line break
    (["x" * 20 + " " + "y" * 14, "zzzzzzzz"], "x" * 20 + " " + "y" * 14 + " zzzzzzzz"),  # wrapped at a space
    (["y" * 36, "y" * 4], "y" * 40),  # a word longer than the box
])
def test_screen_rows_are_joined(rows, text):
    assert draft._join(rows, 36, "claude") == text


def test_a_claude_shell_mode_text_keeps_its_bang(live):  # noqa: F811
    live.h._pane(live.h.agents["x1"].pane_id).output = box("ls -al", glyph="!")
    _, d = draft.inspect(live.h, live.h.agents["x1"].pane_id, "claude")
    assert d.shell and d.text == "!ls -al"


def test_opencode_box_rows_and_the_height_limit(live):  # noqa: F811
    def screen(n):
        return "\n".join(["  ┃", *[f"  ┃  r{i}" for i in range(n)], "  ┃", "  ┃  Build · m1 fake", "  ╹" + "▀" * 74]) + "\n"
    pane = live.h.agents["x1"].pane_id
    live.h._pane(pane).output, live.h._pane(pane).viewport_rows = screen(3), 40
    _, d = draft.inspect(live.h, pane, "opencode")
    assert d.text == "r0\nr1\nr2" and not d.why
    live.h._pane(pane).output = screen(13)
    assert "일부만" in draft.inspect(live.h, pane, "opencode")[1].why


def oc_box(ctx, monkeypatch, takes=True):
    """An opencode box on x1's pane; with `takes` it shows what is pasted."""
    monkeypatch.setattr(draft, "_sleep", lambda s: None)
    pane, typed = ctx.h.agents["x1"].pane_id, [""]

    def draw():
        ctx.h._pane(pane).output = "\n".join(["  ┃", *[f"  ┃  {r}" for r in typed[0].split("\n")], "  ┃",
                                              "  ┃  Build · m1 fake", "  ╹" + "▀" * 74]) + "\n"
    send_text, send_keys = ctx.h.pane_send_text, ctx.h.pane_send_keys

    def pane_send_text(p, text):
        send_text(p, text)
        if takes:
            typed[0] += text.replace("\x1b[200~", "").replace("\x1b[201~", "")
            draw()

    def pane_send_keys(p, *keys):
        send_keys(p, *keys)
        if "ctrl+j" in keys:
            typed[0] += "\n"
            draw()
    ctx.h.pane_send_text, ctx.h.pane_send_keys = pane_send_text, pane_send_keys
    draw()
    return pane


def test_opencode_is_typed_back_in_short_pastes_with_ctrl_j(live, monkeypatch):  # noqa: F811
    pane = oc_box(live, monkeypatch)
    assert draft._type(live.h, pane, "opencode", "!" + "a" * 150 + "\n둘째")
    sent = [c for c in live.h.calls if c[0] in ("pane_send_text", "pane_send_keys")]
    assert sent[0][2] == "!"  # alone: it opens shell mode
    assert [len(c[2]) - 12 for c in sent[1:] if c[0] == "pane_send_text"] == [100, 50, 2]
    assert [c[2] for c in sent if c[0] == "pane_send_keys"] == [("ctrl+j",)]


def test_opencode_gets_no_next_key_until_a_paste_shows(live, monkeypatch):  # noqa: F811
    monkeypatch.setattr(draft, "CLEAR_WAIT_S", 0.5)
    pane = oc_box(live, monkeypatch, takes=False)
    assert not draft._type(live.h, pane, "opencode", "첫째\n둘째")
    assert not any(c[0] == "pane_send_keys" for c in live.h.calls)


def test_an_approval_dialog_is_not_read_as_unsent_text(live):  # noqa: F811
    dash = "╌" * 40
    pane = live.h.agents["x1"].pane_id
    live.h._pane(pane).output = f"{B}\n Bash command\n{dash}\n git status\n{dash}\n Do you want to proceed?\n ❯ 1. Yes\n"
    assert draft.inspect(live.h, pane, "claude") == (False, None)


def test_the_saved_copy_is_private(live):  # noqa: F811
    f = draft.save(live.project, "x1", draft.Draft("claude", "비밀"))
    assert f.read_text() == "비밀" and stat.S_IMODE(f.stat().st_mode) == 0o600


def test_the_copy_stays_when_the_box_shows_the_text_differently(live, monkeypatch):  # noqa: F811
    t = Tui(live, monkeypatch)
    d = draft.Draft("claude", "첫째\n둘째")
    draft.save(live.project, "x1", d)
    live.h.pane_send_text = lambda pane, text: setattr(t, "text", text.replace("\n", " "))
    assert "원문을 남겼습니다" in draft.put_back(live, "x1", t.pane, d) and saved(live)[0].read_text() == "첫째\n둘째"


def test_a_rule_typed_into_the_text_is_part_of_it(live):  # noqa: F811
    pane = live.h.agents["x1"].pane_id
    live.h._pane(pane).output = box("표 위", "─" * 20)
    assert draft.inspect(live.h, pane, "claude")[1].text == "표 위\n" + "─" * 20
    from herdr_ctl.orchresume import draft_in_pane
    assert draft_in_pane(live.h, pane, "claude")


def test_text_in_a_box_that_cannot_be_made_out_is_saved_before_ctrl_c(live, monkeypatch):  # noqa: F811
    t = Tui(live, monkeypatch, "첫 줄이 안 보이는 글")
    screen = f"{B}\n  첫 줄이 안 보이는 글\n{B}\n  ⏵⏵ auto mode on\n"
    t.draw = lambda: setattr(live.h._pane(t.pane), "output", screen if t.text else box(""))
    out = restart(live, "x1", handoff=False, resume=False)
    assert "일부만 저장됨" in out and str(saved(live)[0]) in out
    assert saved(live)[0].read_text().strip() == "첫 줄이 안 보이는 글" and t.typed == []


@pytest.mark.parametrize("stop", ["merge", "recheck"])
def test_a_move_that_stops_after_the_handoffs_gives_the_text_back(live, monkeypatch, stop):  # noqa: F811
    from herdr_ctl import relocate
    t = Tui(live, monkeypatch, "옮기기 전의 글")
    for n in [m.name for m in live.cfg.tab("X").agents if m.name != "x1"] + [ORCH]:
        live.h.on_prompt[n] = lambda a, text: Path(text.rsplit(": ", 1)[1].strip()).write_text("ok") and None
    checks = []

    def preflight(ctx, tab):
        checks.append(1)
        if stop == "recheck" and len(checks) > 1:
            raise relocate.RelocateBlocked("재확인 거절")
        return {"wt": "w", "branch": "b", "base": "main"}

    def merge(*a):
        raise relocate.RelocateBlocked("병합 충돌")
    monkeypatch.setattr(relocate, "direction", lambda ctx, tab: "to_main")
    monkeypatch.setattr(relocate, "_check_idle", lambda ctx, tab: None)
    monkeypatch.setattr(relocate, "_preflight_to_main", preflight)
    monkeypatch.setattr(relocate, "_merge", merge)
    live.state["applied"]["x1"] = "old"
    with pytest.raises(relocate.RelocateBlocked, match="다시 넣었습니다"):
        relocate.relocate_tab(live, "X", 10)
    assert t.text == "옮기기 전의 글" and t.enters == 0 and not live.state["relocating"]


def test_a_second_ctrl_c_only_while_the_text_is_still_there(live, monkeypatch):  # noqa: F811
    t = Tui(live, monkeypatch, "@note.txt")
    menu = [True]
    send = live.h.pane_send_keys

    def pane_send_keys(pane, *keys):
        if "ctrl+c" in keys and menu:  # the first one closes a menu
            menu.pop()
            t.events.append("menu")
            return
        send(pane, *keys)
    live.h.pane_send_keys = pane_send_keys
    assert draft.clear(live.h, t.pane, "claude") and t.events == ["menu", "ctrl+c"] and "x1" in live.h.agents


def test_agys_file_menu_is_not_read_as_the_box(live):  # noqa: F811
    pane = live.h.agents["x1"].pane_id
    menu = "> CLAUDE.md   File\n  docs/a.md   File\n  ↑/↓ navigate · enter select · tab complete"
    live.h._pane(pane).output = f"{B}\n> 여기 @CLAUDE.md\n  둘째\n{B}\n{menu}\n1 CLAUDE.md\n  {B}\n"
    assert draft.inspect(live.h, pane, "agy")[1].text == "여기 @CLAUDE.md\n둘째"


def test_agys_bang_text_is_not_typed_back(live):  # noqa: F811
    pane = live.h.agents["x1"].pane_id
    assert not draft.restore(live.h, "x1", pane, draft.Draft("agy", "!ls"), 0.5)
    assert not [c for c in live.h.calls if c[0] == "pane_send_text"]


def test_opencode_does_not_get_a_bare_slash_line_followed_by_more(live, monkeypatch):  # noqa: F811
    pane = oc_box(live, monkeypatch)
    assert not draft.restore(live.h, "x1", pane, draft.Draft("opencode", "/help\n둘째"), 0.5)
    assert not [c for c in live.h.calls if c[0] == "pane_send_text"]


@pytest.mark.parametrize("v2,joined", [(True, "가" * 17 + " 마바" + "사 끝"), (False, "가" * 17 + " 마바" + " 사 끝")])
def test_opencode_korean_wrap_with_one_column_left(monkeypatch, v2, joined):
    monkeypatch.setattr(draft, "_oc_wraps_anywhere", lambda: v2)
    guessed: list = []
    assert draft._join(["가" * 17 + " 마바", "사 끝"], 40, "opencode", guessed) == joined and bool(guessed) is v2


def test_a_guessed_space_keeps_the_screen_rows(live):  # noqa: F811
    d = draft.Draft("opencode", "마바사", screen="마바\n사")
    f = draft.save(live.project, "x1", d)
    assert f.with_suffix(".screen.txt").read_text() == "마바\n사" and f.read_text() == "마바사"
