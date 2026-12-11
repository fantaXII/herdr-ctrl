"""Making loops: the generator, `hctrl loop add`, the orchestrator's rules, init's and dev-team's loop, templates."""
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
    assert "- blog-loop: researcher → writer → reviewer  (loop: reviewer 판정 → FAIL이면 writer, 최대 2회)" in rules.read_text()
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
    assert [s["agent"] for s in flow["steps"]] == ["writer", "reviewer"] and flow["steps"][1]["fail_to"] == "writer"
    assert "Enter=1,2,3" in asked[0] and "Enter=3" in asked[1] and "Enter=2" in asked[2]
    assert "주석" in asked[3] and "순서: writer → reviewer" in out


def test_add_asks_the_command_of_a_shell_judge(cx, hctrl, monkeypatch):
    terminal(monkeypatch, "", "4", "Make Test", "1", "y")
    assert hctrl("loop", "add", "Blog")[0] == 0
    last = saved(cx)["flows"]["blog-loop"]["steps"][-1]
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
    assert hctrl(*ADD)[0] == 0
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
    assert [(s.agent, s.fail_to) for s in flow.steps] == [("coder", None), ("tester", "coder")]
    role = (p.roles_dir / "dev-team-orch.md").read_text()
    assert "hctrl loop" in role and "최대 3회" not in role and "hctrl run dev" not in role
    assert "git diff" in role and "release" in role and "git stash" in role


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
