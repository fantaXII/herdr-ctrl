"""Settings page (ui_page.html): duration boxes are a number + a unit select, stored as "10m" (never a bare number = seconds)."""
import json
import re

import pytest

from herdr_ctl import unattended
from herdr_ctl.config import check_data
from test_tpl_edit_ui import SRC, needs_node, node, piece

JS_BASE = "".join(piece(n) for n in ("policySeconds", "DUR_UNITS", "DUR_RANGE", "durHuman", "durParts", "durText", "durError"))


def js(expr):
    return node(JS_BASE + f"console.log(JSON.stringify({expr}));")


SMH = '["s","m","h"]'


@needs_node
@pytest.mark.parametrize("value,unit_list,dflt,want", [
    (600, SMH, "m", {"n": "10", "unit": "m"}),
    (90, SMH, "m", {"n": "90", "unit": "s"}),
    (3600, SMH, "m", {"n": "1", "unit": "h"}),
    ("2h", SMH, "m", {"n": "2", "unit": "h"}),
    ("90s", SMH, "m", {"n": "90", "unit": "s"}),
    ("30m", SMH, "m", {"n": "30", "unit": "m"}),
    ("1800s", SMH, "m", {"n": "30", "unit": "m"}),
    (60, SMH, "s", {"n": "1", "unit": "m"}),
    (None, SMH, "s", {"n": "", "unit": "s"}),
    ("", SMH, "m", {"n": "", "unit": "m"}),
    (0, SMH, "m", {"n": "0", "unit": "m"}),
    ("abc", SMH, "m", {"n": "abc", "unit": "m"}),
    (90, '["m","h"]', "m", {"n": "1.5", "unit": "m"}),  # a box without seconds: the next smaller unit it has
    (5400, '["m","h"]', "m", {"n": "90", "unit": "m"}),
    (7200, '["m","h"]', "m", {"n": "2", "unit": "h"}),
])
def test_stored_value_to_box(value, unit_list, dflt, want):
    assert js(f"durParts({json.dumps(value)}, {unit_list}, {json.dumps(dflt)})") == want


@needs_node
@pytest.mark.parametrize("n,unit,want", [("10", "m", "10m"), ("90", "s", "90s"), ("2", "h", "2h"), (" 7 ", "m", "7m"),
                                         ("", "m", None), ("  ", "h", None), ("0", "s", "0s")])
def test_box_to_stored_text(n, unit, want):
    assert js(f"durText({json.dumps(n)}, {json.dumps(unit)}) ?? null") == want


@needs_node
def test_a_bare_number_is_never_stored():
    for n in ("10", "1", "600"):
        for u in "smh":
            assert re.fullmatch(r"\d+[smh]", js(f"durText({json.dumps(n)}, {json.dumps(u)})"))


@needs_node
@pytest.mark.parametrize("n,unit,key,bad", [
    ("", "m", "answer_timeout", False),
    ("10", "m", "answer_timeout", False), ("9", "s", "answer_timeout", True), ("10", "s", "answer_timeout", False),
    ("60", "m", "answer_timeout", False), ("61", "m", "answer_timeout", True), ("2", "h", "answer_timeout", True),
    ("59", "s", "answer_work_timeout", True), ("1", "m", "answer_work_timeout", False), ("6", "h", "answer_work_timeout", False),
    ("361", "m", "answer_work_timeout", True), ("7", "h", "stall_notice", True), ("0", "m", "stall_notice", True),
    ("1", "m", "flood_window", False), ("24", "h", "flood_window", False), ("25", "h", "flood_window", True),
    ("9", "s", "llm_retry_interval", True), ("60", "s", "llm_retry_interval", False), ("1", "h", "llm_retry_interval", False),
    ("1", "m", "auto_for", False), ("24", "h", "auto_for", False), ("25", "h", "auto_for", True), ("0", "m", "auto_for", True),
    ("1.5", "m", "stall_notice", True), ("-5", "m", "stall_notice", True), ("1e2", "s", "answer_timeout", True),
])
def test_out_of_range_is_flagged(n, unit, key, bad):
    msg = js(f"durError({json.dumps(n)}, {json.dumps(unit)}, DUR_RANGE[{json.dumps(key)}])")
    assert bool(msg) == bad, (n, unit, key, msg)
    if bad and n.isdigit():
        assert msg.startswith("⚠ ") and "사이로 입력하세요" in msg


@needs_node
def test_range_message_names_the_range():
    assert js('durError("0", "m", DUR_RANGE.stall_notice)') == "⚠ 1분~6시간 사이로 입력하세요"
    assert js('durError("0", "s", DUR_RANGE.answer_timeout)') == "⚠ 10초~1시간 사이로 입력하세요"
    assert js('durError("0", "m", DUR_RANGE.auto_for)') == "⚠ 1분~24시간 사이로 입력하세요"


# --- the page's ranges are config.py's ranges (the server stays the judge)
POLICY_PATH = {"answer_timeout": lambda v: {"answer_timeout": v}, "answer_work_timeout": lambda v: {"answer_work_timeout": v},
               "flood_window": lambda v: {"flood_guard": {"window": v}}, "llm_retry_interval": lambda v: {"llm_retry_interval": v},
               "stall_notice": lambda v: {"stall_notice": v}}


def server_accepts(key, seconds):
    data = {"session": "s", "tabs": {"T": {"orchestrator": {"kind": "claude"}, "agents": {"a": {"kind": "claude"}},
                                           "unattended_policy": POLICY_PATH[key](f"{seconds}s")}}}
    _, issues = check_data(data, which=lambda k: "/bin/x")
    return not [i for i in issues if i.level == "error" and "unattended_policy" in i.path]


@needs_node
@pytest.mark.parametrize("key", sorted(POLICY_PATH))
def test_page_ranges_equal_config_py(key):
    lo, hi = js(f"DUR_RANGE[{json.dumps(key)}]")
    assert server_accepts(key, lo) and server_accepts(key, hi)
    assert not server_accepts(key, lo - 1) and not server_accepts(key, hi + 1)


@needs_node
def test_auto_for_range_equals_the_cli_limit():
    lo, hi = js("DUR_RANGE.auto_for")
    assert hi == unattended.MAX_INTERVAL_S and lo == 60
    assert "not 60 <= for_s <= MAX_INTERVAL_S" in re.sub(r"\s+", " ", open(unattended.__file__).read()) or "60 <= for_s <= MAX_INTERVAL_S" in open(unattended.__file__).read()


# --- the box itself, on a small fake DOM
FAKE = r'''
class El { constructor(tag, props, kids) { this.tag = tag; this.props = props || {}; this.kids = kids; this.l = {}; this.value = this.props.value ?? "";
  this.textContent = kids.filter((k) => typeof k === "string").join(""); const cls = new Set((this.props.class || "").split(" ").filter(Boolean)); this.cls = cls;
  this.classList = { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)) }; }
  addEventListener(t, f) { this.l[t] = f; } fire(t) { this.l[t](); } }
function h(tag, props, ...kids) { return new El(tag, props, kids.flat()); }
const S = {};
'''


def box(value, units, dflt, key, extra=""):
    return node(piece("policySeconds") + piece("DUR_UNITS") + piece("DUR_RANGE") + piece("durHuman") + piece("durParts") + piece("durText")
                + piece("durError") + piece("durField") + FAKE + f"""
const got = []; const lives = [];
const w = durField({{ key: "k", label: "L", value: {json.dumps(value)}, units: {units}, dflt: "{dflt}", range: DUR_RANGE.{key}, placeholder: "10",
  commit: (v) => got.push(v ?? null), live: (v, e) => lives.push([v ?? null, e]) }});
const [num, sel, err] = w.kids;
const out = (x) => ({{ ...x, bad: w.cls.has("bad"), err: err.textContent, got: [...got], lives: [...lives], num: num.value, unit: sel.value }});
{extra}
""")


@needs_node
def test_box_shows_the_stored_value_and_flags_a_bad_one():
    r = box(600, SMH, "m", "answer_timeout", "console.log(JSON.stringify(out({})));")
    assert (r["num"], r["bad"], r["err"]) == ("10", False, "")
    r = box("2h", SMH, "m", "answer_timeout", "console.log(JSON.stringify(out({})));")  # 2h is out of 10초~1시간
    assert r["num"] == "2" and r["bad"] and "10초~1시간" in r["err"]


@needs_node
def test_typing_updates_the_warning_and_change_stores_text():
    extra = """num.value = "5"; sel.value = "s"; num.fire("input"); const a = out({});
    num.value = "5"; sel.value = "m"; num.fire("input"); const b = out({});
    num.fire("change"); const c = out({}); console.log(JSON.stringify({a, b, c}));"""
    r = box(None, SMH, "m", "answer_timeout", extra)
    assert r["a"]["bad"] and "10초~1시간" in r["a"]["err"]
    assert not r["b"]["bad"] and r["b"]["err"] == ""
    assert r["c"]["got"] == ["5m"]


@needs_node
def test_empty_box_removes_the_key_and_unit_change_commits_only_with_a_number():
    extra = """num.value = ""; num.fire("change"); sel.value = "h"; sel.fire("change"); const a = out({});
    num.value = "2"; sel.value = "h"; sel.fire("change"); console.log(JSON.stringify({a, b: out({})}));"""
    r = box(600, SMH, "m", "answer_timeout", extra)
    assert r["a"]["got"] == [None]  # emptied: no key; the unit change alone stored nothing
    assert r["b"]["got"] == [None, "2h"]


@needs_node
def test_out_of_range_text_is_still_handed_on_so_the_check_blocks_saving():
    extra = """num.value = "90"; sel.value = "m"; num.fire("input"); num.fire("change"); console.log(JSON.stringify(out({})));"""
    r = box(None, SMH, "m", "answer_timeout", extra)
    assert r["got"] == ["90m"] and r["bad"]  # config.py flags it (error) -> the page offers 임시 저장 instead of 저장


@needs_node
def test_empty_custom_time_reports_nothing_and_unit_choice_is_remembered_when_empty():
    extra = """sel.value = "h"; sel.fire("change"); console.log(JSON.stringify({s: S.durUnit, lives}));"""
    r = box(None, '["m","h"]', "m", "auto_for", extra)
    assert r["s"] == {"k": "h"} and r["lives"][0] == [None, ""]


def test_page_no_longer_has_the_free_text_duration_boxes():
    assert "policyDuration(e.target.value)" not in SRC
    for key in ("answer_timeout", "answer_work_timeout", "flood_window", "llm_retry_interval", "stall_notice", "auto_for"):
        assert f"DUR_RANGE.{key}" in SRC, key
    assert "예: 90m, 12h" not in SRC
