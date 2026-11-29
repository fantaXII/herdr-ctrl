"""Check-result display (ui_page.html): names instead of paths, grouping inside one place, the bottom panel by tab."""
import json

from test_tpl_edit_ui import SRC, needs_node, node, piece

MSG = "bypass: 모든 권한 확인을 건너뜁니다."


def run(expr, *names):
    return node("".join(piece(n) for n in names) + f"console.log(JSON.stringify({expr}));")


def group(issues):
    return run(f"groupIssues({json.dumps(issues)})", "issueName", "groupIssues")


def w(path, msg=MSG, level="warning"):
    return {"level": level, "path": path, "message": msg}


@needs_node
def test_same_level_and_message_become_one_line_with_all_paths_in_the_title():
    g, = group([w("tabs.X.orchestrator.permission"), w("tabs.X.agents.coder.permission"), w("tabs.X.agents.tester.permission")])
    assert g["text"] == f"3개 · orchestrator, coder, tester: {MSG}" and g["first"] == "tabs.X.orchestrator.permission"
    assert g["title"].split("\n") == g["paths"] and len(g["paths"]) == 3


@needs_node
def test_one_path_shows_its_name_not_the_path_and_levels_stay_apart():
    r = group([w("tabs.X.agents.a.permission"), w("tabs.X.agents.b.permission", level="error"), w("session", "다른 말")])
    assert [g["level"] for g in r] == ["warning", "error", "warning"]
    assert r[0]["text"] == f"a: {MSG}" and r[0]["title"] == "tabs.X.agents.a.permission"
    assert r[2]["text"] == "session: 다른 말"


@needs_node
def test_issue_names_are_understandable():
    paths = ["tabs.X.agents.coder.permission", "tabs.X.shells.build.run", "tabs.X.orchestrator.permission", "tabs.X.worktree",
             "tabs.X.limits.max_steps_per_ask", "tabs.X", "flows.dev", "flows.dev.steps[0].agent", "flows.dev.steps[2].prompt", "session", "foo.bar"]
    names = run(f"{json.dumps(paths)}.map(issueName)", "issueName")
    assert names == ["coder", "build", "orchestrator", "worktree", "limits", "tabs.X", "dev", "dev 단계 1", "dev 단계 3", "session", "foo.bar"]


CTX = "{order: ['a','b','c'], label: (id) => id === 'b' ? 'Work (b)' : id, current: %s}"


def sections(issues, current="null"):
    return run(f"issueSections({json.dumps(issues)}, {CTX % current})", "issueName", "groupIssues", "issueSections")


@needs_node
def test_sections_current_tab_first_then_menu_order_then_flow_then_project():
    iss = [w("session", "p"), w("flows.dev.steps[0].agent", "f", "error"), w("tabs.c.agents.x.permission"), w("tabs.a.worktree", "wt"),
           w("tabs.b.agents.y.permission"), w("tabs.zzz.worktree", "unknown tab")]
    assert [s["key"] for s in sections(iss)] == ["t:a", "t:b", "t:c", "t:zzz", "flow", "project"]
    assert [s["key"] for s in sections(iss, "'c'")][:3] == ["t:c", "t:a", "t:b"]
    assert [s["key"] for s in sections(iss, "'none'")][0] == "t:a"  # a current tab without issues changes nothing
    r = sections(iss)
    assert [s["label"] for s in r] == ["a", "Work (b)", "c", "zzz", "flow", "프로젝트"]


@needs_node
def test_sections_count_both_levels_and_group_only_inside_a_tab():
    iss = [w("tabs.a.agents.x.permission"), w("tabs.a.agents.y.permission"), w("tabs.b.agents.x.permission"),
           w("tabs.a.agents.z.permission", "e", "error")]
    a, b = sections(iss)
    assert (a["nErr"], a["nWarn"]) == (1, 2) and (b["nErr"], b["nWarn"]) == (0, 1)
    assert [g["text"] for g in a["groups"]] == [f"2개 · x, y: {MSG}", "z: e"]  # no tab prefix; b's x is its own line
    assert [g["text"] for g in b["groups"]] == [f"x: {MSG}"]
    assert a["first"] == "tabs.a.agents.x.permission"  # the head and its click go to the section's first path


def test_bottom_panel_is_collapsed_by_default_and_errors_are_emphasised():
    assert "issuesOpen: false" in SRC
    assert '"ihead" + (nErr ? " has-err" : "")' in SRC
    assert ".issues .ihead.has-err { color: var(--err); font-weight: 800; }" in SRC
    assert ".issues .isec-head.has-err { color: var(--err); font-weight: 800; }" in SRC
    assert "issueScope()" in SRC and "이 탭 " in SRC
    assert SRC.count("S.issuesOpen = true") == 2
    assert 'issueList("", otherIssues())' in SRC
    assert "issueSections(S.issues" in SRC and "tabMenuOrder()" in SRC


@needs_node
def test_count_prefix_only_when_several_paths_are_joined():
    r = group([w("tabs.X.agents.a.permission"), w("tabs.X.agents.a.model"), w("tabs.X.agents.b.permission", "다른"),
               w("tabs.X.agents.c.permission", MSG, "error"), w("tabs.X.agents.d.permission", MSG, "error")])
    # the count is the number of joined paths (two paths of one member = 2); a single path has no prefix
    assert [g["text"] for g in r] == [f"2개 · a: {MSG}", "b: 다른", f"2개 · c, d: {MSG}"]
