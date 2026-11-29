"""Template editor (ui_page.html): member rename follows into flows/prompts/role details, the opencode model plan."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "src" / "herdr_ctl" / "ui_page.html"
SRC = PAGE.read_text()

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node가 없습니다")


def piece(name):
    m = re.search(rf"^(?:async )?function {name}\(.*?^}}\n", SRC, re.S | re.M) or re.search(rf"^const {name} = .*?;\n", SRC, re.M | re.S)
    assert m, name
    return m.group(0)


def node(js):
    return json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)


@needs_node
def test_rename_follows_flow_prompt_role_detail_and_one_liners():
    o = {"tab": {"orchestrator": {"kind": "claude", "goal": "coder를 지휘"}, "agents": {"coder": {"role": "구현", "kind": "claude"}, "tester": {"role": "coder 결과 테스트"}},
                 "shells": {"build": {}}},
         "flows": {"dev": {"steps": [{"agent": "coder", "prompt": "coder 가 구현, coder2는 그대로"}, {"shell": "build", "run": "make"}]}},
         "roles": {"@orch": "coder에게 맡긴다", "coder": "나는 coder", "tester": "`coder` 결과를 본다"}, "err": ""}
    js = "".join(piece(n) for n in ("renameKey", "renameRefs", "hasOrch", "editTplMembers", "editTplRename")) + \
        "const TPL_MEMBER_RE = /^[a-z][a-z0-9_-]{0,31}$/;" + f"const o = {json.dumps(o)};" + \
        "const ok = editTplRename(o, 'coder', 'dev1', false); const shell = editTplRename(o, 'build', 'make', true);" + \
        "const dup = editTplRename(o, 'tester', 'dev1', false); console.log(JSON.stringify({ok, shell, dup, o}));"
    r = node(js)
    o = r["o"]
    assert r["ok"] and r["shell"] and not r["dup"]
    assert list(o["tab"]["agents"]) == ["dev1", "tester"] and list(o["tab"]["shells"]) == ["make"]
    st = o["flows"]["dev"]["steps"]
    assert st[0]["agent"] == "dev1" and st[0]["prompt"] == "dev1 가 구현, coder2는 그대로" and st[1]["shell"] == "make"
    assert list(o["roles"]) == ["@orch", "dev1", "tester"]
    assert o["roles"]["@orch"] == "dev1에게 맡긴다" and o["roles"]["tester"] == "`dev1` 결과를 본다"
    assert o["tab"]["orchestrator"]["goal"] == "dev1를 지휘" and o["tab"]["agents"]["tester"]["role"] == "dev1 결과 테스트"
    assert "이미 있는" in o["err"]


def plan(**kw):
    a = {"hasProvider": True, "value": "p/new", "listed": False, "typing": False, "status": "ready", "fresh": False, "autoStarted": False, "autoDone": False, **kw}
    return node(piece("ocModelPlan") + f"console.log(JSON.stringify(ocModelPlan({json.dumps(a)})));")


def P(pending=False, auto=False, warn=False, failed=False):
    return {"pending": pending, "auto": auto, "warn": warn, "failed": failed}


@needs_node
def test_model_plan_missing_value_refreshes_once_then_warns():
    assert plan(listed=True) == P()
    assert plan(value="") == P()
    assert plan(typing=True)["warn"] is False  # "직접 입력" is the user's choice
    assert plan() == P(pending=True, auto=True)  # stale list: one forced refresh
    assert plan(autoStarted=True) == P(pending=True)  # asked already, answer pending: no second ask
    assert plan(status="loading") == P(pending=True)  # loading: just wait
    assert plan(fresh=True) == P(warn=True)  # a fresh list still lacks it
    assert plan(autoStarted=True, autoDone=True) == P(warn=True)  # the refresh request failed


@needs_node
def test_model_plan_does_not_wait_for_what_cannot_arrive():
    # a value without "provider/" is never in the list: warn at once, no pointless refresh
    assert plan(value="qwen3.8-max", hasProvider=False) == P(warn=True)
    # the last (re)load produced nothing (opencode missing/failing): the old list is no proof; say so, offer a retry
    assert plan(failed=True) == P(warn=True, failed=True)
    assert plan(failed=True, listed=True) == P()
    assert plan(failed=True, status="loading") == P(pending=True)  # a retry in flight is just waited for


def test_page_has_the_editor_and_model_texts():
    for text in ("⟳ 모델 목록 불러오는 중…", "⚠ 목록에 없는 모델", "ⓘ 이름을 바꾸면 flow 단계·prompt·역할 상세 속 이름도 같이 바뀝니다.",
                 "← 멤버로 돌아가기", '["basic", "기본"], ["members", "멤버"], ["flows", "flow"]', "loadModels();", "모델 목록을 새로 받지 못해 확인할 수 없습니다 (opencode models 실패 또는 일부만 출력)"):
        assert text in SRC, text
    assert '["roles", "역할 상세"]' not in SRC  # the role details open from each member now
    for fn in ("agentCard", "shellRow", "tabCx"):  # the tab screen and the editor share these
        assert f"function {fn}(" in SRC
    assert SRC.count("agentCard(") >= 3 and SRC.count("shellRow(") >= 3


@needs_node
def test_pending_model_selects_are_wired_like_the_normal_ones():
    """While the list loads, the shown provider/model selects still act: provider -> its first model (or keep the value
    when the list lacks it), model -> that model, 직접 입력 -> text box."""
    js = piece("h") + piece("ocModelPlan") + piece("modelControl") + """
class El { constructor(t){this.tag=t;this.kids=[];this.attrs={};this.on={};}
 append(...k){this.kids.push(...k)} setAttribute(k,v){this.attrs[k]=v} addEventListener(e,f){this.on[e]=f} }
global.Node = El; global.document = { createElement: (t) => new El(t), createTextNode: (t) => ({ text: String(t) }) };
global.setTimeout = () => {}; const typing = new WeakSet(); const TAB_CX = { changed() {} };
const S = { models: { claude: [], opencode: { p: ["p/a", "p/b"], q: ["q/x"] }, opencode_status: "loading" } };
const refreshModels = () => {};
const got = []; const spec = { kind: "opencode", model: "p/new" };
const el = modelControl(spec, (v) => got.push(v));
const [prov, model] = el.kids;
const fire = (sel, v) => sel.on.change({ target: { value: v } });
fire(prov, "q"); fire(prov, "p"); fire(prov, "p/zzz"); fire(model, "p/b"); fire(prov, "");
fire(prov, "__custom");
console.log(JSON.stringify({ got, typing: typing.has(spec) }));
"""
    r = node(js)
    assert r["got"] == ["q/x", "p/a", "p/new", "p/b", None] and r["typing"]
