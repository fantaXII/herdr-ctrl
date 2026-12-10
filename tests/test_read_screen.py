"""Reading a pane must not scroll it (docs: herdr scrolls an idle full-screen agent when asked for more than its viewport)."""
import pytest

from herdr_ctl import orchresume as O
from herdr_ctl.herdr import Herdr, HerdrError, read_screen
from herdr_ctl.runner import claude_scrolled_back

from test_orch_resume import ERR, ORCH, TAIL, audit_rows, lv, resumed, run, show  # noqa: F401  (lv is a fixture)


class Pane:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def pane_get(self, pane_id):
        if isinstance(self.rows, Exception):
            raise self.rows
        return {} if self.rows is None else {"scroll": {"viewport_rows": self.rows}}

    def pane_read(self, pane_id, lines=80, source="recent-unwrapped"):
        self.asked.append((lines, source))
        return ""


@pytest.mark.parametrize("rows, want, asked", [
    (37, 80, (37, "recent-unwrapped")),
    (17, 120, (17, "recent-unwrapped")),
    (120, 80, (80, "recent-unwrapped")),
    (None, 80, (30, "visible")),
    (0, 80, (30, "visible")),
    (HerdrError("cli_failed", "x"), 60, (30, "visible")),
])
def test_read_screen_never_asks_for_more_than_the_viewport(rows, want, asked):
    p = Pane(rows)
    read_screen(p, "w1:p1", want)
    assert p.asked == [asked]


def test_pane_get_asks_herdr(monkeypatch):
    h, seen = Herdr(), []
    monkeypatch.setattr(h, "call", lambda *a, **k: seen.append(a) or {"pane": {"scroll": {"viewport_rows": 5}}})
    assert h.pane_get("w1:p1")["scroll"]["viewport_rows"] == 5 and seen == [("pane", "get", "w1:p1")]


def scrolled(pill="Jump to bottom (ctrl+End) ↓", body=ERR):
    return body + f"\n  - 이전 대화 줄                    {pill}\n" + TAIL


@pytest.mark.parametrize("pill", ["Jump to bottom (ctrl+End) ↓", "Jump to bottom ↓", "Jump to bottom (click) ↓",
                                  "1 new message (ctrl+End) ↓", "3 new messages · fn+↓ to scroll", "Waiting for your answer ↓"])
def test_the_scrolled_pill_is_seen(pill):
    assert claude_scrolled_back(scrolled(pill))


@pytest.mark.parametrize("screen", [
    ERR + TAIL,
    "● 화면에 Jump to bottom 줄이 있으면 판정을 보류합니다." + TAIL,
    "● pill: Jump to bottom (ctrl+End) ↓\n  첫째\n  둘째\n  셋째" + TAIL,  # quoted higher up, not where the pill is drawn
])
def test_text_about_the_pill_is_not_the_pill(screen):
    assert not claude_scrolled_back(screen)


def test_nothing_is_judged_while_scrolled_up(lv):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, scrolled())
    run(lv, r, 100, 110, 120, 130)
    assert not resumed(lv) and not audit_rows(lv)


def test_a_wait_survives_a_look_further_up(lv):  # noqa: F811
    r = O.OrchResumer(lv.project, lv.h)
    show(lv, ERR + TAIL)
    run(lv, r, 100, 102)
    assert r.st[ORCH]["pending"]
    show(lv, scrolled(body="● 예전 답"))
    run(lv, r, 103, 120)
    assert r.st[ORCH]["pending"] and not resumed(lv) and not audit_rows(lv)  # neither "gone" nor "screen_changed"
    show(lv, ERR + TAIL)
    run(lv, r, 130)
    assert len(resumed(lv)) == 1


MARKED = ("∷ API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again in a moment. If it\n"
          "  persists, check your inference gateway (127.0.0.1:18765).\n\n✻ Worked for 2s · done 9:27 PM\n")


def test_the_marker_of_claude_2_1_337_counts():
    screen = "● pong\n\n❯ again\n" + MARKED + TAIL
    assert O.claude_screen_error(screen)[0] == "retry"


def test_the_monitor_reads_no_more_than_the_viewport(lv, monkeypatch):  # noqa: F811
    pane = lv.h.agents[ORCH].pane_id
    lv.h.panes[pane].viewport_rows = 17
    asked, real = [], lv.h.pane_read

    def pane_read(pane_id, lines=80, source="recent-unwrapped", ansi=False):
        if pane_id == pane and source != "visible":
            asked.append(lines)
        return real(pane_id, lines=lines, source=source, ansi=ansi)

    monkeypatch.setattr(lv.h, "pane_read", pane_read)
    show(lv, ERR + TAIL)
    run(lv, O.OrchResumer(lv.project, lv.h), 100, 102, 120)
    assert asked and set(asked) == {17} and len(resumed(lv)) == 1


def boxed(line):
    return "● 답\n\n" + "─" * 40 + "\n" + line + "\n" + "─" * 40 + "\n"


def test_the_cursor_on_a_dim_suggestion_is_no_draft():  # captured from claude 2.1.337 after an API error
    assert not O.input_has_text("claude", boxed("❯\xa0\x1b[0m\x1b[7mR\x1b[0m\x1b[2mesend your message to try again\x1b[0m"))


@pytest.mark.parametrize("line", [
    "❯\xa0Resend this\x1b[7m \x1b[0m",  # typed, cursor behind it
    "❯\xa0\x1b[7mf\x1b[0mix the test",  # typed, cursor moved to the start
    "❯\xa0/he\x1b[7ml\x1b[0m\x1b[2mp\x1b[0m",  # typed, with a dim completion behind the cursor
])
def test_typed_text_is_still_a_draft(line):
    assert O.input_has_text("claude", boxed(line))


def test_scrolled_up_holds_a_fallback_orchestrator_too(lv, monkeypatch):  # noqa: F811
    """The old error further up must not switch the model either."""
    r = O.OrchResumer(lv.project, lv.h)
    lv.cfg.tab("X").orchestrator.fallback_model = "haiku"
    handled = []
    monkeypatch.setattr(r.fb, "handle", lambda *a, **k: handled.append(a) or True)
    show(lv, scrolled())
    run(lv, r, 100, 110, 120)
    assert not handled and not resumed(lv)
    show(lv, ERR + TAIL)
    run(lv, r, 130)
    assert handled
