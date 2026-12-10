"""Edge cases for the target-'전체' tab question (_need_tab) and the not-a-menu-key hint (handle/_hint).

Companion to test_watch_menu.py; the helpers are repeated here so this file stands alone.
"""
import pytest

from herdr_ctl import watch as W

CANCEL = "[hctrl] 취소했습니다 (바뀐 것 없음)"
CLEAR = "\x1b[J"


def _tabs(*names):
    return [{"name": n, "closed": False, "running": True, "worktree": None, "changes": 0,
             "members": [f"{n}-w"]} for n in names]


def _menu(project, monkeypatch, answers, tabs):
    ran = []
    seq = iter(answers)

    def ask(prompt):
        a = next(seq)
        if isinstance(a, type) and issubclass(a, BaseException):
            raise a
        return a
    menu = W.Menu(project, run=lambda cmd: ran.append(cmd[cmd.index("--project") + 2:]) or 0, ask=ask)
    monkeypatch.setattr(menu, "tabs", lambda: tabs)
    monkeypatch.setattr(menu, "draw", lambda force=False: None)
    menu.target = None
    return menu, ran


# ------------------------------------------------------------ choosing a tab by number
@pytest.mark.parametrize("ans, expect", [
    ("1", "X"),
    (" 2 ", "Y"),     # _input strips surrounding spaces
    ("01", "X"),      # int("01") == 1
    ("3", "Z"),
])
def test_valid_number_selects_that_tab(project, monkeypatch, capsys, ans, expect):
    # 'x' (종료) on 전체: the number picks the tab, then "1" (잠시 닫기) runs `down` on that tab only.
    menu, ran = _menu(project, monkeypatch, [ans, "1"], _tabs("X", "Y", "Z"))
    menu.handle("x")
    assert menu.target == expect
    assert ran == [["down", expect]]


@pytest.mark.parametrize("ans", ["-1", "4", "99999999999999999999", "1.0", "a1", " "])
def test_out_of_range_or_non_numeric_cancels(project, monkeypatch, capsys, ans):
    menu, ran = _menu(project, monkeypatch, [ans], _tabs("X", "Y", "Z"))
    menu.handle("x")
    assert ran == [] and menu.target is None
    assert CANCEL in capsys.readouterr().out


def test_superscript_digit_cancels_instead_of_crashing(project, monkeypatch, capsys):
    # "²".isdigit() is True but int("²") raises ValueError: a non-ASCII digit must cancel, not crash the menu.
    menu, ran = _menu(project, monkeypatch, ["²"], _tabs("X"))
    menu.handle("x")
    assert ran == [] and menu.target is None
    assert CANCEL in capsys.readouterr().out


def test_single_tab_is_still_asked_for(project, monkeypatch, capsys):
    # a closed-by-default tab (not running) so 'o' goes on to ask 이어서/새로; "c" continues the conversation.
    tabs = _tabs("only")
    tabs[0]["running"] = False
    menu, ran = _menu(project, monkeypatch, ["1", "c"], tabs)
    menu.handle("o")
    assert menu.target == "only"
    assert "[1] only" in capsys.readouterr().out
    assert ran == [["tab", "reopen", "only"]]


def test_stale_target_name_asks_for_a_tab(project, monkeypatch, capsys):
    # target names a tab that no longer exists in the config: fall back to asking, do not act on it.
    menu, ran = _menu(project, monkeypatch, [""], _tabs("X", "Y"))
    menu.target = "gone"
    menu.handle("x")
    assert ran == [] and menu.target == "gone"
    assert "[1] X" in capsys.readouterr().out


# ------------------------------------------------------------ not-a-menu-key hint
def test_hint_repeats_after_a_valid_key_reset_it(project, monkeypatch, capsys):
    menu, _ = _menu(project, monkeypatch, [], _tabs("X"))
    capsys.readouterr()
    menu.handle("z")
    menu.handle("\t")   # a real key clears the de-dup memory
    menu.handle("z")
    out = capsys.readouterr().out
    assert out.count("'z'는 메뉴 키가 아닙니다") == 2


def test_hint_for_control_char_hides_the_key(project, monkeypatch, capsys):
    menu, _ = _menu(project, monkeypatch, [], _tabs("X"))
    capsys.readouterr()
    menu.handle("\x01")
    out = capsys.readouterr().out
    assert "메뉴 키가 아닙니다" in out and "'\x01'" not in out


def test_unknown_key_never_touches_the_screen_or_runs_anything(project, monkeypatch, capsys):
    menu, ran = _menu(project, monkeypatch, [], _tabs("X"))
    menu.fixed = True
    capsys.readouterr()
    menu.handle("q")
    out = capsys.readouterr().out
    assert ran == [] and CLEAR not in out


# ------------------------------------------------------------ running = recorded pane still live in herdr
class _PaneHerdr:
    def __init__(self, panes, fail=False):
        self.panes, self.fail, self.calls = panes, fail, 0

    def pane_list(self, workspace_id=None):
        self.calls += 1
        if self.fail:
            raise W.HerdrError("cli_failed", "down")
        return [{"pane_id": p} for p in self.panes]


def _record(project, **panes):
    st = W.State(project)
    for name, pid in panes.items():
        st["members"][name] = {"pane_id": pid}
    st.save()


def test_tab_closed_outside_hctrl_is_not_running(project, capsys):
    # state.json still names X's panes, but herdr no longer has them (tab closed in herdr itself):
    # the header must not say 실행 중 and [o] must offer to open it instead of refusing.
    _record(project, x1="w1:p12", x2="w1:p13", y1="w1:p20")
    ran = []
    menu = W.Menu(project, run=lambda cmd: ran.append(cmd[cmd.index("--project") + 2:]) or 0,
                  ask=lambda _p: "c", h=_PaneHerdr(["w1:p20"]))
    running = {t["name"]: t["running"] for t in menu.tabs()}
    assert running == {"X": False, "Y": True}
    menu.target = "X"
    menu.handle("o")
    assert "이미 실행 중" not in capsys.readouterr().out
    assert ran == [["tab", "reopen", "X"]]


def test_herdr_unreachable_falls_back_to_state(project):
    _record(project, x1="w1:p12")
    menu = W.Menu(project, h=_PaneHerdr([], fail=True))
    assert {t["name"]: t["running"] for t in menu.tabs()}["X"] is True


def test_live_panes_cached_for_header_but_fresh_for_keys(project):
    h = _PaneHerdr(["w1:p12"])
    menu = W.Menu(project, h=h)
    menu.tabs()
    menu.tabs()
    assert h.calls == 1
    menu.target = "X"
    menu._need_tab()
    assert h.calls == 2
