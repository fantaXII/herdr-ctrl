"""Template sharing: user/project/builtin scopes, copy, export + scan, import preview/commit, API, CLI."""
import subprocess

import pytest
import yaml

from herdr_ctl import cli
from herdr_ctl import templates as T
from herdr_ctl.watch import CANCELLED
from test_templates import proj, login  # noqa: F401 (fixtures/helpers)
from test_ui import Client, client, herdr, server  # noqa: F401 (fixtures)


def content(proj):
    return T.build(proj, "X")


def names(items, scope=None):
    return [(t["name"], t["scope"], t["shadowed_by"]) for t in items if scope in (None, t["scope"])]


# ------------------------------------------------------------ scopes and priority
def test_priority_user_over_project_over_builtin(proj):
    T.save("dev-team", content(proj), overwrite=True, description="user", scope="user")
    T.save("dev-team", content(proj), overwrite=True, description="project", scope="project", project=proj)
    items = [t for t in T.list_templates(proj) if t["name"] == "dev-team"]
    assert [(t["scope"], t["shadowed_by"]) for t in items] == [("user", None), ("project", "user"),
                                                                ("builtin", "user")]
    t = T.load("dev-team", project=proj)
    assert t["scope"] == "user" and t["description"] == "user" and t["shadowed_by"] is None
    assert T.load("dev-team", scope="project", project=proj)["description"] == "project"
    assert T.load("dev-team", scope="builtin")["builtin"] is True
    T.delete("dev-team", project=proj)  # default: the highest scope that holds it
    assert T.load("dev-team", project=proj)["scope"] == "project"
    T.delete("dev-team", project=proj)
    assert T.load("dev-team", project=proj)["scope"] == "builtin"
    with pytest.raises(T.TemplateError, match="기본 템플릿"):
        T.delete("dev-team", project=proj)
    with pytest.raises(T.TemplateError, match="기본 템플릿"):
        T.delete("dev-team", "builtin", proj)


def test_project_templates_are_listed_only_with_a_project(proj):
    T.save("x-team", content(proj), scope="project", project=proj)
    assert ("x-team", "project", None) in names(T.list_templates(proj))
    assert not [t for t in T.list_templates() if t["name"] == "x-team"]
    with pytest.raises(T.TemplateError):
        T.load("x-team")
    with pytest.raises(T.TemplateError, match="프로젝트가 필요"):
        T.save("x-team", content(proj), scope="project")
    with pytest.raises(T.TemplateError, match="scope|범위"):
        T.save("x-team", content(proj), scope="builtin")
    assert (proj.flow_dir / "templates" / "x-team.yaml").exists()


def test_rename_and_delete_take_a_scope(proj):
    T.save("a-team", content(proj), scope="user")
    T.save("a-team", content(proj), scope="project", project=proj)
    T.rename("a-team", "b-team", "project", proj)
    assert T.scopes_of("a-team", proj) == ["user"] and T.scopes_of("b-team", proj) == ["project"]
    T.delete("a-team", "user", proj)
    assert T.scopes_of("a-team", proj) == []


def test_init_resolves_name_by_priority(proj, tmp_path):
    T.save("x-team", content(proj), description="p", scope="project", project=proj)
    assert T.load("x-team", project=proj)["scope"] == "project"
    T.save("x-team", content(proj), description="u", scope="user")
    assert T.load("x-team", project=proj)["description"] == "u"  # user beats project
    T.delete("x-team", "user", proj)
    assert T.load("x-team", project=proj)["scope"] == "project"


# ------------------------------------------------------------ git ignore status
def _git_repo(proj, ignore_text):
    subprocess.run(["git", "-C", str(proj.root), "init", "-q"], check=True)
    (proj.root / ".gitignore").write_text(ignore_text)


def test_project_save_reports_git_ignored(proj):
    (proj.root / ".git").rmdir()
    _git_repo(proj, ".herdr-flow/\n")
    path = T.save("x-team", content(proj), scope="project", project=proj)
    st = T.share_status(proj, path)
    assert st["git_ignored"] is True and "!.herdr-flow/templates/" in st["hint"] and ".herdr-flow/*" in st["hint"]
    assert "\n" not in st["hint"]  # one line for the toast and the CLI


def test_hint_rules_really_unignore_the_template(proj):
    """The advice itself must work: only the two-step rule (.herdr-flow/* + !.herdr-flow/templates/) does."""
    (proj.root / ".git").rmdir()
    _git_repo(proj, ".herdr-flow/\n")
    path = T.save("x-team", content(proj), scope="project", project=proj)
    assert T.git_ignored(proj, path) is True
    (proj.root / ".gitignore").write_text(".herdr-flow/\n!.herdr-flow/templates/\n")  # the old advice: no effect
    assert T.git_ignored(proj, path) is True
    (proj.root / ".gitignore").write_text(".herdr-flow/*\n!.herdr-flow/templates/\n")  # what the hint says
    assert T.git_ignored(proj, path) is False
    assert T.share_status(proj, path) == {"git_ignored": False}


def test_project_save_not_ignored_and_no_git(proj):
    (proj.root / ".git").rmdir()
    _git_repo(proj, ".herdr-flow/*\n!.herdr-flow/templates/\n")
    path = T.save("x-team", content(proj), scope="project", project=proj)
    assert T.share_status(proj, path) == {"git_ignored": False}
    (proj.root / ".git" / "HEAD").unlink()  # no longer a repository
    import shutil
    shutil.rmtree(proj.root / ".git")
    assert T.share_status(proj, path) == {}


# ------------------------------------------------------------ copy
def test_copy_between_user_and_project(proj):
    T.save("x-team", content(proj), description="d", scope="user")
    T.copy_template("x-team", "user", "project", project=proj)
    assert T.scopes_of("x-team", proj) == ["user", "project"]
    with pytest.raises(FileExistsError):
        T.copy_template("x-team", "user", "project", project=proj)
    T.copy_template("x-team", "user", "project", project=proj, overwrite=True)
    T.copy_template("x-team", "project", "user", "y-team", project=proj)
    assert T.load("y-team", scope="user")["description"] == "d"
    assert T.load("y-team")["tab"] == T.load("x-team")["tab"]
    with pytest.raises(T.TemplateError, match="같은 범위"):
        T.copy_template("x-team", "user", "user", "z-team", project=proj)


def test_copy_builtin_to_either_scope_but_never_into_builtin(proj):
    T.copy_template("debug-team", "builtin", "user", "my-debug", project=proj)
    T.copy_template("debug-team", "builtin", "project", "my-debug", project=proj)
    assert T.scopes_of("my-debug", proj) == ["user", "project"]
    with pytest.raises(T.TemplateError):
        T.copy_template("my-debug", "user", "builtin", project=proj)
    with pytest.raises(FileExistsError):  # the same name as a built-in would shadow it
        T.copy_template("my-debug", "user", "project", "dev-team", project=proj)


# ------------------------------------------------------------ export and scan
def test_export_drops_source_and_adds_exported_at(proj):
    T.save("x-team", content(proj), {"project": "projA", "tab": "X"}, scope="project", project=proj)
    text, warnings = T.export_text("x-team", "project", proj)
    doc = yaml.safe_load(text)
    assert "source" not in doc and doc["exported_at"] and doc["version"] == T.VERSION and doc["name"] == "x-team"
    assert doc["tab"]["agents"]["x1"]["model"] == "sonnet" and "@orch" in doc["roles"]
    assert isinstance(warnings, list)
    assert T.parse_import(text)["name"] == "x-team"  # a round trip


@pytest.mark.parametrize("text,label", [
    ("cd /home/bob/work", "절대경로"), ("open /Users/amy/x.txt", "절대경로"), (r"cd C:\Users\amy", "절대경로"),
    ("key sk-abcdefghijklmnop1234", "토큰"), ("ghp_" + "a" * 30, "토큰"), ("AKIAABCDEFGHIJKLMNOP", "토큰"),
    ("hash " + "ab12" * 10, "긴 hex"), ("tok " + "Qw3rTy9" * 7, "긴 base64"),
    ("mail me@example.com", "이메일"),
])
def test_scan_patterns(text, label):
    warns = T.scan({"roles": {"x1": text}})
    assert len(warns) >= 1 and any(label in w for w in warns), warns


def test_scan_covers_flows_and_ignores_clean_text():
    t = {"roles": {"x1": "# 역할\n.herdr-flow/work/x/ 아래 파일만 수정"},
         "flows": {"f": {"steps": [{"agent": "a", "prompt": "see /home/me/a.md"}, {"shell": "s", "run": "echo hi"}]}}}
    warns = T.scan(t)
    assert len(warns) == 1 and "flow 'f' 1단계 prompt" in warns[0]
    assert T.scan({"roles": {"x": "short word and path src/app/main.py"}}) == []
    token = "sk-" + "a1" * 12
    assert token not in " ".join(T.scan({"roles": {"x": token}}))  # masked in warnings


# ------------------------------------------------------------ import
SHARED = """
version: 1
name: shared-team
description: 공유 팀
tab:
  orchestrator: {kind: claude, model: opus}
  agents:
    w1: {kind: opencode, model: nope/missing-model}
shells:
  s: {}
flows:
  build:
    tab: "@tab"
    steps:
      - agent: w1
        prompt: "구현 /home/bob/app"
      - shell: s
        run: "rm -rf build && make"
roles:
  "@orch": "# 역할\\n"
  w1: "# 역할\\n"
"""


def test_preview_saves_nothing_and_reports(proj):
    before = sorted(p.name for p in T.templates_dir().glob("*")) if T.templates_dir().exists() else []
    pv = T.preview(SHARED, proj, models={"anthropic/x"})
    assert not (proj.flow_dir / "templates").exists()
    assert (sorted(p.name for p in T.templates_dir().glob("*")) if T.templates_dir().exists() else []) == before
    assert pv["name"] == "shared-team" and pv["template"]["agents"][0]["model"] == "nope/missing-model"
    assert pv["template"]["flows"] == [{"name": "build", "steps": 2}]
    assert pv["shell_steps"] == [{"flow": "build", "step": 2, "shell": "s", "run": "rm -rf build && make"}]
    joined = "\n".join(pv["warnings"])
    assert "모델 목록에 없는" in joined and "절대경로 /home/bob/app" in joined
    assert pv["conflicts"] == []


def test_preview_version_mismatch_and_conflicts(proj):
    T.save("shared-team", content(proj), scope="project", project=proj)
    T.save("shared-team", content(proj), scope="user")
    pv = T.preview(SHARED.replace("version: 1", "version: 7"), proj, models=set())
    assert any("version 7" in w for w in pv["warnings"])
    assert pv["conflicts"] == ["user", "project"]
    assert T.preview(SHARED.replace("name: shared-team", "name: dev-team"), proj)["conflicts"] == ["builtin"]


def test_commit_conflict_and_overwrite(proj):
    path = T.commit_import(SHARED, None, "project", project=proj)
    assert path == proj.flow_dir / "templates" / "shared-team.yaml"
    assert T.load("shared-team", scope="project", project=proj)["source"] == {"imported": True}
    with pytest.raises(FileExistsError):
        T.commit_import(SHARED, None, "project", project=proj)
    T.commit_import(SHARED.replace("공유 팀", "새 설명"), None, "project", overwrite=True, project=proj)
    assert T.load("shared-team", scope="project", project=proj)["description"] == "새 설명"
    T.commit_import(SHARED, "other-name", "user")
    assert T.load("other-name")["name"] == "other-name"
    with pytest.raises(FileExistsError):
        T.commit_import(SHARED, "dev-team", "user")


@pytest.mark.parametrize("text,msg", [
    ("", "비어"), ("a: [", "YAML"), ("- 1\n- 2\n", "형식"), ("name: x\n", "tab이 없음"),
    ("tab: {agents: {Bad Name: {}}}\n", "tab.agents"), ("tab: {agents: [a]}\n", "tab.agents"),
    ("tab: {}\nflows: [1]\n", "flows"), ("tab: {}\nflows: {f: {steps: [1]}}\n", "steps"),
    ("tab: {}\nroles: {../evil: x}\n", "역할 상세 이름"), ("tab: {}\nroles: {a: [1]}\n", "roles"),
    ("name: Bad_Name\ntab: {}\n", "템플릿 이름"), ("!!python/object/apply:os.system ['id']", "YAML"),
    ("x: " + "a" * (T.MAX_IMPORT + 1), "너무 큽니다"),
])
def test_bad_import_text_is_a_korean_error(proj, text, msg):
    with pytest.raises(T.TemplateError, match=msg):
        T.preview(text, proj)
    with pytest.raises(T.TemplateError):
        T.commit_import(text, "good-name", "user")
    assert not T.templates_dir().exists() or not list(T.templates_dir().glob("good-name*"))


# ------------------------------------------------------------ API
def test_api_scopes_export_import_copy(client, proj):
    login(client, proj)
    (proj.root / ".git").rmdir()
    _git_repo(proj, ".herdr-flow/\n")
    body = {"project": "projA", "tab": "X", "name": "x-team"}
    st, res = client.json("POST", "/api/templates", {**body, "scope": "project"})
    assert st == 200 and res["scope"] == "project" and res["git_ignored"] is True and "!.herdr-flow/templates/" in res["hint"]
    assert client.json("POST", "/api/templates", {**body, "scope": "project"})[0] == 409
    assert client.json("POST", "/api/templates", {**body, "scope": "project", "project": ""})[0] == 400
    st, lst = client.json("GET", "/api/templates?project=projA")
    assert ("x-team", "project", None) in names(lst["templates"])
    assert not [t for t in client.json("GET", "/api/templates")[1]["templates"] if t["name"] == "x-team"]
    assert client.json("GET", "/api/templates/x-team?scope=project&project=projA")[1]["scope"] == "project"
    st, ex = client.json("GET", "/api/templates/x-team/export?scope=project&project=projA")
    assert st == 200 and ex["filename"] == "x-team.yaml" and "source" not in yaml.safe_load(ex["yaml"])
    assert isinstance(ex["warnings"], list)
    st, pv = client.json("POST", "/api/templates/import/preview", {"text": SHARED, "project": "projA"})
    assert st == 200 and pv["shell_steps"][0]["run"].startswith("rm -rf")
    assert not [t for t in client.json("GET", "/api/templates")[1]["templates"] if t["name"] == "shared-team"]
    imp = {"text": SHARED, "scope": "user", "project": "projA"}
    assert client.json("POST", "/api/templates/import", imp)[0] == 200
    assert client.json("POST", "/api/templates/import", imp)[0] == 409
    assert client.json("POST", "/api/templates/import", {**imp, "overwrite": True})[0] == 200
    assert client.json("POST", "/api/templates/import", {"text": "a: [", "scope": "user"})[0] == 400
    cp = {"from": "user", "to": "project", "project": "projA"}
    assert client.json("POST", "/api/templates/shared-team/copy", cp)[0] == 200
    assert client.json("POST", "/api/templates/shared-team/copy", cp)[0] == 409
    assert client.json("POST", "/api/templates/shared-team/copy", {**cp, "to": "user"})[0] == 400
    st, res = client.json("POST", "/api/templates/shared-team/delete", {"scope": "user", "project": "projA"})
    assert st == 200 and ("shared-team", "project", None) in names(res["templates"])
    assert client.json("POST", "/api/templates/shared-team/rename",
                       {"name": "renamed", "scope": "project", "project": "projA"})[0] == 200
    assert client.json("POST", "/api/templates/dev-team/delete", {"scope": "builtin"})[0] == 400


# ------------------------------------------------------------ CLI
@pytest.fixture
def shared_file(tmp_path):
    f = tmp_path / "shared.yaml"
    f.write_text(SHARED)
    return f


def _answers(monkeypatch, *answers):
    seq = iter(answers)
    asked = []
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or next(seq))
    return asked


def run_cli(proj, *args):
    return cli.main(["--project", str(proj.root), "template", *args])


def test_cli_import_y_saves_after_showing_the_preview(proj, shared_file, monkeypatch, capsys):
    asked = _answers(monkeypatch, "y")
    assert run_cli(proj, "import", str(shared_file)) == 0
    out = capsys.readouterr().out
    assert "[s]" in out and "rm -rf build && make" in out and "shell 단계" in out and "⚠" in out
    assert "[y/N]" in asked[0] and T.load("shared-team")["scope"] == "user"


@pytest.mark.parametrize("ans", ["n", "", "q", "yes", "\x1b"])
def test_cli_import_anything_but_y_cancels(proj, shared_file, monkeypatch, capsys, ans):
    _answers(monkeypatch, ans)
    assert run_cli(proj, "import", str(shared_file)) == 1
    assert CANCELLED in capsys.readouterr().out
    assert "shared-team" not in [t["name"] for t in T.list_templates(proj)]


def test_cli_import_ctrl_c_saves_nothing(proj, shared_file, monkeypatch):
    monkeypatch.setattr(cli, "tty", lambda: True)

    def boom(prompt=""):
        raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", boom)
    assert run_cli(proj, "import", str(shared_file)) == 130
    assert "shared-team" not in [t["name"] for t in T.list_templates(proj)]


def test_cli_import_needs_yes_without_a_tty(proj, shared_file, monkeypatch, capsys):
    monkeypatch.setattr(cli, "tty", lambda: False)
    assert run_cli(proj, "import", str(shared_file)) == 1
    assert "--yes" in capsys.readouterr().err
    assert "shared-team" not in [t["name"] for t in T.list_templates(proj)]
    assert run_cli(proj, "import", str(shared_file), "--yes", "--project", "--as", "mine") == 0
    assert T.load("mine", scope="project", project=proj)["scope"] == "project"
    assert run_cli(proj, "import", str(shared_file), "--yes", "--project", "--as", "mine") == 1  # name taken
    assert "이미 있습니다" in capsys.readouterr().err


def test_cli_import_overwrite_asks_and_bad_file_fails(proj, shared_file, monkeypatch, capsys, tmp_path):
    T.save("shared-team", content(proj), description="old", scope="user")
    asked = _answers(monkeypatch, "n", "y")
    assert run_cli(proj, "import", str(shared_file)) == 1 and "덮어쓸까요" in asked[0]
    assert T.load("shared-team")["description"] == "old"
    assert run_cli(proj, "import", str(shared_file)) == 0 and T.load("shared-team")["description"] == "공유 팀"
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [")
    assert run_cli(proj, "import", str(bad), "--yes") == 1
    assert "YAML" in capsys.readouterr().err
    assert run_cli(proj, "import", str(tmp_path / "nope.yaml"), "--yes") == 1


def test_cli_export_and_list(proj, tmp_path, capsys):
    T.save("x-team", content(proj), {"project": "projA", "tab": "X"}, scope="project", project=proj)
    out_file = tmp_path / "out.yaml"
    assert run_cli(proj, "export", "x-team", "--scope", "project", "-o", str(out_file)) == 0
    assert "source" not in yaml.safe_load(out_file.read_text())
    capsys.readouterr()
    assert run_cli(proj, "export", "x-team") == 0
    assert "exported_at" in capsys.readouterr().out
    assert run_cli(proj, "list") == 0
    out = capsys.readouterr().out
    assert "x-team" in out and "project" in out and "dev-team" in out and "builtin" in out
    assert run_cli(proj, "export", "nope") == 1


def test_cli_export_warns_on_sensitive_text(proj, capsys):
    c = content(proj)
    c["roles"]["x1"] = "경로 /home/bob/app 토큰 ghp_" + "a" * 30
    T.save("x-team", c)
    assert run_cli(proj, "export", "x-team") == 0
    err = capsys.readouterr().err
    assert "/home/bob/app" in err and "토큰" in err and "ghp_" + "a" * 30 not in err


def test_cli_export_to_existing_file_asks_and_only_y_overwrites(proj, tmp_path, monkeypatch, capsys):
    T.save("x-team", content(proj), scope="user")
    out = tmp_path / "out.yaml"
    out.write_text("old")
    asked = _answers(monkeypatch, "n", "", "y")
    assert run_cli(proj, "export", "x-team", "-o", str(out)) == 1 and out.read_text() == "old"
    assert CANCELLED in capsys.readouterr().out and "[y/N]" in asked[0]
    assert run_cli(proj, "export", "x-team", "-o", str(out)) == 1 and out.read_text() == "old"
    assert run_cli(proj, "export", "x-team", "-o", str(out)) == 0 and "exported_at" in out.read_text()


def test_cli_export_to_existing_file_without_tty_fails(proj, tmp_path, monkeypatch, capsys):
    T.save("x-team", content(proj), scope="user")
    out = tmp_path / "out.yaml"
    out.write_text("old")
    monkeypatch.setattr(cli, "tty", lambda: False)
    assert run_cli(proj, "export", "x-team", "-o", str(out)) == 1
    assert "이미 있습니다" in capsys.readouterr().err
    assert out.read_text() == "old"
    assert run_cli(proj, "export", "x-team", "-o", str(tmp_path / "new.yaml")) == 0


def test_page_carries_the_confirmed_template_texts():
    from pathlib import Path
    page = (Path(T.__file__).parent / "ui_page.html").read_text()
    for text in ("자주 쓰는 팀 구성(멤버·모델·역할 상세 prompt·flow)을 템플릿으로 저장해 두고, 고른 템플릿을 [이 프로젝트에 추가]하면 탭으로 들어옵니다.",
                 "프로젝트 템플릿 — 이 프로젝트의 .herdr-flow/templates/ 에 저장. git에 커밋하면 이 저장소를 받은 팀원도 같은 템플릿을 씁니다.",
                 "내 템플릿 — ~/.config/herdr_ctl/templates/ 에 저장. 이 PC의 모든 프로젝트에서 나만 씁니다.",
                 "기본 템플릿 — hctrl에 들어 있음. 고칠 수 없습니다.",
                 "이름이 같으면 내 템플릿 → 프로젝트 템플릿 → 기본 순서로 앞의 것을 씁니다.",
                 "아직 없습니다. [☆ 현재 탭을 템플릿으로 저장]에서 저장 위치를",
                 "프로젝트 템플릿 — .herdr-flow/templates/ 에 저장. 커밋하면 팀과 공유됩니다. 역할 상세에 개인 경로·비밀값이 없는지 확인하세요.".replace("프로젝트 템플릿 — ", ""),
                 "이 저장소에 들어 있는 템플릿입니다. 고치거나 지우면 git 변경으로 남고, 팀원에게는 커밋 후 반영됩니다. flow의 ⚠ shell 단계는 실행되는 명령이니 내용을 확인하세요.",
                 "가려짐: 같은 이름의 내 템플릿을 대신 씁니다.", "⇩ 가져오기", "⇪ 내보내기",
                 "→ 프로젝트 템플릿으로 복사", "→ 내 템플릿으로 복사"):
        assert text in page, text
