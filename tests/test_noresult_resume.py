"""A turn that ended without a result file (and with no LLM error to explain it) is asked to go on before the step fails."""
import time
from pathlib import Path

import pytest

from herdr_ctl import ocadapter as oa
from herdr_ctl import runner as runner_mod
from herdr_ctl.orchresume import opencode_interrupted
from test_llm_blocked import audit, make as make_oc, run_one as run_oc, typed
from test_llm_progress import actx, audit_rows, cli_env, run_one  # noqa: F401
from test_ocadapter import fake_opencode, write_record  # noqa: F401

ASK = "[hctrl] 결과 파일이 아직 없습니다. 응답이 중간에 끊겼다면 이어서 작업하고, 끝났다면 결과를 "


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.delenv("HC_NORESULT_MAX")  # the default (2)
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")


def writes_on(ctx, name, k, out_of):
    """`name` ends each turn without a result until its k-th prompt."""
    prompts = []

    def cb(agent, text):
        prompts.append(text)
        if len(prompts) >= k:
            Path(out_of(prompts[0])).write_text("결과\n")
        return "done"
    ctx.h.on_prompt[name] = cb
    return prompts


def claude_out(first_prompt):
    from conftest import OUT_RE
    return OUT_RE.search(first_prompt).group(1)


def test_resumed_turn_writes_the_file(actx):  # noqa: F811
    prompts = writes_on(actx, "x1", 2, claude_out)
    rec = run_one(actx)
    step = rec["steps"][0]
    assert rec["status"] == "done", rec
    assert len(prompts) == 2 and prompts[1] == f"{ASK}{step['out']}에 쓰세요."
    assert len(step["noresult_resumes"]) == 1
    row, = [r for r in audit_rows(actx) if r["event"] == "noresult_resume"]
    assert row["n"] == 1 and row["agent"] == "x1"
    assert "자동 재개 1회" in "\n".join(runner_mod.summary(rec))


def test_over_the_limit_fails_with_the_count(actx):  # noqa: F811
    prompts = writes_on(actx, "x1", 99, claude_out)
    rec = run_one(actx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and s["error"].startswith("결과 파일이 없거나 비어 있습니다: ")
    assert s["error"].endswith("(자동 재개 2회)") and len(prompts) == 3 and len(s["noresult_resumes"]) == 2


def test_zero_turns_it_off(actx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_NORESULT_MAX", "0")
    prompts = writes_on(actx, "x1", 99, claude_out)
    rec = run_one(actx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and s["error"] == f"결과 파일이 없거나 비어 있습니다: {s['out']}"
    assert len(prompts) == 1 and not s.get("noresult_resumes")


def test_not_resumed_when_the_step_is_nearly_out_of_time(actx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_LLM_RETRY_S", "30")
    actx.cfg.flows["one"].steps[0].timeout_s = 20
    prompts = writes_on(actx, "x1", 99, claude_out)
    assert run_one(actx)["status"] == "failed" and len(prompts) == 1


@pytest.mark.parametrize("name,asked", [("MessageAbortedError", 0), ("APIError", 2)])
def test_opencode_abort_is_not_resumed(tmp_path, monkeypatch, fake_opencode, name, asked):  # noqa: F811
    ctx, _ = make_oc(tmp_path, monkeypatch, fake_opencode, 1, "off")
    prompts = []

    def cb(agent, text):
        prompts.append(text)
        ad = oa.adapter_for(ctx.project)
        oa.write_json(ad.llm_path(ctx.project, "o1"), {"events": [{"ts": time.time(), "type": "error", "name": name,
                                                                   "message": "x", "statusCode": 400}]})
        return "done"
    ctx.h.on_prompt["o1"] = cb
    rec = run_oc(ctx)
    assert rec["status"] == "failed" and len(prompts) == 1 + asked, rec
    assert len([r for r in audit(ctx) if r["event"] == "noresult_resume"]) == asked


INTERRUPTED = "● 작업 중입니다\n  ⎿  Interrupted · What should Claude do instead?\n\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n"


def stops_with(ctx, screen_text):
    prompts = []

    def cb(agent, text):
        prompts.append(text)
        ctx.h._pane(agent.pane_id).output += screen_text
        return "done"
    ctx.h.on_prompt["x1"] = cb
    return prompts


@pytest.mark.parametrize("before", ["", "● API Error: 529 Overloaded\n"])
def test_claude_interrupted_by_the_user_is_not_resumed(actx, before):  # noqa: F811
    actx.cfg.flows["one"].steps[0].max_retries = 2
    prompts = stops_with(actx, before + INTERRUPTED)
    rec = run_one(actx)
    s = rec["steps"][0]
    assert rec["status"] == "failed" and runner_mod.ABORTED_MSG in s["error"]
    assert len(prompts) == 1 and not s.get("noresult_resumes") and not s.get("llm_resumes")  # not re-sent either


def test_an_interruption_followed_by_an_answer_is_not_one(actx):  # noqa: F811
    prompts = stops_with(actx, INTERRUPTED.replace("\n\n", "\n● 이어서 했습니다\n\n", 1))
    assert run_one(actx)["status"] == "failed" and len(prompts) == 3


@pytest.mark.parametrize("state", ["done", "blocked"])
@pytest.mark.parametrize("name", ["MessageAbortedError", "aborted"])
def test_opencode_abort_after_an_error_is_never_resumed(tmp_path, monkeypatch, fake_opencode, name, state):  # noqa: F811
    monkeypatch.setenv("HC_STALE_BLOCKED_S", "0.2")
    ctx, _ = make_oc(tmp_path, monkeypatch, fake_opencode, 1, "off")
    ctx.cfg.flows["one"].steps[0].timeout_s = 20

    def cb(agent, text):
        now = time.time()
        write_record(ctx, [{"type": "error", "ts": now, "name": "APIError", "message": "Overloaded", "statusCode": 429,
                            "isRetryable": True}, {"type": "error", "ts": now, "name": name, "message": "aborted"}])
        ctx.h._pane(agent.pane_id).output += "429 Too Many Requests\n  tab agents  ctrl+p commands\n"
        return state
    ctx.h.on_prompt["o1"] = cb
    rec = run_oc(ctx)
    assert rec["status"] == "failed" and runner_mod.ABORTED_MSG in rec["steps"][0]["error"], rec
    assert len(ctx.h.agents["o1"].prompts) == 1 and not typed(ctx)


BOX = "  ┃\n  ┃\n  ┃  Build · m fake\n  ╹▀▀▀\n   tab agents  ctrl+p commands\n"


@pytest.mark.parametrize("footer,stopped", [("     ▣  Build · m · interrupted", True),
                                            ("     Build · m · 10.5s · interrupted", True),
                                            ("     ▣  Build · m · 10.5s", False),
                                            ("     the job was interrupted", False)])
def test_opencode_interrupted_screen(footer, stopped):
    assert opencode_interrupted(f"  ┃  say hello\n\n     thinking\n{footer}\n\n{BOX}") is stopped


def test_an_older_interrupted_turn_above_a_new_message_does_not_count():
    assert not opencode_interrupted(f"     Build · m · interrupted\n\n  ┃  다시 해 줘\n\n{BOX}")


def test_opencode_interrupted_on_screen_without_any_record_is_not_resumed(tmp_path, monkeypatch, fake_opencode):  # noqa: F811
    ctx, _ = make_oc(tmp_path, monkeypatch, fake_opencode, 1, "off")

    def cb(agent, text):
        ctx.h._pane(agent.pane_id).output += "     ▣  Build · m · interrupted\n\n" + BOX
        return "done"
    ctx.h.on_prompt["o1"] = cb
    rec = run_oc(ctx)
    assert rec["status"] == "failed" and runner_mod.ABORTED_MSG in rec["steps"][0]["error"], rec
    assert len(ctx.h.agents["o1"].prompts) == 1
