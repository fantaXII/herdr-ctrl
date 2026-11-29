"""Template overwrite confirm: tplDiff in ui_page.html (pure function, run with node)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).parent.parent / "src" / "herdr_ctl" / "ui_page.html"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node가 없습니다")


def diff(old, new):
    m = re.search(r"^function tplDiff\(.*?^}\n", PAGE.read_text(), re.S | re.M)
    assert m, "tplDiff not found"
    js = m.group(0) + f"console.log(JSON.stringify(tplDiff({json.dumps(old)}, {json.dumps(new)})));"
    return json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)


def tpl(agents=None, shells=(), orch=True, flows=None, roles=None, description=""):
    tab = {"agents": agents or {}, "shells": {n: {} for n in shells}}
    if orch:
        tab["orchestrator"] = {"kind": "claude", "goal": "g"}
    return {"tab": tab, "flows": flows or {}, "roles": roles or {}, "description": description}


def texts(items):
    return [f"{i['sym']} {i['text']}" for i in items]


def test_no_change():
    a = tpl({"coder": {"kind": "claude", "model": "opus", "role": "구현"}}, flows={"f": {"steps": [{"agent": "coder"}]}})
    assert diff(a, a) == [{"group": "", "sym": "=", "text": "구성 변화 없음", "warn": False}]


def test_member_added_and_removed():
    old = tpl({"coder": {"kind": "claude", "role": "r"}})
    new = tpl({"tester": {"kind": "opencode", "model": "m1", "role": "r"}}, shells=["build"])
    t = texts(diff(old, new))
    assert "+ ● tester · opencode/m1" in t and "+ ■ build · 쉘" in t and "− ● coder · claude" in t


def test_model_and_role_line_change():
    old = tpl({"coder": {"kind": "claude", "model": "sonnet", "role": "구현"}}, roles={"coder": 3})
    new = tpl({"coder": {"kind": "claude", "model": "opus", "role": "구현+테스트"}}, roles={"coder": 5})
    t = texts(diff(old, new))
    assert "~ ● coder: claude/sonnet → claude/opus" in t
    assert '~ ● coder 역할 한 줄: "구현" → "구현+테스트"' in t
    assert "~ ● coder: 변경됨 (3줄 → 5줄)" in t


def test_flow_changes_and_shell_steps_warn():
    old = tpl(flows={"a": {"steps": [{"agent": "x"}]}, "gone": {"steps": [{"agent": "x"}]}})
    new = tpl(flows={"a": {"steps": [{"agent": "x"}, {"shell": "sh", "run": "ls"}]},
                     "b": {"steps": [{"shell": "sh", "run": "ls"}]}})
    items = diff(old, new)
    t = texts(items)
    assert "~ a: 1 → 2단계" in t and "+ b · 1단계" in t and "− gone · 1단계" in t
    warns = [i["text"] for i in items if i["warn"]]
    assert len(warns) == 2 and all("⚠ shell" in w for w in warns)


def test_description_change():
    assert texts(diff(tpl(description="a"), tpl(description="b"))) == ['~ "a" → "b"']


def test_orchestrator_added_and_removed():
    with_orch, without = tpl(), tpl(orch=False)
    assert "+ ◆ orchestrator · claude" in texts(diff(without, with_orch))
    assert "− ◆ orchestrator · claude" in texts(diff(with_orch, without))


def test_orchestrator_goal_and_role_detail_change():
    old, new = tpl(roles={"@orch": 2}), tpl(roles={"@orch": 4})
    new["tab"]["orchestrator"]["goal"] = "h"
    t = texts(diff(old, new))
    assert '~ ◆ orchestrator 역할 한 줄: "g" → "h"' in t
    assert "~ ◆ orchestrator: 변경됨 (2줄 → 4줄)" in t


def test_shell_member_replaced():
    t = texts(diff(tpl(shells=["build"]), tpl(shells=["lint"])))
    assert "+ ■ lint · 쉘" in t and "− ■ build · 쉘" in t


def test_shell_step_count_unchanged_does_not_warn():
    old = tpl(flows={"a": {"steps": [{"shell": "sh", "run": "ls"}]}})
    new = tpl(flows={"a": {"steps": [{"shell": "sh", "run": "pwd"}]}})
    items = diff(old, new)
    assert texts(items) == ["= 구성 변화 없음"] and not any(i["warn"] for i in items)


def test_removed_flow_with_shell_does_not_warn():
    old = tpl(flows={"a": {"steps": [{"shell": "sh", "run": "ls"}]}})
    items = diff(old, tpl())
    assert texts(items) == ["− a · 1단계"] and not any(i["warn"] for i in items)


def test_old_template_without_roles_flows_description():
    old = {"tab": {"agents": {"coder": {"kind": "claude", "role": "r"}}}}  # no roles / flows / description keys
    new = tpl({"coder": {"kind": "claude", "role": "r"}}, roles={"coder": 3})
    t = texts(diff(old, new))
    assert "~ ● coder: 변경됨 (0줄 → 3줄)" in t
    assert "+ ◆ orchestrator · claude" in t
    assert not any("설명" in i["group"] for i in diff(old, new))


def test_role_text_is_compared_by_content():
    a = tpl({"coder": {"kind": "claude", "role": "r"}}, roles={"coder": "# 역할: r\n\n하나\n둘\n"})
    same = tpl({"coder": {"kind": "claude", "role": "r"}}, roles={"coder": "# 역할: r\n\n하나\n둘\n\n"})
    assert diff(a, same)[0]["sym"] == "="  # trailing blank lines do not count
    other = tpl({"coder": {"kind": "claude", "role": "r"}}, roles={"coder": "# 역할: r\n\n하나\n셋\n"})
    assert texts(diff(a, other)) == ["~ ● coder: 변경됨 (2줄 → 2줄, 내용만 다름)"]
    longer = tpl({"coder": {"kind": "claude", "role": "r"}}, roles={"coder": "# 역할: r\n\n하나\n둘\n셋\n"})
    assert texts(diff(a, longer)) == ["~ ● coder: 변경됨 (2줄 → 3줄)"]
    assert texts(diff(tpl({"coder": {"kind": "claude", "role": "r"}}), a)) == ["~ ● coder: 변경됨 (0줄 → 2줄)"]  # none → text


def test_role_numbers_still_compare_as_line_counts():
    a = tpl({"coder": {"kind": "claude", "role": "r"}}, roles={"coder": 2})
    assert diff(a, a)[0]["sym"] == "="
    assert texts(diff(a, tpl({"coder": {"kind": "claude", "role": "r"}}, roles={"coder": "# 역할: r\n\n하나\n둘\n"}))) == ["= 구성 변화 없음"]  # 2 lines each
