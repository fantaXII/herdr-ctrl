"""The permission a NEW tab's work agents get (docs/hctrl_nonstop.md §6 R3): every way of making a tab, the exceptions,
and that what already exists is left alone. ui_page.html's side is in test_agy.py."""
import copy
import json

import pytest
import yaml

from herdr_ctl import oc2, ocadapter, templates
from herdr_ctl import unattended as ua
from herdr_ctl.config import check_data, new_agent_permission, set_new_tab_permissions
from herdr_ctl.init_cmd import run_init, run_init_template
from herdr_ctl.project import Project
from herdr_ctl.ui import default_config
from conftest import always_found, make_ctx, make_project
from test_init_cli import scripted

MAJORS = [1, 2, None]  # installed opencode: 1.x, 2.x, version unknown


@pytest.fixture
def opencode(monkeypatch):
    def installed(major):
        monkeypatch.setattr(ocadapter, "opencode_major", lambda *a, **k: major)
    installed(2)
    return installed


@pytest.mark.parametrize("kind, unattended, major, permission", [
    ("claude", False, None, "auto"), ("claude", True, None, "auto"), (None, False, 2, "auto"),
    ("opencode", False, 2, "auto"), ("opencode", True, 2, "edit"), ("opencode", False, 1, "edit"),
    ("opencode", False, None, "edit"), ("agy", False, 2, "edit"), ("codex", False, 2, "edit")])
def test_the_one_place_that_decides(kind, unattended, major, permission):
    assert new_agent_permission(kind, unattended, lambda: major) == permission


def test_only_work_agents_without_a_permission_are_written():
    tab = {"orchestrator": {"kind": "claude"}, "unattended": False,  # YAML's bare `off`
           "agents": {"a": {"kind": "claude"}, "b": {"kind": "claude", "permission": "ask"}}, "shells": {"s": {}}}
    set_new_tab_permissions(tab, lambda: 2)
    assert tab["agents"] == {"a": {"kind": "claude", "permission": "auto"}, "b": {"kind": "claude", "permission": "ask"}}
    assert "permission" not in tab["orchestrator"] and tab["shells"] == {"s": {}}


@pytest.mark.parametrize("unattended", ["off", "questions", "approve"])
@pytest.mark.parametrize("kind, major", [("claude", 2), ("opencode", 1), ("opencode", 2), ("opencode", None), ("agy", 2)])
@pytest.mark.parametrize("name", sorted(templates.builtin_names()))
def test_no_builtin_team_starts_with_an_error(opencode, name, kind, major, unattended):
    opencode(major)
    t = copy.deepcopy(templates.load(name, builtin=True))
    tab = t["tab"]
    tab["unattended"] = unattended
    for spec in [*tab["agents"].values(), tab["orchestrator"]]:
        if kind != "claude":
            spec["kind"] = kind
            spec.pop("model", None)
    made, flows, _ = templates.instantiate(t, "work1")
    got = {s["permission"] for s in made["agents"].values()}
    want = "auto" if kind == "claude" or (kind, major, unattended) == ("opencode", 2, "off") else "edit"
    assert got == {want} and "permission" not in made["orchestrator"]
    cfg, issues = check_data({"session": "s", "tabs": {"work1": made}, "flows": flows}, which=always_found,
                             opencode_major=lambda: major)
    assert cfg is not None, issues
    assert not [i for i in issues if i.path.endswith(".permission")], issues


def test_init_from_a_template_writes_the_permission(tmp_path, opencode, capsys):
    p = Project("t", tmp_path)
    assert run_init_template(p, "dev-team", which=always_found)
    tab = yaml.safe_load(p.config_path.read_text())["tabs"]["dev-team"]
    assert {s["permission"] for s in tab["agents"].values()} == {"auto"} and "permission" not in tab["orchestrator"]


def test_a_template_keeps_the_permission_it_names(opencode):
    t = copy.deepcopy(templates.load("dev-team", builtin=True))
    first = next(iter(t["tab"]["agents"]))
    t["tab"]["agents"][first]["permission"] = "ask"
    made, _, _ = templates.instantiate(t, "work1")
    assert made["agents"][first]["permission"] == "ask"


def test_tab_add_writes_only_the_new_tab(tmp_path, opencode, capsys):
    p = make_project(tmp_path)
    before = yaml.safe_load(p.config_path.read_text())["tabs"]
    answers = ["Z", "n", "3", "z1", "claude/haiku", "a", "z2", "opencode", "b", "z3", "agy", "c", "n", "n"]
    assert run_init(p, scripted(answers), add_tab="Z", which=always_found)
    after = yaml.safe_load(p.config_path.read_text())["tabs"]
    assert {n: s["permission"] for n, s in after.pop("Z")["agents"].items()} == {"z1": "auto", "z2": "auto", "z3": "edit"}
    assert after == before  # agents that leave it out still do: they stay `edit`
    cfg, _ = check_data(yaml.safe_load(p.config_path.read_text()), which=always_found)
    assert cfg.member("x1").permission == "edit"


@pytest.mark.parametrize("major, tester", [(2, "auto"), (1, "edit"), (None, "edit")])
def test_the_first_config_of_the_settings_page(tmp_path, opencode, major, tester):
    opencode(major)
    [tab] = default_config(Project("p", tmp_path))["tabs"].values()
    assert [s["permission"] for s in tab["agents"].values()] == ["auto", tester]
    assert "permission" not in tab["orchestrator"]


NEW_TAB = """
session: projA
tabs:
  work1:
    orchestrator: none
    agents:
      c1: { kind: claude, permission: auto }
      o1: { kind: opencode, model: zai/glm-4.7, permission: auto }
"""


def test_a_new_tabs_auto_agents_get_the_refusals(tmp_path):
    ctx = make_ctx(make_project(tmp_path, NEW_TAB))  # no orchestrator: the refusals do not depend on one
    tab = ctx.cfg.tab("work1")
    path = ua.build_claude_settings(ctx, tab, ctx.cfg.member("c1"))
    assert "PreToolUse" in json.loads(path.read_text())["hooks"]  # claude: dangerous and protected calls are refused
    rules = oc2.permissions_for(ctx.cfg.member("o1"), ctx)
    assert {"action": "shell", "resource": "*push*", "effect": "ask"} in rules  # opencode 2.x: asked, the bridge refuses
