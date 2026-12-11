"""Making a loop flow from three answers: the order of work, who judges, and whom a FAIL goes back to.

Pure: reads config data, writes nothing. `hctrl loop add`, `hctrl init` and the settings page use the same rules. The
step prompts are a fixed frame filled with the agent's name and role and the tab's task.md; the result file and the
verdict line are not asked for here, hctrl appends those to every instruction itself.
"""
from __future__ import annotations

import re

from .config import DEFAULT_ROUNDS, check_data, fail_target, orch_name

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
ADD_HINT = "없는 멤버는 만들지 않습니다. 사용자에게 추가할지 먼저 물어본 뒤, 설정 화면(hctrl ui)에서 추가하고 다시 실행하세요"


class LoopError(ValueError):
    pass


def task_file(tab_id: str) -> str:
    return f".herdr-flow/work/{tab_id}/task.md"


def flow_name(data: dict, tab_id: str, wanted: str | None = None) -> str:
    """`wanted`, or `<tab>-loop` (numbered when taken). Names that differ only in case count as taken."""
    taken = {str(n).lower() for n in (data.get("flows") or {})}
    if wanted:
        if not NAME_RE.match(wanted):
            raise LoopError("flow 이름: 영문 또는 숫자로 시작, 영문/숫자/_- 64자 이하")
        if wanted.lower() in taken:
            raise LoopError(f"flow '{wanted}'이 이미 있습니다. 다른 이름을 쓰세요")
        return wanted
    base = f"{tab_id.lower()}-loop"
    name, n = base, 1
    while name in taken:
        n += 1
        name = f"{base}-{n}"
    return name


def build_flow(data: dict, tab_id: str, steps: list[str], judge: str, fail_to: str, run: str | None = None,
               rounds: int | None = None, name: str | None = None,
               roles: dict[str, str] | None = None) -> tuple[str, dict]:
    """(flow name, flow data) for config.yaml. `steps`: member names in the order they work. `judge`: an agent in it,
    or a shell (then `run` is its command; added at the end when the order does not name it). `roles` overrides the
    one-line roles of the config. LoopError with a message for a person."""
    tab = (data.get("tabs") or {}).get(tab_id)
    if not isinstance(tab, dict):
        raise LoopError(f"탭 '{tab_id}'이 설정에 없습니다")
    agents = {str(k): v for k, v in (tab.get("agents") or {}).items()}
    shells = [str(k) for k in (tab.get("shells") or {})]
    steps = [s for s in steps if s]
    if not steps:
        raise LoopError("일하는 순서가 비어 있습니다")
    orch = orch_name(tab_id)
    if isinstance(tab.get("orchestrator"), dict) and orch in [*steps, judge, fail_to]:
        raise LoopError(f"orchestrator({orch})는 loop 단계에 넣을 수 없습니다")
    missing = [n for n in dict.fromkeys([*steps, judge, fail_to]) if n not in agents and n not in shells]
    if missing:
        raise LoopError(f"탭 '{tab_id}'에 없는 멤버: {', '.join(missing)} (agent: {', '.join(agents) or '-'}, "
                        f"쉘: {', '.join(shells) or '-'}). {ADD_HINT}")
    run = (run or "").strip() or None
    if judge in shells:
        if not run:
            raise LoopError(f"판정자 '{judge}'는 쉘이라 실행할 테스트 명령이 필요합니다 (--run)")
        if judge not in steps:
            steps = [*steps, judge]
    elif run:
        raise LoopError("테스트 명령(--run)은 판정자가 쉘일 때만 씁니다")
    elif judge not in steps:
        raise LoopError(f"판정자 '{judge}'가 일하는 순서에 없습니다")
    at = len(steps) - 1 - steps[::-1].index(judge)  # an agent working twice judges the last time
    extra = [s for i, s in enumerate(steps) if s in shells and i != at]
    if extra:
        raise LoopError(f"쉘('{extra[0]}')은 합격 판정자로만 넣을 수 있습니다")
    if fail_to not in agents:
        raise LoopError("불합격이면 돌려보낼 곳은 agent여야 합니다")
    back = fail_target([s if s in agents else None for s in steps], at, fail_to)
    if back is None:
        raise LoopError(f"판정 단계보다 앞에 '{fail_to}'의 단계가 없습니다")
    name = flow_name(data, tab_id, name)
    out = []
    for i, who in enumerate(steps):
        if who in shells:
            out.append({"shell": who, "run": run, "fail_to": fail_to})
            continue
        spec = agents[who] if isinstance(agents[who], dict) else {}
        step = {"agent": who, "prompt": _prompt(task_file(tab_id), who, (roles or {}).get(who) or spec.get("role"),
                                                first=i == 0, judge=i == at, back=i == back)}
        if i == at:
            step["fail_to"] = fail_to
        out.append(step)
    flow = {"tab": tab_id, **({} if rounds is None else {"rounds": rounds}), "steps": out}
    _, issues = check_data({**data, "flows": {**(data.get("flows") or {}), name: flow}}, which=lambda _kind: "found")
    errors = [i for i in issues if i.level == "error" and i.path.startswith(f"flows.{name}")]
    if errors:
        raise LoopError("; ".join(f"{i.path}: {i.message}" for i in errors))
    return name, flow


def _prompt(task: str, agent: str, role, first: bool, judge: bool, back: bool) -> str:
    role = " ".join(str(role or "").split())
    who = f"{agent}(역할: {role})로서 " if role else f"{agent}로서 "
    if judge:
        text = (f"{who}{task} 의 완료 기준으로 판정해줘. 이전 단계 결과({{prev}})를 참고하되 결과물을 직접 확인하고, "
                "새로 생긴 실패나 문제가 없고 완료 기준을 모두 채웠을 때만 PASS야. 확인한 것과 판정 이유를 남겨줘.")
    elif first:
        text = f"{who}{task} 를 읽고 맡은 일을 해줘. 한 일과 결과물의 위치를 남겨줘."
    else:
        text = f"{who}{task} 와 이전 단계 결과({{prev}})를 읽고 이어서 맡은 일을 해줘. 한 일과 결과물의 위치를 남겨줘."
    if back:
        text += " 실패나 지적이 함께 왔으면 원인을 먼저 고쳐줘 (테스트나 검토 기준을 약하게 고치지 말 것)."
    return text


def describe(name: str, flow: dict) -> list[str]:
    """The draft shown to a person before it is saved."""
    steps = flow["steps"]
    judge = next(s for s in steps if s.get("fail_to"))
    who = judge.get("agent") or judge.get("shell")
    return [f"flow: {name} (탭 {flow['tab']})",
            "  순서: " + " → ".join(s.get("agent") or s.get("shell") for s in steps),
            f"  합격 판정: {who}" + (f" (명령: {judge['run']})" if judge.get("run") else ""),
            f"  불합격이면: {judge['fail_to']}",
            f"  최대 회차: {flow.get('rounds', DEFAULT_ROUNDS)}"]
