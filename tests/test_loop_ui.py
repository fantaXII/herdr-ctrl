"""Stage 4: loops in the settings page. The server makes the flow (loopgen on the page's unsaved data), the page shows it."""
import copy
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import always_found, make_ctx, make_project

from herdr_ctl import loopgen
from herdr_ctl import ui as U
from herdr_ctl.state import digest
from herdr_ctl.templates import tab_flows
from herdr_ctl.ui import ApiError, UIServer
from herdr_ctl.up import up

CONFIG = """
session: projA
tabs:
  dev:
    orchestrator: { kind: claude, model: opus }
    agents:
      coder: { kind: claude, model: sonnet, role: "구현" }
      tester: { kind: claude, model: sonnet, role: "테스트" }
    shells:
      build: {}
  solo:
    orchestrator: none
    agents:
      one: { kind: claude, model: sonnet }
flows:
  old:
    tab: dev
    steps:
      - { agent: coder, prompt: "p" }
"""
PAGE = Path(U.__file__).with_name("ui_page.html").read_text()
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node가 없습니다")


@pytest.fixture
def cx(tmp_path):
    ctx = make_ctx(make_project(tmp_path, CONFIG))
    ctx.project.ensure_dirs()
    return ctx


@pytest.fixture
def srv(cx):
    return UIServer("session", start=cx.project, herdr=lambda session=None: cx.h, which=always_found)


def post(srv, path, body):
    return srv.api("POST", f"/api/project/projA/{path}", body)


def data_of(cx):
    return yaml.safe_load(cx.project.config_path.read_text())


def bad(srv, path, body, text=""):
    with pytest.raises(ApiError) as e:
        post(srv, path, body)
    assert e.value.status == 400 and text in str(e.value), str(e.value)


# ---------------------------------------------------------------- server: make a loop
def test_make_loop_uses_the_unsaved_page_data_and_writes_nothing(cx, srv):
    text = cx.project.config_path.read_text()
    data = data_of(cx)
    data["tabs"]["dev"]["agents"]["reviewer"] = {"kind": "claude", "role": "검토"}  # added in the page, not saved
    res = post(srv, "loop", {"data": data, "tab": "dev", "steps": ["coder", "reviewer"], "judge": "reviewer", "fail_to": "coder",
                             "rounds": 2, "role_texts": {"reviewer": "# 역할: 꼼꼼히 본다\n\n상세\n"}})
    assert res["name"] == "dev-loop" and res["flow"]["rounds"] == 2
    steps = res["flow"]["steps"]
    assert [s["agent"] for s in steps] == ["coder", "reviewer"] and steps[1]["fail_to"] == "coder"
    assert "reviewer(역할: 꼼꼼히 본다)" in steps[1]["prompt"] and "work/dev/task.md" in steps[0]["prompt"]
    same = loopgen.build_flow(data, "dev", ["coder", "reviewer"], "reviewer", "coder", rounds=2,
                              roles={"reviewer": "꼼꼼히 본다"})
    assert (res["name"], res["flow"]) == same  # the one set of rules
    assert cx.project.config_path.read_text() == text  # the server does not write config.yaml
    assert "dev-loop" not in (data.get("flows") or {})  # nor the posted data


def test_make_loop_with_a_test_command_and_role_file(cx, srv):
    (cx.project.roles_dir / "coder.md").write_text("# 역할: 파일의 역할\n\n상세\n")
    res = post(srv, "loop", {"data": data_of(cx), "tab": "dev", "steps": ["coder"], "judge": "build", "fail_to": "coder",
                             "run": "pytest -q --junitxml={junit}"})
    steps = res["flow"]["steps"]
    assert steps[-1] == {"shell": "build", "run": "pytest -q --junitxml={junit}", "fail_to": "coder"}
    assert "coder(역할: 파일의 역할)" in steps[0]["prompt"]
    assert "rounds" not in res["flow"]


def test_make_loop_names_do_not_clash_with_unsaved_flows(cx, srv):
    data = data_of(cx)
    data["flows"]["dev-loop"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "x"}]}
    res = post(srv, "loop", {"data": data, "tab": "dev", "steps": ["coder", "tester"], "judge": "tester", "fail_to": "coder"})
    assert res["name"] == "dev-loop-2"


def test_make_loop_refuses_bad_input_with_a_message(cx, srv):
    ok = {"data": data_of(cx), "tab": "dev", "steps": ["coder", "tester"], "judge": "tester", "fail_to": "coder"}
    bad(srv, "loop", {**ok, "data": None}, "형식")
    bad(srv, "loop", {**ok, "data": {"tabs": {"dev": 3}}}, "형식")
    bad(srv, "loop", {**ok, "data": {"tabs": {"dev": {"agents": ["x"]}}}}, "형식")
    bad(srv, "loop", {**ok, "data": {"tabs": {}, "flows": "x"}}, "형식")
    bad(srv, "loop", {**ok, "tab": "nope"}, "nope")
    bad(srv, "loop", {**ok, "tab": 3}, "확인")
    bad(srv, "loop", {**ok, "steps": "coder"}, "확인")
    bad(srv, "loop", {**ok, "steps": ["coder", 3]}, "확인")
    bad(srv, "loop", {**ok, "judge": None}, "확인")
    bad(srv, "loop", {**ok, "rounds": "3"}, "확인")
    bad(srv, "loop", {**ok, "rounds": True}, "확인")
    bad(srv, "loop", {**ok, "rounds": 11})  # loopgen's own range check
    bad(srv, "loop", {**ok, "steps": ["coder", "dev-orch"], "judge": "dev-orch"}, "orchestrator")
    bad(srv, "loop", {**ok, "steps": ["coder", "ghost"], "judge": "ghost"}, "ghost")
    bad(srv, "loop", {**ok, "judge": "coder"})  # nothing earlier to go back to
    bad(srv, "loop", {**ok, "fail_to": "tester"})
    bad(srv, "loop", {**ok, "run": "make test"})  # an agent judges: no command
    bad(srv, "loop", {"data": data_of(cx), "tab": "solo", "steps": ["one"], "judge": "one", "fail_to": "one"})
    bad(srv, "loop", {"data": data_of(cx), "tab": "solo", "steps": ["one"], "judge": "build", "fail_to": "one", "run": "x"})
    assert post(srv, "loop", ok)["name"] == "dev-loop"


# ---------------------------------------------------------------- server: register / remove a test command
def made(cx, srv, **kw):
    data = data_of(cx)
    res = post(srv, "loop", {"data": data, "tab": "dev", "steps": ["coder", "tester"], "judge": "tester", "fail_to": "coder", **kw})
    data["flows"][res["name"]] = res["flow"]
    return data, res["name"]


def test_test_command_moves_the_verdict_to_a_shell_and_back(cx, srv):
    data, name = made(cx, srv)
    before = copy.deepcopy(data)
    flow = post(srv, "loop-test", {"data": data, "flow": name, "run": " pytest -q --junitxml={junit} "})["flow"]
    assert data == before  # the posted data is not changed
    a, b, c = flow["steps"]
    assert "fail_to" not in b and b["agent"] == "tester" and "판정해줘" not in b["prompt"] and "테스트" in b["prompt"]
    assert c == {"shell": "build", "run": "pytest -q --junitxml={junit}", "fail_to": "coder"}
    assert a == data["flows"][name]["steps"][0]
    data["flows"][name] = flow
    again = post(srv, "loop-test", {"data": data, "flow": name, "run": "make test"})["flow"]
    assert again["steps"][2]["run"] == "make test" and again["steps"][:2] == flow["steps"][:2]
    data["flows"][name] = again
    back = post(srv, "loop-test", {"data": data, "flow": name, "run": ""})["flow"]
    assert back == before["flows"][name]  # exactly what the loop was: the generated sentences come back too


def test_test_command_keeps_what_the_user_wrote(cx, srv):
    data, name = made(cx, srv)
    mine = "tester야, 내가 쓴 지시. 판정해줘 라는 말도 있음"
    data["flows"][name]["steps"][1]["prompt"] = mine
    flow = post(srv, "loop-test", {"data": data, "flow": name, "run": "make test"})["flow"]
    assert flow["steps"][1]["prompt"] == mine
    data["flows"][name] = flow
    back = post(srv, "loop-test", {"data": data, "flow": name, "run": ""})["flow"]
    assert back["steps"][1] == {"agent": "tester", "prompt": mine, "fail_to": "coder"}
    # an edit made while it was a shell loop is kept as well
    flow["steps"][1]["prompt"] = "새 지시"
    data["flows"][name] = flow
    assert post(srv, "loop-test", {"data": data, "flow": name, "run": ""})["flow"]["steps"][1]["prompt"] == "새 지시"


def test_test_command_on_the_dev_team_prompts(cx, srv):
    from herdr_ctl import templates
    tpl = yaml.safe_load((Path(U.__file__).parent / "builtin_templates" / "dev-team.yaml").read_text())
    flow = copy.deepcopy(tpl["flows"]["dev-loop"])
    flow["tab"] = "dev"
    flow["steps"][2]["agent"] = "dev-orch"
    judge_prompt = flow["steps"][1]["prompt"].replace("dev-team", "dev")
    flow["steps"][1]["prompt"] = judge_prompt
    data = data_of(cx)
    data["flows"]["dev-loop"] = flow
    out = post(srv, "loop-test", {"data": data, "flow": "dev-loop", "run": "pytest -q"})["flow"]
    assert "PASS" not in out["steps"][1]["prompt"] and "테스트로 작성해줘" in out["steps"][1]["prompt"]
    data["flows"]["dev-loop"] = out
    back = post(srv, "loop-test", {"data": data, "flow": "dev-loop", "run": ""})["flow"]
    assert back["steps"][1]["prompt"] == judge_prompt and templates  # round trip, nothing lost


def test_test_command_needs_a_shell_and_a_safe_shape(cx, srv):
    data = data_of(cx)
    del data["tabs"]["dev"]["shells"]
    data["flows"]["lp"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}, {"agent": "tester", "prompt": "b", "fail_to": "coder"}]}
    bad(srv, "loop-test", {"data": data, "flow": "lp", "run": "make"}, "쉘 창을 먼저 추가")
    data = data_of(cx)
    data["flows"]["two"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}, {"agent": "tester", "prompt": "b", "fail_to": "coder"},
                                                    {"agent": "coder", "prompt": "c", "fail_to": "coder"}]}
    bad(srv, "loop-test", {"data": data, "flow": "two", "run": "make"}, "flow 화면")
    data["flows"]["plain"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}]}
    bad(srv, "loop-test", {"data": data, "flow": "plain", "run": "make"}, "flow 화면")
    data["flows"]["tabless"] = {"steps": [{"agent": "coder", "prompt": "a"}, {"agent": "one", "prompt": "b", "fail_to": "coder"}]}
    bad(srv, "loop-test", {"data": data, "flow": "tabless", "run": "make"})
    bad(srv, "loop-test", {"data": data, "flow": "ghost", "run": "make"}, "읽을 수 없습니다")
    bad(srv, "loop-test", {"data": data, "flow": 3, "run": "make"}, "확인")
    bad(srv, "loop-test", {"data": data, "flow": "two", "run": None}, "확인")
    bad(srv, "loop-test", {"data": None, "flow": "two", "run": "x"}, "형식")
    # a shell loop whose only earlier step is the one it returns to cannot give the verdict back to an agent
    data["flows"]["sh"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}, {"shell": "build", "run": "x", "fail_to": "coder"}]}
    bad(srv, "loop-test", {"data": data, "flow": "sh", "run": ""}, "agent")
    # the writer step that the shell follows is not a verdict step: it cannot be taken for one
    data["flows"]["bare"] = {"tab": "dev", "steps": [{"agent": "tester", "prompt": "a"}, {"shell": "build", "run": "x", "fail_to": "tester"}]}
    bad(srv, "loop-test", {"data": data, "flow": "bare", "run": ""}, "agent")


def test_page_flow_rule_matches_tab_flows():
    data = yaml.safe_load(CONFIG)
    data["flows"].update({"free": {"steps": [{"agent": "coder", "prompt": "x"}, {"shell": "build", "run": "y"}]},
                          "mixed": {"steps": [{"agent": "coder", "prompt": "x"}, {"agent": "one", "prompt": "y"}]},
                          "orch": {"steps": [{"agent": "dev-orch", "prompt": "x"}]},
                          "other": {"tab": "solo", "steps": [{"agent": "coder", "prompt": "x"}]},
                          "upper": {"tab": "DEV", "steps": [{"agent": "coder", "prompt": "x"}]}})
    if shutil.which("node") is None:
        pytest.skip("node가 없습니다")
    js = piece("tabFlowNames") + piece("allMembers") + piece("hasOrch") + \
        f"const d = {json.dumps(data)}; console.log(JSON.stringify(Object.keys(d.tabs).map((t) => tabFlowNames(d, t))));"
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got == [sorted_flows(data, t) for t in data["tabs"]]


def sorted_flows(data, t):
    return tab_flows(data, t)


# ---------------------------------------------------------------- server: a running session
def run_session(cx, srv):
    cx.h.sessions["projA"] = "running"
    up(cx, start_watch=False)
    return cx.project.flow_dir / "orchestrator-dev.md"


def put_config(cx, srv, mutate):
    text = cx.project.config_path.read_text()
    data = yaml.safe_load(text)
    mutate(data)
    return srv.save_config(cx.project, {"data": data, "version": digest(text)})


def test_save_rewrites_the_orchestrator_rules_without_prompting(cx, srv):
    rules = run_session(cx, srv)
    assert "dev-loop" not in rules.read_text()
    sent = {k: list(a.prompts) for k, a in cx.h.agents.items()}
    flow = post(srv, "loop", {"data": data_of(cx), "tab": "dev", "steps": ["coder", "tester"], "judge": "tester", "fail_to": "coder"})
    res = put_config(cx, srv, lambda d: d["flows"].update({flow["name"]: flow["flow"]}))
    assert "dev-loop" in rules.read_text()
    assert any("orchestrator 규칙 파일" in x and "dev-orch" in x for x in res["followed"]), res["followed"]
    assert {k: list(a.prompts) for k, a in cx.h.agents.items()} == sent  # no new prompt to any window
    again = put_config(cx, srv, lambda d: d.update({"session": "projA"}))  # flows did not change
    assert not any("규칙 파일" in x for x in again["followed"])


def test_rules_rewrite_keeps_the_handoff_line(cx, srv):
    rules = run_session(cx, srv)
    handoff = cx.project.flow_dir / "handoff-dev-orch.md"
    handoff.write_text("이전 일")
    from herdr_ctl.up import brief_for
    brief_for(cx, cx.cfg.tab("dev").orchestrator, handoff)
    assert str(handoff) in rules.read_text()
    flow = post(srv, "loop", {"data": data_of(cx), "tab": "dev", "steps": ["coder", "tester"], "judge": "tester", "fail_to": "coder"})
    put_config(cx, srv, lambda d: d["flows"].update({flow["name"]: flow["flow"]}))
    text = rules.read_text()
    assert "dev-loop" in text and str(handoff) in text


def test_no_session_no_rules_rewrite(cx, srv):
    flow = post(srv, "loop", {"data": data_of(cx), "tab": "dev", "steps": ["coder", "tester"], "judge": "tester", "fail_to": "coder"})
    res = put_config(cx, srv, lambda d: d["flows"].update({flow["name"]: flow["flow"]}))
    assert not any("규칙 파일" in x for x in res["followed"])
    assert not (cx.project.flow_dir / "orchestrator-dev.md").exists()


def test_applying_the_flow_change_rewrites_the_rules_too(cx, srv):
    from herdr_ctl.watch import apply_change, detect
    rules = run_session(cx, srv)
    ctx = make_ctx(cx.project, cx.h)
    flow = post(srv, "loop", {"data": data_of(cx), "tab": "dev", "steps": ["coder", "tester"], "judge": "tester", "fail_to": "coder"})
    data = data_of(cx)
    data["flows"][flow["name"]] = flow["flow"]
    cx.project.config_path.write_text(yaml.safe_dump(data, allow_unicode=True))  # edited by hand: the save path did not run
    ctx = make_ctx(cx.project, cx.h)
    change = next(c for c in detect(ctx) if c.type == "flow")
    msg = apply_change(ctx, change, "ack")
    assert "dev-loop" in rules.read_text() and "규칙 파일" in msg
    assert not [c for c in detect(make_ctx(cx.project, cx.h)) if c.type == "flow"]


# ---------------------------------------------------------------- page (node)
def piece(name):
    m = re.search(rf"^(?:async )?function {name}\(.*?^}}\n", PAGE, re.DOTALL | re.MULTILINE) or \
        re.search(rf"^const {name} = .*?;\n", PAGE, re.MULTILINE | re.DOTALL)
    assert m, name
    return m.group(0)


DOM = """
class El { constructor(t){this.tag=t;this.kids=[];this.attrs={};this.on={};this.open=false;this.value=''}
 append(...k){this.kids.push(...k)} setAttribute(k,v){this.attrs[k]=v} addEventListener(e,f){this.on[e]=f}
 get className(){return this.attrs.class||''} set className(v){this.attrs.class=v} }
global.Node = El; global.document = { createElement: (t) => new El(t), createTextNode: (t) => ({ text: String(t) }) };
const text = (e) => e.text !== undefined ? e.text : e.kids.map(text).join("");
const all = (e, tag) => [...(e.tag === tag ? [e] : []), ...(e.kids || []).flatMap((k) => all(k, tag))];
"""


def node(js):
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


LOOP_PIECES = ("h", "code", "desc", "frow", "clone", "forSave", "loopSteps", "loopRounds", "failTarget", "verdictText", "tabFlowNames",
               "tabsOfFlow", "allMembers", "hasOrch", "loopCard", "reviewAt", "loopHead", "keepDefault", "loopForm", "loopMembers")


def view(js, data):
    return node(DOM + "".join(piece(n) for n in LOOP_PIECES) + f"""
const S = {{ data: {json.dumps(data)}, project: "p" }}; const go = () => {{}}; const openAddLoop = () => {{}}; const setTestCommand = () => {{}};
{js}""")


@needs_node
def test_page_shows_loops_on_the_tab_and_in_the_flow():
    data = yaml.safe_load(CONFIG)
    data["flows"]["dev-loop"] = {"tab": "dev", "rounds": 5, "steps": [
        {"agent": "coder", "prompt": "a"}, {"agent": "tester", "prompt": "b", "fail_to": "coder"}]}
    data["flows"]["dev-loop2"] = {"steps": [{"agent": "coder", "prompt": "a"}, {"shell": "build", "run": "x", "fail_to": "coder"}]}
    r = view("""
const card = (t) => text(loopCard(t, S.data.tabs[t]));
console.log(JSON.stringify({ a: loopRounds(S.data.flows["dev-loop"]), b: loopRounds(S.data.flows["dev-loop2"]), none: loopRounds(S.data.flows.old),
  dev: card("dev"), solo: card("solo"), adds: all(loopCard("solo", S.data.tabs.solo), "button").map(text),
  devButtons: all(loopCard("dev", S.data.tabs.dev), "button").map(text),
  verdict: verdictText(S.data.flows["dev-loop"].steps, 1), lost: verdictText([{ agent: "x" }, { agent: "y", fail_to: "z" }], 1) }));""", data)
    assert (r["a"], r["b"], r["none"]) == (5, 3, 0)
    assert "loop: dev-loop" in r["dev"] and "loop: dev-loop2" in r["dev"] and "loop 없음" not in r["dev"]
    assert "loop 없음 · 통과할 때까지 자동으로 고치고 다시 확인합니다" in r["solo"] and r["adds"] == ["+ loop 추가"]
    assert r["devButtons"][-1] == "+ loop 추가"  # also when there already are loops
    assert r["verdict"] == "불합격이면 1단계 coder(으)로" and "앞에 그 agent의 단계가 없음" in r["lost"]


@needs_node
def test_page_flow_head_asks_for_the_test_command_only_where_it_is_safe():
    data = yaml.safe_load(CONFIG)
    flows = data["flows"]
    flows["agentj"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}, {"agent": "tester", "prompt": "b", "fail_to": "coder"}]}
    flows["shellj"] = {"tab": "dev", "rounds": 4, "steps": [{"agent": "coder", "prompt": "a"}, {"shell": "build", "run": "make test", "fail_to": "coder"}]}
    flows["many"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}, {"agent": "tester", "prompt": "b", "fail_to": "coder"},
                                             {"agent": "coder", "prompt": "c", "fail_to": "coder"}]}
    flows["lost"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}, {"agent": "tester", "prompt": "b", "fail_to": "ghost"}]}
    data["tabs"]["solo"]["agents"]["two"] = {"kind": "claude"}
    flows["noshell"] = {"tab": "solo", "steps": [{"agent": "one", "prompt": "a"}, {"agent": "two", "prompt": "b", "fail_to": "one"}]}
    r = view("""
const out = {}; for (const n of ["agentj", "shellj", "many", "lost", "noshell"]) {
  const el = loopHead(n, S.data.flows[n]), inputs = all(el, "input").filter((x) => x.attrs.type !== "checkbox");
  out[n] = { text: text(el), inputs: inputs.length, buttons: all(el, "button").map(text),
    value: (inputs[0] || {}).value, label: (inputs[0] || { attrs: {} }).attrs["aria-label"] }; }
console.log(JSON.stringify(out));""", data)
    assert "↻ loop · 통과할 때까지 반복 (최대 3회)" in r["agentj"]["text"] and "최대 4회" in r["shellj"]["text"]
    assert "tester가 판정합니다 · 테스트 명령을 등록하면 더 정확합니다" in r["agentj"]["text"] and r["agentj"]["inputs"] == 1
    assert "{junit}" in r["agentj"]["text"] and r["agentj"]["buttons"] == ["명령 등록"] and r["agentj"]["value"] == ""
    assert r["shellj"]["value"] == "make test" and r["shellj"]["buttons"] == ["명령 바꾸기"] and "테스트 명령이 판정합니다" in r["shellj"]["text"]
    assert r["agentj"]["label"] == "agentj 테스트 명령"
    for n in ("many", "lost"):
        assert r[n]["inputs"] == 0 and "flow" not in r[n]["text"][:0] and "아래 단계에서 고치세요" in r[n]["text"], n
    assert r["noshell"]["inputs"] == 0 and "쉘 창을 먼저 추가하세요" in r["noshell"]["text"]


@needs_node
def test_page_add_form_prefills_from_the_members_and_explains_what_is_missing():
    r = view("""
const form = (o, agents, shells) => { const f = loopForm(Object.assign({ steps: agents, judge: "", back: "", rounds: "3", run: "" }, o), agents, shells);
  return { steps: f.steps, judge: f.judge, back: f.fail_to, problem: f.problem, judges: f.judges, rounds: f.rounds, run: f.run }; };
const out = {
  three: form({}, ["a", "b", "c"], []), cmd: form({ run: "make" }, ["a", "b"], ["sh"]), noshell: form({ run: "make" }, ["a", "b"], []),
  one: form({}, ["a"], ["sh"]), oneCmd: form({ run: "make" }, ["a"], ["sh"]), none: form({}, [], ["sh"]), r0: form({ rounds: "0" }, ["a", "b"], []),
  r11: form({ rounds: "11" }, ["a", "b"], []), rx: form({ rounds: "x" }, ["a", "b"], []), picked: form({ judge: "b", back: "a" }, ["a", "b", "c"], []),
  stale: form({ judge: "gone", back: "gone" }, ["a", "b"], []), firstJudge: form({ steps: ["b", "a"], judge: "b" }, ["a", "b"], []),
  empty: form({ steps: [] }, ["a", "b"], []), members: loopMembers("dev") };
console.log(JSON.stringify(out));""", yaml.safe_load(CONFIG))
    assert (r["three"]["judge"], r["three"]["back"], r["three"]["problem"]) == ("c", "b", "")
    assert (r["cmd"]["judge"], r["cmd"]["back"], r["cmd"]["problem"], r["cmd"]["judges"]) == ("sh", "a", "", ["sh"])
    assert "쉘 창을 먼저 추가" in r["noshell"]["problem"]
    assert "2개 이상" in r["one"]["problem"] and r["oneCmd"]["problem"] == "" and "agent가 없습니다" in r["none"]["problem"]
    assert "1~10" in r["r0"]["problem"] and "1~10" in r["r11"]["problem"] and "1~10" in r["rx"]["problem"]
    assert (r["picked"]["judge"], r["picked"]["back"]) == ("b", "a") and (r["stale"]["judge"], r["stale"]["back"]) == ("b", "a")
    assert "돌려받을" in r["firstJudge"]["problem"] and "순서" in r["empty"]["problem"]
    assert r["members"] == {"agents": ["coder", "tester"], "shells": ["build"]}


def dialog_script(api_body, *, edit=""):
    return DOM + "".join(piece(n) for n in LOOP_PIECES + ("addLoopBody", "makeLoop", "openAddLoop", "opDialog", "setTestCommand", "changeLoop",
                                                         "setReview",
                                                         "redrawKeepCaret")) + f"""
const dlg = {{ open: false, showModal() {{ this.open = true; }}, close() {{ this.open = false; }} }};
const body = {{ replaceChildren(...k) {{ this.kids = k; }}, kids: [] }};
const $ = (id) => id === "tabOpDialog" ? dlg : id === "tabOpBody" ? body : null;
const toasts = []; const toast = (m) => toasts.push(m); const confirm = () => true;
const S = {{ data: {{ tabs: {json.dumps(yaml.safe_load(CONFIG)["tabs"])}, flows: {{ old: {{ tab: "dev", steps: [{{ agent: "coder", prompt: "p" }}] }} }} }}, project: "p", roleTexts: {{ coder: "# 역할: 구현\\n" }} }};
let changes = 0; const changed = () => {{ changes++; }}; const render = () => {{}};
const calls = []; const api = async (m, p, b) => {{ calls.push({{ m, p, b }}); {api_body} }};
{edit}"""


@needs_node
def test_page_make_puts_the_flow_in_the_unsaved_data_and_keeps_other_edits():
    r = node(dialog_script("return { name: 'dev-loop', flow: { steps: [{ agent: 'coder', prompt: 'x' }, { agent: 'tester', prompt: 'y', fail_to: 'coder' }] } };", edit="""
(async () => {
  S.data.tabs.dev.title = "아직 저장 안 함";  // an unsaved edit
  const o = { tab: "dev", steps: ["coder", "tester"], judge: "", back: "", rounds: "3", run: "", err: "", busy: false };
  addLoopBody(o); const opened = dlg.open;
  await makeLoop(o);
  console.log(JSON.stringify({ opened, open: dlg.open, flows: Object.keys(S.data.flows), title: S.data.tabs.dev.title, changes, toasts, view: S.view, flash: S.flash,
    sent: calls[0].b, path: calls[0].p, dataSent: Object.keys(calls[0].b.data.flows) }));
})();"""))
    assert r["opened"] and not r["open"] and r["flows"] == ["old", "dev-loop"] and r["title"] == "아직 저장 안 함" and r["changes"] == 1
    assert "[저장]을 눌러야 적용됩니다" in r["toasts"][0] and r["view"] == "flows" and r["flash"] == "dev-loop"
    sent = r["sent"]
    assert (sent["tab"], sent["steps"], sent["judge"], sent["fail_to"], sent["run"], sent["rounds"]) == ("dev", ["coder", "tester"], "tester", "coder", None, None)
    assert sent["role_texts"] == {"coder": "# 역할: 구현\n"} and r["path"] == "/api/project/p/loop" and r["dataSent"] == ["old"]


@needs_node
def test_page_make_error_stays_in_the_dialog_and_changes_nothing():
    r = node(dialog_script("throw new Error('판정자가 이상합니다');", edit="""
(async () => {
  const o = { tab: "dev", steps: ["coder", "tester"], judge: "", back: "", rounds: "2", run: "make", err: "", busy: false };
  addLoopBody(o); await makeLoop(o);
  const t = text({ kids: body.kids, text: undefined });
  console.log(JSON.stringify({ open: dlg.open, err: o.err, busy: o.busy, flows: Object.keys(S.data.flows), changes, toasts, shown: t, rounds: calls[0].b.rounds, run: calls[0].b.run, judge: calls[0].b.judge }));
})();"""))
    assert r["open"] and r["err"] == "판정자가 이상합니다" and not r["busy"] and r["flows"] == ["old"] and r["changes"] == 0
    assert "✘ 판정자가 이상합니다" in r["shown"] and (r["rounds"], r["run"], r["judge"]) == (2, "make", "build")


@needs_node
def test_page_make_ignores_a_stale_answer():
    r = node(dialog_script("S.data = { tabs: {}, flows: {} }; return { name: 'x', flow: { steps: [] } };", edit="""
(async () => {
  const o = { tab: "dev", steps: ["coder", "tester"], judge: "", back: "", rounds: "3", run: "", err: "", busy: false };
  const before = S.data; addLoopBody(o); await makeLoop(o);
  console.log(JSON.stringify({ flows: Object.keys(S.data.flows), changes, toasts }));
})();"""))
    assert r["flows"] == [] and r["changes"] == 0 and r["toasts"] == []
    r = node(dialog_script("return { name: 'old', flow: { steps: [] } };", edit="""
(async () => {
  const o = { tab: "dev", steps: ["coder", "tester"], judge: "", back: "", rounds: "3", run: "", err: "", busy: false };
  addLoopBody(o); await makeLoop(o);
  console.log(JSON.stringify({ steps: S.data.flows.old.steps.length, err: o.err, changes }));
})();"""))
    assert r["steps"] == 1 and "같은 이름" in r["err"] and r["changes"] == 0  # never overwrites a flow made meanwhile


@needs_node
def test_page_test_command_replaces_only_that_flow():
    script = dialog_script("return { flow: { steps: [{ agent: 'coder', prompt: 'a' }, { agent: 'tester', prompt: 'b' }, { shell: 'build', run: 'x', fail_to: 'coder' }] } };", edit="""
(async () => {
  S.data.flows.lp = { tab: "dev", steps: [{ agent: "coder", prompt: "a" }, { agent: "tester", prompt: "b", fail_to: "coder" }] };
  S.data.tabs.solo.title = "keep";
  await setTestCommand("lp", "  ");
  const empty = { calls: calls.length, toasts: toasts.slice() };
  await setTestCommand("lp", "make test");
  console.log(JSON.stringify({ empty, steps: S.data.flows.lp.steps.length, old: S.data.flows.old.steps.length, solo: S.data.tabs.solo.title,
    changes, toasts, body: calls[0].b.flow + "|" + calls[0].b.run, path: calls[0].p }));
})();""")
    r = node(script)
    assert r["empty"] == {"calls": 0, "toasts": ["테스트 명령을 입력하세요"]}
    assert r["steps"] == 3 and r["old"] == 1 and r["solo"] == "keep" and r["changes"] == 1
    assert r["body"] == "lp|make test" and r["path"] == "/api/project/p/loop-test" and "[저장]을 눌러야" in r["toasts"][-1]
    err = node(dialog_script("throw new Error('쉘 창이 없습니다');", edit="""
(async () => {
  S.data.flows.lp = { tab: "dev", steps: [{ agent: "coder", prompt: "a" }, { agent: "tester", prompt: "b", fail_to: "coder" }] };
  await setTestCommand("lp", "make"); console.log(JSON.stringify({ steps: S.data.flows.lp.steps.length, changes, toasts }));
})();"""))
    assert err == {"steps": 2, "changes": 0, "toasts": ["쉘 창이 없습니다"]}


def test_page_template_editor_does_not_use_the_loop_widgets():
    """The loop head, the verdict line and the add dialog belong to the settings flow and tab screens; the template editor
    (editTpl*) draws its own flows and must not depend on them."""
    editor = "".join(piece(n) for n in re.findall(r"^(?:async )?function (editTpl\w*)\(", PAGE, re.MULTILINE))
    assert editor and not re.search(r"loopHead|loopCard|openAddLoop|setTestCommand|loopForm", editor)
    assert "[판정]" in piece("renderPipe") and "loopHead(fname, f)" in piece("renderFlows")


def test_tab_flows_tab_name_ignores_case():
    data = yaml.safe_load(CONFIG)
    data["flows"]["lower"] = {"tab": "DEV", "steps": [{"agent": "coder", "prompt": "x"}]}
    assert "lower" in tab_flows(data, "dev") and "lower" in tab_flows(data, "Dev")
    data["flows"]["bad"] = {"tab": 5, "steps": [{"agent": "coder", "prompt": "x"}]}
    assert "bad" not in tab_flows(data, "dev")  # a non-string tab neither matches nor raises


def test_loop_review_and_keep_endpoints(cx, srv):
    data = data_of(cx)
    data["flows"]["lp"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}, {"agent": "tester", "prompt": "b", "fail_to": "coder"}]}
    on = post(srv, "loop-review", {"data": data, "flow": "lp", "on": True})["flow"]
    assert on["rounds"] == 5 and on["steps"][-1]["agent"] == "dev-orch"
    data["flows"]["lp"] = on
    assert post(srv, "loop-keep", {"data": data, "flow": "lp"}) == {"keep": True}
    kept = post(srv, "loop-test", {"data": data, "flow": "lp", "run": "make"})["flow"]
    assert [s.get("agent") or s.get("shell") for s in kept["steps"]] == ["coder", "build", "tester", "dev-orch"]
    moved = post(srv, "loop-test", {"data": data, "flow": "lp", "run": "make", "keep": False})["flow"]
    assert [s.get("agent") or s.get("shell") for s in moved["steps"]] == ["coder", "tester", "build", "dev-orch"]
    assert post(srv, "loop-review", {"data": data, "flow": "lp", "on": False})["flow"]["steps"] == on["steps"][:2]
    bad(srv, "loop-review", {"data": data, "flow": "lp", "on": "yes"}, "확인")
    bad(srv, "loop-test", {"data": data, "flow": "lp", "run": "make", "keep": "yes"}, "확인")
    args = {"tab": "dev", "steps": ["coder", "tester"], "judge": "tester", "fail_to": "coder"}
    made_ = post(srv, "loop", {"data": data_of(cx), **args, "review": True})
    assert made_["flow"]["steps"][-1]["agent"] == "dev-orch" and made_["flow"]["rounds"] == 5


@needs_node
def test_page_review_toggle_and_keep_checkbox():
    data = yaml.safe_load(CONFIG)
    data["flows"]["lp"] = {"tab": "dev", "rounds": 5, "steps": [{"agent": "coder", "prompt": "a"},
                           {"agent": "tester", "prompt": "b", "fail_to": "coder"}, {"agent": "dev-orch", "prompt": "r", "fail_to": "coder"}]}
    data["flows"]["pair"] = {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"}, {"shell": "build", "run": "x", "fail_to": "coder"},
                             {"agent": "tester", "prompt": "b", "fail_to": "coder"}]}
    r = node(dialog_script("return p.endsWith('loop-keep') ? { keep: true } : { flow: { steps: [{ agent: 'coder', prompt: 'n' }] } };", edit=f"""
S.data.flows = {json.dumps(data["flows"])};
(async () => {{
  const boxes = (el) => all(el, "input").filter((x) => x.attrs.type === "checkbox");
  const el = loopHead("lp", S.data.flows.lp), pair = loopHead("pair", S.data.flows.pair);
  await new Promise((done) => setTimeout(done, 0));
  const [review, keep] = boxes(el);
  const out = {{ labels: boxes(el).map((x) => x.attrs["aria-label"]), checked: [review.attrs.checked !== undefined || review.checked === true, keep.checked], pair: text(pair),
    pairValue: all(pair, "input").find((x) => x.attrs.type !== "checkbox").value }};
  all(el, "input").find((x) => x.attrs.type !== "checkbox").value = "make";
  keep.on.change({{ target: {{ checked: false }} }});
  await all(el, "button")[0].on.click();
  S.data.flows.lp = {json.dumps(data["flows"]["lp"])};
  await setReview("lp", false);
  out.sent = calls.map((c) => [c.p.split("/").pop(), c.b.run, c.b.keep, c.b.on]);
  console.log(JSON.stringify(out));
}})();"""))
    assert r["labels"] == ["lp orchestrator 검토", "lp agent 판정도 유지"] and r["checked"] == [True, True]
    assert r["pairValue"] == "x" and "명령 바꾸기" in r["pair"] and "바꿀 수 없습니다" not in r["pair"]
    assert r["sent"] == [["loop-keep", None, None, None], ["loop-test", "make", False, None], ["loop-review", None, None, False]]
