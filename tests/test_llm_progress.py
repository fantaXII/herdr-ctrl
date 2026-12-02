"""PLAN 2-7 (progress signal) and 2-8 (LLM error auto-resume, always on)."""
import json
import textwrap
import time
from pathlib import Path

import pytest

from herdr_ctl import progress
from herdr_ctl import runner as runner_mod
from herdr_ctl import unattended as ua
from herdr_ctl.orchestrator import ScopeError
from herdr_ctl.runner import create_run, execute
from conftest import OUT_RE, make_ctx
from test_unattended import CFG, actx, cli_env, hctrl, make  # noqa: F401
from test_auto import as_orch, tab


def audit_rows(ctx):
    return [json.loads(l) for l in ua.audit_path(ctx.project).read_text().splitlines()] if ua.audit_path(ctx.project).exists() else []


def screen(ctx, name="x1"):
    return ctx.h._pane(ctx.h.agents[name].pane_id)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")


def erring(ctx, line="● API Error: 529 Overloaded. This is a server-side issue", then_ok_on=2):
    """x1 stops with an LLM error on screen until its `then_ok_on`-th prompt, which writes the result."""
    n = {"k": 0}

    def cb(agent, text):
        n["k"] += 1
        if n["k"] >= then_ok_on:
            Path(OUT_RE.search(text).group(1) if OUT_RE.search(text) else ctx_out(text)).write_text("결과\n")
            return "done"
        screen(ctx).output += line + "\n✻ Worked for 2m 55s · done 7:10 PM\n"
        return "done"
    ctx.h.on_prompt["x1"] = cb
    return n


def ctx_out(text):
    import re
    return re.search(r"결과를 (\S+?)에 쓰세요", text).group(1)


def run_one(ctx):
    return execute(ctx, create_run(ctx.project, ctx.cfg.flows["one"]))


# ------------------------------------------------------------- 2-8 LLM error auto-resume
@pytest.mark.parametrize("mode", ["off", "approve"])
def test_llm_error_is_resumed_not_resent_with_or_without_unattended(tmp_path, mode):
    ctx = make(tmp_path, mode)
    erring(ctx)
    rec = run_one(ctx)
    assert rec["status"] == "done", rec
    prompts = ctx.h.agents["x1"].prompts
    assert len(prompts) == 2 and prompts[1].startswith("[hctrl] LLM 오류로 중단됐습니다. 이어서 작업하고 결과를 ")
    assert prompts[1].endswith("에 쓰세요") and prompts[1] != prompts[0]  # a continue request, not the same instruction again
    step = rec["steps"][0]
    assert len(step["llm_resumes"]) == 1 and "API Error: 529" in step["llm_resumes"][0]["reason"]
    assert [r["n"] for r in audit_rows(ctx) if r["event"] == "llm_retry"] == [1]
    assert "LLM 오류 자동 재개 1회" in "\n".join(runner_mod.summary(rec))


def test_retries_are_capped_then_failed_with_the_reason(actx):
    tab(actx).policy["llm_retry_max"] = 2
    n = erring(actx, then_ok_on=99)
    rec = run_one(actx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and "LLM 오류 반복" in s["error"] and len(s["llm_resumes"]) == 2
    assert n["k"] == 3  # the first prompt + 2 resumes; the step is not re-run by max_retries either
    assert any(r["event"] == "llm_giveup" for r in audit_rows(actx))


def test_retry_max_zero_never_resumes(actx):
    tab(actx).policy["llm_retry_max"] = 0
    n = erring(actx, then_ok_on=99)
    rec = run_one(actx)
    assert rec["status"] == "failed" and "LLM 오류 반복" in rec["steps"][0]["error"] and n["k"] == 1


def test_auth_error_is_not_resumed(actx):
    n = erring(actx, line="● API Error: 401 invalid api key · Please run /login", then_ok_on=99)
    rec = run_one(actx)
    assert rec["status"] == "failed" and rec["steps"][0]["error"].startswith("LLM 인증 오류 — 사용자 확인 필요")
    assert n["k"] == 1 and not rec["steps"][0].get("llm_resumes")
    assert any(r["event"] == "llm_auth" for r in audit_rows(actx))


def test_idle_without_error_on_screen_keeps_the_old_failure(actx):
    actx.h.on_prompt["x1"] = lambda a, t: "done"
    rec = run_one(actx)
    assert rec["status"] == "failed" and "결과 파일" in rec["steps"][0]["error"] and len(actx.h.agents["x1"].prompts) == 1


def test_an_old_error_in_the_agents_log_is_not_an_llm_error(actx):
    def cb(agent, text):
        screen(actx).output += "● curl 결과: HTTP 429 error rate limit exceeded (예전 로그)\n" + "\n".join(f"줄 {i}" for i in range(40)) + "\n"
        return "done"
    actx.h.on_prompt["x1"] = cb
    rec = run_one(actx)
    assert rec["status"] == "failed" and "결과 파일" in rec["steps"][0]["error"] and len(actx.h.agents["x1"].prompts) == 1


def test_claudes_own_retry_countdown_is_not_an_error():
    assert runner_mod.classify_llm_error("✻ 529 Overloaded · Retrying in 4s · attempt 4/10\n  ⎿ If it persists, check your gateway") is None
    assert runner_mod.classify_llm_error("● API Error: 529 Overloaded")[0] == "retry"
    assert runner_mod.classify_llm_error("● API Error: 403 permission_error")[0] == "auth"
    assert runner_mod.classify_llm_error("Server is temporarily limiting requests (rate limit)")[0] == "retry"
    assert runner_mod.classify_llm_error("560 files changed") is None  # a bare number is not a status code


def test_company_specific_error_text_from_policy(tmp_path):
    line = "접속자 폭주로 처리하지 못했습니다"
    ctx = make(tmp_path / "a", "off")
    erring(ctx, line=line)
    assert run_one(ctx)["status"] == "failed"  # not in the default list: the old failure
    ctx = make(tmp_path / "b", "off")
    tab(ctx).policy["llm_error_patterns"] = ["접속자 폭주"]
    erring(ctx, line=line)
    rec = run_one(ctx)
    assert rec["status"] == "done" and len(rec["steps"][0]["llm_resumes"]) == 1


def test_waiting_for_a_resume_counts_against_the_total_limit(actx, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "30")
    actx.cfg.flows["one"].steps[0].timeout_s = 0.5
    erring(actx, then_ok_on=99)
    t0 = time.time()
    rec = run_one(actx)
    assert rec["status"] == "timeout" and "총 상한" in rec["steps"][0]["error"] and time.time() - t0 < 5
    assert len(actx.h.agents["x1"].prompts) == 1


def test_working_agent_is_waited_for_not_resumed(actx):
    def cb(agent, text):
        screen(actx).output += "✻ 529 Overloaded · Retrying in 4s · attempt 4/10\n"
        return "timeout"  # herdr: still working when the step's limit ran out
    actx.h.on_prompt["x1"] = cb
    rec = run_one(actx)
    assert rec["status"] == "timeout" and not rec["steps"][0].get("llm_resumes") and len(actx.h.agents["x1"].prompts) == 1


def test_shell_steps_are_untouched(tmp_path):
    ctx = make(tmp_path, "approve")  # no shell in this config: the rule is in the agent path only
    assert "llm_resumes" not in json.dumps(create_run(ctx.project, ctx.cfg.flows["one"])["steps"])


def test_policy_keys_validate_and_default():
    from herdr_ctl.config import check_data
    base = {"session": "s", "tabs": {"X": {"orchestrator": {"kind": "claude"}, "agents": {"a": {"kind": "claude"}}}}}

    def pol(**p):
        d = json.loads(json.dumps(base))
        d["tabs"]["X"]["unattended_policy"] = p
        cfg, issues = check_data(d, which=lambda _: "/x")
        return cfg, [i.path for i in issues if i.level == "error"]
    cfg, errs = pol()
    po = cfg.tab("X").policy
    assert not errs and po["llm_retry_max"] == 10 and po["llm_retry_interval"] == 60 and po["llm_error_patterns"] == [] and po["stall_notice"] == 600
    cfg, errs = pol(llm_retry_max=3, llm_error_patterns=["접속자 폭주"], stall_notice="20m")
    po = cfg.tab("X").policy
    assert not errs and po["llm_retry_max"] == 3 and po["llm_error_patterns"] == ["접속자 폭주"] and po["stall_notice"] == 1200
    assert pol(llm_retry_interval="90s")[0].tab("X").policy["llm_retry_interval"] == 90
    assert pol(llm_retry_interval="2m")[0].tab("X").policy["llm_retry_interval"] == 120
    for bad in ("5s", "2h", "abc", 0, True):
        assert pol(llm_retry_interval=bad)[1] == ["tabs.X.unattended_policy.llm_retry_interval"], bad
    assert pol(llm_retry_max=21)[1] == ["tabs.X.unattended_policy.llm_retry_max"]
    assert pol(llm_retry_max=20)[1] == [] and pol(llm_retry_max=0)[1] == []
    assert pol(llm_retry_max=-1)[1] == ["tabs.X.unattended_policy.llm_retry_max"]
    assert pol(llm_retry_max=True)[1] == ["tabs.X.unattended_policy.llm_retry_max"]
    assert pol(llm_error_patterns=[""])[1] == ["tabs.X.unattended_policy.llm_error_patterns"]
    assert pol(stall_notice="5s")[1] == ["tabs.X.unattended_policy.stall_notice"]


# ------------------------------------------------------------- 2-7 progress signal
SPIN1 = "❯ 작업해\n\n✻ Schlepping… (17s)\n● Bash(ls)\n  ⎿ a b\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  Haiku 5.5 │ ✍️ 0% │ work\n  current ●●●○○  39% ⟳ 7:50pm\n"
SPIN2 = SPIN1.replace("✻ Schlepping… (17s)", "· Simmering… (1m 8s · ↓ 489 tokens)").replace("39%", "40%").replace("0% │", "1% │") \
    + "  ⏸ manual mode on · Advisor toast\n"


def test_digest_ignores_spinner_retry_countdown_and_status_line():
    assert progress.screen_digest(SPIN1) == progress.screen_digest(SPIN2)
    assert progress.screen_digest("✻ 529 Overloaded · Retrying in 4s · attempt 4/10\nX") == progress.screen_digest("✻ 529 Overloaded · Retrying in 3s · attempt 4/10\nX")
    assert progress.screen_digest(SPIN1) != progress.screen_digest(SPIN1.replace("a b", "a b c"))  # real output counts


def sample(ctx, now, **kw):
    return progress.sample(ctx.project, ctx.cfg, ctx.h, ctx.state, now=now, **kw)


def test_last_change_moves_with_output_and_a_stall_notifies_once(actx):
    a = actx.h.agents["x1"]
    a.status = "working"
    screen(actx).output = SPIN1
    t0 = 1_000_000.0
    assert sample(actx, t0)["x1"]["last_change"] == t0
    screen(actx).output = SPIN2  # only the spinner/status line changed
    assert sample(actx, t0 + 300)["x1"]["last_change"] == t0
    assert progress.line(progress.load(actx.project), "x1", "working", now=t0 + 300) == "마지막 변화 5분 전"
    assert not [n for n in actx.h.notifications if "멈춤 의심" in n[0]]
    sample(actx, t0 + 601)  # stall_notice default 10 minutes
    assert [n[0] for n in actx.h.notifications if "멈춤 의심" in n[0]] == ["hctrl: x1 멈춤 의심"]
    sample(actx, t0 + 900)
    sample(actx, t0 + 1200)
    assert len([n for n in actx.h.notifications if "멈춤 의심" in n[0]]) == 1  # once per stall
    assert [r["event"] for r in audit_rows(actx)].count("stall") == 1
    assert "멈춤 의심" in progress.line(progress.load(actx.project), "x1", "working", now=t0 + 1200)
    assert not a.prompts  # nothing was sent, nothing stopped
    assert a.status == "working"
    screen(actx).output = SPIN1.replace("a b", "새 출력")
    e = sample(actx, t0 + 1300)["x1"]
    assert e["last_change"] == t0 + 1300 and e["notified"] is False and len(e["stalls"]) == 1  # a change re-arms; history stays


def test_only_working_agents_get_a_line(actx):
    actx.h.agents["x1"].status = "idle"
    sample(actx, 5.0)
    assert progress.line(progress.load(actx.project), "x1", "idle") is None
    assert progress.line({}, "x1", "working") is None


def test_stall_notice_follows_the_policy(actx):
    tab(actx).policy["stall_notice"] = 60.0
    actx.h.agents["x1"].status = "working"
    screen(actx).output = SPIN1
    sample(actx, 10.0)
    sample(actx, 71.0)
    assert [n[0] for n in actx.h.notifications if "멈춤 의심" in n[0]] == ["hctrl: x1 멈춤 의심"]


def test_status_and_auto_show_the_last_change(cli_env, capsys, monkeypatch):
    ctx = cli_env
    ctx.h.agents["x1"].status = "working"
    screen(ctx).output = SPIN1
    monkeypatch.setattr(progress.time, "time", lambda: 5000.0)
    assert hctrl(ctx, "status") == 0
    out = capsys.readouterr().out
    assert [l for l in out.splitlines() if l.strip().startswith("x1")][0].rstrip().endswith("마지막 변화 0초 전")
    assert hctrl(ctx, "auto") == 0
    assert "진행 신호: x1 working · 마지막 변화" in capsys.readouterr().out


def test_summary_lists_llm_resumes_stalls_and_running_runs():
    rows = [{"ts": 10, "event": "llm_retry", "tab": "X", "agent": "x1", "n": 1, "reason": "API Error: 529"},
            {"ts": 11, "event": "llm_giveup", "tab": "X", "agent": "x1", "reason": "API Error: 529"},
            {"ts": 12, "event": "stall", "tab": "X", "agent": "x2", "for_s": 700},
            {"ts": 13, "event": "llm_retry", "tab": "Y", "agent": "y1", "n": 1, "reason": "other tab"}]
    out = ua.summarize(rows, [], "X", since=0, runs=[{"id": "r0001", "flow": "one", "status": "question"}])
    assert out[-7:] == ["- LLM 오류 자동 재개: 1회", "    · x1 1번째: API Error: 529", "    · x1 재개 횟수 소진: API Error: 529",
                        "- 멈춤 의심 알림: 1회", "    · x2: working인데 화면이 11분째 그대로", "- 진행 중인 run: 1개", "    · r0001 one: question"]


# ------------------------------------------------------------- auto permission refuses `hctrl auto on` from the orchestrator itself
def set_orch_permission(ctx, perm):
    ctx.project.config_path.write_text(ctx.project.config_path.read_text().replace(
        "orchestrator: { kind: claude, model: opus }", f"orchestrator: {{ kind: claude, model: opus, permission: {perm} }}"))


def test_orchestrator_with_auto_permission_cannot_turn_it_on_but_the_user_can(cli_env, monkeypatch, capsys):
    ctx = cli_env
    good = ctx.project.config_path.read_text()
    set_orch_permission(ctx, "auto")
    as_orch(ctx, monkeypatch)
    assert hctrl(ctx, "auto", "on", "approve", "--for", "1h") == 1
    err = capsys.readouterr().err
    assert "auto" in err and "UI" in err and "터미널" in err
    assert ua.effective_mode(ctx, tab(ctx)) != "approve" or not ua.read_mode(ctx.project, "X").get("interval")
    monkeypatch.delenv("HERDR_PANE_ID")
    assert hctrl(ctx, "auto", "on", "approve", "--for", "1h") == 0  # the user (terminal / UI): any permission but bypass
    hctrl(ctx, "auto", "off")
    ctx.project.config_path.write_text(good)
    set_orch_permission(ctx, "bypass")
    assert hctrl(ctx, "auto", "on", "approve") == 1 and "bypass" in capsys.readouterr().err  # bypass: nobody
    ctx.project.config_path.write_text(good)
    set_orch_permission(ctx, "edit")
    as_orch(ctx, monkeypatch)
    assert hctrl(ctx, "auto", "on", "approve", "--for", "1h") == 0  # readonly / ask / edit: allowed (a dialog still appears)


def test_running_auto_process_is_refused_for_the_orchestrator_too(actx):
    actx.h.agents["x-orch"].args = ["--permission-mode", "auto"]
    assert ua.orch_permission_refusal(actx, tab(actx), "orch") and "auto mode" in ua.orch_permission_refusal(actx, tab(actx), "orch")
    assert ua.orch_permission_refusal(actx, tab(actx), "user") is None
    with pytest.raises(ScopeError, match="auto"):
        ua.auto_on(actx, tab(actx), "x-orch", "approve", actor_kind="orch")
    ua.auto_on(actx, tab(actx), "user", "approve", actor_kind="user")


def test_rules_and_command_text_for_an_auto_orchestrator(tmp_path):
    from herdr_ctl.roles import render_orchestrator_rules
    ctx = make(tmp_path, "off")
    set_orch_permission(ctx, "auto")
    c2 = make_ctx(ctx.project, ctx.h)
    text = render_orchestrator_rules(c2.project, c2.cfg, c2.cfg.tab("X")).read_text()
    assert "`hctrl auto on`이 거부됩니다 (권한이 auto라" in text and "UI의 탭 화면" in text and "`/hctrl:auto`를 안내하세요" not in text
    assert "wait`가 timeout이면 먼저 `hctrl status`를 보고 판단" in text and "재전송은 금지" in text
    assert "UI의 탭 화면 [무인 모드 켜기]나 터미널" in ua.AUTO_COMMAND


# ------------------------------------------------- fixed interval, consecutive count
def test_interval_is_fixed_from_policy_and_env_overrides(monkeypatch):
    monkeypatch.delenv("HC_LLM_RETRY_S", raising=False)
    assert runner_mod.llm_interval({"llm_retry_interval": 90.0}) == 90.0
    assert runner_mod.llm_interval(None) == 60.0 == runner_mod.llm_interval({})
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.5,7")
    assert runner_mod.llm_interval({"llm_retry_interval": 90.0}) == 0.5  # first value only
    assert not hasattr(runner_mod, "LLM_DELAYS_S")


def test_every_wait_uses_the_same_interval(actx):
    erring(actx, then_ok_on=4)
    rec = run_one(actx)
    assert rec["status"] == "done" and [r["wait_s"] for r in rec["steps"][0]["llm_resumes"]] == [0.05] * 3


def test_streak_resets_after_a_success_and_new_error(actx, monkeypatch):
    monkeypatch.setenv("HC_LLM_STREAK_RESET_S", "0")  # threshold = max(0, interval x 2) = 0.1s
    tab(actx).policy["llm_retry_max"] = 2
    line = "● API Error: 529 Overloaded. This is a server-side issue"
    n = {"k": 0}

    def cb(agent, text):
        n["k"] += 1
        if n["k"] >= 6:
            Path(ctx_out(text)).write_text("결과\n")
            return "done"
        time.sleep(0.15)  # it worked for a while, then hit a new error
        screen(actx).output += line + "\n"
        return "done"
    actx.h.on_prompt["x1"] = cb
    rec = run_one(actx)
    s = rec["steps"][0]
    assert rec["status"] == "done", rec
    assert len(s["llm_resumes"]) == 5 and s["llm_streak"] <= 1  # more than llm_retry_max in total, never in a row


def test_quick_repeat_after_a_resume_is_not_a_new_streak(actx, monkeypatch):
    monkeypatch.setenv("HC_LLM_STREAK_RESET_S", "300")
    tab(actx).policy["llm_retry_max"] = 3
    n = erring(actx, then_ok_on=99)
    rec = run_one(actx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and "3회 연속" in s["error"] and s["llm_streak"] == 3 and len(s["llm_resumes"]) == 3
    assert n["k"] == 4


# ----------------------------------------- a status number inside a path / identifier / line number is no LLM error
@pytest.mark.parametrize("line", [
    "● 결과를 /tmp/pytest-of-fanta/pytest-401/test_x0/.herdr-flow/runs/j0001/step-1.md 에 쓰세요",
    "/tmp/pytest-of-fanta/pytest-500/x.md", "/x/403/y", "line 401", "error at line 403 of foo.py", "foo.py:401",
    "/srv/api/v2/429/handler", "release v4.0.1 of tool-503",
])
def test_status_numbers_in_paths_and_line_numbers_are_not_llm_errors(line):
    assert runner_mod.classify_llm_error(f"작업 중\n{line}\n✻ Worked for 5s · done") is None


@pytest.mark.parametrize("line,kind", [
    ("● API Error: 401 invalid x-api-key", "auth"), ("HTTP 403 Forbidden", "auth"), ("status 401", "auth"),
    ("API Error: 529 Overloaded", "retry"), ("HTTP 429 Too Many Requests", "retry"), ("API Error: 500 Internal server error", "retry"),
    ("API Error: authentication failed", "auth"), ("API Error (request failed): 401.", "auth"),
])
def test_real_status_lines_still_classify(line, kind):
    assert runner_mod.classify_llm_error(f"작업 중\n{line}\n")[0] == kind


def test_orchestrator_screen_error_ignores_numbers_in_paths():
    from herdr_ctl import orchresume
    box = "─" * 40
    tail = f"\n✻ Worked for 5s · done\n\n{box}\n❯ \n{box}\n"
    assert orchresume.claude_screen_error("● API Error: 401 Unauthorized" + tail)[0] == "auth"
    assert orchresume.claude_screen_error("● API Error: Request failed at /tmp/pytest-401/x/403/y" + tail)[0] == "retry"
    assert orchresume.claude_screen_error("● 결과: /tmp/pytest-401/step-1.md" + tail) is None
