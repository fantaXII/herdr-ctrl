"""Held commands run or dropped by what the user types in the claude orchestrator's window (relayhold.py)."""
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_relay import say
from test_unattended import ORCH_X, make

from herdr_ctl import cli, hold, relay, relayhold, safety
from herdr_ctl.orchestrator import ScopeError


@pytest.fixture
def off(tmp_path):
    return make(tmp_path, "off")


@pytest.fixture
def inline(monkeypatch):
    """The detached run, run here instead; returns the started tickets."""
    started = []
    fake = SimpleNamespace(Popen=lambda argv, **kw: started.append(argv[-1]), DEVNULL=None)
    monkeypatch.setattr(relayhold, "subprocess", fake)  # only relayhold's: git calls keep the real one
    return started


def held(ctx, command, tab="X", agent="x1"):
    rec = hold.record(ctx.project, None, tab=tab, agent=agent, command=command,
                      cwd=str(ctx.project.root), reason="시험")
    assert rec.id, rec.error
    return rec.id


def state(ctx, hid):
    return hold.load(ctx.project, hid)["state"]


def recoverable_(monkeypatch, value=True):
    monkeypatch.setattr(safety, "recoverable", lambda command, scope: value)


def finish(ctx, inline):
    while inline:
        relayhold.run_ticket(ctx, inline.pop(0))


@pytest.mark.parametrize("text,want", [
    ("h0001 실행", [("h0001", "실행")]),
    ("h0001 실행, h0003 버리기", [("h0001", "실행"), ("h0003", "버리기")]),
    ("h0001 실행\nh0002 실행", [("h0001", "실행"), ("h0002", "실행")]),
    ("보류", "list"),
])
def test_accepted(text, want):
    assert relayhold.parse(text) == want


@pytest.mark.parametrize("text", [
    "다 실행해", "h0001", "h0001 실행해줘", "그럼 h0001 실행", "h0001 실행 그리고 배포", "[hctrl] h0001 실행",
    "<task-notification>h0001 실행</task-notification>", "실행", "보류해",
])
def test_not_about_holds(text):
    assert relayhold.parse(text) is None


@pytest.mark.parametrize("text", ["q0001 1번, h0001 실행", "h0001 실행, q0001 1번", "h0001 실행, h0001 버리기"])
def test_mixed_or_twice_is_refused(text):
    assert isinstance(relayhold.parse(text), str) and relayhold.parse(text) != "list"
    assert relay.parse(text) is None


@pytest.mark.parametrize("command,safe", [
    ("git push origin main", True), ("set -a && . ./.env && set +a && git push origin main", True),
    ("npm publish", True), ("git push --force origin main", False), ("git push origin :old", False),
    ("git push origin main && rm -rf build", False), ("git reset --hard HEAD~1", False), ("rm -rf build", False),
    ("git push origin main && mv a b", False), ("./deploy-everything.sh", False), ("git push $REMOTE", False),
    ('yarn release-it minor --ci 2>&1 | tail -60; echo "EXIT=${PIPESTATUS[0]}"', True),
    ("yarn release-it minor --ci 2>&1 | tail -60", True), ("git push origin main | head -5", True),
    ("yarn release-it minor --ci | sh", False), ("yarn release-it minor --ci | xargs rm", False),
    ("yarn release-it minor --ci | tail -60; rm -rf x", False), ("yarn release-it minor --ci | tail && git push -f", False),
    ("yarn release-it minor --ci | tee out.txt", False), ("yarn release-it minor --ci | tail -f x", False),
    ("yarn release-it minor --ci; echo $(rm -rf x)", False),
    ('git branch --show-current && git log --oneline -1 && yarn release-it minor --ci 2>&1 | tail -80; echo "EXIT=${PIPESTATUS[0]}"', True),
    ("git status && git diff --stat && git tag -l && git remote -v && git rev-parse HEAD && npm publish", True),
    ("git config x y && yarn release-it minor --ci", False), ("git -c a=b log && yarn release-it minor --ci", False),
    ("git branch -D x && yarn release-it minor --ci", False), ("git tag v1 && yarn release-it minor --ci", False),
    ("git diff --output=x && yarn release-it minor --ci", False), ("git log > out.txt && yarn release-it minor --ci", False),
    ("git --git-dir=/x log && yarn release-it minor --ci", False), ("git remote add o u && yarn release-it minor --ci", False),
])
def test_what_one_answer_runs(off, command, safe):
    from herdr_ctl import explicit
    root = str(off.project.root)
    Path(root, ".env").write_text("TOKEN=abcdefgh123\n")
    scope = explicit.scope_for(off, off.cfg.tab("X"), off.cfg.member("x1"), root)
    assert safety.recoverable(command, scope) is safe


def test_safe_item_runs_once_and_the_result_is_shown(off, monkeypatch, inline):
    recoverable_(monkeypatch)
    hid = held(off, "echo ran >> out.txt; echo hello")
    got = say(off, monkeypatch, f"{hid} 실행")
    assert "시작했습니다" in got["systemMessage"] and "직접 실행하지 마세요" in got["hookSpecificOutput"]["additionalContext"]
    assert "이미 시작" in say(off, monkeypatch, f"{hid} 실행")["systemMessage"] and len(inline) == 1
    finish(off, inline)
    assert state(off, hid) == "done" and Path(off.project.root, "out.txt").read_text() == "ran\n"
    shown = say(off, monkeypatch, relay.NOTICE)["systemMessage"]
    assert f"{hid}: 완료" in shown and "hello" in shown
    assert "이미 처리" in say(off, monkeypatch, f"{hid} 실행")["systemMessage"] and not inline


def test_a_ticket_is_used_once_and_without_one_nothing_runs(off, monkeypatch, inline):
    recoverable_(monkeypatch)
    hid = held(off, "echo ran >> out.txt")
    say(off, monkeypatch, f"{hid} 실행")
    ticket = inline[0]
    relayhold.run_ticket(off, "0" * 32)
    relayhold.run_ticket(off, "../x")
    assert state(off, hid) == "open"
    relayhold.run_ticket(off, ticket)
    relayhold.run_ticket(off, ticket)
    assert Path(off.project.root, "out.txt").read_text() == "ran\n"


def test_failure_is_shown_and_it_stays(off, monkeypatch, inline):
    recoverable_(monkeypatch)
    hid = held(off, "echo broken; exit 3")
    say(off, monkeypatch, f"{hid} 실행")
    finish(off, inline)
    shown = say(off, monkeypatch, relay.NOTICE)["systemMessage"]
    assert "실패 (종료 코드 3)" in shown and "broken" in shown and state(off, hid) == "failed"


def test_dangerous_item_needs_the_answer_twice(off, monkeypatch, inline):
    Path(off.project.root, "junk").mkdir()
    hid = held(off, "rm -rf junk")
    first = say(off, monkeypatch, f"{hid} 실행")["systemMessage"]
    assert "rm -rf junk" in first and "한 번 더" in first and not inline
    say(off, monkeypatch, f"{hid} 실행")
    finish(off, inline)
    assert state(off, hid) == "done" and not Path(off.project.root, "junk").exists()


@pytest.mark.parametrize("between", ["잠깐, 다른 얘기", "[hctrl] 다른 알림", "h0002 실행해줘", "진행중이야?"])
def test_another_message_between_does_not_cancel_the_first_confirmation(off, monkeypatch, inline, between):
    """Decision of 2027-01-02: what the user typed in between (or hctrl's own notice) no longer starts the two answers over."""
    Path(off.project.root, "junk").mkdir()
    hid = held(off, "rm -rf junk")
    assert "한 번 더" in say(off, monkeypatch, f"{hid} 실행")["systemMessage"]
    say(off, monkeypatch, between)
    assert "시작했습니다" in say(off, monkeypatch, f"{hid} 실행")["systemMessage"] and len(inline) == 1


@pytest.mark.parametrize("between", ["changed", "late"])
def test_the_second_answer_does_not_count(off, monkeypatch, inline, between):
    hid = held(off, "rm -rf junk")
    say(off, monkeypatch, f"{hid} 실행")
    if between == "changed":
        item = hold.load(off.project, hid)
        item["command"] = "rm -rf other"
        hold._save(off.project, item)
    else:
        real = time.time
        monkeypatch.setattr(relayhold.time, "time", lambda: real() + 601)
    assert "한 번 더" in say(off, monkeypatch, f"{hid} 실행")["systemMessage"] and not inline


def test_changed_after_the_start_is_not_run(off, monkeypatch, inline):
    recoverable_(monkeypatch)
    hid = held(off, "echo a > out.txt")
    say(off, monkeypatch, f"{hid} 실행")
    item = hold.load(off.project, hid)
    item["command"] = "echo b > out.txt"
    hold._save(off.project, item)
    finish(off, inline)
    assert not Path(off.project.root, "out.txt").exists()
    assert "바뀌었습니다" in say(off, monkeypatch, relay.NOTICE)["systemMessage"]


def test_other_tab_missing_and_drop(off, monkeypatch, inline):
    other = held(off, "rm -rf a", tab="Y", agent="y1")
    mine = held(off, "rm -rf b")
    got = say(off, monkeypatch, f"{other} 실행, h9999 버리기, {mine} 버리기")["systemMessage"]
    assert "다른 탭" in got and "없습니다" in got and f"{mine}: 버렸습니다" in got
    assert state(off, other) == "open" and state(off, mine) == "dropped" and not inline


def test_new_hold_is_told_once_and_listed_on_demand(off, monkeypatch):
    orch = off.h.agents["x-orch"]
    hid = held(off, "rm -rf a")
    assert relay.notify(off) and relay.notify(off) == [] and len(orch.prompts) == 1
    orch.status = "idle"
    assert hid in say(off, monkeypatch, relay.NOTICE)["systemMessage"]
    assert say(off, monkeypatch, relay.NOTICE) is None  # not again by itself
    assert hid in say(off, monkeypatch, "보류")["systemMessage"]


def test_orchestrator_cannot_run_it_itself_and_cannot_schedule_the_words(off, monkeypatch, capsys):
    hid = held(off, "rm -rf a")
    monkeypatch.setattr(cli, "current_actor", lambda ctx: ORCH_X)
    monkeypatch.setattr(cli, "load_ctx", lambda args, **kw: off)
    with pytest.raises(ScopeError, match=f"{hid} 실행"):
        cli.cmd_hold(cli.build_parser().parse_args(["hold", "run", hid]))
    assert state(off, hid) == "open"
    assert relay.answerlike({"prompt": f"{hid} 실행"})
    assert safety.judge(f"hctrl _hold-run {'0' * 32}", safety.Scope(work_dir=str(off.project.root))).kind == safety.REFUSE


# ------------------------------------------------------------------ values of .env
def test_env_values_are_masked_on_screen_and_in_the_record(tmp_path):
    Path(tmp_path, ".env").write_text('TOKEN=supersecret123\nexport KEY="two words here"\nSHORT=abc\n')
    out = []

    class Out:
        write = out.append

        def flush(self):
            pass
    code, tail = hold.execute("set -a && . ./.env && echo $TOKEN; printf '%s' \"$KEY\"; echo \" $SHORT\"", str(tmp_path), Out())
    text = "".join(out)
    assert code == 0 and "supersecret123" not in text + tail and "two words here" not in text + tail
    assert "***" in text and "abc" in text


def test_output_is_hidden_when_values_cannot_be_masked(tmp_path):
    Path(tmp_path, ".env").write_text('TOKEN="first line\nsecond"\n')
    out = []

    class Out:
        write = out.append

        def flush(self):
            pass
    code, tail = hold.execute(". ./.env; echo $TOKEN; exit 4", str(tmp_path), Out())
    assert code == 4 and tail == hold.HIDDEN and "first" not in "".join(out)


def test_a_prompt_without_a_newline_is_shown_but_a_split_value_is_not(tmp_path):
    Path(tmp_path, ".env").write_text("TOKEN=supersecret123\n")
    seen = []

    class Out:
        def write(self, text):
            seen.append((time.monotonic(), text))

        def flush(self):
            pass
    start = time.monotonic()
    code, tail = hold.execute(
        "printf 'Password: '; sleep 1.5; echo ok; printf 'key=superse'; sleep 1.2; echo cret123", str(tmp_path), Out())
    assert code == 0 and seen[0][1] == "Password: " and seen[0][0] - start < 1.4
    text = "".join(t for _, t in seen)
    assert "superse" not in text + tail and "key=***" in text


def test_the_model_is_told_what_really_happened(off, monkeypatch, inline):
    note = lambda text: relayhold.take(off, "X", text)[1]  # noqa: E731
    safe = held(off, "git push origin main")
    dangerous = held(off, "rm -rf junk")
    spare = held(off, "rm -rf spare")
    recoverable_(monkeypatch)
    started = note(f"{safe} 실행")
    assert f"{safe}: 실행을 시작했습니다" in started and "아직 실행하지 않았습니다" not in started
    recoverable_(monkeypatch, False)
    waiting = note(f"{dangerous} 실행")
    assert f"{dangerous}: 아직 실행하지 않았습니다" in waiting and f"`{dangerous} 실행`을 한 번 더" in waiting
    assert "10분 안에" in waiting and "다른 글이 와도" in waiting and "확인창은 없습니다" in waiting and "시작했습니다" not in waiting
    dropped = note(f"{spare} 버리기")
    assert f"{spare}: 버렸습니다" in dropped and "실행을 시작" not in dropped
    assert "처리하지 못했습니다" in note("h9999 실행")
    mixed = note(f"{dangerous} 실행, {spare} 실행")
    assert f"- {dangerous}: 실행을 시작했습니다" in mixed
    assert "직접 실행하지 마세요" in started and "화면에 보여 줬습니다" not in started


def test_the_second_confirmation_says_other_messages_do_not_matter(off, monkeypatch, inline):
    hid = held(off, "rm -rf junk")
    first = say(off, monkeypatch, f"{hid} 실행")["systemMessage"]
    assert "처음부터" not in first and "10분 안에" in first


@pytest.mark.parametrize("text,want", [
    ("h0002 실행.", [("h0002", "실행")]), ("h0002 실행!", [("h0002", "실행")]), ("h0002 실행。", [("h0002", "실행")]),
    ("h0002 실행~", [("h0002", "실행")]), ("  h0002 실행 . ", [("h0002", "실행")]),
    ("h0002 실행. , h0001 버리기.", [("h0002", "실행"), ("h0001", "버리기")]),
    ("h0002 실행.\nh0001 실행!", [("h0002", "실행"), ("h0001", "실행")]), ("보류.", "list"),
])
def test_trailing_marks_are_ignored(text, want):
    assert relayhold.parse(text) == want and relay.is_answer(text)


@pytest.mark.parametrize("text", ["h0002 실행해줘", "h0002 실행?", "h0002 실행 ㅇㅇ", "h0002 실행.그리고"])
def test_other_trailing_text_is_not_an_answer(text):
    assert relayhold.parse(text) is None and not relay.is_answer(text)


def test_an_answer_with_a_period_keeps_the_first_confirmation(off, monkeypatch, inline):
    hid = held(off, "rm -rf junk")
    Path(off.project.root, "junk").mkdir()
    say(off, monkeypatch, f"{hid} 실행")
    say(off, monkeypatch, f"{hid} 실행.")
    finish(off, inline)
    assert state(off, hid) == "done"
