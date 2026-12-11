"""Flows of an ended (closed: true) tab: judged by templates.tab_flows, refused by `hctrl run`."""
import yaml

from herdr_ctl import cli
from herdr_ctl.orchestrator import Actor
from herdr_ctl.templates import tab_flows
from conftest import SAMPLE, make_ctx, make_project


def ended_project(tmp_path, closed="X"):
    data = yaml.safe_load(SAMPLE)
    data["tabs"][closed]["closed"] = True
    data["flows"]["y-pinned"] = {"tab": "Y", "steps": [{"agent": "y1", "prompt": "p {out}"}]}
    return make_project(tmp_path, yaml.safe_dump(data, allow_unicode=True))


def test_tab_flows_rule():
    data = yaml.safe_load(SAMPLE)
    data["flows"]["y-pinned"] = {"tab": "Y", "steps": [{"agent": "y1", "prompt": "p"}]}
    assert set(tab_flows(data, "X")) == {"build-review-x", "shell-only"}
    assert tab_flows(data, "Y") == ["y-pinned"]  # pinned wins over step members


def test_ended_tab_flow_of():
    import pathlib, tempfile
    p = ended_project(pathlib.Path(tempfile.mkdtemp()))
    cfg = make_ctx(p).cfg
    assert cli.ended_tab_of_flow(cfg, "build-review-x") == "X"
    assert cli.ended_tab_of_flow(cfg, "y-pinned") is None


def test_run_refuses_ended_tab_flow(tmp_path, monkeypatch, capsys):
    p = ended_project(tmp_path)
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: make_ctx(p))
    assert cli.main(["run", "build-review-x"]) == 1
    err = capsys.readouterr().err
    assert "종료된 탭 'X'" in err and "hctrl tab reopen X" in err


def test_run_allows_open_tab_flow(tmp_path, monkeypatch, capsys):
    p = ended_project(tmp_path)
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: make_ctx(p))
    monkeypatch.setattr(cli, "_finish", lambda *a, **k: 0)
    monkeypatch.setattr("herdr_ctl.runner.create_run", lambda *a, **k: {"id": "r"})
    monkeypatch.setattr(cli, "record_orch_job", lambda *a, **k: None)
    monkeypatch.setattr(cli, "enforce", lambda *a, **k: None)
    monkeypatch.setattr(cli, "current_actor", lambda ctx: Actor("user"))
    monkeypatch.setattr("herdr_ctl.loopcmd.claim", lambda *a, **k: None)  # the stub record is not a real run
    assert cli.main(["run", "y-pinned"]) == 0
