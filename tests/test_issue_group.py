"""Check-result display (ui_page.html): same-message grouping, collapsed bottom panel, project-screen list."""
from test_tpl_edit_ui import SRC, needs_node, node, piece

MSG = "bypass: 모든 권한 확인을 건너뜁니다."


def group(issues):
    js = piece("issueName") + piece("groupIssues") + f"const r = groupIssues({__import__('json').dumps(issues)});" + \
        "console.log(JSON.stringify(r.map(g => ({level: g.level, text: g.text, title: g.title, first: g.first, names: g.names, paths: g.paths}))));"
    return node(js)


@needs_node
def test_same_level_and_message_become_one_line_with_all_paths_in_the_title():
    r = group([{"level": "warning", "path": "tabs.X.orchestrator.permission", "message": MSG},
               {"level": "warning", "path": "tabs.X.agents.coder.permission", "message": MSG},
               {"level": "warning", "path": "tabs.X.agents.tester.permission", "message": MSG}])
    assert len(r) == 1
    g = r[0]
    assert g["text"] == f"orchestrator, coder, tester: {MSG}" and g["first"] == "tabs.X.orchestrator.permission"
    assert g["title"].split("\n") == g["paths"] and len(g["paths"]) == 3  # every full path stays reachable


@needs_node
def test_different_level_or_message_stay_apart_and_a_single_issue_keeps_its_path():
    r = group([{"level": "warning", "path": "tabs.X.agents.a.permission", "message": MSG},
               {"level": "error", "path": "tabs.X.agents.b.permission", "message": MSG},
               {"level": "warning", "path": "session", "message": "다른 말"}])
    assert [g["level"] for g in r] == ["warning", "error", "warning"]
    assert r[0]["text"] == f"tabs.X.agents.a.permission: {MSG}" and r[0]["title"] == ""
    assert r[2]["text"] == "session: 다른 말"


@needs_node
def test_names_across_tabs_carry_the_tab_and_duplicates_collapse():
    r = group([{"level": "warning", "path": "tabs.X.agents.c.permission", "message": MSG},
               {"level": "warning", "path": "tabs.Y.agents.c.permission", "message": MSG},
               {"level": "warning", "path": "tabs.Y.shells.s.run", "message": MSG},
               {"level": "warning", "path": "tabs.Y.agents.c.model", "message": MSG}])
    assert r[0]["names"] == ["X/c", "Y/c", "Y/s"]


def test_bottom_panel_is_collapsed_by_default_and_errors_are_emphasised():
    assert "issuesOpen: false" in SRC
    assert '"ihead" + (nErr ? " has-err" : "")' in SRC
    assert ".issues .ihead.has-err { color: var(--err); font-weight: 800; }" in SRC
    assert "issueScope()" in SRC and "이 탭 " in SRC
    assert SRC.count("S.issuesOpen = true") == 2  # warning-ack cancel and error-blocked save still open it
    assert 'issueList("", otherIssues())' in SRC  # project screen shows what no other screen shows
