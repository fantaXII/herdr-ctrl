"""Unattended mode shown where the user looks: the orchestrator tab's herdr title, `hctrl status`, notifications."""
import json
import time

import pytest
import yaml

from herdr_ctl import cli
from herdr_ctl import unattended as ua
from herdr_ctl.herdr import HerdrError
from herdr_ctl.up import pull_titles, strip_tag, sync_mode_titles, sync_titles, up, status
from conftest import make_ctx


def labels(h):
    return {t["label"] for t in h.tab_list()}


def title_of(ctx, tab):
    return (yaml.safe_load(ctx.project.config_path.read_text())["tabs"][tab] or {}).get("title")


def tab_x(ctx):
    return ctx.cfg.tab("X")


def on(ctx, mode="approve", **kw):
    return ua.auto_on(ctx, tab_x(ctx), "user", mode, **({"for_text": "1h"} if not kw else kw))


def test_tag_follows_auto_on_and_off_on_the_orchestrator_tab_only(ctx):
    up(ctx, start_watch=False)
    assert labels(ctx.h) == {"_hc", "X", "X-build", "Y"}
    on(ctx, "approve")
    assert labels(ctx.h) == {"_hc", "X [무인 approve]", "X-build", "Y"}  # -build and the other tab are untouched
    on(ctx, "answer")
    assert "X [무인 answer]" in labels(ctx.h) and "X [무인 approve]" not in labels(ctx.h)
    assert "62" not in "".join(labels(ctx.h))  # no remaining time in the title: it would change all the time
    ua.auto_off(ctx, tab_x(ctx), "user", "사용자")
    assert labels(ctx.h) == {"_hc", "X", "X-build", "Y"}


def test_interval_that_ends_by_itself_is_noticed_by_the_watch_tick(ctx):
    from herdr_ctl.watch import watch_loop
    up(ctx, start_watch=False)
    on(ctx, "approve")
    st = ua.read_mode(ctx.project, "X")
    st["until"] = time.time() - 1
    ua.write_json(ua.mode_path(ctx.project, "X"), st)
    assert "X [무인 approve]" in labels(ctx.h)  # nobody has looked yet
    ctx.h.notifications.clear()
    # the loop reloads config/state itself; `progress` interval 0 so the very first tick samples + syncs
    import os
    os.environ["HC_PROGRESS_S"] = "0"
    try:
        watch_loop(ctx.project, ctx.h, interval=0.01, iterations=1)
    finally:
        del os.environ["HC_PROGRESS_S"]
    assert labels(ctx.h) == {"_hc", "X", "X-build", "Y"}
    assert any("X 무인 모드 꺼짐 (시간 기준 종료)" in t for t, _ in ctx.h.notifications)


def test_flood_guard_and_count_budget_endings_drop_the_tag_too(ctx):
    up(ctx, start_watch=False)
    ua.auto_on(ctx, tab_x(ctx), "user", "approve", answers=1)
    assert "X [무인 approve]" in labels(ctx.h)
    ua.note_use(ctx, tab_x(ctx), "answers")  # budget used: closes at the next look
    sync_mode_titles(ctx)
    assert "X" in labels(ctx.h) and not [l for l in labels(ctx.h) if "무인" in l]


def test_the_tag_never_enters_the_config_title_or_the_applied_titles(ctx):
    up(ctx, start_watch=False)
    on(ctx, "approve")
    assert pull_titles(ctx) == []  # the live label differs from the title only by the tag
    assert title_of(ctx, "X") is None
    from herdr_ctl.up import applied_titles
    assert "무인" not in json.dumps(applied_titles(ctx.project), ensure_ascii=False)
    up(make_ctx(ctx.project, ctx.h), start_watch=False)  # a later `hctrl up` keeps one tag, no duplicates
    assert [l for l in labels(ctx.h) if "무인" in l] == ["X [무인 approve]"]
    sync_titles(make_ctx(ctx.project, ctx.h))
    assert [l for l in labels(ctx.h) if "무인" in l] == ["X [무인 approve]"]


@pytest.mark.parametrize("typed", ["로그인", "로그인 [무인 approve]", "로그인 [무인 answer] [무인 approve]"])
def test_a_title_typed_in_herdr_is_kept_without_a_duplicated_tag(ctx, typed):
    up(ctx, start_watch=False)
    on(ctx, "approve")
    ctx.h.tab_rename(ctx.state["tabs"]["X"]["tab_id"], typed)
    assert pull_titles(ctx, rename_rest=True)
    assert title_of(ctx, "X") == "로그인"
    c2 = make_ctx(ctx.project, ctx.h)
    sync_mode_titles(c2)
    assert sorted(l for l in labels(ctx.h) if "로그인" in l) == ["로그인 [무인 approve]", "로그인-build"]
    sync_mode_titles(c2)
    assert "로그인 [무인 approve]" in labels(ctx.h)  # idempotent


def test_strip_tag():
    assert strip_tag("dev-team3 [무인 approve]") == "dev-team3" and strip_tag("a [무인 answer] ") == "a"
    assert strip_tag("[무인] 작업") == "[무인] 작업" and strip_tag("무인 approve") == "무인 approve"


def test_a_missing_tab_or_unusable_herdr_is_silent(ctx):
    up(ctx, start_watch=False)
    on(ctx, "approve")

    def boom(*a, **k):
        raise HerdrError("down", "no herdr")
    ctx.h.tab_list = boom
    assert sync_mode_titles(ctx) == []
    ctx.h.tab_list = type(ctx.h).tab_list.__get__(ctx.h)
    ctx.h.tabs.pop(ctx.state["tabs"]["X"]["tab_id"])  # the tab is closed
    assert sync_mode_titles(ctx) == []
    # auto on/off themselves never fail because of the display
    ctx.h.tab_list = boom
    ctx.h.notify = boom
    ua.auto_off(ctx, tab_x(ctx), "user", "사용자")
    on(ctx, "approve")


def test_status_line_shows_remaining_time_or_counts_and_nothing_when_off(ctx):
    up(ctx, start_watch=False)
    head = lambda: [l for l in status(ctx) if l.startswith("[X")]
    assert head() == ["[X]", "[X-build]"]
    ua.auto_on(ctx, tab_x(ctx), "user", "approve", for_text="42m")
    assert head()[0] in ("[X] 무인 approve · 남은 42분", "[X] 무인 approve · 남은 41분") and head()[1] == "[X-build]"
    ua.auto_on(ctx, tab_x(ctx), "user", "answer", answers=12, steps=8)
    assert head()[0] == "[X] 무인 answer · 남은 답변 12 · 지시 8"
    ua.auto_on(ctx, tab_x(ctx), "user", "approve", answers=5)
    assert head()[0] == "[X] 무인 approve · 남은 답변 5"
    ua.auto_off(ctx, tab_x(ctx), "user", "사용자")
    assert head() == ["[X]", "[X-build]"]


def test_human_span():
    assert [ua.human_span(s) for s in (30, 60, 2520, 3600, 5400, 21600)] == ["30초", "1분", "42분", "1시간", "1시간 30분", "6시간"]


def test_notifications_on_and_off(ctx):
    up(ctx, start_watch=False)
    ctx.h.notifications.clear()
    on(ctx, "approve")
    assert ctx.h.notifications[-1][0] == "hctrl: X 무인 모드 켜짐 (approve, 1시간)"
    ua.auto_on(ctx, tab_x(ctx), "user", "answer", answers=50, steps=40)
    assert ctx.h.notifications[-1][0] == "hctrl: X 무인 모드 켜짐 (answer, 답변 50회 · 지시 40회)"
    ctx.h.notifications.clear()
    ua.auto_off(ctx, tab_x(ctx), "user", "사용자")
    title, body = ctx.h.notifications[-1]
    assert title == "hctrl: X 무인 모드 꺼짐 (사용자가 껐습니다)" and "요약: hctrl auto off" in body


def test_cli_auto_on_off_changes_the_title_and_ui_does_too(ctx, monkeypatch):
    up(ctx, start_watch=False)
    monkeypatch.setattr(cli, "make_herdr", lambda session: ctx.h)
    assert cli.main(["--project", str(ctx.project.root), "auto", "on", "approve", "--for", "2h"]) == 0
    assert "X [무인 approve]" in labels(ctx.h)
    assert cli.main(["--project", str(ctx.project.root), "auto", "off"]) == 0
    assert "X" in labels(ctx.h) and not [l for l in labels(ctx.h) if "무인" in l]
