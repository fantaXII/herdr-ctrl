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
    m = re.search(rf"^(?:async )?function {name}\(.*?^}}\n", SRC, re.S | re.M) or re.search(rf"^(?:const|let) {name} = .*?;\n", SRC, re.M | re.S)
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
    js = piece("h") + piece("ocModelPlan") + piece("modelProblem") + piece("modelNotice") + piece("modelControl") + """
class El { constructor(t){this.tag=t;this.kids=[];this.attrs={};this.on={};}
 append(...k){this.kids.push(...k)} setAttribute(k,v){this.attrs[k]=v} addEventListener(e,f){this.on[e]=f} }
global.Node = El; global.document = { createElement: (t) => new El(t), createTextNode: (t) => ({ text: String(t) }) };
global.setTimeout = () => {}; const typing = new WeakSet(); const TAB_CX = { changed() {} };
const S = { models: { claude: [], opencode: { p: ["p/a", "p/b"], q: ["q/x"] }, opencode_status: "loading" } };
const refreshModels = () => {}; const retrying = new Map(); const retryModels = () => {};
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


@needs_node
def test_policy_boxes_parse_delete_and_summarize():
    js = "".join(piece(n) for n in ("policyDuration", "policyCount", "policyDeny", "setPolicy", "policySeconds", "policySummary", "POLICY_DEFAULT")) + """
const t = {unattended: "approve"};
setPolicy(t, "answer_timeout", policyDuration(" 20m "));
setPolicy(t, "max_answers_per_ask", policyCount("12"));
setPolicy(t, "deny", policyDeny("rm -rf\\n\\n  git push  \\n"));
const full = JSON.parse(JSON.stringify(t)); const sum = policySummary(t);
const dflt = {unattended_policy: {answer_timeout: "600s", max_answers_per_ask: 30}};
const bad = {}; setPolicy(bad, "max_answers_per_ask", policyCount("1.5")); setPolicy(bad, "answer_timeout", policyDuration("600"));
const badSum = policySummary(bad);
setPolicy(t, "answer_timeout", policyDuration("")); setPolicy(t, "max_answers_per_ask", policyCount("  ")); setPolicy(t, "deny", policyDeny("\\n \\n"));
console.log(JSON.stringify({full, sum, dsum: policySummary(dflt), bad, badSum, emptied: t}));"""
    r = node(js)
    assert r["full"]["unattended_policy"] == {"answer_timeout": "20m", "max_answers_per_ask": 12, "deny": ["rm -rf", "git push"]}
    assert r["sum"] == ["답변 대기 20m", "답변 상한 12", "deny 2개"]
    assert r["dsum"] == []                                      # defaults are not summarized
    assert r["bad"]["unattended_policy"] == {"max_answers_per_ask": "1.5", "answer_timeout": 600}  # wrong form is kept for config.py to refuse
    assert r["badSum"] == ["답변 상한 1.5"]
    assert "unattended_policy" not in r["emptied"] and r["emptied"]["unattended"] == "approve"  # all empty → key gone, mode stays


@needs_node
def test_whole_page_script_parses():
    js = re.findall(r"<script>(.*?)</script>", SRC, re.S)[-1]
    r = subprocess.run(["node", "--check", "-"], input=js, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[:600]


@needs_node
def test_policy_flood_work_timeout_and_auto_summary_helpers():
    js = "".join(piece(n) for n in ("policyDuration", "policyCount", "policyDeny", "policyFlood", "setPolicy", "policySeconds", "policySummary",
                                   "POLICY_DEFAULT", "fmtLeft", "autoSummary")) + """
const t = {};
setPolicy(t, "flood_guard", policyFlood(false, "5m", ""));
const a = JSON.stringify(t.unattended_policy); const s1 = policySummary(t);
setPolicy(t, "flood_guard", policyFlood(true, "5m", "9")); const b = JSON.stringify(t.unattended_policy); const s2 = policySummary(t);
setPolicy(t, "flood_guard", policyFlood(false, "", "")); setPolicy(t, "answer_work_timeout", policyDuration("45m"));
const s3 = policySummary(t); setPolicy(t, "answer_work_timeout", policyDuration("30m")); const s4 = policySummary(t);
setPolicy(t, "llm_retry_max", policyCount("3")); setPolicy(t, "llm_retry_interval", policyDuration("90s")); setPolicy(t, "stall_notice", policyDuration("20m")); setPolicy(t, "llm_error_patterns", policyDeny("접속자 폭주")); const s5 = policySummary(t);
console.log(JSON.stringify({a, s1, b, s2, s3, s4, s5, left: [fmtLeft(59), fmtLeft(3725)],
  off: autoSummary({mode: "off", ended: "시간 기준 종료"}), nul: autoSummary(null),
  time: autoSummary({mode: "approve", interval: true, kind: "time", left_s: 90, flood_guard: {window: 600, max: 20}}),
  count: autoSummary({mode: "questions", interval: true, kind: "count", budget: {answers: 5, steps: null}, used: {answers: 2}, flood_guard: null}),
  start: autoSummary({mode: "approve", interval: false})}));"""
    r = node(js)
    assert r["a"] == '{"flood_guard":{"window":"5m"}}' and r["s1"] == ["폭주 감지 5m/20회"]
    assert r["b"] == '{"flood_guard":false}' and r["s2"] == ["폭주 감지 꺼짐"]
    assert r["s3"] == ["작성 대기 45m"] and r["s4"] == []  # 30m is the default
    assert r["s5"] == ["LLM 재개 3회", "LLM 재개 간격 90s", "LLM 오류 문구 1개", "멈춤 알림 20m"]
    assert r["left"] == ["0분 59초", "1시간 2분"]
    assert r["off"] == "off · 마지막 종료: 시간 기준 종료" and r["nul"] == "상태를 읽지 못했습니다"
    assert r["time"] == "approve (질문 + 승인) · 남은 시간 1분 30초 · 폭주 감지 10분 20회"
    assert r["count"] == "answer (질문만) · 답변 3회 남음 · 폭주 감지 꺼짐"
    assert r["start"] == "approve (질문 + 승인) · 설정 파일의 시작 기본 모드 (구간 아님)"


def test_policy_defaults_match_config_for_llm_retry():
    from herdr_ctl.config import DEFAULT_POLICY
    page = (Path(__file__).resolve().parent.parent / "src" / "herdr_ctl" / "ui_page.html").read_text()
    assert f"llm_retry_max: {DEFAULT_POLICY['llm_retry_max']}, llm_retry_interval: {int(DEFAULT_POLICY['llm_retry_interval'])}," in page
    # the interval box is a number + unit select (default unit 초): its placeholder is the default in seconds
    assert f'dflt: "s", range: DUR_RANGE.llm_retry_interval,\n          placeholder: "{int(DEFAULT_POLICY["llm_retry_interval"])}"' in page
    assert 'placeholder: "10 (기본)"' in page
