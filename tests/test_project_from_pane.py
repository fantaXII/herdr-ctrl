"""A pane of a worktree tab runs outside the project folder (~/.herdr/worktrees/...): hctrl finds its project from the
private pane registry (orchestrator.register_panes), after --project, HC_PROJECT and the current folder."""
import pytest

from conftest import make_project
from herdr_ctl import cli, orchestrator
from herdr_ctl.state import write_json


@pytest.fixture
def world(tmp_path, monkeypatch):
    proj = make_project(tmp_path, name="projA")
    other = make_project(tmp_path, name="projB")
    outside = tmp_path / "elsewhere" / "worktrees" / "t1"  # what herdr makes: a folder with no .herdr-flow above it
    outside.mkdir(parents=True)
    write_json(orchestrator.registry_path(), {
        "sess|w1:p3": {"root": str(proj.root.resolve()), "member": "orch", "type": "orch", "tab": "T"},
        "sess|w1:p4": {"root": str((tmp_path / "gone").resolve()), "member": "x", "type": "agent", "tab": "T"},  # root is no project
    })
    monkeypatch.chdir(outside)
    return proj, other, outside


def in_pane(monkeypatch, session="sess", pane="w1:p3"):
    monkeypatch.setenv("HERDR_SESSION", session)
    monkeypatch.setenv("HERDR_PANE_ID", pane)


def test_registered_pane_outside_the_project_finds_it(world, monkeypatch):
    proj, _, _ = world
    in_pane(monkeypatch)
    assert cli.resolve_project(None).root == proj.root


def test_template_project_uses_the_same_order(world, monkeypatch):
    proj, _, _ = world

    class A:
        project = None
    assert cli._template_project(A()) is None  # not in a pane: nothing
    in_pane(monkeypatch)
    assert cli._template_project(A()).root == proj.root
    assert cli._template_project(A(), need=True).root == proj.root


def test_session_comes_from_the_socket_path_when_herdr_session_is_missing(world, monkeypatch):
    proj, _, _ = world
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p3")
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/home/u/.config/herdr/sessions/sess/herdr.sock")
    assert cli.resolve_project(None).root == proj.root


@pytest.mark.parametrize("env", [
    {},  # not a herdr pane
    {"HERDR_SESSION": "sess", "HERDR_PANE_ID": "w9:p9"},  # a pane nobody registered
    {"HERDR_SESSION": "other", "HERDR_PANE_ID": "w1:p3"},  # same pane id in another herdr session
    {"HERDR_SESSION": "sess", "HERDR_PANE_ID": "w1:p4"},  # registered, but its root is not a project
    {"HERDR_PANE_ID": "w1:p3"},  # session unknown
])
def test_other_panes_keep_the_old_error(world, monkeypatch, capsys, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(cli.Fail, match="현재 위치에서 프로젝트를 찾을 수 없습니다"):
        cli.resolve_project(None)
    assert cli._template_project(type("A", (), {"project": None})()) is None


def test_project_option_and_hc_project_come_first(world, monkeypatch):
    proj, other, _ = world
    in_pane(monkeypatch)
    assert cli.resolve_project(str(other.root)).root == other.root  # --project
    monkeypatch.setenv("HC_PROJECT", str(other.root))
    assert cli.resolve_project(None).root == other.root  # HC_PROJECT beats the pane
    assert cli.resolve_project(str(proj.root)).root == proj.root  # --project beats HC_PROJECT


def test_an_explicit_path_that_is_no_project_is_not_replaced_by_the_pane(world, monkeypatch, tmp_path):
    in_pane(monkeypatch)
    with pytest.raises(cli.Fail, match="프로젝트를 찾을 수 없습니다"):
        cli.resolve_project(str(tmp_path / "nowhere"))


def test_the_current_folder_wins_over_the_pane(world, monkeypatch):
    _, other, _ = world
    in_pane(monkeypatch)
    monkeypatch.chdir(other.root)
    assert cli.resolve_project(None).root == other.root


def test_a_command_runs_from_a_worktree_folder_without_project(world, monkeypatch, capsys):
    """End to end: `hctrl status`-like command from outside the project, only the pane tells the project."""
    proj, _, _ = world
    in_pane(monkeypatch)
    assert cli.load_ctx(type("A", (), {"project": None})()).project.root == proj.root
