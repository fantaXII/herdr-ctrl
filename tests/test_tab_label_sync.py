"""Tab display titles reach the _hc menu and the settings UI (F5) at once; concurrent config writes are serialised."""
import textwrap
import threading

import pytest
import yaml

from herdr_ctl import watch as W
from herdr_ctl.herdr import HerdrError
from herdr_ctl.state import config_lock, digest
from herdr_ctl.tabops import _edit_config
from herdr_ctl.ui import ApiError, UIServer
from herdr_ctl.up import pull_titles, up
from conftest import SAMPLE, always_found, make_ctx, make_project


def title_of(project, tab="X"):
    return (yaml.safe_load(project.config_path.read_text())["tabs"][tab] or {}).get("title")


def titled(tmp_path, title="tab-name"):
    return make_project(tmp_path, textwrap.dedent(SAMPLE.replace("  X:\n", f"  X:\n    title: {title}\n", 1)))


def menu_for(project, answers=()):
    ran, prompts, seq = [], [], iter(answers)

    def ask(prompt):
        prompts.append(prompt)
        return next(seq)
    menu = W.Menu(project, run=lambda cmd: ran.append(cmd[cmd.index("--project") + 2:]) or 0, ask=ask)
    return menu, ran, prompts


# ---- _hc menu
def test_menu_shows_title_and_id_but_commands_take_the_id(tmp_path, capsys):
    menu, ran, prompts = menu_for(titled(tmp_path), ["1", "2"])
    assert [t["label"] for t in menu.tabs()] == ["tab-name (X)", "Y"]
    menu.handle("x")  # target 전체: pick by number
    assert "[1] tab-name (X)  [2] Y" in capsys.readouterr().out
    assert menu.target == "X" and prompts[1].startswith("'tab-name (X)' 탭:")
    assert ran == [["tab", "end", "X"]]
    assert "[1/2] tab-name (X) ▶" in menu.header_lines()[0]
    menu.handle("t")
    assert "· tab-name (X) ·" in capsys.readouterr().out and ran[-1] == ["status", "X"]


def test_menu_restart_prompt_and_wait_prefix_use_the_label(tmp_path, monkeypatch):
    project = titled(tmp_path)
    menu, ran, prompts = menu_for(project, ["a", "f"])
    tab = {**menu.tabs()[0], "running": True}
    monkeypatch.setattr(menu, "tabs", lambda: [tab])
    menu.target = "X"
    menu.handle("r")
    assert "탭 'tab-name (X)' 전체" in prompts[0] and ran == [["restart", "--tab", "X", "--fresh"]]
    menu.target = None
    member = tab["members"][0]
    monkeypatch.setattr(W.llmwait, "load", lambda *_a: {member: {"n": 1}})
    monkeypatch.setattr(W.llmwait, "level", lambda _e: "ok")
    monkeypatch.setattr(W.llmwait, "describe", lambda _e: "복구됨")
    assert f"tab-name (X)/{member}" in menu.wait_lines([tab])[0]


def test_menu_without_title_looks_as_before(project, capsys):
    menu, ran, _ = menu_for(project, [""])
    assert [t["label"] for t in menu.tabs()] == ["X", "Y"]
    menu.handle("x")
    assert "[1] X  [2] Y" in capsys.readouterr().out and ran == []


# ---- settings UI
@pytest.fixture
def live(project):
    ctx = make_ctx(project)
    up(ctx, start_watch=False)
    srv = UIServer("session", cwd=project.root, start=project, herdr=lambda _s: ctx.h, which=always_found,
                   models=lambda: {})
    ctx.h.session_list = lambda: [{"name": ctx.cfg.session, "status": "running"}]
    yield ctx, srv
    srv.httpd.server_close()


def rename_x(ctx, label="로그인"):
    ctx.h.tab_rename(ctx.state["tabs"]["X"]["tab_id"], label)


def test_get_config_has_the_herdr_name_and_a_version_that_saves(live):
    ctx, srv = live
    rename_x(ctx)
    got = srv.get_config(ctx.project)
    assert got["data"]["tabs"]["X"]["title"] == "로그인"
    assert got["version"] == digest(ctx.project.config_path.read_text())
    assert "로그인-build" in {t["label"] for t in ctx.h.tab_list()}
    saved = srv.save_config(ctx.project, {"data": got["data"], "version": got["version"]})
    assert saved["version"] == digest(ctx.project.config_path.read_text())
    assert title_of(ctx.project) == "로그인"


@pytest.mark.parametrize("where", ["session_list", "tab_list", "tab_rename"])
def test_get_config_answers_when_herdr_fails(live, monkeypatch, where):
    ctx, srv = live
    rename_x(ctx)
    before = ctx.project.config_path.read_text()

    def boom(*_a, **_k):
        raise HerdrError("x", "boom")
    monkeypatch.setattr(ctx.h, where, boom)
    got = srv.get_config(ctx.project)
    assert got["version"] == digest(ctx.project.config_path.read_text()) and got["data"]["tabs"]["X"] is not None
    if where != "tab_rename":  # that one fails only after the title was saved
        assert ctx.project.config_path.read_text() == before


def test_get_config_with_a_broken_config_reports_the_parse_error(live):
    ctx, srv = live
    ctx.project.config_path.write_text("tabs: [\n")
    got = srv.get_config(ctx.project)
    assert got["parse_error"] and got["version"] == digest("tabs: [\n")


def test_save_is_refused_when_a_title_was_pulled_while_it_was_checked(live, monkeypatch):
    ctx, srv = live
    got = srv.get_config(ctx.project)
    check = srv.check

    def check_then_pull(project, data):
        rename_x(ctx)
        pull_titles(make_ctx(project, ctx.h))
        return check(project, data)
    monkeypatch.setattr(srv, "check", check_then_pull)
    with pytest.raises(ApiError) as e:
        srv.save_config(ctx.project, {"data": got["data"], "version": got["version"]})
    assert e.value.status == 409 and title_of(ctx.project) == "로그인"


# ---- concurrent writers
def test_stale_pull_does_not_overwrite_a_saved_title(live):
    ctx, srv = live
    rename_x(ctx)
    stale = make_ctx(ctx.project, ctx.h)  # read before the UI save below
    data = yaml.safe_load(ctx.project.config_path.read_text())
    data["tabs"]["X"]["title"] = "저장한 이름"
    srv.save_config(ctx.project, {"data": data, "version": digest(ctx.project.config_path.read_text())})
    assert pull_titles(stale, rename_rest=True) == []
    assert title_of(ctx.project) == "저장한 이름"


@pytest.mark.parametrize("label", ["로그인", "Y"])  # applied / refused (taken by another tab)
def test_a_second_pull_judged_before_the_first_reports_nothing(live, label):
    ctx, _ = live
    rename_x(ctx, label)
    other = make_ctx(ctx.project, ctx.h)
    tab_list, first = ctx.h.tab_list, []

    def tab_list_then_other_pull(*a):
        rows = tab_list(*a)
        if not first:  # the other pull runs after this one read the config and the records
            first.append(None)
            first[0] = pull_titles(other)
        return rows
    mine = make_ctx(ctx.project, ctx.h)
    ctx.h.tab_list = tab_list_then_other_pull
    assert pull_titles(mine) == [] and len(first[0]) == 1


def test_edit_config_waits_for_the_config_lock(project):
    ctx = make_ctx(project)
    done = threading.Event()

    def edit():
        _edit_config(ctx, lambda d: d["tabs"]["X"].update(title="뒤"))
        done.set()
    with config_lock(project):
        t = threading.Thread(target=edit, daemon=True)
        t.start()
        assert not done.wait(0.3) and title_of(project) is None
    assert done.wait(5) and title_of(project) == "뒤"
