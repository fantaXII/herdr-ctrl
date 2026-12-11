"""Settings page: a missing CLI or a model list that failed is told under the model control, and can be asked again."""
import json
import subprocess

import pytest
from conftest import always_found
from test_tpl_edit_ui import needs_node, node, piece
from test_ui import Client, FakeSessions

from herdr_ctl import agy
from herdr_ctl.ui import ApiError, UIServer

AGY_LIST = [("gemini-4-neon-high", "Gemini 4 Neon (High)")]
OC_LIST = {"zai": ["zai/glm-5.3"]}


# ---------------------------------------------------------------- agy.py
class Res:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.returncode = stdout, returncode


def test_agy_load_models_tells_a_failed_run_from_an_empty_list():
    def boom(exc):
        def run(*a, **k):
            raise exc
        return run
    for run in (boom(FileNotFoundError("agy")), boom(subprocess.TimeoutExpired("agy", 30)), lambda *a, **k: Res("not logged in", 1)):
        with pytest.raises(agy.ModelsError):
            agy.load_models(run=run)
        assert agy.list_models(run=run) == []
    assert agy.load_models(run=lambda *a, **k: Res("")) == []
    assert agy.load_models(run=lambda *a, **k: Res("a-1\tA 1\n", 1)) == [("a-1", "A 1")]  # a list wins over the exit code


# ---------------------------------------------------------------- server
class World:
    """What is installed and what the loaders return; counts the loader calls."""

    def __init__(self):
        self.installed = False
        self.calls = {"opencode": 0, "agents": 0, "agy": 0}

    def which(self, name):
        return "/usr/bin/" + name if self.installed else None

    def opencode(self):
        self.calls["opencode"] += 1
        return OC_LIST if self.installed else {}

    def agents(self):
        self.calls["agents"] += 1
        return ["build"] if self.installed else []

    def agy(self):
        self.calls["agy"] += 1
        if not self.installed:
            raise agy.ModelsError("missing")
        return AGY_LIST


def settled(s, **kw):
    import time
    m = s.models(wait=5, **kw)
    for _ in range(200):
        if "loading" not in (m["agy_status"], m["opencode_status"], m["opencode_agents_status"]):
            return m
        time.sleep(0.02)
        m = s.models(wait=5)
    raise AssertionError(m)


@pytest.fixture
def world():
    return World()


@pytest.fixture
def srv(tmp_path, world):
    s = UIServer("launcher", cwd=tmp_path, herdr=lambda session=None: FakeSessions(), which=world.which,
                 models=world.opencode, agents=world.agents, agy_models=world.agy)
    yield s
    s.httpd.server_close()


def test_failed_lists_load_again_on_a_new_page_but_not_while_polling(srv, world):
    m = settled(srv)
    assert m["installed"] == {"claude": False, "opencode": False, "agy": False}
    assert (m["agy_status"], m["agy_error"], m["opencode_status"], m["opencode_agents_status"]) == ("failed", "run", "failed", "failed")
    world.installed = True
    seen = dict(world.calls)
    m = settled(srv)  # the 2s polling GET
    assert world.calls == seen and m["agy_status"] == "failed" and m["installed"]["agy"]  # installed is not cached
    m = settled(srv, retry=True)
    assert m["agy"] == [list(AGY_LIST[0])] and (m["agy_status"], m["agy_error"]) == ("ready", None)
    assert m["opencode"] == OC_LIST and m["opencode_agents"] == ["build"]
    seen = dict(world.calls)
    settled(srv, retry=True)
    assert world.calls == seen  # nothing failed: nothing to load


def test_retry_keeps_the_older_opencode_list(srv, world):
    world.installed = True
    settled(srv)
    world.installed = False
    srv.api("POST", "/api/models/refresh", {"kind": "opencode"})
    m = settled(srv)
    assert m["opencode"] == OC_LIST and m["opencode_failed"] is True
    m = settled(srv, retry=True)
    assert m["opencode"] == OC_LIST and m["opencode_failed"] is True and world.calls["opencode"] == 3
    world.installed = True
    assert settled(srv, retry=True)["opencode_failed"] is False


def test_refresh_loads_only_the_asked_kind(srv, world):
    settled(srv)
    world.installed = True
    seen = dict(world.calls)
    m = srv.api("POST", "/api/models/refresh", {"kind": "claude"})
    assert world.calls == seen and m["installed"]["claude"]
    srv.api("POST", "/api/models/refresh", {"kind": "agy"})
    assert settled(srv)["agy_status"] == "ready" and world.calls == {**seen, "agy": seen["agy"] + 1}
    srv.api("POST", "/api/models/refresh", {"kind": "opencode"})
    assert settled(srv)["opencode"] == OC_LIST
    assert world.calls == {"opencode": seen["opencode"] + 1, "agents": seen["agents"] + 1, "agy": seen["agy"] + 1}
    for kind in ("nope", "", ["agy"]):
        with pytest.raises(ApiError) as e:
            srv.api("POST", "/api/models/refresh", {"kind": kind})
        assert e.value.status == 400


def test_refresh_without_a_kind_loads_every_list(srv, world):
    settled(srv)
    world.installed = True
    seen = dict(world.calls)
    srv.api("POST", "/api/models/refresh", None)
    m = settled(srv)
    assert world.calls == {"opencode": seen["opencode"] + 1, "agents": seen["agents"] + 1, "agy": seen["agy"] + 1}
    assert m["agy_status"] == "ready" and m["opencode"] == OC_LIST and m["installed"]["agy"]


def test_agy_ran_but_listed_nothing(tmp_path):
    s = UIServer("launcher", cwd=tmp_path, herdr=lambda session=None: FakeSessions(), which=always_found,
                 models=lambda: OC_LIST, agy_models=list)
    try:
        m = settled(s)
        assert (m["agy_status"], m["agy_error"]) == ("failed", "empty")
    finally:
        s.httpd.server_close()


def test_retry_query_and_unknown_kind_over_http(tmp_path, world):
    s = UIServer("launcher", cwd=tmp_path, herdr=FakeSessions(), which=world.which,
                 models=world.opencode, agents=world.agents, agy_models=world.agy).start()
    try:
        c = Client(s)
        c.login()
        assert c.json("GET", "/api/models")[1]["agy_status"] == "failed"
        world.installed = True
        assert c.json("GET", "/api/models")[1]["agy_status"] == "failed"
        assert c.json("GET", "/api/models?retry=1")[1]["agy_status"] == "ready"
        assert c.json("POST", "/api/models/refresh", {"kind": "nope"})[0] == 400
    finally:
        s.stop()


# ---------------------------------------------------------------- page
DOM = """
class El { constructor(t){this.tag=t;this.kids=[];this.attrs={};this.on={};this.open=true}
 append(...k){this.kids.push(...k)} setAttribute(k,v){this.attrs[k]=v} addEventListener(e,f){this.on[e]=f} }
global.Node = El; global.document = { createElement: (t) => new El(t), createTextNode: (t) => ({ text: String(t) }) };
const text = (e) => e.text !== undefined ? e.text : e.kids.map(text).join("");
const all = (e, tag) => [...(e.tag === tag ? [e] : []), ...(e.kids || []).flatMap((k) => all(k, tag))];
const typing = new WeakSet(); const TAB_CX = { changed() {} }; const retrying = new Map();
"""
PIECES = ("h", "code", "ocModelPlan", "modelProblem", "modelNotice", "modelControl", "agyModelGroups", "agyModelState",
          "EFFORTS", "AGY_EFFORT_RE", "AGY_LABEL_EFFORT_RE")


def draw(kind, models, model=None, notices=True):
    js = DOM + "".join(piece(n) for n in PIECES) + f"""
const retryModels = () => {{}}; const refreshModels = () => {{}}; global.setTimeout = () => {{}};
const S = {{ models: {json.dumps(models)}, modelsFresh: true }};
const el = modelControl({json.dumps({"kind": kind, **({"model": model} if model else {})})}, () => {{}}, TAB_CX, "(기본)", {json.dumps(notices)});
console.log(JSON.stringify({{ text: text(el), buttons: all(el, "button").map(text), selects: all(el, "select").length, inputs: all(el, "input").length }}));
"""
    return node(js)


def models(kind, state):
    m = {"claude": ["opus", "sonnet"], "opencode": {}, "opencode_status": "ready", "opencode_failed": False, "agy": [], "agy_status": "ready",
         "agy_error": None, "installed": {"claude": True, "opencode": True, "agy": True}}
    if state in ("ok", "missing"):
        m.update(opencode=OC_LIST, agy=[list(AGY_LIST[0])])
    if state == "missing":
        m["installed"][kind] = False
        if kind != "claude":  # nothing was ever loaded
            m.update({"opencode": {}, "opencode_status": "failed", "opencode_failed": True, "agy": [], "agy_status": "failed", "agy_error": "run"})
    if state == "failed":
        m.update(opencode_status="failed", opencode_failed=True, agy_status="failed", agy_error="run")
    if state == "empty":
        m.update(agy_status="failed", agy_error="empty")
    if state == "loading":
        m.update(opencode_status="loading", agy_status="loading")
    return m


@needs_node
@pytest.mark.parametrize("kind", ["claude", "opencode", "agy"])
def test_notice_for_a_missing_cli(kind):
    r = draw(kind, models(kind, "missing"))
    assert f"⚠ {kind}가 설치되어 있지 않습니다 (PATH에서 찾을 수 없음). 설치한 뒤 다시 확인하세요." in r["text"]
    assert r["buttons"] == ["다시 확인"] and r["text"].count("⚠") == 1
    assert (r["selects"], r["inputs"]) == ((1, 0) if kind == "claude" else (0, 1))  # the control stays usable
    fb = draw(kind, models(kind, "missing"), notices=False)
    assert "⚠" not in fb["text"] and fb["buttons"] == []


@needs_node
@pytest.mark.parametrize("kind", ["claude", "opencode", "agy"])
def test_notice_for_failed_ok_and_loading(kind):
    failed = draw(kind, models(kind, "failed"), model="zai/old" if kind == "opencode" else None)
    if kind == "claude":  # its list is in the code
        assert "⚠" not in failed["text"] and failed["selects"] == 1
    else:
        assert f"⚠ {kind} 모델 목록을 불러오지 못했습니다. 터미널에서 {kind} models가 되는지 확인하세요." in failed["text"]
        assert failed["buttons"] == ["다시 시도"] and failed["text"].count("⚠") == 1 and failed["inputs"] == 1
        fb = draw(kind, models(kind, "failed"), model="zai/old" if kind == "opencode" else None, notices=False)
        assert "⚠" not in fb["text"] and fb["buttons"] == []
    ok = draw(kind, models(kind, "ok"))
    assert "⚠" not in ok["text"] and "불러오는 중" not in ok["text"] and ok["selects"] >= 1
    loading = draw(kind, models(kind, "loading"))
    assert ("모델 목록 불러오는 중…" in loading["text"]) is (kind != "claude") and "⚠" not in loading["text"]
    assert loading["text"].count("불러오는 중") <= 1 and loading["buttons"] == []


@needs_node
def test_agy_empty_list_stale_list_warning_and_old_server():
    r = draw("agy", models("agy", "empty"))
    assert "⚠ agy 모델 목록이 비어 있습니다. agy에 로그인되어 있는지 확인하세요." in r["text"] and r["buttons"] == ["다시 시도"]
    assert "⚠ 목록에 없는 모델" in draw("opencode", models("opencode", "ok"), model="zai/gone")["text"]
    for kind in ("claude", "opencode", "agy"):
        old = models(kind, "ok")
        del old["installed"], old["agy_error"]
        assert "⚠" not in draw(kind, old)["text"]


@needs_node
def test_retry_button_asks_once_toasts_when_nothing_changed_and_rechecks_after_install():
    base = models("agy", "missing")
    js = DOM.replace("const retrying = new Map(); ", "").replace("const retrying = new Map();", "") + \
        "".join(piece(n) for n in ("modelProblem", "modelsLoading", "setModels", "refreshModels", "retryModels", "settleRetries", "retrying")) + f"""
const S = {{ models: {json.dumps(base)}, data: {{ edited: true }} }}; const EDIT = null;
let posts = [], toasts = [], checks = 0, reply = {json.dumps(base)};
const api = async (m, p, body) => {{ posts.push(body); return JSON.parse(JSON.stringify(reply)); }};
const toast = (t) => toasts.push(t); const runCheck = () => checks++; const rerenderModels = () => {{}}; const pollModels = () => {{}};
(async () => {{
  await Promise.all([retryModels("agy"), retryModels("agy")]);
  const first = {{ posts: posts.length, toasts: toasts.slice(), checks, left: retrying.size }};
  reply = {json.dumps({**models("agy", "ok")})};
  await retryModels("agy");
  console.log(JSON.stringify({{ first, posts, toasts, checks, data: S.data, left: retrying.size }}));
}})();
"""
    r = node(js)
    assert r["first"] == {"posts": 1, "toasts": ["agy를 아직 PATH에서 찾을 수 없습니다"], "checks": 0, "left": 0}
    assert r["posts"] == [{"kind": "agy"}] * 2 and len(r["toasts"]) == 1  # fixed: no second toast
    assert r["checks"] == 1 and r["data"] == {"edited": True} and r["left"] == 0
