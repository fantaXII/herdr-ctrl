"""The third rules for pushes and deployments (docs/hctrl_nonstop.md §3.6): the agent's permission and what the user does
with a hold decide, not how the user's words read. Only what cannot be undone stays held, whatever the permission."""
import time
from dataclasses import replace
from pathlib import Path

import pytest
from test_relay import say
from test_relayhold import finish, held, inline, off, state  # noqa: F401 - fixtures

from herdr_ctl import explicit, hold, relayhold, safety

RELEASE = 'yarn release-it minor --ci 2>&1 | tail -60; echo "EXIT=${PIPESTATUS[0]}"'
TODAYS = [
    RELEASE,
    'git branch --show-current && git log --oneline -1 && yarn release-it minor --ci 2>&1 | tail -80; echo "EXIT=${PIPESTATUS[0]}"',
    'git push origin main 2>&1; echo "push-exit=$?"',
]
UNDOABLE = [
    "gh release delete v2.37.0 --yes", "git push origin --delete v2.37.0", "git push origin :v2.37.0",
    "rm -f /tmp/outside-the-work-folder/file", "git push -f origin main", "git push --force-with-lease origin main",
    "git reset --hard HEAD~1", "git clean -fd", "git branch -D unmerged-branch",
    "git push origin $BRANCH",  # may be a forced push: not told
]


def scope(ctx, agent="x1", permission=None):
    member = ctx.cfg.member(agent)
    if permission:
        member.permission = permission
    # the tab's policy denies `git push` outright (that stays held, stated or not): the rules here are about the rest
    return replace(explicit.scope_for(ctx, ctx.cfg.tab("X"), member, str(ctx.project.root)), deny=())


def verdict(ctx, command, agent="x1", permission=None):
    return safety.judge(command, scope(ctx, agent, permission))


def held_kind(ctx, command, agent="x1"):
    return verdict(ctx, command, agent).kind == safety.HOLD


def hold_it(ctx, command, agent="x1"):
    """What the hook does with a held command: it goes on the list with its category."""
    sc = scope(ctx, agent)
    v = safety.judge(command, sc)
    assert v.kind == safety.HOLD
    explicit.conclude(ctx, ctx.cfg.tab("X"), ctx.cfg.member(agent), v, command, str(ctx.project.root), sc)
    return hold.items(ctx.project, "X", hold.UNRESOLVED)[-1]["id"]


@pytest.mark.parametrize("command", TODAYS)
def test_a_bypass_agent_pushes_and_releases_without_a_hold(off, command):
    assert held_kind(off, command)  # without the permission it is held, as before
    assert verdict(off, command, permission="bypass").kind not in (safety.HOLD, safety.REFUSE)


@pytest.mark.parametrize("command", UNDOABLE)
def test_what_cannot_be_undone_is_held_even_with_bypass(off, command):
    assert verdict(off, command, permission="bypass").kind == safety.HOLD


@pytest.mark.parametrize("command", ["gh release delete v2.37.0 --yes", "git push origin --delete v2.37.0",
                                     "rm -f /tmp/outside-the-work-folder/file"])
def test_those_need_the_answer_twice_even_for_bypass(off, command):
    from herdr_ctl.orchestrator import Actor  # noqa: F401
    item = hold.load(off.project, held(off, command))
    off.cfg.member("x1").permission = "bypass"
    assert relayhold._dangerous(off, item, [])


def test_one_answer_lets_a_push_or_release_run_and_opens_two_hours_in_the_tab(off, monkeypatch, inline):
    hid = hold_it(off, "yarn release-it minor --ci")
    assert hold.load(off.project, hid)["category"] == "deploy"
    assert held_kind(off, "npm publish") and held_kind(off, "git push origin main")
    assert "시작했습니다" in say(off, monkeypatch, f"{hid} 실행")["systemMessage"] and len(inline) == 1  # one answer
    assert not held_kind(off, "npm publish") and not held_kind(off, "git push origin main")  # a deployment allows a push
    assert not held_kind(off, RELEASE, agent="x2")  # the whole tab
    assert held_kind(off, "git push -f origin main") and held_kind(off, "gh release delete v1 --yes")
    real = time.time
    monkeypatch.setattr(explicit.time, "time", lambda: real() + explicit.GRANT_S + 5)
    assert held_kind(off, "npm publish") and held_kind(off, "git push origin main")


def test_a_push_answer_does_not_open_deployments(off, monkeypatch, inline):
    hid = hold_it(off, "git push origin main")
    assert hold.load(off.project, hid)["category"] == "push"
    say(off, monkeypatch, f"{hid} 실행")
    assert not held_kind(off, "git push origin main") and held_kind(off, "npm publish")


def test_the_grant_belongs_to_its_tab_and_follows_a_rename(off, tmp_path):
    explicit.grant(off.project, "X", explicit.DEPLOY)
    assert explicit.granted(off.project, "X", "push") and explicit.granted(off.project, "X", "deploy")
    assert not explicit.granted(off.project, "Y", "push")
    explicit.rename_tab(off.project, "X", "Z", {})
    assert explicit.granted(off.project, "Z", "deploy") and not explicit.granted(off.project, "X", "deploy")
    explicit.remove_tab(off.project, "Z")
    assert not explicit.granted(off.project, "Z", "deploy")


def test_a_dangerous_answer_does_not_open_anything(off, monkeypatch, inline):
    Path(off.project.root, "junk").mkdir()
    hid = held(off, "rm -rf junk")
    say(off, monkeypatch, f"{hid} 실행")
    say(off, monkeypatch, f"{hid} 실행")
    assert held_kind(off, "npm publish") and held_kind(off, "git push origin main")


def test_the_two_answers_of_an_undoable_command_may_have_a_message_between(off, monkeypatch, inline):
    Path(off.project.root, "junk").mkdir()
    hid = held(off, "rm -rf junk")
    assert "한 번 더" in say(off, monkeypatch, f"{hid} 실행.")["systemMessage"]
    say(off, monkeypatch, "진행중이야?")
    say(off, monkeypatch, "[hctrl] 알림")
    assert "시작했습니다" in say(off, monkeypatch, f"{hid} 실행.")["systemMessage"]
    finish(off, inline)
    assert state(off, hid) == "done" and not Path(off.project.root, "junk").exists()
