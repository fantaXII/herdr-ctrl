"""Making loops: the generator, `hctrl loop add`, the orchestrator's rules, init's and dev-team's loop, templates."""
import copy
import sys
from pathlib import Path

import pytest
import yaml
from conftest import OUT_RE, always_found, make_ctx, make_project

from herdr_ctl import cli, loopgen
from herdr_ctl import runner as R
from herdr_ctl import templates as T
from herdr_ctl.config import check_data, check_file
from herdr_ctl.init_cmd import default_flow, run_init, run_init_template
from herdr_ctl.orchestrator import Actor, _budget_path
from herdr_ctl.project import Project
from herdr_ctl.state import read_json
from herdr_ctl.up import up

CONFIG = """
session: projA
tabs:
  Blog:
    orchestrator: { kind: claude, model: opus, goal: "글" }
    agents:
      researcher: { kind: claude, model: sonnet, role: 조사 }
      writer: { kind: claude, model: sonnet, role: 작성 }
      reviewer: { kind: claude, model: sonnet, role: 검토 }
    shells:
      build: {}
  Solo:
    orchestrator: none
    agents:
      solo: { kind: claude, model: sonnet }
"""
TASK = "## 완료 기준\n- 글 한 편\n"
ADD = ("loop", "add", "Blog", "--steps", "researcher,writer,reviewer", "--judge", "reviewer", "--fail-to", "writer")


def data():
    return yaml.safe_load(CONFIG)


def errors(d):
    return [str(i) for i in check_data(d, which=always_found)[1] if i.level == "error"]


# ----------------------------------------------------------------- the generator
def test_flow_from_three_answers():
    d = data()
    before = yaml.safe_dump(d)
    name, flow = loopgen.build_flow(d, "Blog", ["researcher", "writer", "reviewer"], "reviewer", "writer")
    assert name == "blog-loop" and flow["tab"] == "Blog" and "rounds" not in flow
    assert yaml.safe_dump(d) == before  # pure
    first, back, judge = flow["steps"]
    assert [s["agent"] for s in flow["steps"]] == ["researcher", "writer", "reviewer"]
    task = ".herdr-flow/work/Blog/task.md"
    assert all(task in s["prompt"] and "{out}" not in s["prompt"] and "판정:" not in s["prompt"] for s in flow["steps"])
    assert "researcher(역할: 조사)" in first["prompt"] and "{prev}" not in first["prompt"]
    assert "{prev}" in back["prompt"] and "약하게 고치지 말 것" in back["prompt"] and "약하게" not in first["prompt"]
    assert judge["fail_to"] == "writer" and "완료 기준" in judge["prompt"] and "PASS" in judge["prompt"]
    assert not errors({**d, "flows": {name: flow}})


def test_shell_judge_names_rounds_and_roles():
    d = data()
    d["flows"] = {"BLOG-loop": {"steps": [{"agent": "writer", "prompt": "x"}]}, "blog-loop-2": {"steps": []}}
    name, flow = loopgen.build_flow(d, "Blog", ["writer"], "build", "writer", run="pytest -q", rounds=5,
                                    roles={"writer": "파일의 역할"})
    assert name == "blog-loop-3" and flow["rounds"] == 5
    assert flow["steps"][1] == {"shell": "build", "run": "pytest -q", "fail_to": "writer"}
    assert "파일의 역할" in flow["steps"][0]["prompt"] and "약하게" in flow["steps"][0]["prompt"]


def test_an_agent_twice_judges_the_last_time_and_steps_may_follow():
    _, flow = loopgen.build_flow(data(), "Blog", ["writer", "reviewer", "writer", "reviewer", "researcher"], "reviewer",
                                 "writer")
    assert [bool(s.get("fail_to")) for s in flow["steps"]] == [False, False, False, True, False]
    assert ["약하게" in s["prompt"] for s in flow["steps"]] == [False, False, True, False, False]


@pytest.mark.parametrize("kw, word", [
    ({"steps": ["blog-orch", "writer"], "judge": "writer", "fail_to": "blog-orch"}, "orchestrator"),
    ({"steps": ["writer", "editor"], "judge": "editor", "fail_to": "writer"}, "없는 멤버: editor"),
    ({"steps": ["writer"], "judge": "build", "fail_to": "writer"}, "테스트 명령이 필요"),
    ({"steps": ["writer", "reviewer"], "judge": "reviewer", "fail_to": "writer", "run": "x"}, "쉘일 때만"),
    ({"steps": ["build", "writer", "reviewer"], "judge": "reviewer", "fail_to": "writer"}, "판정자로만"),
    ({"steps": ["writer", "researcher"], "judge": "reviewer", "fail_to": "writer"}, "순서에 없습니다"),
    ({"steps": ["writer", "reviewer"], "judge": "writer", "fail_to": "reviewer"}, "앞에 'reviewer'"),
    ({"steps": ["writer"], "judge": "writer", "fail_to": "writer"}, "앞에 'writer'"),
    ({"steps": [], "judge": "writer", "fail_to": "writer"}, "비어"),
    ({"steps": ["writer", "reviewer"], "judge": "reviewer", "fail_to": "writer", "rounds": 11}, "rounds"),
    ({"steps": ["writer", "reviewer"], "judge": "reviewer", "fail_to": "writer", "name": "a.b"}, "flow 이름"),
])
def test_generator_refuses(kw, word):
    with pytest.raises(loopgen.LoopError, match=word):
        loopgen.build_flow(data(), "Blog", **kw)


# ----------------------------------------------------------------- hctrl loop add
@pytest.fixture
def cx(tmp_path, monkeypatch):
    ctx = make_ctx(make_project(tmp_path, "# 내 주석\n" + CONFIG))
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
        a.prompts.clear()

    def done(agent, text):
        Path(OUT_RE.search(text).group(1)).write_text("결과\n")
        return "done"
    ctx.h.default_on_prompt = done
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: ctx)
    return ctx


@pytest.fixture
def hctrl(cx, capsys):
    def run(*argv):
        capsys.readouterr()
        code = cli.main(list(argv))
        got = capsys.readouterr()
        return code, got.out, got.err
    return run


def saved(ctx):
    return yaml.safe_load(ctx.project.config_path.read_text())


def terminal(monkeypatch, *answers):
    """A person at a terminal; every question must have an answer."""
    left, asked = list(answers), []

    def reply(prompt):
        asked.append(prompt)
        assert left, f"unexpected question: {prompt}"
        return left.pop(0)
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda q: reply(q).strip().lower())
    monkeypatch.setattr(cli, "_ask_text", lambda q: reply(q).strip())
    return asked


def test_add_with_every_answer(cx, hctrl):
    rules = cx.project.flow_dir / "orchestrator-Blog.md"
    assert "- blog-loop:" not in rules.read_text()
    code, out, err = hctrl(*ADD, "--rounds", "2")
    assert code == 0, err
    flow = saved(cx)["flows"]["blog-loop"]
    assert flow["tab"] == "Blog" and flow["rounds"] == 2 and flow["steps"][2]["fail_to"] == "writer"
    assert "내 주석" not in cx.project.config_path.read_text() and "주석은 사라집니다" in out
    assert "hctrl loop Blog" in out and "hctrl role blog-orch --apply" in out and str(rules) in out
    assert "- blog-loop: researcher → writer → reviewer → blog-orch  (loop: reviewer 판정 → FAIL이면 writer, blog-orch 판정 → FAIL이면 writer, 최대 2회)" in rules.read_text()
    assert not cx.h.agents["blog-orch"].prompts  # nothing is slipped into its conversation
    assert check_file(cx.project.config_path, which=always_found)[0] is not None
    code, out, _ = hctrl(*ADD)
    assert code == 0 and "blog-loop-2" in saved(cx)["flows"] and "--flow blog-loop-2" in out
    assert "이미 있습니다" in hctrl(*ADD, "--name", "blog-loop")[2]


def test_add_without_a_person_needs_every_answer(cx, hctrl):
    before = cx.project.config_path.read_text()
    code, _, err = hctrl("loop", "add", "Blog", "--steps", "writer,reviewer")
    assert code == 1 and "--judge" in err and "--fail-to" in err and "researcher, writer, reviewer" in err and "build" in err
    code, _, err = hctrl("loop", "add", "Blog", "--steps", "writer", "--judge", "build", "--fail-to", "writer")
    assert code == 1 and "--run" in err
    code, _, err = hctrl("loop", "add", "Blog", "--steps", "writer,editor", "--judge", "editor", "--fail-to", "writer")
    assert code == 1 and "editor" in err and "물어본 뒤" in err and "hctrl ui" in err
    assert cx.project.config_path.read_text() == before


def test_add_permissions_and_budget(cx, hctrl, monkeypatch):
    as_actor = lambda a: monkeypatch.setattr(cli, "current_actor", lambda ctx: a)
    as_actor(Actor("agent", "writer", "Blog"))
    assert "작업 agent" in hctrl(*ADD)[2]
    as_actor(Actor("orch", "solo-orch", "Solo"))
    assert "자기 탭" in hctrl(*ADD)[2]
    assert not saved(cx).get("flows")
    as_actor(Actor("orch", "blog-orch", "Blog"))
    monkeypatch.setattr(cli, "tty", lambda: True)  # an orchestrator is never asked, even in a terminal
    assert "--steps" in hctrl("loop", "add", "Blog")[2]
    code, out, err = hctrl(*ADD)
    assert code == 0, err
    assert "다시 읽으세요" in out and "--apply" not in out
    assert not (read_json(_budget_path(cx, cx.cfg.tab("Blog"))) or {}).get("steps")


def test_add_while_a_loop_runs_in_the_tab(cx, hctrl):
    assert hctrl(*ADD)[0] == 0
    rec = R.create_run(cx.project, cx.cfg.flows["blog-loop"], tab="Blog")
    from herdr_ctl.loopcmd import claim
    claim(cx.project, rec)
    assert hctrl(*ADD)[0] == 0


def test_add_refuses_options_of_other_forms(cx, hctrl):
    assert "--detach" in hctrl(*ADD, "--detach")[2]
    assert "hctrl loop add에서만" in hctrl("loop", "Blog", "--steps", "writer")[2]
    assert not saved(cx).get("flows")


def test_add_asks_by_number(cx, hctrl, monkeypatch):
    asked = terminal(monkeypatch, "2,3", "", "", "y")  # order, judge and fail_to by default
    code, out, err = hctrl("loop", "add", "Blog")
    assert code == 0, err
    flow = saved(cx)["flows"]["blog-loop"]
    assert [s["agent"] for s in flow["steps"]] == ["writer", "reviewer", "blog-orch"] and flow["steps"][1]["fail_to"] == "writer"
    assert "Enter=1,2,3" in asked[0] and "Enter=3" in asked[1] and "Enter=2" in asked[2]
    assert "주석" in asked[3] and "순서: writer → reviewer" in out


def test_add_asks_the_command_of_a_shell_judge(cx, hctrl, monkeypatch):
    terminal(monkeypatch, "", "4", "Make Test", "1", "y")
    assert hctrl("loop", "add", "Blog")[0] == 0
    last = saved(cx)["flows"]["blog-loop"]["steps"][-2]  # before the review
    assert last == {"shell": "build", "run": "Make Test", "fail_to": "researcher"}


def test_add_draft_can_be_declined(cx, hctrl, monkeypatch):
    before = cx.project.config_path.read_text()
    terminal(monkeypatch, "n")
    assert "추가하지 않았습니다" in hctrl(*ADD)[2] and cx.project.config_path.read_text() == before


def test_loop_on_a_tab_without_one(cx, hctrl, monkeypatch):
    task = cx.project.root / ".herdr-flow" / "work" / "Blog" / "task.md"
    task.parent.mkdir(parents=True)
    task.write_text(TASK)
    code, _, err = hctrl("loop", "Blog")
    assert code == 1 and "loop flow가 없습니다" in err and "hctrl loop add Blog" in err
    terminal(monkeypatch, "n")
    assert hctrl("loop", "Blog")[0] == 1 and not saved(cx).get("flows")
    cx.h.on_prompt["reviewer"] = lambda a, t: (Path(OUT_RE.search(t).group(1)).write_text("좋음\n판정: PASS\n"), "done")[1]
    asked = terminal(monkeypatch, "y", "", "", "", "y")
    cx.h.on_prompt["blog-orch"] = lambda a, t: (cli.main(["verdict", "r0001", "pass"]), "done")[1]  # the added review
    monkeypatch.setenv("HC_ORCH_IDLE_S", "0.05")
    code, out, err = hctrl("loop", "Blog")
    assert code == 0, (out, err)
    assert "추가할까요" in asked[0] and R.list_runs(cx.project)[-1]["status"] == "done"
    assert len(cx.h.agents["researcher"].prompts) == 1


def test_a_generated_loop_really_goes_back(cx, hctrl):
    """End to end: add, then run it on the fake herdr: the reviewer fails once, the writer works again."""
    answers = ["고칠 것\n판정: FAIL", "좋음\n판정: PASS"]

    def review(agent, text):
        Path(OUT_RE.search(text).group(1)).write_text(answers.pop(0) + "\n")
        return "done"
    cx.h.on_prompt["reviewer"] = review
    assert hctrl(*ADD, "--no-review")[0] == 0
    task = cx.project.root / ".herdr-flow" / "work" / "Blog" / "task.md"
    task.parent.mkdir(parents=True)
    task.write_text(TASK)
    code, out, err = hctrl("loop", "Blog")
    assert code == 0, (out, err)
    rec = R.list_runs(cx.project)[-1]
    assert [v["verdict"] for v in rec["verdicts"]] == ["FAIL", "PASS"] and rec["round"] == 2
    assert len(cx.h.agents["researcher"].prompts) == 1 and len(cx.h.agents["writer"].prompts) == 2
    again = cx.h.agents["writer"].prompts[1]
    assert "이전 판정 실패 결과" in again and "약하게 고치지 말 것" in again and "{" not in again


def test_every_orchestrator_has_the_loop_rules(cx):
    text = (cx.project.flow_dir / "orchestrator-Blog.md").read_text()
    for word in ("## loop", "hctrl loop add Blog", "hctrl loop Blog --detach", ".herdr-flow/work/Blog/task.md",
                 "summary.md", "--continue", "--same-folder", "제안", "동의를 받고"):
        assert word in text, word


# ----------------------------------------------------------------- init and dev-team
@pytest.mark.parametrize("agents, test, want", [
    (["a", "b", "c"], "", (["a", "b", "c"], "c", "b")),
    (["a", "b"], "pytest", (["a", "b", "build"], "build", "a")),
    (["a"], "pytest", (["a", "build"], "build", "a")),
    (["a"], "", None), ([], "pytest", None),
])
def test_init_default_loop(agents, test, want):
    tab = {"orchestrator": "none", "agents": {a: {"kind": "claude"} for a in agents}, "shells": {"build": {}},
           "_test": ("build", test)}
    got = default_flow("Dev", tab, {})
    if want is None:
        assert got is None
        return
    steps = got["dev-loop"]["steps"]
    judge = steps[-1]
    assert ([s.get("agent") or s.get("shell") for s in steps], judge.get("agent") or judge.get("shell"),
            judge["fail_to"]) == want


def test_init_asks_for_a_test_command(tmp_path, capsys):
    p = Project("shop", tmp_path)
    prompts = []
    answers = iter(["", "Dev", "n", "2", "", "", "", "", "", "", "", "", "make test", "", "n"])

    def ask(q):
        prompts.append(q)
        return next(answers)
    assert run_init(p, ask, which=always_found)
    assert any("테스트 명령 (비우면 tester가 판정)" in q and "[" not in q for q in prompts)
    flow = yaml.safe_load(p.config_path.read_text())["flows"]["dev-loop"]
    assert flow["steps"][-1] == {"shell": "build", "run": "make test", "fail_to": "coder"}
    assert "hctrl loop Dev" in capsys.readouterr().out


def test_dev_team_comes_with_a_loop(tmp_path):
    p = Project("shop", tmp_path)
    assert run_init_template(p, "dev-team", ask=lambda q: "", which=always_found)
    cfg, issues = check_file(p.config_path, which=always_found)
    assert cfg is not None and issues == [] and list(cfg.flows) == ["dev-loop"]
    flow = cfg.flows["dev-loop"]
    assert [(s.agent, s.fail_to) for s in flow.steps] == [("coder", None), ("tester", "coder"), ("dev-team-orch", "coder")]
    role = (p.roles_dir / "dev-team-orch.md").read_text()
    assert "hctrl loop dev-team --detach" in role  # the tab is called dev-team here
    assert "최대 3회" not in role and "hctrl run dev" not in role
    assert "hctrl diff" in role and "hctrl verdict" in role and "release" in role and flow.rounds == 5


# ----------------------------------------------------------------- templates
def work_refs(content):
    texts = [s.get(k, "") for f in content["flows"].values() for s in f["steps"] for k in ("prompt", "run")]
    return " ".join(texts + list(content["roles"].values()))


def test_saving_a_tab_moves_its_work_folder_to_the_template_name(cx, hctrl, tmp_path):
    assert hctrl(*ADD, "--rounds", "4")[0] == 0
    assert hctrl("loop", "add", "Blog", "--steps", "writer", "--judge", "build", "--fail-to", "writer", "--run",
                 f"{sys.executable} .herdr-flow/work/Blog/check.py", "--name", "check")[0] == 0
    cx.project.roles_dir.mkdir(parents=True, exist_ok=True)
    (cx.project.roles_dir / "writer.md").write_text(
        "# 역할: 작성\n\n.herdr-flow/work/Blog/a.md, .herdr-flow/work/Blog-old/b.md, .herdr-flow/work/Blo/c.md\n")
    content = T.build(cx.project, "Blog", "story")
    refs = work_refs(content)
    assert "work/Blog/" not in refs and "work/story/task.md" in refs and "work/story/check.py" in refs
    assert "work/Blog-old/b.md" in refs and "work/Blo/c.md" in refs
    T.save("story", content)
    tab, flows, texts = T.instantiate(T.load("story"), "News")
    assert "work/story/" not in work_refs({"flows": flows, "roles": texts})
    assert ".herdr-flow/work/News/task.md" in flows["blog-loop"]["steps"][0]["prompt"]
    assert flows["blog-loop"]["rounds"] == 4 and flows["blog-loop"]["steps"][2]["fail_to"] == "writer"
    assert flows["check"]["steps"][1]["fail_to"] == "writer" and flows["blog-loop"]["tab"] == "News"
    assert not errors({"session": "s", "tabs": {"News": tab}, "flows": flows})


def test_template_rename_copy_import_keep_the_pair(cx, hctrl):
    assert hctrl(*ADD)[0] == 0
    T.save("story", T.build(cx.project, "Blog", "story"))
    T.rename("story", "tale")
    assert "work/tale/task.md" in work_refs(T.load("tale"))
    T.copy_template("tale", "user", "project", "saga", cx.project)
    assert "work/saga/task.md" in work_refs(T.load("saga", scope="project", project=cx.project))
    text, _ = T.export_text("tale")
    T.commit_import(text, name="legend")
    assert "work/legend/task.md" in work_refs(T.load("legend"))
    T.update("legend", "user", T.load("legend"), new_name="myth")
    assert "work/myth/task.md" in work_refs(T.load("myth")) and "work/legend/" not in work_refs(T.load("myth"))


# ----------------------------------------------------------------- the orchestrator's review and the test command (3a)
def looped(review=True, rounds=None):
    d = data()
    name, flow = loopgen.build_flow(d, "Blog", ["researcher", "writer", "reviewer"], "reviewer", "writer", rounds=rounds)
    d["flows"] = {name: flow}
    if review:
        d["flows"][name] = loopgen.set_orch_review(d, name, True)
    return d, name


def steps_of(flow):
    return [(s.get("agent") or s.get("shell"), s.get("fail_to")) for s in flow["steps"]]


def test_review_on_off_round_trip(cx, hctrl):
    d, name = looped(review=False)
    before = copy.deepcopy(d)
    on = loopgen.set_orch_review(d, name, True)
    assert d == before and on["rounds"] == 5 and steps_of(on)[-1] == ("blog-orch", "writer")
    assert ".herdr-flow/work/Blog/task.md" in on["steps"][-1]["prompt"]
    d["flows"][name] = on
    assert not errors(d) and loopgen.set_orch_review(d, name, True) == on
    off = loopgen.set_orch_review(d, name, False)
    assert off["steps"] == before["flows"][name]["steps"] and off["rounds"] == 5
    assert looped(rounds=2)[0]["flows"]["blog-loop"]["rounds"] == 2  # what was written stays
    d["flows"]["only"] = {"tab": "Blog", "steps": [{"agent": "writer", "prompt": "a"},
                                                  {"agent": "blog-orch", "prompt": "b", "fail_to": "writer"}]}
    with pytest.raises(loopgen.LoopError, match="판정 단계가 없습니다"):
        loopgen.set_orch_review(d, "only", False)
    # the command: new loops get the review, --no-review and `loop review` change it
    assert hctrl(*ADD)[0] == 0
    assert steps_of(saved(cx)["flows"]["blog-loop"])[-1] == ("blog-orch", "writer")
    code, out, err = hctrl("loop", "review", "Blog", "off")
    assert code == 0, err
    assert "껐습니다" in out and "blog-orch" not in [s["agent"] for s in saved(cx)["flows"]["blog-loop"]["steps"]]
    assert "이미 꺼져" in hctrl("loop", "review", "Blog", "off")[1]
    assert "켰습니다" in hctrl("loop", "review", "on", "--tab", "Blog")[1]
    assert steps_of(saved(cx)["flows"]["blog-loop"])[-1] == ("blog-orch", "writer")
    assert hctrl(*ADD, "--no-review", "--name", "plain")[0] == 0
    assert "rounds" not in saved(cx)["flows"]["plain"] and len(saved(cx)["flows"]["plain"]["steps"]) == 3
    assert "--flow로 고르세요" in hctrl("loop", "review", "Blog", "on")[2]
    assert hctrl("loop", "review", "Blog", "--flow", "plain", "on")[0] == 0
    assert "loop flow 'ghost'이 없습니다" in hctrl("loop", "review", "Blog", "--flow", "ghost", "on")[2]
    assert "사용법" in hctrl("loop", "review", "Blog")[2]
    assert "--rounds는" in hctrl("loop", "review", "Blog", "on", "--rounds", "2")[2]


def test_review_without_orchestrator_refused(cx, hctrl):
    add = ("loop", "add", "Solo", "--steps", "solo", "--judge", "solo", "--fail-to", "solo")
    d = data()
    d["flows"] = {"s": {"tab": "Solo", "steps": [{"agent": "solo", "prompt": "a"}]}}
    with pytest.raises(loopgen.LoopError, match="orchestrator가 없습니다"):
        loopgen.set_orch_review(d, "s", True)
    assert "orchestrator가 없습니다" in hctrl(*add, "--review")[2]
    cfg = saved(cx)
    cfg["tabs"]["Solo"]["agents"]["two"] = {"kind": "claude"}
    cx.project.config_path.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False))
    cx.cfg = check_file(cx.project.config_path, which=always_found)[0]
    assert hctrl("loop", "add", "Solo", "--steps", "solo,two", "--judge", "two", "--fail-to", "solo")[0] == 0
    assert len(saved(cx)["flows"]["solo-loop"]["steps"]) == 2  # no orchestrator: no review, no error
    assert "orchestrator가 없습니다" in hctrl("loop", "review", "Solo", "on")[2]


def test_review_off_by_orch_refused(cx, hctrl, monkeypatch):
    assert hctrl(*ADD)[0] == 0
    before = cx.project.config_path.read_text()
    as_actor = lambda a: monkeypatch.setattr(cli, "current_actor", lambda ctx: a)
    as_actor(Actor("orch", tab="Blog", name="blog-orch"))
    for argv in (("loop", "review", "Blog", "off"), (*ADD, "--no-review")):
        assert "orchestrator 검토는 사용자만 끌 수 있습니다" in hctrl(*argv)[2], argv
    assert cx.project.config_path.read_text() == before
    assert hctrl("loop", "review", "Blog", "on")[0] == 0
    as_actor(Actor("agent", tab="Blog", name="writer"))
    assert hctrl("loop", "review", "Blog", "off")[0] != 0 and cx.project.config_path.read_text() == before


def test_test_command_keep_inserts_before_agent_judge():
    d, name = looped()
    d["flows"][name]["steps"][2]["prompt"] = "내가 쓴 판정 지시"
    before = copy.deepcopy(d)
    assert loopgen.keep_default(d, name) is True
    out = loopgen.set_test_command(d, name, "make test")
    assert d == before
    assert steps_of(out) == [("researcher", None), ("writer", None), ("build", "writer"), ("reviewer", "writer"),
                             ("blog-orch", "writer")]
    assert out["steps"][3] == before["flows"][name]["steps"][2]  # the agent's judge step is untouched
    d["flows"][name] = out
    assert not errors(d)
    assert loopgen.set_test_command(d, name, "pytest")["steps"][2]["run"] == "pytest"
    moved = loopgen.set_test_command(before, name, "make test", keep=False)
    assert steps_of(moved)[2:4] == [("reviewer", None), ("build", "writer")]
    # a sentence hctrl wrote can be turned into a test writer's: the command takes the verdict, as without a review
    d, name = looped()
    assert loopgen.keep_default(d, name) is False
    assert steps_of(loopgen.set_test_command(d, name, "make"))[2:4] == [("reviewer", None), ("build", "writer")]
    d["flows"][name]["steps"].insert(3, {"agent": "researcher", "prompt": "x", "fail_to": "writer"})
    with pytest.raises(loopgen.LoopError, match="판정이 한 곳인"):
        loopgen.set_test_command(d, name, "make")


@pytest.mark.parametrize("review", [True, False])
@pytest.mark.parametrize("keep", [True, False])
def test_test_command_remove_keeps_agent_judge(review, keep):
    for prompt in (None, "내가 쓴 판정 지시"):
        d, name = looped(review)
        if prompt:
            d["flows"][name]["steps"][2]["prompt"] = prompt
        before = copy.deepcopy(d["flows"][name])
        d["flows"][name] = loopgen.set_test_command(d, name, "make", keep=keep)
        d["flows"][name] = loopgen.set_test_command(d, name, "make test")
        assert [s["run"] for s in d["flows"][name]["steps"] if "shell" in s] == ["make test"]
        assert loopgen.set_test_command(d, name, "") == before  # prompts and all


def test_v1_and_new_dev_team_prompts_swap():
    task = ".herdr-flow/work/dev/task.md"
    for writer, judge in loopgen.DEV_TEAM_PROMPTS:
        d = {"tabs": {"dev": {"orchestrator": {"kind": "claude"}, "agents": {"coder": {"kind": "claude"},
             "tester": {"kind": "claude"}}, "shells": {"build": {}}}}, "session": "s",
             "flows": {"f": {"tab": "dev", "steps": [{"agent": "coder", "prompt": "a"},
                       {"agent": "tester", "fail_to": "coder", "prompt": judge.replace("{task}", task)},
                       {"agent": "dev-orch", "fail_to": "coder", "prompt": "r"}]}}}
        before = copy.deepcopy(d["flows"]["f"])
        assert loopgen.keep_default(d, "f") is False
        d["flows"]["f"] = loopgen.set_test_command(d, "f", "pytest -q")
        assert d["flows"]["f"]["steps"][1]["prompt"] == writer.replace("{task}", task)
        assert loopgen.set_test_command(d, "f", "") == before
    builtin = T.instantiate(T.load("dev-team"), "dev")[1]["dev-loop"]["steps"][1]["prompt"]
    assert builtin == loopgen.DEV_TEAM_PROMPTS[0][1].replace("{task}", task)


def test_no_review_loop_unchanged():
    d, name = looped(review=False)
    d["flows"][name]["steps"][2]["prompt"] = "내가 쓴 판정 지시"
    before = copy.deepcopy(d["flows"][name])
    assert loopgen.keep_default(d, name) is False  # as before: the command takes over the verdict
    out = loopgen.set_test_command(d, name, "make")
    assert steps_of(out) == [("researcher", None), ("writer", None), ("reviewer", None), ("build", "writer")]
    assert "rounds" not in out and out["steps"][2]["prompt"] == "내가 쓴 판정 지시"
    d["flows"][name] = out
    assert loopgen.set_test_command(d, name, "") == before
