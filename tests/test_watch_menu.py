"""_hc tab key menu: hctrl watch keeps polling while handling s/c/t/p."""
import pytest

from herdr_ctl import ui as ui_mod
from herdr_ctl import watch as W
from herdr_ctl.fake import FakeHerdr


def scripted_keys(*keys):
    seq = list(keys)

    def get(timeout):
        return seq.pop(0) if seq else None
    return get


def test_keys_dispatch_while_polling(project, monkeypatch, capsys):
    polls = []
    monkeypatch.setattr(W, "watch_once", lambda *a, **k: (polls.append(1) or "sig", None, None))
    ran = []
    menu = W.Menu(project, run=lambda cmd: ran.append(cmd[-1]) or 0, ask=lambda p: "")  # x on 전체 asks for a tab: Enter cancels
    settings = []
    monkeypatch.setattr(menu, "settings", lambda: settings.append(1))
    W.watch_loop(project, FakeHerdr(), interval=0.3, iterations=3, keys=scripted_keys("c", "t", "x", "P", "s"),
                 menu=menu)
    assert ran == ["changes", "status", "pending"] and settings == [1]
    assert len(polls) == 3  # change detection kept running
    out = capsys.readouterr().out
    assert all(ln in out for ln in W.MENU_LINES) and W.MENU not in out  # two short lines, never one 150-column line


def test_menu_commands_target_project_and_use_cooked_tty(project):
    events = []

    class Cooked:
        def __enter__(self):
            events.append("cooked")

        def __exit__(self, *a):
            events.append("cbreak")
    menu = W.Menu(project, cooked=Cooked, run=lambda cmd: events.append(cmd) or 0)
    menu.handle("c")
    assert events[0] == "cooked" and events[2] == "cbreak"
    assert events[1][-3:] == ["--project", str(project.root), "changes"]


def test_settings_reuses_one_server_with_fresh_links(project, monkeypatch):
    opened = []
    monkeypatch.setattr(ui_mod, "open_browser", lambda url: opened.append(url) or True)
    menu = W.Menu(project)
    try:
        menu.handle("s")
        server = menu.ui
        menu.handle("s")
        assert menu.ui is server and server.mode == "session"
        assert len(opened) == 2 and opened[0] != opened[1]
        assert all(f":{server.port}/?t=" in u and u.endswith("&p=projA") for u in opened)
    finally:
        menu.close()
    assert menu.ui is None


def test_non_tty_watch_has_no_menu(project, monkeypatch, capsys):
    monkeypatch.setattr(W, "watch_once", lambda *a, **k: ("sig", None, None))
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    monkeypatch.setattr(W.select, "select", lambda *a: pytest.fail("stdin read without a tty"))
    W.watch_loop(project, FakeHerdr(), interval=0, iterations=2)
    assert W.MENU_LINES[0] not in capsys.readouterr().out


def test_cmd_watch_without_tty_uses_plain_loop(project, monkeypatch):
    from herdr_ctl import cli
    seen = {}
    monkeypatch.setattr(cli, "tty", lambda: False)
    monkeypatch.setattr(W, "watch_loop", lambda p, h, interval, **kw: seen.update(kw=kw))
    assert cli.main(["--project", str(project.root), "watch"]) == 0
    assert seen["kw"] == {}


def test_tty_keys_on_a_real_pty():
    import os
    import pty
    import termios
    master, slave = pty.openpty()
    try:
        before = termios.tcgetattr(slave)
        with W.TtyKeys(slave) as keys:
            assert not termios.tcgetattr(slave)[3] & termios.ICANON  # cbreak: no Enter needed
            assert keys(0.01) is None
            os.write(master, b"s")
            assert keys(1) == "s"
            with keys.cooked():
                assert termios.tcgetattr(slave)[3] & termios.ICANON
            assert not termios.tcgetattr(slave)[3] & termios.ICANON
        assert termios.tcgetattr(slave) == before
    finally:
        os.close(master)
        os.close(slave)


def _ixon(fd):
    import termios
    return bool(termios.tcgetattr(fd)[0] & termios.IXON)


def test_ttykeys_disables_ixon_and_restores():
    import os
    import pty
    import termios
    master, slave = pty.openpty()
    try:
        attrs = termios.tcgetattr(slave)
        attrs[0] |= termios.IXON | termios.IXOFF
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        before = termios.tcgetattr(slave)
        with W.TtyKeys(slave) as keys:
            now = termios.tcgetattr(slave)
            assert not now[0] & (termios.IXON | termios.IXOFF)
            with keys.cooked():
                assert termios.tcgetattr(slave) == before
                assert _ixon(slave)
            assert not termios.tcgetattr(slave)[0] & (termios.IXON | termios.IXOFF)
        assert termios.tcgetattr(slave) == before
    finally:
        os.close(master)
        os.close(slave)


def test_open_browser_detaches_stdin(monkeypatch):
    import subprocess
    seen = {}
    monkeypatch.setattr(ui_mod, "browser_command", lambda url: ["somebrowser", url])
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: seen.update(kw))
    assert ui_mod.open_browser("http://x") is True
    assert seen["stdin"] is subprocess.DEVNULL


class _BusyUI:
    port, secret = 4321, "s3cret"

    def editing(self):
        return True

    def stop(self):
        pass


def test_settings_restarts_into_installed_newer_version_even_when_ui_has_unsaved_edits(project, monkeypatch):
    # an old settings server (in use) must not be reused once a newer hctrl is installed on disk
    from herdr_ctl import update
    monkeypatch.setattr(update, "disk_version", lambda: "99.0.0")
    monkeypatch.setattr(ui_mod, "open_browser", lambda url: pytest.fail("old UI link was opened"))
    menu = W.Menu(project)
    menu.ui = _BusyUI()
    with pytest.raises(W.Reexec) as e:
        menu.handle("s")
    assert e.value.new == "99.0.0" and e.value.reopen_ui is True


def test_settings_restarts_even_without_a_running_ui(project, monkeypatch):
    from herdr_ctl import update
    monkeypatch.setattr(update, "disk_version", lambda: "99.0.0")
    menu = W.Menu(project)
    with pytest.raises(W.Reexec) as e:
        menu.handle("s")
    assert e.value.reopen_ui is True and menu.ui is None


def test_settings_reuses_ui_when_disk_version_matches(project, monkeypatch):
    from herdr_ctl import __version__, update
    monkeypatch.setattr(update, "disk_version", lambda: __version__)
    opened = []
    monkeypatch.setattr(ui_mod, "open_browser", lambda url: opened.append(url) or True)
    menu = W.Menu(project)
    try:
        menu.handle("s")
        server = menu.ui
        menu.handle("s")
        assert menu.ui is server and len(opened) == 2
    finally:
        menu.close()


# ------------------------------------------------------- target tab in the header
def test_target_tab_scopes_menu_commands(project):
    ran = []
    answers = iter(["", "f", "2"])
    menu = W.Menu(project, run=lambda cmd: ran.append(cmd[cmd.index("--project") + 2:]) or 0,
                  ask=lambda prompt: next(answers))
    assert menu.target is None and "[전체]" in menu.header_lines()[0]
    menu.handle("c")
    assert ran[-1] == ["changes"]  # every tab, as before
    menu.handle("\t")
    assert menu.target == "X" and "[1/2] X" in menu.header_lines()[0]
    menu.handle("c")
    menu.handle("t")
    assert ran[-2:] == [["changes", "--tab", "X"], ["status", "X"]]
    menu.handle("2")
    assert menu.target == "Y"
    menu.handle("0")
    assert menu.target is None
    menu.handle("1")
    menu.handle("r")  # not running: nothing is run
    assert ran[-1] == ["status", "X"]


def test_finish_and_reopen_keys_build_tab_commands(project, monkeypatch):
    ran = []
    answers = iter(["2", "a", "f", "1"])
    menu = W.Menu(project, run=lambda cmd: ran.append(cmd[cmd.index("--project") + 2:]) or 0,
                  ask=lambda prompt: next(answers))
    monkeypatch.setattr(menu, "tabs", lambda: [{"name": "X", "closed": False, "running": True, "worktree": None,
                                                "changes": 0, "members": ["w1", "w2"]}])
    menu.target = "X"
    menu.handle("x")
    assert ran[-1] == ["tab", "end", "X"]
    menu.handle("r")
    assert ran[-1] == ["restart", "--tab", "X", "--fresh"]
    menu.handle("x")
    assert ran[-1] == ["down", "X"]
    menu.handle("d")  # lowercase d does nothing: deleting settings is uppercase D only
    assert ran[-1] == ["down", "X"]
    menu.handle("D")
    assert ran[-1] == ["tab", "delete", "X"]


def test_help_explains_the_keys(project, capsys):
    W.Menu(project).handle("?")
    out = capsys.readouterr().out
    assert "잠시 닫기" in out and "탭 종료" in out and "탭 설정 삭제" in out and "병합" in out


def test_arrow_keys_move_the_target_and_run_nothing(project):
    ran = []
    menu = W.Menu(project, run=lambda cmd: ran.append(cmd) or 0)
    for k in "\x1b[C":
        menu.handle(k)
    assert menu.target == "X"
    for k in "\x1b[D\x1b[D":
        menu.handle(k)
    assert menu.target == "Y"
    for k in "\x1b[1;5C":  # ctrl+→: parameters are swallowed too
        menu.handle(k)
    assert ran == [] and menu.target is None


# ------------------------------------------------- cancel rules: Enter is never an action
CANCEL = "[hctrl] 취소했습니다 (바뀐 것 없음)"


def _menu(project, monkeypatch, answers, *, closed=False, running=True):
    ran = []
    seq = iter(answers)

    def ask(prompt):
        a = next(seq)
        if isinstance(a, BaseException) or (isinstance(a, type) and issubclass(a, BaseException)):
            raise a
        return a
    menu = W.Menu(project, run=lambda cmd: ran.append(cmd[cmd.index("--project") + 2:]) or 0, ask=ask)
    tab = {"name": "X", "closed": closed, "running": running, "worktree": None, "changes": 0,
           "members": ["w1", "Boss"]}
    monkeypatch.setattr(menu, "tabs", lambda: [tab])
    monkeypatch.setattr(menu, "draw", lambda force=False: None)
    menu.target = "X"
    return menu, ran


BAD = ["", "q", "Q", "n", "z", "\x1b", "\x1b[A", "yes", "12"]


@pytest.mark.parametrize("bad", BAD + [KeyboardInterrupt, EOFError])
def test_x_cancels_on_anything_but_1_or_2(project, monkeypatch, capsys, bad):
    menu, ran = _menu(project, monkeypatch, [bad])
    menu.handle("x")
    assert ran == [] and CANCEL in capsys.readouterr().out


@pytest.mark.parametrize("key,args", [("1", ["down", "X"]), ("2", ["tab", "end", "X"])])
def test_x_keys_run_the_command(project, monkeypatch, key, args):
    menu, ran = _menu(project, monkeypatch, [key])
    menu.handle("x")
    assert ran == [args]


@pytest.mark.parametrize("bad", BAD + [KeyboardInterrupt, EOFError])
def test_r_first_question_cancels(project, monkeypatch, capsys, bad):
    menu, ran = _menu(project, monkeypatch, [bad])
    menu.handle("r")
    assert ran == [] and CANCEL in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["ghost", "w1", "Boss", "0", "3", "12"])
def test_r_names_and_out_of_range_keys_cancel(project, monkeypatch, capsys, bad):
    menu, ran = _menu(project, monkeypatch, [bad])  # a name is never taken: the list has numbers
    menu.handle("r")
    assert ran == [] and CANCEL in capsys.readouterr().out


def test_r_prompt_lists_agents_by_number_in_member_order(project, monkeypatch):
    menu, ran = _menu(project, monkeypatch, [""])
    prompts = []
    ask = menu.ask
    menu.ask = lambda p: prompts.append(p) or ask(p)
    menu.handle("r")
    assert prompts == ["재시작: [a] 탭 'X' 전체  [1] w1  [2] Boss  [Enter] 취소 > "]


@pytest.mark.parametrize("bad", [b for b in BAD if b != "n"] + [KeyboardInterrupt, EOFError])  # n = no handoff
def test_r_second_question_cancels(project, monkeypatch, capsys, bad):
    menu, ran = _menu(project, monkeypatch, ["a", bad])
    menu.handle("r")
    assert ran == [] and CANCEL in capsys.readouterr().out


@pytest.mark.parametrize("who,how,args", [
    ("a", "c", ["restart", "--tab", "X"]),
    ("a", "f", ["restart", "--tab", "X", "--fresh"]),
    ("a", "n", ["restart", "--tab", "X", "--no-handoff"]),
    ("a", "t", ["restart", "--tab", "X", "--reset"]),
    ("1", "c", ["restart", "w1"]),
    ("2", "f", ["restart", "Boss", "--fresh"]),  # agent names keep their case
    ("2", "n", ["restart", "Boss", "--no-handoff"]),
])
def test_r_keys_build_restart_args(project, monkeypatch, who, how, args):
    menu, ran = _menu(project, monkeypatch, [who, how])
    menu.handle("r")
    assert ran == [args]


def test_r_single_agent_disables_reset_key(project, monkeypatch, capsys):
    menu, ran = _menu(project, monkeypatch, ["1", "t"])
    menu.handle("r")
    assert ran == [] and CANCEL in capsys.readouterr().out


@pytest.mark.parametrize("bad", BAD + [KeyboardInterrupt, EOFError])
def test_o_open_closed_tab_cancels(project, monkeypatch, capsys, bad):
    menu, ran = _menu(project, monkeypatch, [bad], running=False)
    menu.handle("o")
    assert ran == [] and CANCEL in capsys.readouterr().out


@pytest.mark.parametrize("key,args", [("c", ["tab", "reopen", "X"]), ("f", ["tab", "reopen", "X", "--fresh"])])
def test_o_keys_build_reopen_args(project, monkeypatch, key, args):
    menu, ran = _menu(project, monkeypatch, [key], running=False)
    menu.handle("o")
    assert ran == [args]


@pytest.mark.parametrize("bad", ["", "n", "N", "q", "\x1b", "ok", "yy", KeyboardInterrupt, EOFError])
def test_o_ended_tab_needs_y(project, monkeypatch, capsys, bad):
    menu, ran = _menu(project, monkeypatch, [bad], closed=True, running=False)
    menu.handle("o")
    assert ran == [] and CANCEL in capsys.readouterr().out


def test_o_ended_tab_y_opens_fresh(project, monkeypatch):
    menu, ran = _menu(project, monkeypatch, ["y"], closed=True, running=False)
    menu.handle("o")
    assert ran == [["tab", "reopen", "X", "--fresh"]]


def test_ctrl_c_in_child_command_cancels_instead_of_ending_watch(project, monkeypatch, capsys):
    def boom(cmd):
        raise KeyboardInterrupt
    menu = W.Menu(project, run=boom)
    assert menu._hctrl("tab", "delete", "X") == 130
    assert CANCEL in capsys.readouterr().out


def test_help_mentions_new_keys():
    for text in ("[a]", "[c] 같은 대화", "[Enter]", "[y/N]", "Ctrl-C", "[t]", "복구"):
        assert text in W.HELP or text == "[Enter]"
    assert "[Enter] 탭 전체" not in W.HELP and "Enter·q·Esc" in W.HELP


# ----------------------------------------------- clearing, dividers, hc.log
def test_menu_lines_fit_80_columns_and_name_l():
    assert all(W._width(ln) <= 80 for ln in W.MENU_LINES)
    assert "[l] 화면 지우기" in W.MENU and "[l]" in W.HELP and "Ctrl-L" in W.HELP and "hc.log" in W.HELP


def _fixed(project, monkeypatch, capsys):
    menu = W.Menu(project, run=lambda cmd: 0, fixed=True)
    monkeypatch.setattr(menu, "tabs", lambda: [{"name": "X", "closed": False, "running": True, "worktree": None,
                                                "changes": 0, "members": []}])
    menu.target = "X"
    capsys.readouterr()
    return menu


CLEAR = "\x1b[J"


def test_command_key_clears_scroll_area_and_prints_divider(project, monkeypatch, capsys):
    menu = _fixed(project, monkeypatch, capsys)
    menu.handle("t")
    out = capsys.readouterr().out
    assert CLEAR in out and out.index(CLEAR) < out.index("── [t] 상태 · X · ")
    assert out.count("── [t]") == 1


@pytest.mark.parametrize("key", ["\t", "1", "0", "\x1b", "z", "d"])
def test_target_switch_and_unknown_keys_do_not_clear(project, monkeypatch, capsys, key):
    menu = _fixed(project, monkeypatch, capsys)
    menu.handle(key)
    assert CLEAR not in capsys.readouterr().out


def test_arrow_keys_do_not_clear(project, monkeypatch, capsys):
    menu = _fixed(project, monkeypatch, capsys)
    for k in "\x1b[C":
        menu.handle(k)
    assert CLEAR not in capsys.readouterr().out


@pytest.mark.parametrize("key", ["l", "\x0c"])
def test_l_and_ctrl_l_clear_without_running_anything(project, monkeypatch, capsys, key):
    ran = []
    menu = _fixed(project, monkeypatch, capsys)
    menu.run = lambda cmd: ran.append(cmd) or 0
    menu.handle(key)
    assert CLEAR in capsys.readouterr().out and ran == []


def test_every_command_key_gets_a_divider(project, monkeypatch, capsys):
    menu = _fixed(project, monkeypatch, capsys)
    monkeypatch.setattr(menu, "settings", lambda: None)
    menu.ask = lambda p: ""
    for key in "sctprxoD?":
        menu.handle(key)
    out = capsys.readouterr().out
    for key, label in W.KEY_LABELS.items():
        if key != "l":
            assert f"── [{key}] {label} · X · " in out


def test_not_fixed_prints_divider_without_clearing(project, monkeypatch, capsys):
    menu = W.Menu(project, run=lambda cmd: 0)
    menu.handle("t")
    out = capsys.readouterr().out
    assert CLEAR not in out and "── [t] 상태 · " in out


def test_hc_log_gets_watcher_lines_and_commands(project, monkeypatch, capsys):
    menu = W.Menu(project, run=lambda cmd: 3)
    menu.handle("t")
    log = (project.var_dir / "hc.log").read_text()
    assert "── [t] 상태" in log and "$ hctrl status" in log and "종료 코드 3" in log


def test_watch_events_are_logged(project, monkeypatch):
    W.say(project, "[hctrl watch] 변경 감지: x")
    assert "변경 감지: x" in (project.var_dir / "hc.log").read_text()


def test_hc_log_rotates_once_past_1mb(project, monkeypatch):
    log = project.var_dir / "hc.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("x" * (W.LOG_MAX + 1))
    W.log_line(project, "new")
    old = log.with_name("hc.log.1")
    assert old.stat().st_size == W.LOG_MAX + 1 and "new" in log.read_text() and log.stat().st_size < 100
    log.write_text("y" * (W.LOG_MAX + 1))
    W.log_line(project, "again")
    assert log.with_name("hc.log.1").read_text().startswith("y") and not log.with_name("hc.log.2").exists()


def test_child_output_is_not_piped(project, monkeypatch):
    seen = {}

    def run(cmd, **kw):
        seen["kw"] = kw
        return 0
    W.Menu(project, run=run)._hctrl("status")
    assert seen["kw"] == {}  # the real runner is subprocess.call: nothing captured, questions stay visible


# ------------------------------------------------- target '전체': ask for the tab instead of ending
def _all_menu(project, monkeypatch, answers):
    menu, ran = _menu(project, monkeypatch, answers)
    menu.target = None
    return menu, ran


def test_r_with_all_target_asks_tab_then_agent(project, monkeypatch, capsys):
    menu, ran = _all_menu(project, monkeypatch, ["1", "a", "c"])
    prompts = []
    ask = menu.ask
    menu.ask = lambda p: prompts.append(p) or ask(p)
    menu.handle("r")
    assert menu.target == "X" and ran == [["restart", "--tab", "X"]]
    assert "재시작할 탭 번호" in prompts[0] and "[1] w1" in prompts[1]
    assert "[1] X" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["", "0", "2", "x", "\x1b", KeyboardInterrupt, EOFError])
@pytest.mark.parametrize("key", ["r", "x", "o", "D"])
def test_tab_key_with_all_target_cancels(project, monkeypatch, capsys, key, bad):
    menu, ran = _all_menu(project, monkeypatch, [bad])
    menu.handle(key)
    assert ran == [] and menu.target is None and CANCEL in capsys.readouterr().out


def test_tab_key_with_no_tabs_only_says_so(project, monkeypatch, capsys):
    menu, ran = _all_menu(project, monkeypatch, [])
    monkeypatch.setattr(menu, "tabs", lambda: [])
    menu.handle("r")
    assert ran == [] and "탭이 없습니다" in capsys.readouterr().out


def test_enter_and_unknown_keys_print_one_hint_without_clearing(project, monkeypatch, capsys):
    menu = _fixed(project, monkeypatch, capsys)
    ran = []
    menu.run = lambda cmd: ran.append(cmd) or 0
    capsys.readouterr()
    for key in ["\r", "\r", "\n", "z", "\x01"]:
        menu.handle(key)
    out = capsys.readouterr().out
    assert CLEAR not in out and ran == []
    assert out.count("Enter는 명령이 아닙니다") == 1  # repeated Enter is not echoed again
    assert "'z'는 메뉴 키가 아닙니다" in out and "메뉴 키가 아닙니다 (" not in out.split("'z'")[0]


def test_header_shows_running_version(project):
    from herdr_ctl import __version__
    menu = W.Menu(project, run=lambda cmd: 0, ask=lambda prompt: "")
    assert menu.header_lines()[0].endswith(f"  ·  hctrl v{__version__}")  # all tabs
    menu.handle("\t")
    assert menu.target == "X"
    assert menu.header_lines()[0].endswith(f"  ·  hctrl v{__version__}")  # one tab


# ------------------------------------------------- [r] with 10 or more agents: number + Enter
def _many(project, monkeypatch, answers, n=12):
    menu, ran = _menu(project, monkeypatch, answers)
    names = [f"a{i}" for i in range(1, n + 1)]
    monkeypatch.setattr(menu, "tabs", lambda: [{"name": "X", "closed": False, "running": True, "worktree": None,
                                                "changes": 0, "members": names}])
    return menu, ran


def test_r_ten_or_more_agents_take_a_number_and_enter(project, monkeypatch):
    menu, ran = _many(project, monkeypatch, ["11", "n"])
    prompts = []
    ask = menu.ask
    menu.ask = lambda p: prompts.append(p) or ask(p)
    menu.handle("r")
    assert ran == [["restart", "a11", "--no-handoff"]] and "[12] a12" in prompts[0]


def test_r_ten_or_more_agents_a_is_the_whole_tab(project, monkeypatch):
    menu, ran = _many(project, monkeypatch, ["a", "c"], n=10)
    menu.handle("r")
    assert ran == [["restart", "--tab", "X"]]


@pytest.mark.parametrize("bad", ["0", "13", "x", "a1", "-1", "1.5"])
def test_r_ten_or_more_agents_bad_number_is_asked_once_more(project, monkeypatch, capsys, bad):
    menu, ran = _many(project, monkeypatch, [bad, "3", "c"])
    menu.handle("r")
    out = capsys.readouterr().out
    assert ran == [["restart", "a3"]] and "목록의 번호가 아닙니다" in out


@pytest.mark.parametrize("answers", [[""], ["\x1b"], ["99", ""], ["99", "x"], [EOFError], ["99", KeyboardInterrupt]])
def test_r_ten_or_more_agents_cancel(project, monkeypatch, capsys, answers):
    menu, ran = _many(project, monkeypatch, answers)
    menu.handle("r")
    assert ran == [] and CANCEL in capsys.readouterr().out


def test_help_text_describes_numbers_not_names():
    assert "agent 번호" in W.HELP and "agent 이름" not in W.HELP


def test_r_nine_agents_is_still_one_key(project, monkeypatch):  # 경계: 9개까지는 한 글자 키
    menu, ran = _many(project, monkeypatch, ["9", "n"], n=9)
    menu.handle("r")
    assert ran == [["restart", "a9", "--no-handoff"]]


def test_r_ten_agents_is_the_first_number_and_enter_case(project, monkeypatch):  # 경계: 10개부터 번호+Enter
    menu, ran = _many(project, monkeypatch, ["10", "n"], n=10)
    menu.handle("r")
    assert ran == [["restart", "a10", "--no-handoff"]]
