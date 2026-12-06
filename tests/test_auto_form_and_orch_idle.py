"""(1) an orchestrator's `hctrl auto on` must have the shape the confirmation-dialog ask rules match;
(2) the time the orchestrator rests (idle/done, recorded by the hc tab watcher) does not count against max_minutes_per_ask."""
import fnmatch
import json
import sys
import time

import pytest

from herdr_ctl import cli, progress
from herdr_ctl import unattended as ua
from herdr_ctl.orchestrator import LimitExceeded, _budget_path, _ledger_path, _orch_minutes, enforce, start_ask
from herdr_ctl.state import read_json, write_json
from test_auto import as_orch, tab
from test_unattended import AGENT_X1, ORCH_X, actx, cli_env  # noqa: F401


@pytest.fixture(autouse=True)
def project_from_env(cli_env, monkeypatch):
    """The commands below carry no --project (an orchestrator must not use it for `auto on`); the project comes from HC_PROJECT."""
    monkeypatch.setenv("HC_PROJECT", str(cli_env.project.root))


def hctrl(ctx, *args):
    return cli.main(list(args))


def audit_events(ctx):
    p = ua.audit_path(ctx.project)
    return [json.loads(ln) for ln in p.read_text().splitlines()] if p.exists() else []


def set_by(ctx):
    """Who turned the mode on last (`up` records the config baseline first: its set_by is not an actor's name)."""
    return (ua.read_mode(ctx.project, "X") or {}).get("set_by")


def mode_off(ctx):
    """True while neither the orchestrator nor the user has turned a mode on in this test."""
    return set_by(ctx) not in ("x-orch", "user")


# ------------------------------------------------------------------ shape of an orchestrator's `auto on`
@pytest.mark.parametrize("args", [
    ["auto", "--tab", "X", "on", "approve", "--for", "6h"],  # the seen bypass: options between auto and on
    ["auto", "--for", "6h", "on", "approve"],
    ["auto", "on"],
])
def test_orchestrator_auto_on_in_another_order_is_refused(cli_env, monkeypatch, capsys, args):
    as_orch(cli_env, monkeypatch)
    assert hctrl(cli_env, *args) == 1
    err = capsys.readouterr().err
    assert "형태로만 무인 모드를 켤 수 있습니다" in err and "/hctrl:auto" in err
    assert mode_off(cli_env)
    ev = [e for e in audit_events(cli_env) if e["event"] == "auto_on_refused"]
    assert len(ev) == 1 and ev[0]["agent"] == "x-orch" and ev[0]["reason"] == "form"


@pytest.mark.parametrize("args", [
    ["auto", "on", "approve", "--tab", "X", "--for", "6h"],
    ["auto", "on", "approve", "--for", "6h", "--tab", "X"],
    ["auto", "on", "answer", "--answers", "5", "--steps", "5"],
    ["auto", "on", "approve"],
])
def test_orchestrator_auto_on_in_the_documented_shape_passes(cli_env, monkeypatch, args):
    as_orch(cli_env, monkeypatch)
    assert hctrl(cli_env, *args) == 0
    assert not mode_off(cli_env)
    assert not [e for e in audit_events(cli_env) if e["event"] == "auto_on_refused"]


@pytest.mark.parametrize("pre", [["--project", "{root}"], ["--project={root}"]])
def test_orchestrator_may_not_put_project_before_auto(cli_env, monkeypatch, capsys, pre):
    as_orch(cli_env, monkeypatch)
    root = str(cli_env.project.root)
    assert cli.main([*[p.format(root=root) for p in pre], "auto", "on", "approve", "--for", "6h"]) == 1
    err = capsys.readouterr().err
    assert "--project 없이" in err and "/hctrl:auto" in err
    assert mode_off(cli_env)
    ev = [e for e in audit_events(cli_env) if e["event"] == "auto_on_refused"]
    assert len(ev) == 1 and ev[0]["reason"] == "form"


@pytest.mark.parametrize("pre", [["--project", "{root}"], ["--project={root}"]])
def test_the_user_may_still_use_project_before_auto(cli_env, pre):
    root = str(cli_env.project.root)
    assert cli.main([*[p.format(root=root) for p in pre], "auto", "on", "approve"]) == 0
    assert not mode_off(cli_env)


def test_orch_auto_on_form_ok_unit():
    ok = cli.orch_auto_on_form_ok
    assert ok(["auto", "on", "approve"]) and ok(["auto", "on", "answer", "--for", "1h"])
    assert not ok(["--project", "P", "auto", "on", "answer", "--for", "1h"]) and not ok(["--project=P", "auto", "on", "approve"])
    assert not ok(["auto", "--tab", "X", "on", "approve"]) and not ok(["auto", "on"]) and not ok([])
    assert not ok(["--tab", "X", "auto", "on", "approve"])  # nothing may come before `auto`
    assert not ok(["auto", "off"]) and not ok(["status", "auto", "on", "approve"])


def test_the_user_may_put_the_options_anywhere(cli_env):
    assert hctrl(cli_env, "auto", "--tab", "X", "on", "approve", "--for", "6h") == 0
    assert not mode_off(cli_env)
    assert hctrl(cli_env, "auto", "off") == 0 and hctrl(cli_env, "auto", "--for", "2h", "on", "answer", "--tab", "X") == 0
    assert ua.read_mode(cli_env.project, "X")["mode"] in ("questions", "answer", "approve")


def test_orchestrator_may_still_read_and_turn_off_in_any_order(cli_env, monkeypatch):
    assert hctrl(cli_env, "auto", "on", "approve") == 0
    as_orch(cli_env, monkeypatch)
    assert hctrl(cli_env, "auto", "--tab", "X") == 0
    assert hctrl(cli_env, "auto", "--tab", "X", "off") == 0 and ua.effective_mode(cli_env, tab(cli_env)) == "off"


# ------------------------------------------------------------------ name of the program
def real_cli(monkeypatch, ctx, argv0, *args):
    monkeypatch.setattr(sys, "argv", [argv0, *args])
    return cli.main()


@pytest.mark.parametrize("argv0", ["/home/u/.local/bin/hctrl", "hctrl", "/usr/bin/herdr_ctl"])
def test_orchestrator_may_run_as_hctrl_or_herdr_ctl(cli_env, monkeypatch, argv0):
    as_orch(cli_env, monkeypatch)
    assert real_cli(monkeypatch, cli_env, argv0, "auto", "on", "approve") == 0
    assert not mode_off(cli_env)


@pytest.mark.parametrize("argv0", ["/repo/src/herdr_ctl/cli.py", "python3", "/tmp/evil/hctrl2", "-c"])
def test_orchestrator_started_any_other_way_is_refused(cli_env, monkeypatch, capsys, argv0):
    as_orch(cli_env, monkeypatch)
    assert real_cli(monkeypatch, cli_env, argv0, "auto", "on", "approve") == 1
    assert "형태로만" in capsys.readouterr().err and mode_off(cli_env)
    ev = [e for e in audit_events(cli_env) if e["event"] == "auto_on_refused"]
    assert ev and ev[-1]["reason"].startswith("command:")


def test_the_user_may_start_it_any_way(cli_env, monkeypatch):
    assert real_cli(monkeypatch, cli_env, "/repo/src/herdr_ctl/cli.py", "auto", "on", "approve") == 0


# ------------------------------------------------------------------ ask rules
def rule_matches(rule: str, command: str) -> bool:
    body = rule[len("Bash("):-1]
    if body.endswith(":*"):  # Claude Code's prefix form
        prefix = body[:-2]
        return command == prefix or command.startswith(prefix + " ")
    return fnmatch.fnmatchcase(command, body)


def asked(command: str) -> bool:
    return any(rule_matches(r, command) for r in ua.ASK_RULES)


@pytest.mark.parametrize("command", [
    "hctrl auto on approve --for 6h", "hctrl auto on approve --tab X --for 6h", "hctrl auto on answer --answers 5 --steps 5",
    "herdr_ctl auto on approve --for 6h", "herdr_ctl auto on answer",
])
def test_ask_rules_match_the_shape_the_cli_accepts(command):
    assert asked(command)


@pytest.mark.parametrize("command", [  # an instruction that merely mentions it, and commands that are not `auto on`
    "hctrl send coder4 \"… 'hctrl auto on' 확인 규칙을 … 'hctrl auto *on*' …\"", "hctrl send coder4 \"auto mode … on …\"",
    "herdr_ctl send x \"... auto on ...\"", "hctrl run dev3 --detach", "hctrl ask X \"auto on\"",
    "hctrl auto --tab X on approve --for 6h",  # mixed order: no rule, the CLI refuses it for an orchestrator (test_orch_*)
    "hctrl auto --for 6h on approve", "hctrl --project /p auto --tab X on approve",
    "hctrl --project /p auto on approve", "hctrl --project=/p auto on approve",  # no rule: the CLI refuses these for an orchestrator
    "hctrl --project /p send x \"… auto on …\"", "hctrl send x \"… auto on …\"", "hctrl auto only",
])
def test_ask_rules_do_not_catch_mentions_or_mixed_order(command):
    assert not asked(command)


@pytest.mark.parametrize("command", [
    "hctrl auto", "hctrl auto off", "hctrl auto --tab X off", "hctrl --project /p auto",
    "hctrl status", "hctrl send x1 hi", "herdr_ctl auto off",
])
def test_ask_rules_leave_status_and_off_alone(command):
    assert not asked(command)


def test_the_original_rules_are_kept():
    assert ua.ASK_RULES == ["Bash(hctrl auto on:*)", "Bash(herdr_ctl auto on:*)"]  # one prefix per command name, no `*` anywhere


# ------------------------------------------------------------------ idle ledger
def sample(ctx, now):
    return progress.sample(ctx.project, ctx.cfg, ctx.h, ctx.state, now=now)


def test_idle_ledger_records_two_spans_and_follows_seen(actx):  # noqa: F811
    o = actx.h.agents["x-orch"]
    o.status = "idle"
    sample(actx, 1000.0)
    sample(actx, 1030.0)
    sp = read_json(progress.idle_path(actx.project))["x-orch"]
    assert sp == [{"start": 1000.0, "seen": 1030.0, "open": True}]
    o.status = "working"
    sample(actx, 1060.0)
    sp = read_json(progress.idle_path(actx.project))["x-orch"]
    assert sp == [{"start": 1000.0, "seen": 1030.0, "open": False}]  # ends where idle was last seen
    o.status = "done"  # done counts as resting as well
    sample(actx, 1090.0)
    sample(actx, 1120.0)
    sp = read_json(progress.idle_path(actx.project))["x-orch"]
    assert sp == [{"start": 1000.0, "seen": 1030.0, "open": False}, {"start": 1090.0, "seen": 1120.0, "open": True}]
    assert progress.idle_spans(actx.project, "x-orch") == [(1000.0, 1030.0), (1090.0, 1120.0)]
    o.status = "blocked"  # waiting for an answer is not resting
    sample(actx, 1150.0)
    assert read_json(progress.idle_path(actx.project))["x-orch"][-1]["open"] is False


def test_idle_ledger_ignores_work_agents_and_prunes_old_spans(actx):  # noqa: F811
    actx.h.agents["x1"].status = "idle"
    actx.h.agents["x-orch"].status = "idle"
    day = 86400.0
    write_json(progress.idle_path(actx.project), {"x-orch": [{"start": 10.0, "seen": 20.0, "open": False}]})
    sample(actx, 8 * day)
    led = read_json(progress.idle_path(actx.project))
    assert "x1" not in led and led["x-orch"] == [{"start": 8 * day, "seen": 8 * day, "open": True}]  # the 8-day-old span is gone


def test_a_gone_orchestrator_closes_its_span(actx):  # noqa: F811
    actx.h.agents["x-orch"].status = "idle"
    sample(actx, 1000.0)
    actx.h.kill_agent("x-orch")
    sample(actx, 1030.0)
    assert read_json(progress.idle_path(actx.project))["x-orch"] == [{"start": 1000.0, "seen": 1000.0, "open": False}]


# ------------------------------------------------------------------ _orch_minutes
def set_idle(ctx, spans):
    write_json(progress.idle_path(ctx.project), {"x-orch": [{"start": a, "seen": b, "open": False} for a, b in spans]})


def set_jobs(ctx, spans):
    write_json(_ledger_path(ctx.project), {"j1": {"orch": "x-orch", "created": spans[0][0],
                                                   "spans": [{"start": a, "end": b} for a, b in spans]}})


def test_minutes_without_a_watcher_are_wall_time(actx):  # noqa: F811
    now = time.time()
    assert abs(_orch_minutes(actx, ORCH_X, now - 90 * 60) - 90) < 0.1


def test_minutes_subtract_the_union_of_job_and_idle_spans(actx):  # noqa: F811
    now = time.time()
    m = 60.0
    set_idle(actx, [(now - 80 * m, now - 50 * m)])
    set_jobs(actx, [(now - 60 * m, now - 30 * m)])  # overlaps the idle span by 10 min: counted once
    # 100 min of wall time minus (-80..-30) = 50 min
    assert abs(_orch_minutes(actx, ORCH_X, now - 100 * m) - 50) < 0.1


def test_idle_span_before_the_ask_started_is_clipped(actx):  # noqa: F811
    now = time.time()
    set_idle(actx, [(now - 200 * 60, now - 40 * 60)])
    assert abs(_orch_minutes(actx, ORCH_X, now - 60 * 60) - 40) < 0.1  # only -60..-40 of the span is inside the ask


def test_other_orchestrators_idle_time_is_not_subtracted(actx):  # noqa: F811
    now = time.time()
    write_json(progress.idle_path(actx.project), {"other-orch": [{"start": now - 3000, "seen": now - 10, "open": False}]})
    assert abs(_orch_minutes(actx, ORCH_X, now - 60 * 60) - 60) < 0.1


def test_a_loop_of_130_minutes_with_20_working_is_not_refused(actx):  # noqa: F811
    t = tab(actx)
    t.limits["max_minutes_per_ask"] = 120
    start_ask(actx, t)
    now = time.time()
    m = 60.0
    b = read_json(_budget_path(actx, t))
    b["started"] = now - 130 * m
    write_json(_budget_path(actx, t), b)
    with pytest.raises(LimitExceeded, match="시간 상한 120분"):  # no watcher: as before
        enforce(actx, ORCH_X, ["x1"], "작업")
    b = read_json(_budget_path(actx, t))
    b["steps"] = 0
    write_json(_budget_path(actx, t), b)
    # the orchestrator really worked -120..-115, -60..-50, -5..0 (20 min); it rested the rest of the time
    set_idle(actx, [(now - 130 * m, now - 120 * m), (now - 115 * m, now - 60 * m), (now - 50 * m, now - 5 * m)])
    assert abs(_orch_minutes(actx, ORCH_X, now - 130 * m) - 20) < 0.2
    enforce(actx, ORCH_X, ["x1"], "작업")  # no LimitExceeded
