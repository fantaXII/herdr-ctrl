"""A tab id change takes the team work folder along: step texts, role details, the folder itself."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import OUT_RE, always_found, make_ctx, make_project

from herdr_ctl import cli
from herdr_ctl import runner as R
from herdr_ctl.init_cmd import write_config
from herdr_ctl.state import digest
from herdr_ctl.tabrename import rename_in_data, rename_tabs
from herdr_ctl.ui import UIServer
from herdr_ctl.up import up

CONFIG = """
session: projA
tabs:
  dev:
    orchestrator: { kind: claude, model: opus }
    agents:
      coder: { kind: claude, model: sonnet }
      tester: { kind: claude, model: sonnet }
    shells:
      build: {}
  dev-team:
    orchestrator: none
    agents:
      other: { kind: claude, model: sonnet }
flows:
  dev-loop:
    tab: dev
    steps:
      - { agent: coder, prompt: ".herdr-flow/work/dev/task.md 를 읽어. 참고 .herdr-flow/work/dev-team/x.md" }
      - { agent: tester, fail_to: coder, prompt: ".herdr-flow/work/dev/task.md 로 판정" }
  untabbed:
    steps:
      - { shell: build, run: "cat .herdr-flow/work/dev/task.md" }
  theirs:
    tab: dev-team
    steps:
      - { agent: other, prompt: ".herdr-flow/work/dev/task.md 와 .herdr-flow/work/dev-team/task.md" }
"""
ROLE = "# 역할: 일\n\n.herdr-flow/work/dev/task.md 를 본다. .herdr-flow/work/dev-team/ 은 남의 것.\n"
NEW_ROLE = ROLE.replace("work/dev/", "work/core/")
TASK = "## 완료 기준\n- 통과\n"


@pytest.fixture
def cx(tmp_path):
    ctx = make_ctx(make_project(tmp_path, CONFIG))
    p = ctx.project
    p.ensure_dirs()
    ctx.h.sessions["projA"] = "running"
    for name in ("dev-orch", "coder", "other"):
        (p.roles_dir / f"{name}.md").write_text(ROLE)
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
        a.prompts.clear()
    return ctx


def folder(root, tab):
    return Path(root) / ".herdr-flow" / "work" / tab


def put(root, tab, text=TASK):
    folder(root, tab).mkdir(parents=True, exist_ok=True)
    (folder(root, tab) / "task.md").write_text(text)


def rename(ctx, old="dev", new="core"):
    data = rename_in_data(yaml.safe_load(ctx.project.config_path.read_text()), old, new)
    return rename_tabs(ctx.project, {old: new}, lambda: write_config(ctx.project, data), ctx.h, True)


def flows(ctx):
    return yaml.safe_load(ctx.project.config_path.read_text())["flows"]


def check_paths(ctx):
    f = flows(ctx)
    assert f["dev-loop"]["steps"][0]["prompt"] == ".herdr-flow/work/core/task.md 를 읽어. 참고 .herdr-flow/work/dev-team/x.md"
    assert ".herdr-flow/work/core/task.md" in f["dev-loop"]["steps"][1]["prompt"]
    assert f["untabbed"]["steps"][0]["run"] == "cat .herdr-flow/work/core/task.md"
    assert f["theirs"]["steps"][0]["prompt"] == ".herdr-flow/work/dev/task.md 와 .herdr-flow/work/dev-team/task.md"


def test_texts_and_folder_follow_and_other_tabs_stay(cx):
    put(cx.project.root, "dev")
    put(cx.project.root, "dev-team", "남의 것")
    report = rename(cx)
    check_paths(cx)
    p = cx.project
    assert (p.roles_dir / "core-orch.md").read_text() == NEW_ROLE and (p.roles_dir / "coder.md").read_text() == NEW_ROLE
    assert (p.roles_dir / "other.md").read_text() == ROLE
    assert (folder(p.root, "core") / "task.md").read_text() == TASK and not folder(p.root, "dev").exists()
    assert (folder(p.root, "dev-team") / "task.md").read_text() == "남의 것"
    assert any("작업 폴더 이동" in line for line in report) and any("hctrl changes" in line for line in report)
    rules = (p.flow_dir / "orchestrator-core.md").read_text()
    assert "work/core/task.md" in rules and "work/dev/" not in rules


def test_an_existing_new_folder_is_left_alone(cx):
    put(cx.project.root, "dev")
    put(cx.project.root, "core", "이미 있던 것")
    report = rename(cx)
    assert (folder(cx.project.root, "dev") / "task.md").read_text() == TASK
    assert (folder(cx.project.root, "core") / "task.md").read_text() == "이미 있던 것"
    line = next(x for x in report if "이미 있어" in x)
    assert str(folder(cx.project.root.resolve(), "core")) in line and str(folder(cx.project.root.resolve(), "dev")) in line
    check_paths(cx)  # the rename itself went through


def test_an_empty_new_folder_is_not_replaced(cx):
    put(cx.project.root, "dev")
    folder(cx.project.root, "core").mkdir(parents=True)
    rename(cx)
    assert (folder(cx.project.root, "dev") / "task.md").exists()


def test_case_only_rename_and_symlinked_folder(cx, tmp_path):
    real = tmp_path / "elsewhere"
    real.mkdir()
    (real / "task.md").write_text(TASK)
    folder(cx.project.root, "x").parent.mkdir(parents=True, exist_ok=True)
    folder(cx.project.root, "dev").symlink_to(real, target_is_directory=True)
    rename(cx, "dev", "Dev")
    moved = folder(cx.project.root, "Dev")
    assert moved.is_symlink() and moved.resolve() == real and (real / "task.md").read_text() == TASK
    assert not folder(cx.project.root, "dev").is_symlink()
    assert "work/Dev/task.md" in flows(cx)["dev-loop"]["steps"][0]["prompt"]


def test_move_failure_keeps_the_rename(cx, monkeypatch):
    put(cx.project.root, "dev")
    real = Path.rename

    def refuse(self, target):
        if self.name == "dev":
            raise OSError("busy")
        return real(self, target)
    monkeypatch.setattr(Path, "rename", refuse)
    report = rename(cx)
    assert any("옮기지 못했습니다" in x for x in report) and folder(cx.project.root, "dev").exists()
    check_paths(cx)


def test_failed_config_write_moves_nothing(cx):
    put(cx.project.root, "dev")

    def fail():
        raise OSError("disk full")
    with pytest.raises(OSError):
        rename_tabs(cx.project, {"dev": "core"}, fail, cx.h, True)
    assert folder(cx.project.root, "dev").exists() and not folder(cx.project.root, "core").exists()
    assert (cx.project.roles_dir / "coder.md").read_text() == ROLE


def test_worktree_folder_moves_too(cx, tmp_path):
    wt = tmp_path / "wt"
    put(wt, "dev")
    cx.state["worktrees"]["dev"] = {"branch": "b", "cwd": str(wt)}
    cx.state.save()
    rename(cx)
    assert (folder(wt, "core") / "task.md").exists() and not folder(wt, "dev").exists()


def test_loop_after_rename_starts_from_the_new_task(cx, monkeypatch, capsys):
    put(cx.project.root, "dev")
    rename(cx)
    after = make_ctx(cx.project, cx.h)
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: after)

    def done(agent, text):
        Path(OUT_RE.search(text).group(1)).write_text("좋음\n판정: PASS\n")
        return "done"
    cx.h.default_on_prompt = done
    capsys.readouterr()
    assert cli.main(["loop", "core", "--flow", "dev-loop"]) == 0, capsys.readouterr()
    assert R.list_runs(cx.project)[-1]["task"]["path"].endswith("work/core/task.md")
    assert "work/core/task.md" in cx.h.agents["coder"].prompts[-1]


def test_ui_save_rewrites_and_tells_the_page(cx, monkeypatch):
    put(cx.project.root, "dev")
    srv = UIServer("session", start=cx.project, herdr=lambda session=None: cx.h, which=always_found)
    data = yaml.safe_load(cx.project.config_path.read_text())
    version = digest(cx.project.config_path.read_text())
    # what the page sends: the tab and its flows renamed, the texts as they were
    data["tabs"] = {("core" if k == "dev" else k): v for k, v in data["tabs"].items()}
    data["flows"]["dev-loop"]["tab"] = "core"
    data["tabs"]["core"]["agents"]["extra"] = {"kind": "claude"}
    body = {"data": data, "version": version, "renames": {"dev": "core"}, "role_texts": {"extra": ROLE}}
    res = srv.save_config(cx.project, body)
    check_paths(cx)
    assert (folder(cx.project.root, "core") / "task.md").exists()
    assert (cx.project.roles_dir / "extra.md").read_text() == NEW_ROLE
    assert sorted((f, i, k) for f, i, k, _ in res["paths"]) == [("dev-loop", 0, "prompt"), ("dev-loop", 1, "prompt"),
                                                                ("untabbed", 0, "run")]
    assert any("작업 폴더 이동" in x for x in res["renamed"])


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_the_page_takes_the_new_texts_over(tmp_path):
    page = (Path(cli.__file__).parent / "ui_page.html").read_text()
    fn = re.search(r"^function followPaths\(.*?^}\n", page, re.MULTILINE | re.DOTALL).group(0)
    assert "followPaths(res.paths, sent, S.data);" in page
    step = lambda text: {"flows": {"f": {"steps": [{"prompt": text}, {"prompt": "old2"}]}}}
    script = fn + f"""
const sent = {json.dumps(step("old"))}, data = {json.dumps(step("old"))};
data.flows.f.steps[1].prompt = "edited while saving";
followPaths([["f", 0, "prompt", "new"], ["f", 1, "prompt", "new2"], ["gone", 0, "prompt", "x"]], sent, data);
console.log(JSON.stringify({{sent, data}}));
"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert [s["prompt"] for s in out["data"]["flows"]["f"]["steps"]] == ["new", "edited while saving"]
    assert [s["prompt"] for s in out["sent"]["flows"]["f"]["steps"]] == ["new", "new2"]
