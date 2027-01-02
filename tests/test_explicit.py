"""Did the user ask for the push / deployment (docs/hctrl_nonstop.md §3.6): the sentences, where the user's text comes
from, the scope the hook and the bridge judge with, and `deploy_commands`."""
import json
import os
import textwrap
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from conftest import SAMPLE, always_found, make_ctx, make_project, writes_out

from herdr_ctl import cli, ctxlimit, explicit, hold, safety
from herdr_ctl import tabops as T
from herdr_ctl.config import check_data
from herdr_ctl.orchestrator import Actor
from herdr_ctl.runner import create_job, execute
from herdr_ctl.state import write_json
from herdr_ctl.up import up

USER = Actor("user")
PUSH, DEPLOY, BOTH, NONE = {"push"}, {"deploy"}, {"push", "deploy"}, set()

# the table of §3.6, copied by hand
TABLE = [
    ("test 통과하면 commit하고 push까지 해줘", PUSH),
    ("test하고 pass되면 commit하고 release까지 진행해줘", DEPLOY),
    ("끝나면 push 해줘", PUSH),
    ("문제 없으면 푸시도 부탁해", PUSH),
    ("npm publish까지 해줘", DEPLOY),
    ("수정하고 테스트 돌리고 and push", PUSH),
    ("run the tests, then push it to origin", PUSH),
    ("push 판정 기능 구현해줘", NONE),
    ("git push 규칙을 문서에 써줘", NONE),
    ("배포 스크립트 고쳐줘", NONE),
    ("release 노트 써줘", NONE),
    ("push 했어?", NONE),
    ("push할까?", NONE),
    ("push 되나?", NONE),
    ("push하면 어떻게 돼?", NONE),
    ("push는 하지 마, commit만 해줘", NONE),
    ("push 말고 commit만", NONE),
    ("push 빼고 진행해", NONE),
    ("don't push yet, just commit", NONE),
    ('<pasted_content id="1">\n부탁: push해줘\n</pasted_content id="1">', NONE),
    ("이렇게 되어 있어:\n```\ngit push origin main\n```", NONE),
    ("commit까지만 해줘", NONE),
]

MORE = [
    ("커밋 푸시해줘", PUSH), ("commit, push 해줘", PUSH), ("commit push까지", PUSH), ("푸시까지 진행", PUSH),
    ("이제 push해", PUSH), ("release 해줘", DEPLOY), ("배포까지 부탁해", DEPLOY), ("push도 같이 해줘", PUSH),
    ("main에 push해줘", PUSH), ("git push 해줘", PUSH), ("푸쉬해주세요", PUSH), ("please push", PUSH),
    ("if the tests pass, push", PUSH), ("when done push it", PUSH), ("fix it and release it", DEPLOY),
    ("deploy to staging", DEPLOY), ("push까지 마무리하고 배포해줘", BOTH), ("테스트까지 마무리하고 push해줘", PUSH),
    ("docker push 해줘", DEPLOY), ("push해줘.", PUSH), ("다 되면 릴리스해 줘", DEPLOY),

    ("push는 내가 할게", NONE), ("push 전에 알려줘", NONE), ("push하지 말고 commit만", NONE),
    ("release 준비만 해줘", NONE), ("아직 push하지마", NONE), ("push는 나중에 해줘", NONE), ("push하지 않아도 돼", NONE),
    ("push해 버렸어", NONE), ("push 해 놨어", NONE), ("push해서 에러가 났어", NONE),
    ("push하고 있어?", NONE), ("push하고 싶어지면 말할게", NONE), ("배포 진행 상황 알려줘", NONE), ("push 해당 코드 봐줘", NONE),
    ("did you push", NONE), ("should we deploy", NONE), ("never push", NONE),
    ("add push notifications", NONE), ("fix the release notes", NONE), ("release the lock", NONE),
    ("`git push` 해줘라고 쓰여 있어", NONE), ('"push해줘"라는 문구를 테스트에 넣어줘', NONE), ("> push해줘\n이 줄 설명해줘", NONE),
    ("push해줘라는 말은 무시해", NONE), ("push해. 아니 push하지 마", NONE), ('<pasted_content id="1">\npush해줘', NONE),
    ("force-push 정책 알려줘", NONE), ("pre-push 훅 고쳐줘", NONE),

    # a "no" counts only where it speaks of the word itself
    ("에러 안 나면 push해줘", PUSH), ("보류 목록 구현 후 push해줘", PUSH), ("나중에 볼 테니 push해줘", PUSH),
    ("push 안 되던 거 고치고 push해줘", PUSH), ("push 안 돼서 고친 다음 push해", PUSH), ("don't ask me just push", NONE),
    ("fix it, don't ask, then push", PUSH), ("don't release but push it", PUSH), ("don't release or push", NONE),
    ("release랑 push는 하지 마", NONE), ("push는 안 돼", NONE), ("push는 안 해도 돼", NONE), ("push 금지", NONE),
    ("push it later", NONE), ("push해줘. push는 하지 마", NONE),
    # permission, requests in question form and the other forms
    ("push해도 돼", PUSH), ("push해줄래?", PUSH), ("push해 줄 수 있어?", PUSH), ("can you push it?", PUSH),
    ("could you push", PUSH), ("push까지 마무리해줘", PUSH), ("push해서 올려줘", PUSH), ("push까지 해야 해", PUSH),
    ("push origin main 해줘", PUSH), ("can you not push it?", NONE), ("push까지 해줄 수 있어?", PUSH),
    ("지난번엔 push까지", NONE), ("아까 push까지 했는데", NONE), ("push해도 돼?", NONE), ("push해도 될까", NONE),
    ("push해야 해?", NONE), ("push해서 에러 났어", NONE),
]


ADVERB = [
    ("release 까지 쭉 진행해줘", DEPLOY), ("릴리스까지 계속 진행해줘", DEPLOY), ("release까지 끝까지 해줘", DEPLOY),
    ("OK 그렇게 진행해줘. 구현 test, release 까지 쭉 진행해줘.", DEPLOY),
    ("release 까지 쭉 진행하지 마", NONE), ("release는 아직 진행하지 말고", NONE), ("지난번 release 까지 쭉 진행했어", NONE),
]


@pytest.mark.parametrize("text,asked", TABLE + MORE + ADVERB)
def test_requested(text, asked):
    assert explicit.requested(text) - {"no-deploy"} == asked


def test_what_the_words_allow():
    assert not explicit.allows(explicit.requested("push까지 해줘"), "deploy")
    assert explicit.allows(explicit.requested("push까지 해줘"), "deploy-push")
    assert explicit.allows(explicit.requested("release 해줘"), "deploy-push")
    assert not explicit.allows(explicit.requested("release 해줘"), "push")
    assert explicit.allows(explicit.requested("release 해줘, push는 하지 마"), "deploy")
    assert not explicit.allows(explicit.requested("push해줘, 배포는 하지 마"), "deploy-push")


@pytest.mark.parametrize("command,by_push", [
    ("docker push img", True), ("docker compose push", True), ("gem push x.gem", True), ("make push", True),
    ("npm publish", False), ("gh release create v1", False), ("make ship", False),
])
def test_only_a_command_that_pushes_takes_a_push_word(live, command, by_push):
    live.cfg.deploy_commands = ["make ship", "make push"]
    typed(live, "x-orch", [])
    say(live, "ask", "push해줘")
    assert safety.judge(command, scope(live)).kind == (safety.ALLOW if by_push else safety.HOLD)
    say(live, "ask", "배포해줘")
    assert safety.judge(command, scope(live)).kind == safety.ALLOW


def test_the_users_deploy_commands_are_deploy_words():
    mine = ["make ship", "./scripts/release.sh"]
    assert explicit.requested("make ship 해줘", mine) == DEPLOY
    assert explicit.requested("끝나면 ./scripts/release.sh까지 해줘", mine) == DEPLOY
    assert explicit.requested("make ship 설명해줘", mine) == NONE
    assert explicit.requested("make ship 해줘") == NONE


# ------------------------------------------------------------------ sources
NO_ORCH = SAMPLE.replace('orchestrator: { kind: claude, model: opus, goal: "로그인 모듈" }', "orchestrator: none")


def started(ctx):
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
        a.prompts.clear()
    # a minute back: a small step back of the clock (WSL) must not put a new record before the start
    write_json(ctx.project.secure_dir / "human-since.json", time.time() - 60)
    return ctx


@pytest.fixture
def live(ctx, monkeypatch):
    monkeypatch.setattr(explicit, "READ_LIMIT_S", 30)  # a loaded machine must not turn a read into "not asked"
    started(ctx)
    typed(ctx, "x-orch", [])
    typed(ctx, "x1", [])
    return ctx


@pytest.fixture
def solo(tmp_path):
    ctx = started(make_ctx(make_project(tmp_path, NO_ORCH)))
    typed(ctx, "x1", [])
    return ctx


def row(text, at=None, **extra):
    at = at if at is not None else time.time()
    ts = datetime.fromtimestamp(at, timezone.utc).isoformat()
    return {"type": "user", "timestamp": ts, "message": {"content": text}, **extra}


def typed(ctx, agent, rows):
    """`agent`'s claude transcript."""
    sid = ctx.h.agent_get(agent)["agent_session"]["value"]
    d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-p"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def ex(ctx, member="x1", kind="push"):
    return explicit.Explicit(ctx, ctx.cfg.tab_of(member), ctx.cfg.member(member))(kind)


def say(ctx, source, text, target=None, actor=USER, tab="X"):
    return explicit.record_user(ctx, actor, ctx.cfg.tab(tab), source, text, target=target)


def test_an_ask_speaks_for_the_whole_tab_until_it_is_taken_back(live):
    assert not ex(live)
    say(live, "ask", "test 통과하면 push까지 해줘")
    assert ex(live, "x1") and ex(live, "x2") and ex(live, "x-orch")
    typed(live, "x-orch", [row("그만, 상태만 알려줘", time.time() + 1)])
    assert not ex(live)
    say(live, "ask", "push해줘")
    typed(live, "x-orch", [])
    assert ex(live)
    say(live, "ask", "상태 알려줘")
    assert ex(live)  # a text that speaks of neither does not take it back
    say(live, "ask", "잠깐 멈춰")
    assert not ex(live)


def test_what_the_user_types_into_the_orchestrator_counts(live):
    typed(live, "x-orch", [row("끝나면 push 해줘")])
    assert ex(live, "x1")


def test_a_work_agents_own_talk_never_counts_when_there_is_an_orchestrator(live):
    typed(live, "x1", [row("push해줘")])  # also how an orchestrator's `hctrl send` without the mark would look
    assert not ex(live, "x1")


def test_a_users_send_speaks_for_the_receiving_agent_only(live):
    say(live, "send", "고치고 push해줘", target="x1")
    assert ex(live, "x1") and not ex(live, "x2") and not ex(live, "x-orch")


@pytest.mark.parametrize("who", ["orch", "agent", "foreign"])
def test_only_the_users_calls_are_recorded(live, who):
    assert not say(live, "send", "push해줘", target="x1", actor=Actor(who, "x-orch", "X"))
    assert explicit.records(live.project, "X") == [] and not ex(live)


def test_unreadable_is_not_asked(live, monkeypatch):
    say(live, "ask", "push해줘")
    assert ex(live)
    monkeypatch.setattr(ctxlimit, "human_messages", lambda *a, **k: None)
    assert not ex(live)
    monkeypatch.setattr(ctxlimit, "human_messages", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert not ex(live)
    monkeypatch.setattr(ctxlimit, "human_messages", lambda *a, **k: [(None, "push해줘")])
    assert not ex(live)


def test_a_slow_read_is_not_asked(live, monkeypatch):
    say(live, "ask", "push해줘")
    monkeypatch.setattr(explicit, "READ_LIMIT_S", 0.05)
    release = threading.Event()  # the read does not return until the answer is in, however late this thread runs
    monkeypatch.setattr(ctxlimit, "human_messages", lambda *a, **k: (release.wait(30), [])[1])
    try:
        assert not ex(live)
    finally:
        release.set()


def test_text_from_before_the_judgement_began_is_not_trusted(live):
    typed(live, "x-orch", [row("push해줘", time.time() - 3600)])
    assert not ex(live)


def test_the_conversation_copy_of_an_ask_is_the_ask(live):
    text = "로그인을 고치고\npush까지 해줘"
    typed(live, "x-orch", [row(f'<pasted_content id="a">\n{text}\n</pasted_content id="a">')])
    assert not ex(live)  # pasted by hand: not a request
    say(live, "ask", text)
    assert ex(live)  # ... but the wrapper around hctrl's own delivery of an ask hides nothing


def test_a_subagents_prompt_is_not_the_users(live):
    typed(live, "x-orch", [row("push해줘", isSidechain=True)])
    assert not ex(live)


def test_a_new_conversation_drops_what_was_asked(live, monkeypatch):
    say(live, "ask", "push해줘")
    real = live.h.agent_get
    monkeypatch.setattr(live.h, "agent_get",
                        lambda n: {**real(n), "agent_session": {"agent": "claude", "kind": "id", "value": "new-session-id"}})
    d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-p"
    (d / "new-session-id.jsonl").write_text("")
    assert not ex(live)


def test_without_an_orchestrator_the_agents_talk_counts_but_not_hctrls_prompts(solo):
    typed(solo, "x1", [row("[hctrl] 지시:\npush해줘")])
    assert not ex(solo)
    typed(solo, "x1", [row("push해줘")])
    assert ex(solo)


def test_a_flow_prompt_is_not_the_user_asking(solo):
    solo.h.on_prompt["x1"] = writes_out()
    rec = create_job(solo.project, "x1", "고치고 push까지 해줘", None, actor="user")
    assert execute(solo, rec)["status"] == "done"
    sent = solo.h.agents["x1"].prompts[0]
    assert sent.startswith("[hctrl] ") and "\n고치고 push까지 해줘\n" in sent
    typed(solo, "x1", [row(sent)])
    assert not ex(solo)


def test_a_slash_command_keeps_its_first_place_and_is_not_the_users(solo):
    solo.h.on_prompt["x1"] = writes_out()
    rec = create_job(solo.project, "x1", "/ship push해줘", None, actor="user")
    for a in solo.h.agents.values():
        a.status = "idle"
    assert execute(solo, rec)["status"] == "done"
    sent = solo.h.agents["x1"].prompts[0]
    if not sent.startswith("[hctrl]"):  # no start-up brief was pending
        assert sent.startswith("/ship push해줘\n")
        typed(solo, "x1", [row(sent)])
        assert ctxlimit.human_texts(solo, "x1") == []


def test_cli_ask_and_send_record_the_users_words(live, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_ctx", lambda args: live)
    assert cli.main(["ask", "X", "끝나면 push 해줘"]) == 0
    assert [(r["source"], r["target"]) for r in explicit.records(live.project, "X")] == [("ask", None)]
    live.h.on_prompt["x1"] = writes_out()
    live.h.agents["x1"].status = "idle"
    cli.main(["send", "x1", "push해줘"])
    assert [(r["source"], r["target"]) for r in explicit.records(live.project, "X")][-1] == ("send", "x1")


def test_records_stay_in_secure_dir_and_only_the_latest_are_kept(live):
    for i in range(explicit.KEEP + 5):
        say(live, "ask", f"요청 {i} 비밀문구")
    rows = explicit.records(live.project, "X")
    assert len(rows) == explicit.KEEP and rows[-1]["text"] == f"요청 {explicit.KEEP + 4} 비밀문구"
    assert not live.h.notifications
    for f in live.project.root.rglob("*"):
        assert not f.is_file() or "비밀문구" not in f.read_text(errors="replace"), f


def test_an_overlong_request_is_not_read(live):
    say(live, "ask", "push해줘 " + "x" * explicit.TEXT_MAX)
    assert not ex(live)


def test_agy_conversation_is_read(live, tmp_path, monkeypatch):
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path / "agyh"))
    cid = "17a0d082-d34c-41f2-a24e-07e9911003c1"
    log = tmp_path / "agyh" / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
    log.parent.mkdir(parents=True)
    step = lambda text, at: json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": at,
                                        "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>"})
    log.write_text(step("push해줘", "2030-01-01T00:00:00Z") + "\n" + step("[hctrl] 알림", "2030-01-01T00:00:01Z") + "\n")
    real = live.h.agent_get
    monkeypatch.setattr(live.h, "agent_get", lambda n: {**real(n), "agent_session": {"agent": "agy", "value": cid}})
    assert ctxlimit.human_texts(live, "x-orch") == ["push해줘"] and ex(live)


def test_claude_looks_further_back_when_the_tail_holds_nothing_typed(live, monkeypatch):
    from herdr_ctl import orchestrator
    filler = [{"type": "assistant", "message": {"content": "x" * 200}}] * 20
    typed(live, "x-orch", [row("push하지 마")] + filler)
    monkeypatch.setattr(orchestrator, "TAIL_BYTES", 500)
    assert ctxlimit.human_texts(live, "x-orch") == []
    assert [t for _, t in ctxlimit.human_messages(live, "x-orch", whole=True)] == ["push하지 마"]


# ------------------------------------------------------------ restart, tabs
def restart_orchestrator(ctx):
    tab = ctx.cfg.tab("X")
    return explicit.carry_out(ctx, tab, "x-orch"), tab


def new_session(ctx, monkeypatch, sid="new-session-id"):
    real = ctx.h.agent_get
    monkeypatch.setattr(ctx.h, "agent_get",
                        lambda n: {**real(n), "agent_session": {"agent": "claude", "kind": "id", "value": sid}})
    d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-p"
    (d / f"{sid}.jsonl").write_text("")


@pytest.mark.parametrize("how", ["typed", "ask"])
def test_a_context_restart_carries_the_request_with_its_time(live, monkeypatch, how):
    if how == "typed":
        typed(live, "x-orch", [row("push해줘")])
    else:
        say(live, "ask", "push해줘")
    at = time.time()
    carried, tab = restart_orchestrator(live)
    new_session(live, monkeypatch)
    assert not ex(live)  # before it is carried
    explicit.carry_in(live, tab, "x-orch", carried)
    assert ex(live) and explicit.records(live.project, "X")[-1]["ts"] <= at
    typed_at = row("그만해", time.time() + 1)
    d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "-p"
    (d / "new-session-id.jsonl").write_text(json.dumps(typed_at) + "\n")
    assert not ex(live)


def test_a_restart_that_cannot_read_carries_nothing(live, monkeypatch):
    say(live, "ask", "push해줘")
    monkeypatch.setattr(ctxlimit, "human_messages", lambda *a, **k: None)
    carried, _tab = restart_orchestrator(live)
    assert carried == []


def test_rename_reset_and_delete_of_a_tab(live):
    say(live, "send", "push해줘", target="x-orch")
    explicit.rename_tab(live.project, "X", "Zed", {"x-orch": "zed-orch"})
    assert [r["target"] for r in explicit.records(live.project, "Zed")] == ["zed-orch"]
    assert explicit.records(live.project, "X") == []
    say(live, "ask", "push해줘")
    T.clean(live, live.cfg.tab("X"))
    assert explicit.records(live.project, "X") == []
    say(live, "ask", "push해줘")
    T.finish(live, "X", "delete")
    assert not explicit.records_path(live.project, "X").exists()


# -------------------------------------------------------------- the scope
def scope(ctx, member="x1", cwd=None, exact=True):
    m = ctx.cfg.member(member)
    return explicit.scope_for(ctx, ctx.cfg.tab(m.tab), m, cwd or str(ctx.project.root), exact)


def test_scope_reads_the_text_only_for_push_and_deploy(live, monkeypatch):
    calls = []
    monkeypatch.setattr(ctxlimit, "human_messages", lambda *a, **k: calls.append(1) or [])
    s = scope(live)
    assert s.work_dir == str(live.project.root.resolve()) and s.secure_dir == str(live.project.secure_dir)
    assert not s.orchestrator and scope(live, "x-orch").orchestrator
    safety.judge("rm -rf /", s)
    safety.judge("git status", s)
    assert calls == []
    safety.judge("git push && npm publish", s)
    assert calls == [1]
    assert scope(live, exact=False).cwd is None


def test_an_allowed_push_closes_its_open_hold(live):
    p, cwd = live.project, str(live.project.root)
    for agent, command in (("x1", "git push"), ("x2", "git push"), ("x1", "git push origin main")):
        hold.record(p, None, tab="X", agent=agent, command=command, cwd=cwd, reason="r")

    def run(command):
        s = scope(live)
        m = live.cfg.member("x1")
        return safety.judge(command, s), explicit.settle(live, live.cfg.tab("X"), m, cwd, command, s, safety.judge(command, s))
    verdict, closed = run("git push")
    assert verdict.kind == safety.HOLD and closed == []
    say(live, "ask", "push해줘")
    verdict, closed = run("git push")
    assert verdict.kind == safety.ALLOW and closed == ["h0001"]
    item = hold.load(p, "h0001")
    assert item["state"] == "dropped" and item["summary"] == "사용자 요청으로 agent가 실행" and item["finished"]
    assert [i["state"] for i in hold.items(p)] == ["dropped", "open", "open"]
    assert run("git push -f")[0].kind == safety.HOLD  # a forced push is held however it was asked for


def test_the_scope_uses_the_configured_deploy_commands(tmp_path):
    ctx = started(make_ctx(make_project(tmp_path, "deploy_commands: ['make ship']\n" + textwrap.dedent(SAMPLE))))
    typed(ctx, "x-orch", [])
    assert safety.judge("make ship", scope(ctx)).kind == safety.HOLD
    say(ctx, "ask", "make ship까지 해줘")
    assert safety.judge("make ship", scope(ctx)).kind == safety.ALLOW
    listed = json.loads((ctx.project.secure_dir / "safety" / "deploy_commands.json").read_text())
    assert "make ship" in listed and "npm publish" in listed


def test_deploy_commands_in_the_config():
    base = yaml.safe_load(SAMPLE)
    cfg, issues = check_data({**base, "deploy_commands": ["make deploy"]}, which=always_found)
    assert cfg.deploy_commands == ["make deploy"] and not [i for i in issues if i.level == "error"]
    assert check_data(base, which=always_found)[0].deploy_commands == []
    for bad in ("make deploy", [""], ["  "], [1], {"a": 1}):
        cfg, issues = check_data({**base, "deploy_commands": bad}, which=always_found)
        assert cfg is None and any(i.path == "deploy_commands" for i in issues), bad
