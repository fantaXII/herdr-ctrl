"""The other "users only" steps asked in the claude orchestrator's window (relayapprove.py)."""
import pytest
from test_relayhold import finish, inline, off  # noqa: F401 - fixtures

from herdr_ctl import approval, relay, relayapprove, relayhold, roles, taskcmd
from herdr_ctl import unattended as ua
from herdr_ctl.orchestrator import Actor, ScopeError

TASK = "## 목표\n무언가\n\n## 완료 기준\n- 테스트 통과\n"


@pytest.fixture
def windowed(off):  # noqa: F811
    off.state.data.setdefault("applied", {})["x-orch"] = {"relay": True}
    off.state.save()
    return off


def task_path(ctx):
    path = taskcmd.resolve_path(ctx, ctx.cfg.tab("X"), None)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def ask(ctx, action, **args):
    said = relayapprove.request(ctx, "X", action, args)
    assert said
    return ua.pending(ctx.project, "X")[-1]["id"]


def answer(ctx, inline, text):  # noqa: F811
    got = relay.take(ctx.project, "X", text, ctx=ctx)
    finish(ctx, inline)
    return got[0], "\n".join(relayhold.listing(ctx.project, "X"))


def test_a_task_is_approved_only_after_it_was_shown(windowed, inline):  # noqa: F811
    path = task_path(windowed)
    path.write_text(TASK)
    qid = ask(windowed, relayapprove.TASK, flow=None)
    assert ask(windowed, relayapprove.TASK, flow=None) == qid  # asked once
    first, _ = answer(windowed, inline, f"{qid} 1번")
    assert "아직 내용을 보여 드리지 않았습니다" in first and "테스트 통과" in first
    assert approval.state(windowed.project, "X", str(path), TASK) == "none"
    message, after = answer(windowed, inline, f"{qid} 1번")
    assert "전달했습니다" in message and "작업을 승인했습니다" in after
    assert approval.state(windowed.project, "X", str(path), TASK) == "approved"


def test_refused_or_changed_content_is_not_approved(windowed, inline):  # noqa: F811
    path = task_path(windowed)
    path.write_text(TASK)
    qid = ask(windowed, relayapprove.TASK, flow=None)
    relay.show(windowed.project, "X")
    assert "승인하지 않았습니다" in answer(windowed, inline, f"{qid} 2번")[1]
    qid = ask(windowed, relayapprove.TASK, flow=None)
    relay.show(windowed.project, "X")
    path.write_text(TASK + "- 배포도\n")
    assert "내용이 바뀌어" in answer(windowed, inline, f"{qid} 1번")[1]
    assert approval.load(windowed.project, "X") is None


def test_a_role_proposal(windowed, inline):  # noqa: F811
    n = roles.propose(windowed.project, "x1", "테스트 담당", "x-orch", "필요")
    qid = ask(windowed, relayapprove.ROLE, id=n)
    assert "테스트 담당" in relay.show(windowed.project, "X")
    assert "승인했습니다" in answer(windowed, inline, f"{qid} 1번")[1]
    assert roles.effective_role(windowed.project, windowed.cfg.member("x1"))[0] == "테스트 담당"


def test_hctrl_answer_cannot_carry_it_out_and_no_window_means_no_request(windowed, off):  # noqa: F811
    task_path(windowed).write_text(TASK)
    qid = ask(windowed, relayapprove.TASK, flow=None)
    for actor in (Actor("user"), Actor("orch", "x-orch", "X")):
        with pytest.raises(ScopeError):
            ua.answer(windowed, actor, qid, "1")
    windowed.state.data["applied"]["x-orch"] = {}
    assert relayapprove.request(windowed, "X", relayapprove.TASK, {"flow": None}) is None


def test_the_wording_follows_the_window(windowed, tmp_path):
    from herdr_ctl import hold
    hid = hold.record(windowed.project, None, tab="X", agent="x1", command="git push", cwd=str(windowed.project.root),
                      reason="시험").id
    assert f"`{hid} 실행`" in hold.note(windowed.project, "X")
    windowed.state.data["applied"]["x-orch"] = {}
    windowed.state.save()
    assert f"hctrl hold run {hid}" in hold.note(windowed.project, "X")


def test_a_restart_is_done_only_on_1(windowed, inline, monkeypatch):  # noqa: F811
    from herdr_ctl import watch
    done = []
    monkeypatch.setattr(watch, "detect", lambda ctx, tab=None: [watch.Change("x1", "restart", "model 변경")])
    monkeypatch.setattr(watch, "restart", lambda ctx, name, **kw: done.append(name) or f"{name} 재시작함")
    for number, expect in ((2, []), (1, ["x1"])):
        qid = ask(windowed, relayapprove.RESTART, agent="x1")
        assert "model 변경" in relay.show(windowed.project, "X")
        answer(windowed, inline, f"{qid} {number}번")
        assert done == expect


@pytest.mark.parametrize("text,word", [("1번", "pass"), ("2번: 빠진 테스트", "fail"), ("2번", None)])
def test_a_review_that_went_to_the_user(windowed, inline, monkeypatch, text, word):  # noqa: F811
    from herdr_ctl import cli, review
    said = []
    rec = {"tab": "X", "root": None, "rounds": {"1": {"gave_up": "검토 답 없음", "verdict": None}}}
    monkeypatch.setattr(review, "get", lambda project, rid: rec)
    monkeypatch.setattr(review, "_lines", lambda *a: "a.py")
    monkeypatch.setattr(review, "verdict", lambda ctx, actor, rid, w, why, to: said.append((w, why)) or "판정함")
    monkeypatch.setattr(cli, "resume_detached", lambda ctx, rid: said.append(("resume", rid)))
    qid = ask(windowed, relayapprove.REVIEW, run="r0001")
    assert "r0001" in relay.show(windowed.project, "X")
    answer(windowed, inline, f"{qid} {text}")
    expect = [(word, "빠진 테스트" if word == "fail" else ""), ("resume", "r0001")] if word else []
    assert said == expect


def test_the_list_offers_the_agent_window_only_where_one_can_answer(windowed):
    task_path(windowed).write_text(TASK)
    ask(windowed, relayapprove.TASK, flow=None)
    assert "agent 창에서" not in relay.show(windowed.project, "X")
    assert "처리 결과" in relay.NOTICE  # the same notice announces results, not only questions
