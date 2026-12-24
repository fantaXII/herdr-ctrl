"""Launcher page (ui_page.html): the unregistered-folder notice, which buttons are primary, and the question asked
before opening another folder's session."""
import json

from conftest import always_found
from test_tpl_edit_ui import needs_node, node, piece
from test_ui import Client, FakeSessions

from herdr_ctl.ui import UIServer

# a page with just enough DOM: h() builds plain objects, the server is `W`
STUB = r"""
const W = __WORLD__;
const posts = [], asked = [], toasts = [];
let answer = true, focused = 0;
const h = (tag, attrs, ...kids) => ({ tag, attrs: attrs || {}, kids: kids.flat().filter((k) => k !== null && k !== undefined && k !== false),
  append(...k) { this.kids.push(...k); }, addEventListener() {}, focus() { focused++; }, value: (attrs || {}).value || "" });
const code = (t) => h("code", {}, t), desc = (...p) => h("p", {}, ...p);
const els = {};
const $ = (id) => els[id] || (els[id] = { kids: [], replaceChildren(...k) { this.kids = k; }, classList: { add() {} } });
const location = { hash: "" };
const confirm = (m) => { asked.push(m); return answer; };
const toast = (m) => toasts.push(m);
const unsaved = () => false;
const api = async (method, path, body) => {
  if (method === "GET" && path === "/api/state") return { cwd: W.cwd, cwd_project: W.cwd_project, start: W.start };
  if (method === "GET" && path === "/api/projects") return W.rows;
  posts.push([path, body]);
  if (path === "/api/projects" && W.fail) { const e = new Error("taken"); e.status = W.fail; throw e; }
  return { name: body.name || "new", message: "ok" };
};
const S = { created: new Set(), mode: W.mode || "launcher", cwd: W.cwd, root: W.root };
const text = (n) => typeof n === "string" ? n : n.kids.map(text).join("");
const all = (n) => typeof n === "string" ? [] : [n, ...n.kids.flatMap(all)];
const buttons = () => $("app").kids.flatMap(all).filter((n) => n.tag === "button");
const click = async (label) => { await buttons().find((b) => text(b) === label).attrs.onclick(); };
const primary = () => buttons().filter((b) => b.attrs.class === "primary").map(text);
"""
PIECES = ("base", "isCwdProject", "confirmOpen", "addProject", "showLauncher", "openSession", "finish")
ROWS = [{"name": "projA", "root": "/w/projA", "has_config": True, "exists": True, "running": True},
        {"name": "projB", "root": "/w/projB", "has_config": True, "exists": True, "running": False}]


def run(body, **world):
    w = {"cwd": "/w/other", "cwd_project": None, "start": None, "rows": ROWS, **world}
    return node(STUB.replace("__WORLD__", json.dumps(w)) + "".join(piece(n) for n in PIECES)
                + "(async () => {" + body + "})();")


@needs_node
def test_unregistered_folder_shows_notice_with_the_only_primary_button():
    r = run("""await showLauncher();
        const first = text($("app").kids[0]), p = primary();
        await click("이 폴더를 추가하고 설정");
        console.log(JSON.stringify({ first, p, posts, hash: location.hash, labels: buttons().map(text) }));""")
    assert "현재 폴더 other는 아직 등록되지 않았습니다" in r["first"] and "/w/other" in r["first"]
    assert r["p"] == ["이 폴더를 추가하고 설정"]
    assert "projA 열기" in r["labels"] and "projB 열기" in r["labels"]
    assert r["posts"] == [["/api/projects", {"path": "/w/other"}]] and r["hash"] == "#/project/new"


@needs_node
def test_notice_add_that_fails_focuses_the_name_field():
    for status, want in ((409, 1), (400, 1), (500, 0)):
        r = run("""await showLauncher(); await click("이 폴더를 추가하고 설정");
            console.log(JSON.stringify({ toasts, focused, hash: location.hash }));""", fail=status)
        assert r == {"toasts": ["taken"], "focused": want, "hash": ""}


@needs_node
def test_current_project_is_primary_and_the_notice_goes_once_registered():
    r = run("""await showLauncher(); const before = buttons().map(text);
        W.cwd = "/w/projA"; W.cwd_project = "projA"; await showLauncher();
        console.log(JSON.stringify({ before, p: primary(), after: buttons().map(text) }));""")
    assert "이 폴더를 추가하고 설정" in r["before"] and "이 폴더를 추가하고 설정" not in r["after"]
    assert r["p"] == ["projA 열기", "추가하고 설정"]


@needs_node
def test_session_mode_launcher_is_unchanged():
    r = run("""await showLauncher(); console.log(JSON.stringify({ labels: buttons().map(text), p: primary() }));""",
            mode="session")
    assert r["labels"] == ["설정", "설정", "추가하고 설정"] and r["p"] == ["추가하고 설정"]


@needs_node
def test_opening_another_project_asks_first_and_cancel_does_nothing():
    r = run("""await showLauncher(); answer = false;
        await click("projA 열기"); await click("projB 열기"); const cancelled = posts.length;
        answer = true; await click("projB 열기");
        console.log(JSON.stringify({ asked, cancelled, posts }));""")
    a, b = r["asked"][0], r["asked"][1]
    assert "현재 폴더가 아닌 projA의 실행 중인 세션에 접속합니다" in a and "/w/other" in a and "/w/projA" in a and "계속" in a
    assert "현재 폴더가 아닌 projB의 세션을 엽니다" in b
    assert r["cancelled"] == 0 and r["posts"] == [["/api/open", {"name": "projB"}]]


@needs_node
def test_not_asked_for_the_current_or_the_named_start_project():
    body = """await showLauncher(); await click("projB 열기"); console.log(JSON.stringify({ asked, posts }));"""
    for world in ({"cwd": "/w/projB/src", "cwd_project": "projB", "start": "projB"}, {"start": "projB"},
                  {"cwd": "/w/projA", "cwd_project": "projA", "start": "projB"}):
        r = run(body, **world)
        assert r["asked"] == [] and len(r["posts"]) == 1, world
    # a copy of projB's folder: its config gives cwd_project (and start) the same name, the folder is another one
    r = run(body, cwd="/w/copy", cwd_project="projB", start="projB")
    assert len(r["asked"]) == 1


@needs_node
def test_save_and_open_asks_before_saving_except_for_a_config_made_here():
    body = """S.project = "projB"; S.issues = []; S.exists = true; answer = false; let saves = 0;
        const dirty = () => true, save = async () => { saves++; return true; };
        await finish(); const cancelled = [saves, posts.length];
        S.created.add("projB"); await finish();
        S.created.clear(); S.exists = false; await finish();
        console.log(JSON.stringify({ cancelled, asked: asked.length, saves, opened: posts.length }));"""
    # finish() takes dirty / save from the body's scope, so it has to be defined there
    r = node(STUB.replace("__WORLD__", json.dumps({"cwd": "/w/other", "cwd_project": None, "start": None, "rows": ROWS}))
             + "".join(piece(n) for n in PIECES if n != "finish")
             + "(async () => {" + body.replace("await finish(); const", piece("finish") + "await finish(); const") + "})();")
    assert r == {"cancelled": [0, 0], "asked": 1, "saves": 2, "opened": 2}


def test_state_tells_the_folder_is_registered_after_adding(tmp_path):
    s = UIServer("launcher", cwd=tmp_path, herdr=FakeSessions(), which=always_found).start()
    try:
        c = Client(s)
        c.login()
        assert c.json("GET", "/api/state")[1]["cwd_project"] is None
        st, res = c.json("POST", "/api/projects", {"path": str(tmp_path)})
        assert st == 200 and c.json("GET", "/api/state")[1]["cwd_project"] == res["name"]
    finally:
        s.stop()
