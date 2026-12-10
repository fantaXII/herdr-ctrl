"""statusLine wrapper (docs/cli-gap-probe.md §7): the wrapper script, the settings it is put in, the readers, the limit verdicts,
the `hctrl status` note and claude's auto-continue wait. The JSON inputs are the shapes measured on claude 2.1.316 / agy 1.5.27."""
import json
import os
import subprocess
import time
from datetime import datetime, timezone

import pytest

from conftest import make_ctx, make_project
from herdr_ctl import orchresume as O
from herdr_ctl import runner as rn
from herdr_ctl import statusline as sl
from herdr_ctl.up import fingerprint, status, up

CFG = """session: slS
tabs:
  T:
    orchestrator: { kind: claude }
    agents:
      c1: { kind: claude }
      a1: { kind: agy }
  U:
    orchestrator: none
    agents:
      c2: { kind: claude }
      o1: { kind: opencode }
"""


@pytest.fixture
def ctx(tmp_path):
    c = make_ctx(make_project(tmp_path, CFG, name="slP"))
    return c


def put(ctx, name, data, age=0.0):
    p = sl.data_path(ctx.project, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data))
    if age:
        t = time.time() - age
        os.utime(p, (t, t))


def claude_rl(five=None, seven=None, now=None):
    now = now or time.time()
    rl = {}
    if five is not None:
        rl["five_hour"] = {"used_percentage": five, "resets_at": int(now + 7200)}
    if seven is not None:
        rl["seven_day"] = {"used_percentage": seven, "resets_at": int(now + 400000)}
    return {"model": {"id": "claude-sonnet-5-5"}, "rate_limits": rl} if rl else {"model": {"id": "claude-sonnet-5-5"}}


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def agy_q(model, five, weekly=1.0, now=None, g_reset=7200):
    now = now or time.time()
    return {"model": {"id": model}, "quota": {
        "3p-5h": {"remaining_fraction": 0.2 if model.startswith("Claude") else 1}, "3p-weekly": {"remaining_fraction": 1},
        "gemini-5h": {"remaining_fraction": five, "reset_time": iso(now + g_reset), "reset_in_seconds": g_reset},
        "gemini-weekly": {"remaining_fraction": weekly, "reset_time": iso(now + 258516), "reset_in_seconds": 258516}}}


# ------------------------------------------------------------------ the wrapper script (real sh)
def run_wrapper(ctx, name, stdin, orig=None):
    wrap = sl.install_wrapper(ctx.project)
    cmdf = sl.cmd_path(ctx.project, name)
    cmdf.unlink(missing_ok=True)
    if orig is not None:
        cmdf.write_text(orig)
    return subprocess.run(["sh", str(wrap), str(sl.data_path(ctx.project, name)), str(cmdf)], input=stdin.encode(),
                          capture_output=True, timeout=20)


def test_wrapper_saves_the_input_and_passes_the_original_output_and_exit_code(ctx):
    sl.data_path(ctx.project, "c1").parent.mkdir(parents=True, exist_ok=True)
    raw = '{"a": 1,\n "b": "한글"}'
    r = run_wrapper(ctx, "c1", raw, "printf '\\033[31mRED\\033[0m\\nline2\\n'; cat | wc -c; exit 3")
    assert r.returncode == 3  # claude shows nothing for a failing command: the original behaviour is kept
    assert r.stdout.decode().startswith("\x1b[31mRED\x1b[0m\nline2\n") and str(len(raw.encode())) in r.stdout.decode()  # same stdin, ANSI, two lines
    assert sl.data_path(ctx.project, "c1").read_text() == raw  # byte for byte, nothing parsed
    assert not list(sl.dir_of(ctx.project).glob("*.tmp*"))


def test_wrapper_without_an_original_command_prints_nothing_and_still_saves(ctx):
    sl.data_path(ctx.project, "c1").parent.mkdir(parents=True, exist_ok=True)
    r = run_wrapper(ctx, "c1", '{"x": 2}')
    assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")
    assert sl.data_path(ctx.project, "c1").read_text() == '{"x": 2}'


def test_wrapper_records_before_a_failing_or_slow_original_and_survives_a_missing_folder(ctx):
    sl.data_path(ctx.project, "c1").parent.mkdir(parents=True, exist_ok=True)
    r = run_wrapper(ctx, "c1", '{"y": 3}', "nonexistent-command-xyz")
    assert r.returncode == 127 and sl.data_path(ctx.project, "c1").read_text() == '{"y": 3}'
    # the data folder is gone: the screen must not break (exit 0, original still runs)
    bad = subprocess.run(["sh", str(sl.wrapper_path(ctx.project)), "/nonexistent-dir/x.json", ""], input=b"{}", capture_output=True, timeout=20)
    assert bad.returncode == 0


# ------------------------------------------------------------------ the user's own statusLine and the settings
def test_user_statusline_search_order_claude(tmp_path, monkeypatch):
    cwd = tmp_path / "proj"
    (cwd / ".claude").mkdir(parents=True)
    home = tmp_path / "claude-home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    assert sl.user_statusline("claude", str(cwd)) is None
    (home / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": "user-cmd"}}))
    assert sl.user_statusline("claude", str(cwd))["command"] == "user-cmd"
    (cwd / ".claude" / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": "project-cmd"}}))
    assert sl.user_statusline("claude", str(cwd))["command"] == "project-cmd"
    (cwd / ".claude" / "settings.local.json").write_text(json.dumps({"statusLine": {"type": "command", "command": "local-cmd"}}))
    assert sl.user_statusline("claude", str(cwd))["command"] == "local-cmd"
    (cwd / ".claude" / "settings.local.json").write_text(json.dumps({"statusLine": {"type": "static", "command": "x"}}))  # not a command
    assert sl.user_statusline("claude", str(cwd))["command"] == "project-cmd"
    (cwd / ".claude" / "settings.json").write_text("{not json")
    assert sl.user_statusline("claude", str(cwd))["command"] == "user-cmd"


def test_agy_statusline_without_user_command_stacks_the_default_and_with_one_keeps_theirs(ctx, tmp_path):
    line = sl.statusline_for(ctx.project, "agy", "a1")
    assert line["stack_with_default"] is True and not sl.cmd_path(ctx.project, "a1").exists()
    assert line["command"].startswith("sh ") and str(sl.data_path(ctx.project, "a1")) in line["command"]
    home = tmp_path / "agy-home"
    home.mkdir()
    (home / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": "~/s.sh"}}))
    line = sl.statusline_for(ctx.project, "agy", "a1")
    assert "stack_with_default" not in line and sl.cmd_path(ctx.project, "a1").read_text() == "~/s.sh"
    (home / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": "~/s.sh", "stack_with_default": True}}))
    assert sl.statusline_for(ctx.project, "agy", "a1")["stack_with_default"] is True
    assert (home / "settings.json").read_text().count("~/s.sh") == 1  # the user's file is only read


def test_claude_settings_file_keeps_the_hook_keys_and_adds_the_statusline(ctx, tmp_path):
    src = ctx.project.secure_dir / "hooks" / "c1.json"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(json.dumps({"hooks": {"PermissionRequest": [1]}}))
    m = ctx.cfg.member("c1")
    path = sl.claude_settings(ctx, m, src, str(tmp_path))
    data = json.loads(path.read_text())
    assert path == src and data["hooks"] == {"PermissionRequest": [1]} and data["statusLine"]["type"] == "command"
    other = sl.claude_settings(ctx, ctx.cfg.member("c2"), None, str(tmp_path))  # an agent that had no settings file
    assert list(json.loads(other.read_text())) == ["statusLine"]


def test_every_claude_and_agy_agent_starts_with_the_wrapper(ctx):
    up(ctx, start_watch=False)
    starts = {c[1]: c[4] for c in ctx.h.calls if c[0] == "agent_start"}
    for name in ("c1", "c2", "t-orch"):
        args = list(starts[name])
        f = args[args.index("--settings") + 1]
        assert json.loads(open(f).read())["statusLine"]["command"].startswith("sh "), name
    a = list(starts["a1"])
    assert json.loads(a[a.index("--settings") + 1])["statusLine"]["stack_with_default"] is True
    assert "--settings" not in list(starts["o1"])  # opencode is not a target


def test_agy_orchestrator_readonly_settings_are_merged_with_the_statusline():
    from herdr_ctl import agy
    args = agy.permission_args(None, "orch", {"type": "command", "command": "x"})
    assert args[:2] == ["--mode", "accept-edits"]
    s = json.loads(args[3])
    assert s["permissions"] == agy.ORCH_READONLY_SETTINGS["permissions"] and s["statusLine"]["command"] == "x"
    assert agy.permission_args("edit", "agent") == ["--mode", "accept-edits"]  # no wrapper: as before


def test_fingerprint_has_the_wrapper_version_for_claude_and_agy_only(ctx):
    for name, want in (("c1", sl.VERSION), ("c2", sl.VERSION), ("a1", sl.VERSION), ("o1", None)):
        assert fingerprint(ctx.project, ctx.cfg.member(name)).get("sl") == want, name
    assert fingerprint(ctx.project, ctx.cfg.member("a1"))["agy"] == 2
    old = {k: v for k, v in fingerprint(ctx.project, ctx.cfg.member("c1")).items() if k != "sl"}  # state written before the wrapper
    from herdr_ctl import watch
    ctx.state["applied"]["c1"] = old
    assert [c.type for c in watch.detect(ctx) if c.name == "c1"] == ["restart"]  # applied at the next restart, never forced


# ------------------------------------------------------------------ readers
def test_claude_windows(ctx):
    now = time.time()
    put(ctx, "c1", claude_rl(95, 13, now))
    w = {x["key"]: x for x in sl.windows(ctx.project, "c1", "claude", now)}
    assert round(w["5h"]["used"], 2) == 0.95 and w["weekly"]["used"] == 0.13 and w["5h"]["reset"] == int(now + 7200)
    put(ctx, "c1", claude_rl())  # API-key mode: no rate_limits at all
    assert sl.windows(ctx.project, "c1", "claude", now) == []
    put(ctx, "c1", claude_rl(100, now=now - 20000))  # that window has reset since
    assert sl.windows(ctx.project, "c1", "claude", now) == []
    put(ctx, "c1", claude_rl(100, now=now), age=700)  # too old
    assert sl.windows(ctx.project, "c1", "claude", now) == []
    assert sl.windows(ctx.project, "nobody", "claude", now) == []
    sl.data_path(ctx.project, "c1").write_text("{broken")
    assert sl.windows(ctx.project, "c1", "claude", now) == []


def test_agy_windows_pick_gemini_or_third_party_by_the_model(ctx):
    now = time.time()
    put(ctx, "a1", agy_q("Gemini 4 Neon (High)", 0.25, 0.8, now))
    w = {x["key"]: x for x in sl.windows(ctx.project, "a1", "agy", now)}
    assert round(w["5h"]["used"], 2) == 0.75 and round(w["weekly"]["used"], 2) == 0.2
    assert abs(w["5h"]["reset"] - (now + 7200)) < 2
    put(ctx, "a1", agy_q("Claude Sonnet 4.6 (Thinking)", 0.9, 1.0, now))
    w = {x["key"]: x for x in sl.windows(ctx.project, "a1", "agy", now)}
    assert round(w["5h"]["used"], 2) == 0.8 and w["5h"]["reset"] is None  # `3p-*` carry no reset time
    put(ctx, "a1", {"model": None, "agent_state": "authenticating"})  # before the login
    assert sl.windows(ctx.project, "a1", "agy", now) == []


# ------------------------------------------------------------------ verdicts and the status note
def test_limit_verdict(ctx):
    now = time.time()
    put(ctx, "c1", claude_rl(100, 30, now))
    msg = sl.limit(ctx.project, "c1", "claude", now)
    assert msg and "5h 한도 소진" in msg and "리셋" in msg
    put(ctx, "c1", claude_rl(99, 100, now))
    assert "주간 한도 소진" in sl.limit(ctx.project, "c1", "claude", now)
    put(ctx, "c1", claude_rl(99, 30, now))
    assert sl.limit(ctx.project, "c1", "claude", now) is None
    put(ctx, "a1", agy_q("Gemini 4 Neon", 0.0, 1.0, now))
    assert "5h 한도 소진" in sl.limit(ctx.project, "a1", "agy", now)
    put(ctx, "a1", agy_q("Claude Sonnet 4.6", 0.0, 1.0, now))  # the gemini window is empty, but this model is billed on 3p-*
    assert sl.limit(ctx.project, "a1", "agy", now) is None
    assert sl.limit(ctx.project, "o1", "opencode", now) is None


def test_status_shows_a_window_from_90_percent_only(ctx):
    up(ctx, start_watch=False)
    now = time.time()
    put(ctx, "c1", claude_rl(95, 10, now))
    put(ctx, "a1", agy_q("Gemini 4 Neon", 0.5, 0.8, now))
    lines = status(ctx)
    c1 = next(l for l in lines if l.startswith("  c1 "))
    a1 = next(l for l in lines if l.startswith("  a1 "))
    assert "5h 한도 95%" in c1 and "리셋" in c1
    assert "한도" not in a1
    put(ctx, "c1", claude_rl(89, 10, now))
    assert "한도" not in next(l for l in status(ctx) if l.startswith("  c1 "))


# ------------------------------------------------------------------ work agent: limit from the record, never resumed
def work_runner(ctx, name="c1"):
    up(ctx, start_watch=False)
    ctx.h.agents[name].status = "idle"
    return rn.Runner(ctx, rn.create_job(ctx.project, name, "do it", 10))


@pytest.mark.parametrize("name,data", [("c1", lambda now: claude_rl(100, 20, now)), ("a1", lambda now: agy_q("Gemini 4 Neon", 0.0, 1.0, now))])
def test_work_agent_without_result_and_a_used_up_window_is_a_limit(ctx, name, data, monkeypatch):
    r = work_runner(ctx, name)
    put(ctx, name, data(time.time()))
    ctx.h._pane(ctx.h.agents[name].pane_id).output = "● 작업을 하다가 멈췄습니다\n"  # no error text on the screen
    monkeypatch.setattr(r, "_prompt", lambda *a, **k: pytest.fail("resumed"))
    step = {"sent_at": time.time() - 1}
    res = r._llm_recover(step, name, ctx.project.root / "out.md", time.time() + 100)
    assert res[:2] == ("final", "failed") and rn.LLM_LIMIT_MSG in res[2] and "리셋" in res[2] and r.no_retry
    assert any("LLM 사용 한도" in str(n) for n in ctx.h.notifications)


def test_work_agent_without_a_used_up_window_keeps_the_old_judgement(ctx, monkeypatch):
    r = work_runner(ctx)
    put(ctx, "c1", claude_rl(60, 20))
    ctx.h._pane(ctx.h.agents["c1"].pane_id).output = "● 끝났습니다\n"
    assert r._llm_recover({"sent_at": time.time() - 1}, "c1", ctx.project.root / "out.md", time.time() + 100) is None
    put(ctx, "c1", claude_rl(100, 20), age=700)  # a stale record says nothing
    assert r._llm_recover({"sent_at": time.time() - 1}, "c1", ctx.project.root / "out.md", time.time() + 100) is None


def test_a_retryable_screen_error_becomes_a_limit_when_the_record_says_used_up(ctx):
    r = work_runner(ctx)
    put(ctx, "c1", claude_rl(100, 20))
    ctx.h._pane(ctx.h.agents["c1"].pane_id).output = "● API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again in a moment.\n"
    res = r._llm_recover({"sent_at": time.time() - 1}, "c1", ctx.project.root / "out.md", time.time() + 100)
    assert res[:2] == ("final", "failed") and rn.LLM_LIMIT_MSG in res[2]


def test_agy_third_party_limit_text_is_a_limit():
    from herdr_ctl import agy
    assert rn.classify_llm_error("  5-hour third-party usage limit reached\n")[0] == "limit"
    assert agy.screen_limit("x\n  5-hour third-party usage limit reached\n") is not None


# ------------------------------------------------------------------ claude's auto-continue: wait, tell once
AUTO = "● Usage limit reached · continuing automatically at 3:33pm · esc to cancel\n"
STATUS_LINE = "  ⚠ Usage limit reached · limit resets 3:33pm\n  Continuing automatically at 3:33pm · Esc to cancel\n"


@pytest.mark.parametrize("screen", [AUTO, STATUS_LINE, "● x\n" + AUTO + "\n❯ \n"])
def test_auto_continue_screens(screen):
    assert rn.claude_auto_continue(screen) is not None
    assert rn.classify_llm_error(screen) is None  # it is no failure


def test_auto_continue_is_not_found_in_ordinary_text():
    assert rn.claude_auto_continue("● 문서에서 'continuing automatically' 라는 말을 설명합니다\n") is None
    assert rn.claude_auto_continue("● Usage limit reached 라는 문구는 한도 때 나옵니다\n") is None


def test_work_agent_waits_through_auto_continue_and_tells_once(ctx, monkeypatch):
    monkeypatch.setenv("HC_LIMIT_WAIT_S", "0.05")
    r = work_runner(ctx)
    ctx.h._pane(ctx.h.agents["c1"].pane_id).output = AUTO
    monkeypatch.setattr(r, "_prompt", lambda *a, **k: pytest.fail("typed into a waiting agent"))
    step = {"sent_at": time.time() - 1}
    out = ctx.project.root / "out.md"
    for _ in range(3):
        assert r._llm_recover(step, "c1", out, time.time() + 100) == ("busy", False)  # the step goes on waiting, not failed
    assert len([n for n in ctx.h.notifications if "LLM 사용 한도" in str(n)]) == 1
    assert not r.no_retry
    # the same wait ends and a later one is told again
    ctx.h._pane(ctx.h.agents["c1"].pane_id).output = "● 계속하겠습니다\n"
    assert r._llm_recover(step, "c1", out, time.time() + 100) is None and "limit_wait_told" not in step
    ctx.h._pane(ctx.h.agents["c1"].pane_id).output = AUTO
    r._llm_recover(step, "c1", out, time.time() + 100)
    assert len([n for n in ctx.h.notifications if "LLM 사용 한도" in str(n)]) == 2


def test_auto_continue_wait_ends_with_the_steps_time_limit(ctx, monkeypatch):
    monkeypatch.setenv("HC_LIMIT_WAIT_S", "0.05")
    r = work_runner(ctx)
    ctx.h._pane(ctx.h.agents["c1"].pane_id).output = AUTO
    res = r._llm_recover({"sent_at": time.time() - 1}, "c1", ctx.project.root / "out.md", time.time() - 1)
    assert res[:2] == ("final", "timeout")


# ------------------------------------------------------------------ orchestrator
def orch_ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    c = make_ctx(make_project(tmp_path, CFG, name="slO"))
    up(c, start_watch=False)
    for a in c.h.agents.values():
        a.status = "idle"
    return c


def orch_tick(c, r, *times):
    out = []
    for t in times:
        out += r.tick(c, now=t)
    return out


def test_orchestrator_with_a_used_up_window_is_told_once_and_not_resumed(tmp_path, monkeypatch):
    c = orch_ctx(tmp_path, monkeypatch)
    put(c, "t-orch", claude_rl(100, 40))
    c.h._pane(c.h.agents["t-orch"].pane_id).output = "● 정리했습니다\n"
    r = O.OrchResumer(c.project, c.h)
    said = orch_tick(c, r, 100, 110, 120, 130)
    assert len([s for s in said if rn.LLM_LIMIT_MSG in s and "리셋" in s]) == 1
    assert not [p for p in c.h.agents["t-orch"].prompts if p == O.ORCH_RESUME_TEXT]
    assert len([n for n in c.h.notifications if n[0] == "LLM 사용 한도"]) == 1


def test_orchestrator_auto_continue_is_told_once_per_wait(tmp_path, monkeypatch):
    c = orch_ctx(tmp_path, monkeypatch)
    pane = c.h._pane(c.h.agents["t-orch"].pane_id)
    pane.output = AUTO
    r = O.OrchResumer(c.project, c.h)
    said = orch_tick(c, r, 100, 110, 120, 130)
    assert len([s for s in said if "자동으로 이어집니다" in s]) == 1
    assert not [p for p in c.h.agents["t-orch"].prompts if p == O.ORCH_RESUME_TEXT] and not [x for x in c.h.calls if x[0] == "typed_prompt"]
    pane.output = "● 계속합니다\n"
    orch_tick(c, r, 140, 150)
    pane.output = AUTO
    said = orch_tick(c, r, 160, 170)
    assert len([s for s in said if "자동으로 이어집니다" in s]) == 1  # a new wait is told again
