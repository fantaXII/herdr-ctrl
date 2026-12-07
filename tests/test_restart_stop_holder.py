"""`hctrl restart --stop-holder` and the _hc [r] menu's offer, when a run/job holds the agent's lock."""
import pytest

from herdr_ctl import watch as W
from herdr_ctl.runner import create_job, load_run, save_run
from herdr_ctl.state import acquire, lock_holder, release
from herdr_ctl.tabops import restart_tab
from test_watch_menu import _menu
from test_watch_roles import cli_env, hctrl, live  # noqa: F401


def held_by_job(ctx, agent="x1"):
    rec = create_job(ctx.project, agent, "일", None)
    rec["status"] = rec["steps"][0]["status"] = "running"
    save_run(ctx.project, rec)
    acquire(ctx.project, agent, rec["id"])
    ctx.h.agents[agent].status = "idle"
    return rec["id"]


def test_without_the_option_it_fails_and_says_how(cli_env, capsys):  # noqa: F811
    rid = held_by_job(cli_env)
    assert hctrl(cli_env, "restart", "x1") == 1
    out = capsys.readouterr()
    assert f"locked by {rid}" in out.out + out.err and "hctrl restart x1 --stop-holder" in out.out + out.err
    assert load_run(cli_env.project, rid)["status"] == "running" and not cli_env.h.agents["x1"].keys


def test_stop_holder_stops_the_job_and_restarts(cli_env, capsys):  # noqa: F811
    rid = held_by_job(cli_env)
    old = cli_env.h.agents["x1"]
    cli_env.h.on_prompt["x1"] = lambda a, text: (cli_env.h.kill_agent(a.name) if text == "/exit" else None) or "idle"
    assert hctrl(cli_env, "restart", "x1", "--stop-holder", "--no-handoff") == 0, capsys.readouterr()
    assert load_run(cli_env.project, rid)["status"] == "stopped" and old.keys == ["esc"]
    assert cli_env.h.agents["x1"] is not old
    assert lock_holder(cli_env.project, "x1") is None
    assert rid in capsys.readouterr().out


@pytest.mark.parametrize("owner", ["restart", "role-apply", "relocate"])
def test_stop_holder_refuses_a_holder_that_is_not_a_run(cli_env, capsys, owner):  # noqa: F811
    acquire(cli_env.project, "x1", owner)
    assert hctrl(cli_env, "restart", "x1", "--stop-holder") == 1
    out = capsys.readouterr()
    assert "중단하지 않습니다" in out.out + out.err and lock_holder(cli_env.project, "x1")["owner"] == owner
    assert hctrl(cli_env, "restart", "x1") == 1
    out = capsys.readouterr()
    assert "--stop-holder" not in out.out + out.err  # it would not help here


def test_stop_holder_gives_up_when_the_lock_stays(cli_env, monkeypatch, capsys):  # noqa: F811
    rid = held_by_job(cli_env)
    from herdr_ctl import runner
    monkeypatch.setattr(runner, "stop", lambda ctx, run_id: None)  # the lock is not released
    monkeypatch.setattr(W, "STOP_HOLDER_WAIT_S", 0.3)
    assert hctrl(cli_env, "restart", "x1", "--stop-holder") == 1
    out = capsys.readouterr()
    assert "풀리지 않았습니다" in out.out + out.err and lock_holder(cli_env.project, "x1")["owner"] == rid


def test_stop_holder_is_for_one_agent(cli_env):  # noqa: F811
    rid = held_by_job(cli_env)
    assert hctrl(cli_env, "restart", "--tab", "X", "--stop-holder") == 1
    assert load_run(cli_env.project, rid)["status"] == "running"


def test_an_orchestrator_cannot_stop_work_that_reaches_another_tab(cli_env, monkeypatch):  # noqa: F811
    rid = held_by_job(cli_env)
    rec = load_run(cli_env.project, rid)
    rec["steps"].append({**rec["steps"][0], "index": 1, "agent": "y1", "status": "pending"})
    save_run(cli_env.project, rec)
    monkeypatch.setenv("HERDR_PANE_ID", cli_env.state.member("x-orch")["pane_id"])
    assert hctrl(cli_env, "restart", "x1", "--stop-holder") == 1
    assert load_run(cli_env.project, rid)["status"] == "running" and not cli_env.h.agents["x1"].keys


def test_tab_restart_names_the_option_for_the_held_agent(cli_env):  # noqa: F811
    held_by_job(cli_env)
    line, = [ln for ln in restart_tab(cli_env, "X") if ln.startswith("x1:")]
    assert "✘" in line and "hctrl restart x1 --stop-holder" in line


# ------------------------------------------------- the _hc menu
@pytest.mark.parametrize("pick,target", [("1", ["w1"]), ("a", ["--tab", "X"])])
def test_menu_offers_to_stop_the_work_holding_the_lock(project, monkeypatch, pick, target):  # noqa: F811
    menu, ran = _menu(project, monkeypatch, [pick, "f", "s"])
    menu.run = lambda cmd: ran.append(cmd[cmd.index("--project") + 2:]) or (0 if "--stop-holder" in cmd else 1)
    acquire(project, "w1", "j0046")
    menu.handle("r")
    assert ran == [["restart", *target, "--fresh"], ["restart", "w1", "--stop-holder", "--fresh"]]


@pytest.mark.parametrize("owner,code,answers", [("j0046", 1, ["1", "c", ""]), ("relocate", 1, ["1", "c"]),
                                                ("j0046", 130, ["1", "c"]), (None, 1, ["1", "c"])])
def test_menu_offer_is_cancellable_and_only_for_run_locks(project, monkeypatch, owner, code, answers):  # noqa: F811
    menu, ran = _menu(project, monkeypatch, answers)
    menu.run = lambda cmd: ran.append(cmd) or code
    if owner:
        acquire(project, "w1", owner)
    menu.handle("r")  # a further question would exhaust `answers` and fail
    assert len(ran) == 1
    release(project, "w1")
