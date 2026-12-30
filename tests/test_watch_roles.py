import json
import textwrap
from pathlib import Path

import pytest

from herdr_ctl import cli, unattended
from herdr_ctl import roles as R
from herdr_ctl.herdr import HerdrError
from herdr_ctl.orchestrator import Actor, LimitExceeded, ScopeError, ask, current_actor, enforce, start_ask
from herdr_ctl.up import up
from herdr_ctl.watch import apply_change, default_actions, detect, restart, watch_once
from conftest import SAMPLE, make_ctx, writes_out


@pytest.fixture
def live(ctx):
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    return ctx


def reload(ctx, text):
    ctx.project.config_path.write_text(textwrap.dedent(text))
    return make_ctx(ctx.project, ctx.h)


# ---------------------------------------------------------------- detect
def test_no_changes_after_up(live):
    assert detect(live) == []


def test_detect_change_types(live):
    text = (SAMPLE.replace("model: sonnet", "model: opus")
            .replace('role: "테스트"', 'role: "테스트 + 원인 분석"')
            .replace("      y1: { kind: claude, model: haiku, permission: auto }",
                     "      y2: { kind: claude }")
            .replace('run: "echo hello"', 'run: "echo bye"'))
    c2 = reload(live, text)
    kinds = {(c.name, c.type) for c in detect(c2)}
    assert ("x1", "restart") in kinds and ("x2", "role") in kinds
    assert ("y2", "add") in kinds and ("y1", "remove") in kinds and ("flows", "flow") in kinds


def test_role_file_edit_detected(live):
    m = live.cfg.member("x1")
    R.write_role(live.project, m, detail="결제 모듈만 담당")
    assert [(c.name, c.type) for c in detect(live)] == [("x1", "role")]


def test_watch_once_reports_errors_and_changes(live):
    sig, ch, err = watch_once(live.project, live.h, None)
    assert ch == [] and err is None
    live.project.config_path.write_text(textwrap.dedent(SAMPLE).replace("model: sonnet", "modle: sonnet"))
    sig2, ch, err = watch_once(live.project, live.h, sig)
    assert err and "modle" in err
    live.project.config_path.write_text(textwrap.dedent(SAMPLE).replace("model: sonnet", "model: opus"))
    sig3, ch, err = watch_once(live.project, live.h, sig2)
    assert err is None and [(c.name, c.type) for c in ch] == [("x1", "restart")]
    assert watch_once(live.project, live.h, sig3)[1] is None  # unchanged


# --------------------------------------------------------------- restart
def test_restart_with_handoff(live):
    c2 = reload(live, SAMPLE.replace("model: sonnet", "model: opus"))
    pane = c2.state.member("x1")["pane_id"]

    def write_handoff(agent, text):
        if "인수인계" in text or "요약해 쓰세요" in text:
            Path(text.rsplit(": ", 1)[1].strip()).write_text("진행: 로그인 폼 완료")
            return "idle"
        if text == "/exit":
            c2.h.kill_agent(agent.name)
            return "idle"
        return "done"
    c2.h.on_prompt["x1"] = write_handoff
    c2.h.on_prompt["x-orch"] = lambda a, t: "idle"
    msg = restart(c2, "x1")
    assert "재시작 완료" in msg
    new = c2.h.agents["x1"]
    assert new.pane_id == pane and "--model" in new.args and "opus" in new.args
    brief = (c2.project.var_dir / "briefs" / "x1.md").read_text()
    assert "handoff/x1.md" in brief
    assert any("재시작" in p for p in c2.h.agents["x-orch"].prompts)  # orchestrator told
    assert detect(c2) == []


def test_restart_refuses_when_handoff_missing(live):
    live.h.on_prompt["x1"] = lambda a, t: "idle"  # never writes the handoff file
    with pytest.raises(RuntimeError, match="인수인계 파일"):
        restart(live, "x1")
    assert "x1" in live.h.agents  # still running


def test_restart_refuses_blocked(live):
    live.h.agents["x1"].status = "blocked"
    with pytest.raises(RuntimeError, match="승인 대기"):
        restart(live, "x1")


def test_restart_waits_for_working(live):
    live.h.agents["x1"].status = "working"

    def exit_on_cmd(agent, text):
        if text == "/exit":
            live.h.kill_agent(agent.name)
        return "idle"
    live.h.on_prompt["x1"] = exit_on_cmd
    assert "재시작" in restart(live, "x1", handoff=False)


def test_apply_add_and_remove(live):
    text = SAMPLE.replace("      y1: { kind: claude, model: haiku, permission: auto }",
                          "      y1: { kind: claude, model: haiku, permission: auto }\n      y2: { kind: claude }")
    c2 = reload(live, text)
    [ch] = detect(c2)
    assert ch.type == "add"
    apply_change(c2, ch, "add")
    assert "y2" in c2.h.agents
    c3 = reload(c2, SAMPLE)
    [ch] = detect(c3)
    assert ch.type == "remove"
    apply_change(c3, ch, "remove")
    assert "y2" not in c3.h.agents and c3.state.member("y2") is None


def test_notify_role(live):
    R.write_role(live.project, live.cfg.member("x2"), one="리뷰 전담")
    [ch] = detect(live)
    apply_change(live, ch, "notify")
    assert "역할이 변경" in live.h.agents["x2"].prompts[-1]
    assert detect(live) == []


# ------------------------------------------------------------------ roles
def test_effective_role_and_history(project):
    ctx = make_ctx(project)
    m = ctx.cfg.member("x1")
    assert R.effective_role(project, m) == ("구현", "")
    R.write_role(project, m, one="결제 구현", detail="결제 모듈만", actor="user", reason="범위 축소")
    assert R.effective_role(project, m) == ("결제 구현", "결제 모듈만")
    h = R.history(project, "x1")
    assert h[0]["actor"] == "user" and h[0]["before"] == ""
    R.revert(project, m, 1)
    assert R.effective_role(project, m) == ("구현", "")


def test_proposals(project):
    ctx = make_ctx(project)
    pid = R.propose(project, "x1", "리팩터링", "x-orch", "중복 많음")
    assert [p["id"] for p in R.proposals(project)] == [pid]
    R.resolve_proposal(project, ctx.cfg, pid, accept=True)
    assert R.effective_role(project, ctx.cfg.member("x1"))[0] == "리팩터링"
    assert R.proposals(project) == []
    assert R.history(project, "x1")[-1]["actor"] == "x-orch"


# ---------------------------------------------------------- orchestrator
def test_actor_detection(live, monkeypatch):
    assert current_actor(live).kind == "user"
    monkeypatch.setenv("HERDR_PANE_ID", live.state.member("x-orch")["pane_id"])
    a = current_actor(live)
    assert (a.kind, a.name, a.tab) == ("orch", "x-orch", "X")
    monkeypatch.setenv("HERDR_PANE_ID", live.state.member("x1")["pane_id"])
    assert current_actor(live).kind == "agent"


def test_enforce_scope_and_limits(live):
    orch = Actor("orch", "x-orch", "X")
    with pytest.raises(ScopeError):
        enforce(live, orch, ["y1"], "hi")
    with pytest.raises(ScopeError):
        enforce(live, Actor("agent", "x1", "X"), ["x2"], "hi")
    enforce(live, Actor("user"), ["y1"], "hi")  # user is never limited
    start_ask(live, live.cfg.tab("X"))
    enforce(live, orch, ["x1"], "same")
    enforce(live, orch, ["x1"], "same")
    with pytest.raises(LimitExceeded, match="같은 지시"):
        enforce(live, orch, ["x1"], "same")  # max_retries_per_agent = 2
    start_ask(live, live.cfg.tab("X"))
    for i in range(3):
        enforce(live, orch, ["x2"], f"p{i}")
    with pytest.raises(LimitExceeded, match="지시 상한"):
        enforce(live, orch, ["x2"], "p4")  # max_steps_per_ask = 3
    assert live.h.notifications


def test_ask(live):
    with pytest.raises(RuntimeError, match="orchestrator가 없습니다"):
        ask(live, "Y", "do it")
    ask(live, "X", "로그인 완성")
    assert live.h.agents["x-orch"].prompts[-1] == "로그인 완성"
    live.h.agents["x-orch"].status = "working"
    with pytest.raises(RuntimeError, match="작업 중"):
        ask(live, "X", "또")


# ------------------------------------------------------------ cli wiring
@pytest.fixture
def cli_env(live, monkeypatch):
    monkeypatch.setattr(cli, "make_herdr", lambda session: live.h)
    return live


def hctrl(ctx, *args):
    return cli.main(["--project", str(ctx.project.root), *args])


def test_cli_role_policies(cli_env, monkeypatch, capsys):
    ctx = cli_env
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x-orch")["pane_id"])
    assert hctrl(ctx, "role", "x1", "결제만", "--reason", "범위") == 0  # confirm → proposal
    assert "제안 #1" in capsys.readouterr().out
    assert R.effective_role(ctx.project, ctx.cfg.member("x1"))[0] == "구현"
    assert hctrl(ctx, "role", "y1", "다른 탭") == 1  # scope
    assert hctrl(ctx, "role", "x-orch", "나 자신") == 1
    monkeypatch.delenv("HERDR_PANE_ID")
    assert hctrl(ctx, "role", "--accept", "1") == 0
    assert R.effective_role(ctx.project, ctx.cfg.member("x1"))[0] == "결제만"
    # auto policy applies immediately and tells the agent
    ctx.project.config_path.write_text(textwrap.dedent(SAMPLE).replace("role_update: confirm", "role_update: auto"))
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x-orch")["pane_id"])
    ctx.h.agents["x2"].status = "idle"
    assert hctrl(ctx, "role", "x2", "리뷰 전담") == 0
    assert "역할이 변경" in ctx.h.agents["x2"].prompts[-1]
    ctx.project.config_path.write_text(textwrap.dedent(SAMPLE).replace("role_update: confirm", "role_update: off"))
    assert hctrl(ctx, "role", "x2", "또 변경") == 1
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x1")["pane_id"])
    assert hctrl(ctx, "role", "x2", "agent가 변경") == 1


def test_cli_role_list_history_draft(cli_env, monkeypatch, capsys, tmp_path):
    ctx = cli_env
    assert hctrl(ctx, "role") == 0
    assert "x1" in capsys.readouterr().out
    assert hctrl(ctx, "role", "x1", "새 역할") == 0
    assert hctrl(ctx, "role", "x1", "--history") == 0
    assert "새 역할" in capsys.readouterr().out
    fake = tmp_path / "fakeclaude"
    fake.write_text("#!/bin/sh\necho '- 담당: 결제'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("HC_DRAFT_CMD", str(fake))
    assert hctrl(ctx, "role", "x1", "--draft") == 0
    assert (ctx.project.roles_dir / "x1.draft.md").read_text().startswith("- 담당")


def test_cli_send_run_limits(cli_env, monkeypatch, capsys):
    ctx = cli_env
    ctx.h.default_on_prompt = writes_out()
    assert hctrl(ctx, "send", "x2", "테스트 추가") == 0
    assert hctrl(ctx, "run", "shell-only") == 0
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x-orch")["pane_id"])
    assert hctrl(ctx, "send", "y1", "다른 탭") == 1
    assert "다른 탭" in capsys.readouterr().err
    assert hctrl(ctx, "run", "build-review-x") == 0


def test_cli_changes_yes(cli_env, capsys):
    ctx = cli_env
    R.write_role(ctx.project, ctx.cfg.member("x2"), one="리뷰")
    assert hctrl(ctx, "changes", "--list") == 0
    assert "역할 변경" in capsys.readouterr().out
    assert hctrl(ctx, "changes", "--yes") == 0
    assert "역할이 변경" in ctx.h.agents["x2"].prompts[-1]
    assert hctrl(ctx, "changes") == 0
    assert "없습니다" in capsys.readouterr().out


# ---------------------------------------------------- review regressions
def test_orchestrator_cannot_self_approve_or_manage(cli_env, monkeypatch, capsys):
    """H2/M1: orchestrator may propose roles but not approve, edit, revert or run user-only commands."""
    ctx = cli_env
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x-orch")["pane_id"])
    assert hctrl(ctx, "role", "x1", "결제만") == 0
    for args in (["role", "--accept", "1"], ["role", "--reject", "1"]):
        assert hctrl(ctx, *args) == 0, args  # only asks the user in the window
    for args in (["role", "--review"],
                 ["role", "x1", "--revert", "1"], ["role", "x1", "--edit"], ["role", "x1", "--draft"],
                 ["up"], ["down"], ["changes", "--yes"], ["ask", "X", "x"],
                 ["restart", "y1"], ["restart", "x-orch"]):
        assert hctrl(ctx, *args) == 1, args
    assert R.proposals(ctx.project)[0]["status"] == "pending"
    assert R.effective_role(ctx.project, ctx.cfg.member("x1"))[0] == "구현"
    ctx.h.agents["x2"].status = "idle"
    assert hctrl(ctx, "role", "x2", "--apply") == 0       # own tab: allowed
    assert hctrl(ctx, "role", "y1", "--apply") == 1       # other tab: refused


def test_work_agent_is_read_only(cli_env, monkeypatch):
    ctx = cli_env
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x1")["pane_id"])
    for args in (["send", "x2", "hi"], ["run", "shell-only"], ["up"], ["role", "x2", "--apply"]):
        assert hctrl(ctx, *args) == 1, args
    assert hctrl(ctx, "status") == 0


def test_shell_pane_user_is_user(cli_env, monkeypatch):
    """M2: a person typing hctrl in a shell pane is the user, not a work agent."""
    ctx = cli_env
    ctx.h.default_on_prompt = writes_out()
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("xbuild")["pane_id"])
    assert current_actor(ctx).kind == "user"
    assert hctrl(ctx, "send", "y1", "hi") == 0


def test_orchestrator_resume_and_stop_are_scoped(cli_env, monkeypatch):
    ctx = cli_env
    from herdr_ctl.runner import create_job, execute
    ctx.h.on_prompt["y1"] = lambda a, t: "blocked"
    rec = execute(ctx, create_job(ctx.project, "y1", "hi", 0.5))  # an approval wait ends with the time limit
    monkeypatch.setenv("HERDR_PANE_ID", ctx.state.member("x-orch")["pane_id"])
    assert hctrl(ctx, "resume", rec["id"]) == 1
    assert hctrl(ctx, "stop", rec["id"]) == 1


def test_pending_changes_file_not_state(live):
    from herdr_ctl.watch import load_pending
    R.write_role(live.project, live.cfg.member("x1"), detail="x")
    before = live.project.state_path.read_text()
    watch_once(live.project, live.h, None)
    assert live.project.state_path.read_text() == before
    assert [c["name"] for c in load_pending(live.project)] == ["x1"]


def test_watch_signature_sees_edit_within_same_mtime_tick(live):
    import os
    from herdr_ctl.watch import _signature
    c = live.project.config_path
    st = c.stat()
    before = _signature(live.project)
    c.write_text(c.read_text().replace("model: sonnet", "model: opus"))
    os.utime(c, ns=(st.st_atime_ns, st.st_mtime_ns))  # coarse clock: same mtime as before
    assert _signature(live.project) != before


def test_orchestrator_may_write_only_its_handoff_file(live):
    """A readonly claude orchestrator has no allow rule for the file: its hook tells the handoff file apart."""
    args = list(live.h.agents["x-orch"].args)
    i = args.index("--permission-mode")
    assert args[i:] == ["--permission-mode", "auto", "--allowedTools", "Read", "Grep", "Glob", "Bash(hctrl:*)"]

    def answer(path, event):
        data = {"tool_name": "Write", "tool_input": {"file_path": str(path)}, "cwd": str(live.project.root)}
        return unattended.orch_hook(live, "x-orch", event, json.dumps(data))
    own = live.project.handoff_dir / "x-orch.md"
    assert answer(own, "pre") == unattended.ORCH_JUDGE_PASS and '"allow"' in answer(own, "dialog")
    for other in (live.project.handoff_dir / "x1.md", live.project.root / "a.py"):
        assert '"deny"' in answer(other, "pre") and '"deny"' in answer(other, "dialog")
    # edit/auto agents can already write inside the project: no extra rule
    assert not any(a.startswith("Edit(") for a in live.h.agents["x1"].args)


def test_ask_agent_gets_handoff_rule():
    from herdr_ctl.config import Member, agent_args
    m = Member(name="a1", type="agent", tab="X", kind="claude", permission="ask")
    assert agent_args(m, handoff_file=Path("/p/.herdr-flow/handoff/a1.md"))[-4:] == \
        ["--permission-mode", "default", "--allowedTools", "Edit(//p/.herdr-flow/handoff/a1.md)"]


def test_fresh_restart_skips_handoff(live):
    c2 = reload(live, SAMPLE.replace("model: sonnet", "model: opus"))
    asked = []

    def on_prompt(agent, text):
        asked.append(text)
        if text == "/exit":
            c2.h.kill_agent(agent.name)
        return "idle"
    c2.h.on_prompt["x1"] = on_prompt
    c2.h.on_prompt["x-orch"] = lambda a, t: "idle"
    ch = next(c for c in detect(c2) if c.name == "x1")
    assert "fresh" in default_actions(ch)
    msg = apply_change(c2, ch, "fresh")
    assert "재시작 완료" in msg and not any("인수인계" in t for t in asked)
    assert "opus" in c2.h.agents["x1"].args


def test_missing_handoff_error_points_to_fresh(live):
    live.h.on_prompt["x1"] = lambda a, t: "idle"
    with pytest.raises(RuntimeError, match=r"\[f\]"):
        restart(live, "x1")


# ----------------------------------------------- restart robustness (stalled prompt, start race)
@pytest.fixture
def no_sleep(monkeypatch):
    from herdr_ctl import watch as W
    monkeypatch.setattr(W, "_sleep", lambda s: None)


def test_restart_survives_a_stalled_handoff_prompt(live, no_sleep):
    """herdr returns agent_prompt_stalled when the agent does not look busy within 5 s,
    but the prompt went in and the agent writes the handoff a moment later."""
    c2 = reload(live, SAMPLE.replace("model: sonnet", "model: opus"))
    polls = {"n": 0}

    def on_prompt(agent, text):
        if text == "/exit":
            c2.h.kill_agent(agent.name)
            return "idle"
        polls["path"] = Path(text.rsplit(": ", 1)[1].strip())
        return "stalled"
    c2.h.on_prompt["x1"] = on_prompt
    c2.h.on_prompt["x-orch"] = lambda a, t: "idle"
    real_list = c2.h.agent_list

    def agent_list():  # the file shows up on the 3rd status poll
        polls["n"] += 1
        if polls["n"] == 3 and "path" in polls:
            polls["path"].write_text("진행 중: 로그인")
        return real_list()
    c2.h.agent_list = agent_list
    real_get = c2.h.agent_get

    def agent_get(t):
        agent_list()
        return real_get(t)
    c2.h.agent_get = agent_get
    msg = restart(c2, "x1")
    assert "재시작 완료" in msg and "opus" in c2.h.agents["x1"].args


def test_restart_retries_when_herdr_still_sees_the_old_agent(live, no_sleep):
    c2 = reload(live, SAMPLE.replace("model: sonnet", "model: opus"))
    c2.h.on_prompt["x-orch"] = lambda a, t: "idle"

    def on_prompt(agent, text):
        if text == "/exit":
            c2.h.kill_agent(agent.name)
        return "idle"
    c2.h.on_prompt["x1"] = on_prompt
    real_start, tries = c2.h.agent_start, []

    def flaky_start(name, *a, **k):
        tries.append(name)
        if len(tries) == 1:
            raise HerdrError("pane_not_available", "agent still detected")
        return real_start(name, *a, **k)
    c2.h.agent_start = flaky_start
    assert "재시작 완료" in restart(c2, "x1", handoff=False) and len(tries) == 2


def test_failed_start_stays_pending_and_reuses_the_handoff(live, no_sleep):
    c2 = reload(live, SAMPLE.replace("model: sonnet", "model: opus"))
    c2.h.on_prompt["x-orch"] = lambda a, t: "idle"

    def on_prompt(agent, text):
        if text == "/exit":
            c2.h.kill_agent(agent.name)
            return "idle"
        Path(text.rsplit(": ", 1)[1].strip()).write_text("진행: 폼")
        return "idle"
    c2.h.on_prompt["x1"] = on_prompt
    real_start = c2.h.agent_start

    def down(*a, **k):
        raise HerdrError("pane_not_available", "nope")
    c2.h.agent_start = down
    with pytest.raises(RuntimeError, match="시작 실패.*인수인계 파일로"):
        restart(c2, "x1")
    assert "x1" not in c2.h.agents and any(c.name == "x1" for c in detect(c2))
    c2.h.agent_start = real_start  # next apply: the agent is gone, its handoff is reused
    msg = restart(c2, "x1")
    assert "인수인계 x1.md" in msg and "handoff/x1.md" in (c2.project.var_dir / "briefs" / "x1.md").read_text()


def test_restart_keeps_an_earlier_handoff_the_agent_calls_current(live, no_sleep):
    """Seen live: asked again, the agent answered 'the handoff I wrote is still current' and wrote
    nothing; hctrl had removed that file and then waited 30 minutes for it."""
    c2 = reload(live, SAMPLE.replace("model: sonnet", "model: opus"))
    hp = c2.project.handoff_dir / "x1.md"
    hp.parent.mkdir(parents=True, exist_ok=True)
    hp.write_text("진행: 로그인 폼 (이전 인수인계)")
    c2.h.on_prompt["x-orch"] = lambda a, t: "idle"

    def on_prompt(agent, text):
        if text == "/exit":
            c2.h.kill_agent(agent.name)
        return "idle"  # answers without writing the file
    c2.h.on_prompt["x1"] = on_prompt
    msg = restart(c2, "x1")
    assert "재시작 완료" in msg and hp.read_text() == "진행: 로그인 폼 (이전 인수인계)"


def test_stalled_turn_that_ends_without_a_file_fails_fast(live, no_sleep, monkeypatch):
    from herdr_ctl import watch as W
    c2 = reload(live, SAMPLE.replace("model: sonnet", "model: opus"))
    states = iter(["idle", "working", "working"] + ["idle"] * 10000)
    real_list = c2.h.agent_list

    def agent_list():
        out = real_list()
        for a in out:
            if a["name"] == "x1":
                a["agent_status"] = next(states)
        return out
    c2.h.agent_list = agent_list
    c2.h.on_prompt["x1"] = lambda a, t: "stalled"
    clock = iter(range(0, 100000))
    monkeypatch.setattr(W, "_now", lambda: float(next(clock)))
    with pytest.raises(RuntimeError, match="인수인계 파일"):
        restart(c2, "x1")
    assert "x1" in c2.h.agents  # not stopped


def test_watcher_start_drops_its_own_stale_locks(tmp_path):
    from herdr_ctl.state import acquire, release_own
    from herdr_ctl.project import Project
    p = Project("p", tmp_path)
    p.var_dir.mkdir(parents=True, exist_ok=True)
    acquire(p, "coder", "restart")
    assert release_own(p) == ["coder"]
    acquire(p, "coder", "restart")  # free again


def test_effort_change_needs_a_restart(live):
    c2 = reload(live, SAMPLE.replace('x1: { kind: claude, model: sonnet, role: "구현" }',
                                     'x1: { kind: claude, model: sonnet, effort: high, role: "구현" }'))
    ch = {c.name: c for c in detect(c2)}
    assert ch["x1"].type == "restart" and "effort None → 'high'" in ch["x1"].detail and len(ch) == 1


def test_restart_quits_an_agent_herdr_lost(live, monkeypatch):
    """A claude still running in the pane that herdr no longer lists (lost, or started there by
    hand) is quit with quick ctrl+c presses, then the configured agent starts."""
    import herdr_ctl.watch as W
    monkeypatch.setattr(W, "_sleep", lambda s: None)
    pane = live.state.member("x1")["pane_id"]
    live.h.kill_agent("x1")
    live.h._pane(pane).stray = "claude"
    msg = restart(live, "x1", handoff=False)
    assert "재시작 완료" in msg and "x1" in live.h.agents
    presses = [c for c in live.h.calls if c[0] == "pane_send_keys" and c[1] == pane]
    assert len(presses) == 2  # stopped as soon as the shell was back


def test_restart_leaves_other_programs_alone(live):
    pane = live.state.member("x1")["pane_id"]
    live.h.kill_agent("x1")
    live.h._pane(pane).busy = True  # e.g. an editor someone opened there
    with pytest.raises(RuntimeError, match="쉘 프롬프트로 돌아오지 않았습니다"):
        restart(live, "x1", handoff=False)
    assert not [c for c in live.h.calls if c[0] == "pane_send_keys" and c[1] == pane]


# ------------------------------------------- an agent quit and started again by hand in its pane
def _hand_restarted(ctx, name, kind):
    """The agent died / was quit, then someone typed its CLI into the pane again: herdr detects
    it without a name, so name-based calls (send, ask, restart) could not reach it."""
    pane = ctx.state.member(name)["pane_id"]
    ctx.h.kill_agent(name)
    ctx.h.hand_start(pane, kind)
    return pane


def test_hand_started_agent_is_adopted_by_status(live):
    from herdr_ctl.up import status
    pane = _hand_restarted(live, "x2", "opencode")
    row = next(ln for ln in status(live) if ln.strip().startswith("x2"))
    assert "정지" not in row and "idle" in row
    assert live.h.agents["x2"].pane_id == pane


def test_hand_started_agent_of_another_kind_is_not_adopted(live):
    from herdr_ctl.up import live_agent_status
    _hand_restarted(live, "x2", "claude")  # x2 is configured as opencode
    assert live_agent_status(live, "x2") is None
    assert "x2" not in live.h.agents


def test_up_adopts_a_hand_started_agent(live):
    from herdr_ctl.up import up
    _hand_restarted(live, "x2", "opencode")
    n = len(live.h.calls)
    rep = up(live, tab="X", start_watch=False)
    assert "x2" in rep.skipped and "x2" not in rep.attention
    assert not [c for c in live.h.calls[n:] if c[0] == "agent_start"]


def test_ask_reaches_a_hand_started_orchestrator(live):
    from herdr_ctl.orchestrator import ask
    _hand_restarted(live, "x-orch", "claude")
    ask(live, "X", "계속 진행")
    assert live.h.agents["x-orch"].prompts[-1] == "계속 진행"


def _quits_on_exit(ctx, name):
    def exit_on_cmd(agent, text):
        if text == "/exit":
            ctx.h.kill_agent(agent.name)
        return "idle"
    ctx.h.on_prompt[name] = exit_on_cmd


def test_restart_adopts_a_hand_started_agent(live):
    pane = _hand_restarted(live, "x2", "opencode")
    _quits_on_exit(live, "x2")
    msg = restart(live, "x2", resume=True)
    assert "재시작 완료" in msg and "대화 유지" in msg  # the hand-started conversation goes on
    assert live.h.agents["x2"].pane_id == pane


def test_restart_reports_an_agent_that_quits_right_after_start(live, no_sleep):
    _quits_on_exit(live, "x2")
    live.h.quits_on_start["x2"] = lambda args: True
    with pytest.raises(RuntimeError, match="시작 직후 종료"):
        restart(live, "x2", handoff=False)
    assert "x2" not in live.h.agents


def test_restart_starts_fresh_when_the_conversation_cannot_be_resumed(live, no_sleep):
    """e.g. an opencode conversation past its context limit: resuming it quits at once."""
    _quits_on_exit(live, "x2")
    live.h.quits_on_start["x2"] = lambda args: "--session" in args
    msg = restart(live, "x2", resume=True)
    assert "재시작 완료" in msg and "새 대화로 시작" in msg
    assert "--session" not in live.h.agents["x2"].args


def test_restart_of_a_new_hand_started_agent_needs_no_handoff(live):
    """Started by hand and never used: herdr reports no conversation, so there is nothing to hand
    off or continue; the default restart just starts the configured agent (as before adoption)."""
    _hand_restarted(live, "x2", "opencode")
    live.h.no_session = {"x2"}
    _quits_on_exit(live, "x2")
    msg = restart(live, "x2", resume=True)
    assert "재시작 완료" in msg
    assert not [p for p in live.h.calls if p[0] == "agent_prompt" and "인수인계" in p[2]]
    assert "--session" not in live.h.agents["x2"].args
