"""Ending a tab (close / end / reopen / delete), merge-checked worktree removal and
restarting with the conversation kept."""
import subprocess

import pytest
import yaml

from herdr_ctl import cli
from herdr_ctl import tabops as T
from herdr_ctl.up import status, up
from herdr_ctl.watch import detect, restart
from conftest import make_ctx


@pytest.fixture
def live(ctx):
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
    for name in list(ctx.h.agents):  # agents leave on /exit
        ctx.h.on_prompt[name] = lambda a, t: (ctx.h.kill_agent(a.name) if t == "/exit" else None) or "idle"
    return ctx


def saved(ctx):
    return yaml.safe_load(ctx.project.config_path.read_text())


def test_end_removes_session_files_keeps_settings_and_prompts(live):
    """탭 종료: the tab's hctrl session is over. Session files go; settings and prompts stay; the tab is
    no longer laid out or watched."""
    import herdr_ctl.roles as R
    p = live.project
    (p.flow_dir / "work" / "X").mkdir(parents=True)
    p.handoff_dir.mkdir(parents=True, exist_ok=True)
    (p.handoff_dir / "x1.md").write_text("h")
    R.write_role(p, live.cfg.member("x1"), "구현", "## 범위\n- 로그인")
    plan = {r["item"] for r in T.clean_plan(live, live.cfg.tab("X"))}
    assert {"work", "handoff", "briefs"} <= plan and "roles" not in plan
    lines = T.finish(live, "X", "end")
    assert any("종료" in ln for ln in lines)
    assert not (p.flow_dir / "work" / "X").exists() and not (p.handoff_dir / "x1.md").exists()
    assert (p.roles_dir / "x1.md").exists()  # the prompt stays
    from herdr_ctl.up import load_sessions
    assert "x1" not in load_sessions(p)
    assert saved(live)["tabs"]["X"]["closed"] is True and "agents" in saved(live)["tabs"]["X"]
    c2 = make_ctx(p, live.h)
    assert [t.name for t in c2.cfg.open_tabs] == ["Y"] and "x1" not in live.h.agents
    assert detect(c2) == []  # no "new agent" noise for the ended tab
    up(c2, start_watch=False)
    assert "x1" not in c2.h.agents  # a full `up` does not bring it back
    with pytest.raises(RuntimeError, match="종료된 탭"):
        up(c2, tab="X", start_watch=False)
    assert "[X] 종료됨" in "\n".join(status(c2))


def test_close_keeps_config_and_reopen_continues_conversations(live, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    d = tmp_path / "claude" / "projects" / "-p"
    d.mkdir(parents=True)
    (d / "fake-x1-session.jsonl").write_text("{}\n")  # x1's transcript still exists
    T.finish(live, "X", "close")
    assert "closed" not in saved(live)["tabs"]["X"]
    from herdr_ctl.up import load_sessions
    assert load_sessions(live.project)["x1"]["id"] == "fake-x1-session"
    lines = T.reopen(live, "X", resume=True)
    assert any("이전 대화 이어서" in ln for ln in lines)
    assert live.h.agents["x1"].args[:2] == ["--resume", "fake-x1-session"]
    assert live.h.agents["x2"].args[:2] == ["--session", "fake-x2-session"]  # opencode
    assert "--resume" not in live.h.agents["x-orch"].args  # its transcript is gone: fresh start


def test_reopen_an_ended_tab_starts_fresh(live):
    T.finish(live, "X", "end")
    c2 = make_ctx(live.project, live.h)
    T.reopen(c2, "X", resume=True)  # nothing recorded is left to continue
    assert "closed" not in saved(c2)["tabs"]["X"]
    assert "--session" not in c2.h.agents["x2"].args


def test_delete_removes_settings_only(live):
    work = live.project.flow_dir / "work" / "X"
    work.mkdir(parents=True)
    (work / "task.md").write_text("t")
    assert "flow build-review-x" in T.delete_plan(live, live.cfg.tab("X"))
    lines = T.finish(live, "X", "delete")
    data = saved(live)
    assert "X" not in data["tabs"]
    assert not any(s.get("agent") in ("x1", "x2") for f in (data.get("flows") or {}).values() for s in f["steps"])
    assert any("삭제" in ln for ln in lines)
    assert work.exists()  # files stay


def test_restart_resume_keeps_the_conversation(live):
    msg = restart(live, "x2", resume=True)
    assert "대화 유지" in msg
    assert live.h.agents["x2"].args[:2] == ["--session", "fake-x2-session"]


def test_restart_resume_falls_back_without_a_conversation(live):
    msg = restart(live, "y1", resume=True, handoff=False)  # claude without transcript
    assert "새로 시작" in msg and "--resume" not in live.h.agents["y1"].args


def test_restart_tab_orders_orchestrator_last(live):
    lines = T.restart_tab(live, "X", resume=False, handoff=False)
    assert [ln.split(":")[0] for ln in lines] == ["x1", "x2", "x-orch"]


# ------------------------------------------- whole-tab restart vs. the orchestrator's input box
BOX = "─" * 30
DRAFT = f"{BOX}\n❯ hctrl이 보낸 알림\n{BOX}\n"


def _wire_notice_stays_in_box(ctx):
    """Agents quit on /exit and write a handoff on request; a "[hctrl] ..." notice the orchestrator receives stays
    unsent in its input box (the race seen in hc.log: the next agent's turn comes while it is still there)."""
    def on(a, t):
        if t == "/exit":
            ctx.h.kill_agent(a.name)
        elif "파일을 새로 만드세요" in t:
            from pathlib import Path
            Path(t.rsplit(": ", 1)[1].strip()).write_text("진행: 로그인")
        elif a.name == "x-orch" and t.startswith("[hctrl]"):
            ctx.h._pane(a.pane_id).output = DRAFT
        return None
    for name in list(ctx.h.agents):
        ctx.h.on_prompt[name] = on


def _prompts(ctx, name):
    return [c[2] for c in ctx.h.calls if c[0] == "agent_prompt" and c[1] == name]


def test_fresh_tab_restart_does_not_leave_its_own_notice_in_the_orchestrators_box(live, monkeypatch):
    from herdr_ctl import watch as W
    monkeypatch.setattr(W, "_sleep", lambda s: None)
    _wire_notice_stays_in_box(live)
    lines = T.restart_tab(live, "X", resume=False, handoff=True)
    assert [ln.split(":")[0] for ln in lines] == ["x1", "x2", "x-orch"]
    assert all("재시작 완료" in ln and "✘" not in ln for ln in lines), lines
    assert not any(t.startswith("[hctrl] '") for t in _prompts(live, "x-orch"))  # nobody was told: it restarts itself


def test_tab_restart_tells_the_orchestrator_once_when_its_own_restart_failed(live, monkeypatch):
    from herdr_ctl import watch as W
    told = []
    monkeypatch.setattr(W, "_tell_orchestrator", lambda ctx, m, text: told.append((m.name, text)))
    live.h.agents["x-orch"].status = "blocked"  # waiting for an approval: not restarted
    lines = T.restart_tab(live, "X", resume=False, handoff=False)
    assert "재시작 완료" in lines[0] and "재시작 완료" in lines[1] and "✘" in lines[2]
    assert len(told) == 1 and "x1" in told[0][1] and "x2" in told[0][1]


def test_tab_restart_tells_only_about_agents_that_restarted(live, monkeypatch):
    from herdr_ctl import watch as W
    told = []
    monkeypatch.setattr(W, "_tell_orchestrator", lambda ctx, m, text: told.append(text))
    live.h.agents["x-orch"].status = "blocked"
    live.h.agents["x2"].status = "blocked"
    T.restart_tab(live, "X", resume=False, handoff=False)
    assert len(told) == 1 and "x1" in told[0] and "x2" not in told[0]


def test_tab_restart_tell_false_sends_nothing_even_when_the_orchestrator_fails(live, monkeypatch):
    from herdr_ctl import watch as W
    told = []
    monkeypatch.setattr(W, "_tell_orchestrator", lambda ctx, m, text: told.append(text))
    live.h.agents["x-orch"].status = "blocked"
    T.restart_tab(live, "X", resume=False, handoff=False, tell=False)
    assert told == []


def test_tab_without_an_orchestrator_restarts_as_before(live):
    lines = T.restart_tab(live, "Y", resume=False, handoff=False)
    assert len(lines) == 1 and "재시작 완료" in lines[0]


def test_restarting_one_agent_still_tells_the_orchestrator(live):
    restart(live, "x1", handoff=False)
    assert "x1" in _prompts(live, "x-orch")[-1]


# ---------------------------------------------------------------- worktree
def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


@pytest.fixture
def wt(live, tmp_path):
    root = live.project.root
    git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("a\n")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "init")
    path = tmp_path / "wt-x"
    git(root, "worktree", "add", "-q", "-b", "feat/x", str(path))
    live.state["worktrees"]["X"] = {"workspace_id": "gone", "cwd": str(path), "branch": "feat/x", "base": "main"}
    live.state.save()
    return live, path


def test_unmerged_worktree_is_kept_and_reported(wt):
    ctx, path = wt
    (path / "b.txt").write_text("b\n")
    git(path, "add", "b.txt")
    git(path, "commit", "-q", "-m", "add b")
    (path / "c.txt").write_text("dirty\n")
    info = T.worktree_info(ctx, ctx.cfg.tab("X"))
    assert not info["safe"] and info["unmerged"][0].endswith("add b") and info["dirty"] == ["c.txt"]
    with pytest.raises(T.WorktreeNotMerged, match="커밋 1개"):
        T.finish(ctx, "X", "end", worktree="remove")
    assert "x1" in ctx.h.agents and path.exists()  # refused before anything was touched
    T.finish(ctx, "X", "end", worktree="force")
    assert not path.exists()
    assert subprocess.run(["git", "-C", str(ctx.project.root), "rev-parse", "--verify", "feat/x"],
                          capture_output=True).returncode == 0  # forced: the branch stays


def test_squash_merged_worktree_is_removed_with_its_branch(wt):
    ctx, path = wt
    (path / "b.txt").write_text("b\n")
    git(path, "add", "b.txt")
    git(path, "commit", "-q", "-m", "add b")
    root = ctx.project.root
    git(root, "merge", "-q", "--squash", "feat/x")
    git(root, "commit", "-q", "-m", "squash feat/x")
    info = T.worktree_info(ctx, ctx.cfg.tab("X"))
    assert info["safe"], info
    lines = T.finish(ctx, "X", "close", worktree="remove")
    assert not path.exists() and any("브랜치 삭제: feat/x" in ln for ln in lines)


# --------------------------------------------------------------------- cli
def test_cli_end_reopen_delete(live, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: make_ctx(live.project, live.h))
    assert cli.main(["tab", "end", "X"]) == 1  # not a tty: needs --yes
    assert "--yes" in capsys.readouterr().err and "closed" not in saved(live)["tabs"]["X"]
    assert cli.main(["tab", "end", "X", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "지우는 것" in out and "남는 것: 탭 설정, prompt" in out
    assert saved(live)["tabs"]["X"]["closed"] is True
    assert cli.main(["tab", "reopen", "X"]) == 0 and "closed" not in saved(live)["tabs"]["X"]
    assert cli.main(["down", "X"]) == 0 and "closed" not in saved(live)["tabs"]["X"]
    assert cli.main(["tab", "delete", "X", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "남는 것  : prompt" in out and "X" not in saved(live)["tabs"]
    assert cli.main(["status"]) == 0


def test_cli_confirm_declined_says_cancelled(live, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: make_ctx(live.project, live.h))
    monkeypatch.setattr(cli, "tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert cli.main(["tab", "delete", "X"]) == 1
    assert "취소했습니다 (바뀐 것 없음)" in capsys.readouterr().out and "X" in saved(live)["tabs"]


def test_conversation_record_is_private_and_validated(live):
    """state.json is writable by auto-edit agents: a forged conversation id there must never reach
    --resume/--session; the record lives in the private state home and is re-validated on read."""
    import json
    from herdr_ctl.up import _sessions_path, load_sessions
    T.finish(live, "X", "close")
    assert not _sessions_path(live.project).is_relative_to(live.project.root)
    state_file = live.project.flow_dir / "state.json"
    data = json.loads(state_file.read_text())
    data["sessions"] = {"x2": {"agent": "opencode", "id": "worker-conversation"}}
    state_file.write_text(json.dumps(data))
    rec = json.loads(_sessions_path(live.project).read_text())
    rec["x1"] = {"agent": "claude", "id": "../../etc/passwd"}
    _sessions_path(live.project).write_text(json.dumps(rec))
    assert "x1" not in load_sessions(live.project)
    T.reopen(make_ctx(live.project, live.h), "X", resume=True)
    assert live.h.agents["x2"].args[:2] == ["--session", "fake-x2-session"]  # its own record, not state.json's
    assert "--resume" not in live.h.agents["x1"].args


# ----------------------------------------- worktree prompts: Enter is never an action
def _cli_with_answers(ctx, monkeypatch, answers):
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: make_ctx(ctx.project, ctx.h))
    monkeypatch.setattr(cli, "tty", lambda: True)
    seq = iter(answers)
    asked = []

    def fake(prompt=""):
        asked.append(prompt)
        a = next(seq)
        if a is KeyboardInterrupt:
            raise a
        return a
    monkeypatch.setattr("builtins.input", fake)
    return asked


def _squash_merge(ctx, path):
    (path / "b.txt").write_text("b\n")
    git(path, "add", "b.txt")
    git(path, "commit", "-q", "-m", "add b")
    git(ctx.project.root, "merge", "-q", "--squash", "feat/x")
    git(ctx.project.root, "commit", "-q", "-m", "squash feat/x")


@pytest.mark.parametrize("worktree_ans,removed", [("y", True), ("", False), ("n", False), ("q", False),
                                                  ("\x1b", False), ("Y ", True)])
def test_end_merged_worktree_question_is_y_n(wt, monkeypatch, capsys, worktree_ans, removed):
    ctx, path = wt
    _squash_merge(ctx, path)
    asked = _cli_with_answers(ctx, monkeypatch, [worktree_ans, "y"])
    assert cli.main(["tab", "end", "X"]) == 0
    out = capsys.readouterr().out
    assert "[y/N]" in asked[0] and "[Y/n]" not in asked[0]
    assert path.exists() is (not removed)
    assert removed or "worktree는 남겼습니다" in out


@pytest.fixture
def unmerged(wt):
    ctx, path = wt
    (path / "b.txt").write_text("b\n")
    git(path, "add", "b.txt")
    git(path, "commit", "-q", "-m", "add b")
    return ctx, path


@pytest.mark.parametrize("bad", ["", "c", "q", "Q", "x", "\x1b", "\x1b[A", "yes", KeyboardInterrupt])
def test_end_unmerged_worktree_cancels_everything(unmerged, monkeypatch, capsys, bad):
    ctx, path = unmerged
    _cli_with_answers(ctx, monkeypatch, ["y", bad])  # y = tab end confirm, then the worktree question
    if bad is KeyboardInterrupt:
        assert cli.main(["tab", "end", "X", "--remove-worktree"]) == 130
    else:
        assert cli.main(["tab", "end", "X", "--remove-worktree"]) == 1
        assert "[hctrl] 취소했습니다 (바뀐 것 없음)" in capsys.readouterr().out
    assert path.exists() and "x1" in ctx.h.agents and "closed" not in saved(ctx)["tabs"]["X"]


def test_end_unmerged_worktree_k_keeps_it_and_ends_tab(unmerged, monkeypatch, capsys):
    ctx, path = unmerged
    asked = _cli_with_answers(ctx, monkeypatch, ["y", "k"])
    assert cli.main(["tab", "end", "X", "--remove-worktree"]) == 0
    assert "[k]" in asked[1] and "(기본)" not in asked[1] and "[Enter] 취소" in asked[1]
    assert path.exists() and saved(ctx)["tabs"]["X"]["closed"] is True


@pytest.mark.parametrize("confirm,removed", [("y", True), ("n", False), ("", False)])
def test_end_unmerged_worktree_f_needs_y(unmerged, monkeypatch, capsys, confirm, removed):
    ctx, path = unmerged
    _cli_with_answers(ctx, monkeypatch, ["y", "f", confirm])
    rc = cli.main(["tab", "end", "X", "--remove-worktree"])
    assert rc == (0 if removed else 1) and path.exists() is (not removed)


# ------------------------------------------------ grouped output (details with -v)
def _many_runs(ctx, n=12):
    import json
    for i in range(1, n + 1):
        d = ctx.project.runs_dir / f"j{i:04d}"
        d.mkdir(parents=True)
        (d / "run.json").write_text(json.dumps({"id": f"j{i:04d}", "steps": [{"agent": "x1"}]}))
        (d / "step-1.md").write_text("x" * 3000)
    briefs = ctx.project.var_dir / "briefs"
    briefs.mkdir(parents=True, exist_ok=True)
    for m in ("x1", "x2"):
        (briefs / f"{m}.md").write_text("brief")


def test_end_preview_and_result_group_same_kind(live, monkeypatch, capsys):
    _many_runs(live)
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: make_ctx(live.project, live.h))
    assert cli.main(["tab", "end", "X", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "실행 기록 12개 (j0001–j0012, 35 KB)" in out
    import re
    assert re.search(r"  agent 안내문\(brief\) \d+개", out) and re.search(r"삭제: agent 안내문\(brief\) \d+개", out)
    assert "삭제: 실행 기록 12개" in out
    assert "j0005" not in out and out.count("\n") < 20
    assert not list(live.project.runs_dir.glob("j*"))


def test_end_verbose_lists_every_file(live, monkeypatch, capsys):
    _many_runs(live)
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: make_ctx(live.project, live.h))
    assert cli.main(["tab", "end", "X", "--yes", "-v"]) == 0
    out = capsys.readouterr().out
    assert out.count("j0005") == 2 and "삭제: " + str(live.project.runs_dir / "j0005") in out


def test_tabops_default_keeps_per_file_lines(live):
    _many_runs(live, 3)
    lines = T.finish(live, "X", "end")
    assert sum(1 for ln in lines if ln.startswith("삭제: ") and "/runs/" in ln) == 3


# ------------------------------------------------ reset (new topic) vs recovery
def test_reset_tab_cleans_history_and_restarts_fresh(live, tmp_path):
    """다른 주제로 새로 시작: clears work (incl. worktree work dir), handoff, runs, sessions,
    pending questions (tool + text), ask budget, orch ledger, and llmwait; keeps windows,
    worktree, config, role prompts; restarts fresh with orchestrator last and no tell notice."""
    import json
    from herdr_ctl import llmwait, orchestrator as orch_mod, roles as R, unattended as ua
    from herdr_ctl.state import write_json
    from herdr_ctl.up import load_sessions, update_sessions

    p = live.project
    (p.flow_dir / "work" / "X").mkdir(parents=True)
    (p.flow_dir / "work" / "X" / "task.md").write_text("old task")
    wt_dir = tmp_path / "wt-reset-x"
    (wt_dir / ".herdr-flow" / "work" / "X").mkdir(parents=True)
    (wt_dir / ".herdr-flow" / "work" / "X" / "wt.md").write_text("wt task")
    live.state["worktrees"]["X"] = {"workspace_id": "gone", "cwd": str(wt_dir), "branch": "feat/x", "base": "main"}
    live.state.save()
    p.handoff_dir.mkdir(parents=True, exist_ok=True)
    (p.handoff_dir / "x1.md").write_text("old handoff")
    run_dir = p.runs_dir / "j0001"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"id": "j0001", "steps": [{"agent": "x1"}]}))
    R.write_role(p, live.cfg.member("x1"), "구현", "## 범위\n- 로그인")
    q1 = ua.create(p, "permission", "x1", "X", tool_name="Bash", tool_input={"command": "ls"})
    q2 = ua.create(p, "text", "x2", "X", question="어느 방식?")
    write_json(orch_mod._budget_path(live, live.cfg.tab("X")), {"started": 1.0, "steps": 3, "repeats": {}})
    write_json(orch_mod._ledger_path(p), {"j0001": {"orch": "x-orch", "created": 1.0, "spans": []},
                                          "j0002": {"orch": "y-orch", "created": 1.0, "spans": []}})
    llmwait.set_wait(p, "x1", "hctrl", 9999999999.0, 1, 10, "rate limit")
    update_sessions(p, lambda rec: rec.update({"x1": {"agent": "claude", "id": "old-x1-session", "at": 1.0}}))

    told_orch = []
    orig_x_orch = live.h.on_prompt["x-orch"]

    def track_orch(a, t):
        told_orch.append(t)
        return orig_x_orch(a, t)
    live.h.on_prompt["x-orch"] = track_orch

    plan_items = {r["item"] for r in T.clean_plan(live, live.cfg.tab("X"))}
    assert {"work", "handoff", "runs", "sessions", "questions"} <= plan_items

    lines = T.reset_tab(live, "X", verbose=False)
    # history cleared
    assert not (p.flow_dir / "work" / "X").exists()
    assert not (wt_dir / ".herdr-flow" / "work" / "X").exists()
    assert not (p.handoff_dir / "x1.md").exists()
    assert not run_dir.exists()
    assert "x1" not in load_sessions(p)
    assert ua.load(p, q1["id"])["status"] == "expired"
    assert ua.load(p, q2["id"])["status"] == "expired"
    assert not orch_mod._budget_path(live, live.cfg.tab("X")).exists()
    ledger = json.loads(orch_mod._ledger_path(p).read_text())
    assert "j0001" not in ledger and "j0002" in ledger
    assert "x1" not in llmwait.load(p)
    # kept
    assert (p.roles_dir / "x1.md").exists()
    assert "closed" not in saved(live)["tabs"]["X"]
    assert wt_dir.exists()
    assert "x1" in live.h.agents and "x2" in live.h.agents and "x-orch" in live.h.agents
    assert "--resume" not in live.h.agents["x1"].args
    assert "--session" not in live.h.agents["x2"].args
    assert "--resume" not in live.h.agents["x-orch"].args
    # orchestrator was last and did not receive worker restart notices
    restart_lines = [ln.split(":")[0] for ln in lines if "재시작 완료" in ln]
    assert restart_lines == ["x1", "x2", "x-orch"]
    assert not any("재시작" in t for t in told_orch)


def test_reset_tab_preflight_refuses_locked_or_blocked_without_deleting(live):
    from herdr_ctl.state import acquire, release
    p = live.project
    work = p.flow_dir / "work" / "X"
    work.mkdir(parents=True)
    (work / "task.md").write_text("keep me")
    acquire(p, "x1", "j0009")
    try:
        with pytest.raises(T.TabOpError, match="hctrl stop j0009"):
            T.reset_tab(live, "X")
        assert (work / "task.md").exists()
    finally:
        release(p, "x1", "j0009")
    live.h.agents["x1"].status = "blocked"
    with pytest.raises(T.TabOpError, match="승인 대기"):
        T.reset_tab(live, "X")
    assert (work / "task.md").exists()


def test_no_handoff_recovery_keeps_history_and_clears_old_session(live):
    import json
    from herdr_ctl.up import load_sessions, update_sessions
    p = live.project
    work = p.flow_dir / "work" / "X"
    work.mkdir(parents=True)
    (work / "task.md").write_text("keep")
    p.handoff_dir.mkdir(parents=True, exist_ok=True)
    (p.handoff_dir / "x1.md").write_text("keep handoff")
    run_dir = p.runs_dir / "j0001"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"id": "j0001", "steps": [{"agent": "x1"}]}))
    update_sessions(p, lambda rec: rec.update({"x1": {"agent": "claude", "id": "broken-x1-session", "at": 1.0}}))

    msg = restart(live, "x1", resume=False, handoff=False)
    assert "재시작 완료" in msg
    assert (work / "task.md").read_text() == "keep"
    assert (p.handoff_dir / "x1.md").read_text() == "keep handoff"
    assert run_dir.exists()
    assert "x1" not in load_sessions(p)


def test_cli_restart_reset_confirm_flags_and_guards(live, monkeypatch, capsys):
    p = live.project
    work = p.flow_dir / "work" / "X"
    work.mkdir(parents=True)
    (work / "task.md").write_text("old topic")
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: make_ctx(p, live.h))

    # --tab required
    assert cli.main(["restart", "x1", "--reset", "--yes"]) == 1
    assert "--tab" in capsys.readouterr().err
    # mutually exclusive with --fresh / --no-handoff
    assert cli.main(["restart", "--tab", "X", "--reset", "--fresh", "--yes"]) == 1
    assert "--fresh/--no-handoff" in capsys.readouterr().err
    # non-tty requires --yes
    assert cli.main(["restart", "--tab", "X", "--reset"]) == 1
    assert "--yes" in capsys.readouterr().err and (work / "task.md").exists()
    # tty declined
    _cli_with_answers(live, monkeypatch, ["n"])
    assert cli.main(["restart", "--tab", "X", "--reset"]) == 1
    assert "취소했습니다" in capsys.readouterr().out and (work / "task.md").exists()
    # confirmed with --yes
    assert cli.main(["restart", "--tab", "X", "--reset", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "다른 주제로 새로 시작" in out and "지우는 것" in out and "남는 것" in out
    assert not work.exists() and "closed" not in saved(live)["tabs"]["X"]
