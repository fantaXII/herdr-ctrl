"""Loop v0.2 stage 2a: the orchestrator review step in config, who it gives work to, templates, review.json."""
import copy
import time

import pytest
import yaml
from conftest import always_found
from reviewhelp import CONFIG, ORCH, USER, WORKER, review_ctx, runner_of

from herdr_ctl import config as C
from herdr_ctl import loopcmd, review, templates
from herdr_ctl import runner as R


@pytest.fixture
def cx(tmp_path, monkeypatch):
    return review_ctx(tmp_path, monkeypatch)


@pytest.fixture
def hctrl(cx, capsys, monkeypatch):
    return runner_of(monkeypatch, capsys)


def errors(data):
    cfg, issues = C.check_data(data, which=always_found)
    return [i.message for i in issues if i.level == "error"], cfg


def data_with(fn):
    data = yaml.safe_load(CONFIG)
    fn(data["flows"]["dev-loop"])
    return data


def test_review_step_accepted():
    for edit in (lambda f: None, lambda f: f.pop("tab"), lambda f: f["steps"].pop(1)):
        errs, cfg = errors(data_with(edit))
        assert not errs and loopcmd.review_step(cfg, cfg.flows["dev-loop"]) == len(cfg.flows["dev-loop"].steps) - 1


@pytest.mark.parametrize("edit, want", [
    (lambda f: f["steps"][2].pop("fail_to"), "판정 단계여야 합니다"),
    (lambda f: f["steps"].insert(1, f["steps"].pop(2)), "마지막이어야 합니다"),
    (lambda f: f["steps"].append(dict(f["steps"][2])), "하나만 둘 수 있습니다"),
    (lambda f: f["steps"][2].update(agent="other-orch"), "'other-orch'는 flow의 탭 'Dev'"),
    (lambda f: f["steps"][2].pop("prompt"), "agent 단계에는 prompt가 필요합니다"),
    (lambda f: f["steps"][2].update(max_retries=0), "max_retries를 쓸 수 없습니다"),
    (lambda f: f["steps"][2].update(on_fail="stop"), "on_fail를 쓸 수 없습니다"),
    (lambda f: f["steps"][2].update(fail_to="dev-orch"), "작업 agent여야 합니다"),
    (lambda f: f["steps"][2].update(fail_to="solo"), "앞에 agent 'solo'의 단계가 없습니다"),
    (lambda f: (f.pop("tab"), f["steps"][0].update(agent="solo")), "탭을 정할 수 없습니다"),
])
def test_review_step_must_be_last_single_with_fail_to(edit, want):
    errs, _ = errors(data_with(edit))
    assert any(want in e for e in errs), errs


def test_other_tab_orch_refused():
    errs, _ = errors(data_with(lambda f: (f.pop("tab"), f["steps"][2].update(agent="other-orch"))))
    assert any("'other-orch'는 flow의 탭 'Dev'의 orchestrator가 아닙니다" in e for e in errs), errs


def test_non_loop_orch_step_unchanged():
    errs, _ = errors(data_with(lambda f: f.update(steps=[{"agent": "dev-orch", "prompt": "a", "max_retries": 1},
                                                         {"agent": "coder", "prompt": "b"}])))
    assert not errs


def test_review_ignore_checked():
    data = data_with(lambda f: f["steps"].pop(2))
    data["tabs"]["Dev"]["unattended_policy"] = {"review_ignore": ["*.snap"]}
    errs, cfg = errors(data)
    assert not errs and cfg.tab("Dev").policy["review_ignore"] == ["*.snap"]
    data["tabs"]["Dev"]["unattended_policy"] = {"review_ignore": "*.snap"}
    assert any("목록이어야" in e for e in errors(data)[0])


def test_orch_can_start_and_resume_own_review_loop(cx, hctrl, monkeypatch):
    code, _, err = hctrl("loop", "Dev", "--detach", actor=ORCH)
    assert code == 0, err
    rec = R.list_runs(cx.project)[-1]
    got = review.load(cx.project, rec["id"])
    assert (got["tab"], got["orch"], got["step"], got["root"], got["base_tree"]) == ("Dev", "dev-orch", 2, None, None)
    assert got["task_text"] == (R.run_dir(cx.project, rec["id"]) / "task.md").read_text() and got["rounds"] == {}
    R.save_run(cx.project, {**rec, "status": "failed", "pid": None})
    resumed = []
    monkeypatch.setattr(R, "spawn_worker", lambda project, r, **kw: resumed.append(r["id"]) or 0)
    code, _, err = hctrl("resume", rec["id"], "--detach", actor=ORCH)
    assert code == 0 and resumed == [rec["id"]], err


def test_continue_counts_work_targets_only(cx, hctrl):
    assert hctrl("loop", "Dev")[0] == 0
    rec = R.list_runs(cx.project)[-1]
    R.save_run(cx.project, {**rec, "status": "failed", "end_reason": "rounds_exceeded", "pid": None, "round": 3,
                            "verdicts": [{"step": 1, "verdict": "FAIL", "round": 3}]})
    code, _, err = hctrl("loop", "Dev", "--continue", "더", "--detach", actor=ORCH)
    assert code == 0, err


def test_send_to_self_still_refused(cx, hctrl):
    for argv in (("send", "dev-orch", "x"), ("loop", "Dev", "--detach")):
        code, _, err = hctrl(*argv, actor=ORCH)
        assert (code == 0) == (argv[0] == "loop"), err
    assert "orchestrator 자신에게는 지시할 수 없습니다" in hctrl("send", "dev-orch", "x", actor=ORCH)[2]
    assert hctrl("loop", "Dev", actor=WORKER)[0] == 1


# ---------------------------------------------------------------- templates
def test_template_round_trips_orch_step(cx):
    built = templates.build(cx.project, "Dev", "team")
    assert [s["agent"] for s in built["flows"]["dev-loop"]["steps"]] == ["coder", "tester", "@orch"]
    doc = {"name": "team", **copy.deepcopy(built)}
    assert templates.parse_import(yaml.safe_dump(doc, allow_unicode=True))["flows"] == built["flows"]
    _, flows, _ = templates.instantiate(doc, "New")
    assert flows["dev-loop"]["steps"][2]["agent"] == "new-orch" and flows["dev-loop"]["tab"] == "New"
    assert doc["flows"]["dev-loop"]["steps"][2]["agent"] == "@orch"  # the template itself is left alone


def test_import_orch_step_without_orchestrator_refused():
    doc = {"tab": {"agents": {"a": {}}}, "flows": {"f": {"steps": [{"agent": "@orch", "prompt": "x"}]}}}
    with pytest.raises(templates.TemplateError, match="@orch 단계가 있는데 tab.orchestrator가 없습니다"):
        templates.parse_import(yaml.safe_dump(doc))


# ---------------------------------------------------------------- review.json
@pytest.mark.parametrize("rid", ["r1", "../r0001", "r0001/..", "j0001", "r0000000001", "r００01", "", None])
def test_bad_run_id_refused(cx, rid):
    with pytest.raises(review.ReviewError, match="loop run id가 아닙니다"):
        review.dir_for(cx.project, rid)


def test_open_round_and_user_reset(cx):
    review.create(cx.project, "r0001", tab="Dev", orch="dev-orch")
    review.open_round(cx.project, "r0001", 1)
    review.update(cx.project, "r0001", lambda r: r["rounds"]["1"].update(strikes=3, told_at=1, gave_up="x", reads=2))
    assert review.open_round(cx.project, "r0001", 1)["strikes"] == 3
    got = review.reset_for_user(cx.project, "r0001")["rounds"]["1"]
    assert (got["strikes"], got["told_at"], got["gave_up"], got["reads"]) == (0, None, None, 2)
    assert review.reset_for_user(cx.project, "r0009") is None


def test_prune_keeps_recent_active_and_last_per_tab(cx):
    ids = [f"r{n:04d}" for n in range(1, 8)]
    for rid in ids:
        review.create(cx.project, rid, tab="Old" if rid == "r0002" else "Dev", orch="x")
    run_dir = R.run_dir(cx.project, "r0001")
    run_dir.mkdir(parents=True)
    R.save_run(cx.project, {"id": "r0001", "kind": "flow", "status": "running", "steps": [], "created": time.time()})
    (review.root_dir(cx.project) / ".tmp-left").mkdir()
    review.prune(cx.project, keep=2)
    assert sorted(d.name for d in review.root_dir(cx.project).iterdir()) == ["r0001", "r0002", "r0006", "r0007"]


def test_user_start_of_a_loop_without_review_writes_none(cx, hctrl):
    cx.cfg.flows["dev-loop"].steps.pop()
    assert hctrl("loop", "Dev", actor=USER)[0] == 0 and not review.root_dir(cx.project).exists()
