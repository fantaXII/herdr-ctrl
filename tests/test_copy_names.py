"""Tab copy / team template: how a taken member or flow name gets its new name (copyName in ui_page.html)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "src" / "herdr_ctl" / "ui_page.html"
NAME_RE = "/^[a-z][a-z0-9_-]{0,31}$/"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node가 없습니다")


def run(cases):
    """cases: [(n, used, srcId, newId, max, useNameRe)] -> results."""
    m = re.search(r"^function copyName\(.*?^}\n", PAGE.read_text(), re.S | re.M)
    assert m, "copyName not found"
    js = (m.group(0) + f"const NAME_RE = {NAME_RE};\n"
          + f"const cases = {json.dumps(cases)};\n"
          + "console.log(JSON.stringify(cases.map(([n, used, s, nw, max, re]) => "
            "copyName(n, new Set(used), s, nw, max, re ? NAME_RE : null))));")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def one(n, used, src, new, max=32, re_=True):
    return run([[n, used, src, new, max, re_]])[0]


def test_free_name_stays():
    assert one("designer", ["coder"], "a", "b") == "designer"


def test_new_id_suffix_is_appended():
    assert one("designer", ["designer"], "design-review-team", "design-review-team2") == "designer2"


def test_source_id_inside_name_is_replaced():
    assert one("designer-design-review-team", ["designer-design-review-team"],
               "design-review-team", "design-review-team2") == "designer-design-review-team2"
    assert one("coder-Old", ["coder-old"], "old", "new") == "coder-new"


def test_source_id_only_replaced_as_a_whole_piece():
    assert one("manager", ["manager"], "a", "b") == "manager2"  # 'a' inside a word is left alone
    assert one("qa-lead", ["qa-lead"], "qa", "qa2") == "qa2-lead"
    assert one("lead_qa", ["lead_qa"], "qa", "new") == "lead_new"
    assert one("qatester", ["qatester"], "qa", "qa2") == "qatester2"  # suffix rule, not a mid-word replace
    assert one("a-b-a", ["a-b-a"], "a", "x") == "x-b-x"


def test_number_goes_up_when_candidate_taken_or_no_suffix():
    assert one("designer", ["designer", "designer2"], "design-review-team", "design-review-team2") == "designer3"
    assert one("designer", ["designer"], "a", "totally-other") == "designer2"
    assert one("designer", ["designer", "designer2", "designer3"], "a", "b") == "designer4"
    assert one("coder2", ["coder2"], "a", "b") == "coder3"  # trailing digits are replaced, not stacked


def test_32_char_limit():
    long = "a" * 32
    out = one(long, [long], "x", "y")
    assert out == "a" * 31 + "2" and len(out) == 32
    out = one(long, [long, "a" * 31 + "2"], "x", "y")
    assert out == "a" * 31 + "3"
    # suffix candidate too long → falls back to numbering
    assert one(long, [long], "t", "t9") == "a" * 31 + "2"


def test_invalid_name_gets_a_valid_one():
    assert one("Designer", [], "a", "b") == "designer2"  # uppercase is not a valid member name; no endless loop


def test_flow_names():
    used = ["design-draft"]
    assert one("design-draft", used, "design-review-team", "design-review-team2", 64, False) == "design-draft2"
    assert one("design-draft", used + ["design-draft2"], "design-review-team", "design-review-team2", 64, False) == "design-draft3"
    assert one("free-flow", used, "a", "b", 64, False) == "free-flow"


def test_no_duplicate_top_level_function_names():
    """A second `function x(` silently replaces the first in the page script."""
    names = re.findall(r"^(?:async )?function\s+([A-Za-z_$][\w$]*)\s*\(", PAGE.read_text(), re.M)
    dups = sorted({n for n in names if names.count(n) > 1})
    assert not dups, f"ui_page.html에 중복된 함수 선언: {dups}"


def test_redraw_keeps_the_caret():
    """redrawKeepCaret puts the caret back where it was (cut to the new value; trimmed leading spaces shift it)."""
    m = re.search(r"^function redrawKeepCaret\(.*?^}\n", PAGE.read_text(), re.S | re.M)
    assert m
    js = m.group(0) + """
let cur;
const $ = () => cur;
const mk = (value, s, e) => ({ id: "x", value, selectionStart: s, selectionEnd: e, focus() {}, setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; } });
const run = (before, after, s, e) => { const el = mk(before, s, e); cur = el; global.document = { activeElement: el };
  redrawKeepCaret(() => { cur = mk(after, 0, 0); }); return [cur.selectionStart, cur.selectionEnd]; };
console.log(JSON.stringify([run("abXcd", "abXcd", 3, 3), run("abc ", "abc", 4, 4), run(" ab", "ab", 2, 2), run("abcd", "abcd", 1, 3)]));
"""
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [[3, 3], [3, 3], [1, 1], [1, 3]]


@pytest.mark.parametrize("kind", ["tpl", "tab"])
def test_copying_a_builtin_team_renames_what_its_texts_call(kind):
    """debug-team added (or a tab of it copied) where its member names are taken: steps, prompts, role texts, the work
    folder and `hctrl loop <tab>` all name the new ones; a tab copy leaves commands' plain words alone."""
    from herdr_ctl import templates as T
    page = PAGE.read_text()

    def piece(name):
        m = re.search(rf"^function {name}\(.*?^}}\n", page, re.DOTALL | re.MULTILINE) or \
            re.search(rf"^(?:const|let) {name} = .*?;\n", page, re.DOTALL | re.MULTILINE)
        assert m, name
        return m.group(0)
    tpl = T.load("debug-team")
    src = {"name": "debug-team", "tab": tpl["tab"], "flows": tpl["flows"], "roles": tpl["roles"]}
    if kind == "tab":
        tab, flows, texts = T.instantiate(tpl, "debug-team")
        flows["debug-loop"]["steps"].insert(2, {"shell": "test", "run": "run investigator .herdr-flow/work/debug-team/t",
                                                "fail_to": "fixer"})
    taken = {"investigator": {"kind": "claude"}, "fixer": {"kind": "claude"}}
    data = {"tabs": {"old": {"orchestrator": "none", "agents": taken}}, "flows": {}}
    names = ("copyName", "renameRefs", "hasOrch", "allMembers", "copyPlan", "copyTab", "tplSource", "tabSource", "clone",
             "autoPerm", "autoFor", "newAutoDefault", "refillAuto", "tabUnattended")
    setup_stubs = "const newAutoOn = () => false;\n"
    setup = f"const data = {json.dumps(data)}; const tpl = {json.dumps(src)};\n"
    if kind == "tab":
        setup += (f"data.tabs['debug-team'] = {json.dumps(tab)}; data.flows = {json.dumps(flows)};\n"
                  f"const roleTexts = {json.dumps(texts)};\n")
    js = (f"const NAME_RE = {NAME_RE};\n" + "".join(piece(n) for n in names) + setup_stubs + setup + f"""
const S = {{ data, roleTexts: {"roleTexts" if kind == "tab" else "{}"}, copies: {{}} }}; const changed = () => {{}}; const toast = () => {{}};
const source = {"tabSource('debug-team')" if kind == "tab" else "tplSource(tpl)"};
const id = "bugs2";
copyTab({{ src: source, id, flows: true, roles: true }}, copyPlan(source, id), true);
console.log(JSON.stringify({{ flows: S.data.flows, roles: S.roleTexts, agents: Object.keys(S.data.tabs[id].agents) }}));""")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr[-600:]
    r = json.loads(out.stdout)
    new = r["agents"][0]
    assert new != "investigator" and r["agents"][1] != "fixer"
    flow = r["flows"]["debug-loop2" if kind == "tab" else "debug-loop"]
    assert flow["steps"][0]["agent"] == new and flow["steps"][-1]["agent"] == "bugs2-orch"
    assert f"`--to {new}`" in flow["steps"][-1]["prompt"] and ".herdr-flow/work/bugs2/repro.md" in flow["steps"][-1]["prompt"]
    orch = r["roles"]["bugs2-orch"]
    assert "hctrl loop bugs2 --detach" in orch and f"--to {new}" in orch and "work/debug-team/" not in orch
    assert ".herdr-flow/work/bugs2/repro.md" in r["roles"][new]
    if kind == "tab":
        assert flow["steps"][2]["run"] == "run investigator .herdr-flow/work/bugs2/t"


def test_a_copied_tab_can_still_recompute_what_the_page_filled_in():
    """A tab just added and then copied: the copy's filled-in permission follows its unattended mode too, a picked one stays."""
    page = PAGE.read_text()

    def piece(name):
        m = re.search(rf"^function {name}\(.*?^}}\n", page, re.DOTALL | re.MULTILINE) or \
            re.search(rf"^(?:const|let) {name} = .*?;\n", page, re.DOTALL | re.MULTILINE)
        assert m, name
        return m.group(0)
    names = ("copyName", "renameRefs", "hasOrch", "allMembers", "copyPlan", "copyTab", "tabSource", "clone",
             "autoPerm", "autoFor", "newAutoDefault", "refillAuto", "tabUnattended")
    js = (f"const NAME_RE = {NAME_RE};\n" + "".join(piece(n) for n in names) + """
const newAutoOn = () => true; const changed = () => {}; const toast = () => {};
const S = { ocMajor: 2, roleTexts: {}, copies: {}, data: { flows: {}, tabs: { a: { orchestrator: { kind: 'claude' }, agents: {
  made: { kind: 'opencode' }, mine: { kind: 'opencode', permission: 'auto' } } } } } };
newAutoDefault(S.data.tabs.a.agents.made, false);
copyTab({ src: tabSource('a'), id: 'b' }, copyPlan(tabSource('a'), 'b'), true);
const t = S.data.tabs.b; t.unattended = 'approve';
for (const x of Object.values(t.agents)) refillAuto(x, true);
console.log(JSON.stringify(Object.values(t.agents).map((x) => x.permission)));""")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr[-600:]
    assert json.loads(out.stdout) == ["edit", "auto"]

