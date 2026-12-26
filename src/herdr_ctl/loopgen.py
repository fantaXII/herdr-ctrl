"""Making a loop flow from three answers: the order of work, who judges, and whom a FAIL goes back to.

Pure: reads config data, writes nothing. `hctrl loop add`, `hctrl init` and the settings page use the same rules. The
step prompts are a fixed frame filled with the agent's name and role and the tab's task.md; the result file and the
verdict line are not asked for here, hctrl appends those to every instruction itself.
"""
from __future__ import annotations

import copy
import re

from .config import DEFAULT_ROUNDS, check_data, fail_target, orch_name
from .templates import tab_flows

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
ADD_HINT = "없는 멤버는 만들지 않습니다. 사용자에게 추가할지 먼저 물어본 뒤, 설정 화면(hctrl ui)에서 추가하고 다시 실행하세요"


# the body of a generated prompt after "<agent>로서 ", with {task} the tab's task.md. set_test_command turns one into
# the other when a command takes over the verdict, and back.
JUDGE_BODY = ("{task} 의 완료 기준으로 판정해줘. 이전 단계 결과({prev})를 참고하되 결과물을 직접 확인하고, "
              "새로 생긴 실패나 문제가 없고 완료 기준을 모두 채웠을 때만 PASS야. 확인한 것과 판정 이유를 남겨줘.")
WRITER_BODY = "{task} 와 이전 단계 결과({prev})를 읽고 결과를 확인할 테스트를 작성해줘. 작성한 테스트와 확인한 것을 남겨줘."
# the same pair for the built-in dev-team's tester, only swapped when the whole prompt is still that
# (writer, judge) of the built-in dev-team's tester, the current one first and the v1 one after it
DEV_TEAM_WRITER = ("{prev} 의 구현에 대한 테스트를 작성하고, 새 테스트와 기존 테스트를 모두 실행해줘. "
                   "실행한 명령, 통과/실패 수, 실패 로그 요약을 {out} 에 써줘")
DEV_TEAM_JUDGE = DEV_TEAM_WRITER + ". {task} 의 완료 기준을 채웠고 새로 생긴 실패가 없을 때만 PASS"
DEV_TEAM_PROMPTS = [
    (("{prev} 의 구현에 대해 {task} 의 테스트할 경우를 빠짐없이 테스트로 작성해줘 (기존 테스트를 약하게 고치지 말 것). "
      "작성한 테스트를 {out} 에 써줘"),
     ("{prev} 의 구현에 대해 {task} 의 테스트할 경우를 빠짐없이 테스트로 작성하고, 새 테스트와 기존 테스트를 모두 실행해줘. "
      "실행한 명령, 통과/실패 수, 실패 로그 요약을 {out} 에 써줘. 완료 기준을 하나씩 확인해 근거를 쓰고, 모두 채웠고 "
      "새로 생긴 실패가 없을 때만 PASS")),
    (DEV_TEAM_WRITER, DEV_TEAM_JUDGE),
]
ORCH_REVIEW_PROMPT = "{task} 의 완료 기준을 채웠는지, 구조·중복·빠진 예외, 범위 밖 변경, 약해진 테스트가 없는지 검토해줘"
REVIEW_ROUNDS = 5  # a loop that gets the orchestrator's review may run this many rounds unless it says otherwise


UNSAFE = "여기서 바꿀 수 없는 모양입니다. flow 화면의 단계에서 직접 고치세요"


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
            raise LoopError(f"판정자 '{judge}'는 쉘이라 실행할 테스트 명령이 필요합니다")
        if judge not in steps:
            steps = [*steps, judge]
    elif run:
        raise LoopError("테스트 명령은 판정자가 쉘일 때만 씁니다")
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
    _check(data, name, flow)
    return name, flow


def _check(data: dict, name: str, flow: dict) -> None:
    _, issues = check_data({**data, "flows": {**(data.get("flows") or {}), name: flow}}, which=lambda _kind: "found")
    errors = [i for i in issues if i.level == "error" and (i.path == f"flows.{name}" or i.path.startswith(
        (f"flows.{name}.", f"flows.{name}[")))]
    if errors:
        raise LoopError("; ".join(f"{i.path}: {i.message}" for i in errors))


def _flow_of(data: dict, name: str) -> tuple[dict, str]:
    """(a copy of flow `name`, the id of its tab). LoopError when it cannot be read or belongs to no one tab."""
    original = (data.get("flows") or {}).get(name)
    if not isinstance(original, dict) or not isinstance(original.get("steps"), list) \
            or not all(isinstance(s, dict) for s in original["steps"]):
        raise LoopError(f"flow '{name}'을 읽을 수 없습니다")
    tabs = [str(t) for t, spec in (data.get("tabs") or {}).items() if isinstance(spec, dict) and name in tab_flows(data, t)]
    if len(tabs) != 1:
        raise LoopError(f"flow '{name}'이 어느 탭의 것인지 알 수 없습니다. {UNSAFE}")
    return copy.deepcopy(original), tabs[0]


def review_at(steps: list, tab_id: str) -> int | None:
    """Index of the orchestrator's review step: the last step, the tab's orchestrator with a `fail_to`."""
    last = steps[-1] if steps else {}
    return len(steps) - 1 if last.get("agent") == orch_name(tab_id) and last.get("fail_to") else None


def _verdicts(steps: list, tab_id: str) -> list[int]:
    """Steps that judge, the orchestrator's review aside."""
    skip = review_at(steps, tab_id)
    return [i for i, s in enumerate(steps) if s.get("fail_to") and i != skip]


def _pair(steps: list, judges: list[int]) -> bool:
    """A command and right after it an agent, both judging and sending a FAIL to the same agent."""
    if len(judges) != 2 or judges[1] != judges[0] + 1:
        return False
    first, second = steps[judges[0]], steps[judges[1]]
    return first.get("shell") is not None and second.get("agent") and first["fail_to"] == second["fail_to"]


def set_orch_review(data: dict, name: str, on: bool) -> dict:
    """The loop flow `name` with or without the tab's orchestrator reviewing as its last step (a new flow dict)."""
    flow, tab_id = _flow_of(data, name)
    steps = flow["steps"]
    at = review_at(steps, tab_id)
    if on:
        if not isinstance((data.get("tabs") or {})[tab_id].get("orchestrator"), dict):
            raise LoopError(f"탭 '{tab_id}'에는 orchestrator가 없습니다")
        if at is not None:
            return flow
        judges = [s for s in steps if s.get("fail_to")]
        if not judges:
            raise LoopError(f"flow '{name}'은 loop flow가 아닙니다 (판정 단계가 없음)")
        steps.append({"agent": orch_name(tab_id), "fail_to": judges[-1]["fail_to"],
                      "prompt": ORCH_REVIEW_PROMPT.replace("{task}", task_file(tab_id))})
        if "rounds" not in flow:
            flow = {**{k: v for k, v in flow.items() if k != "steps"}, "rounds": REVIEW_ROUNDS, "steps": steps}
    elif at is None:
        return flow
    else:
        if not _verdicts(steps, tab_id):
            raise LoopError("검토를 빼면 판정 단계가 없습니다")
        del steps[at]
    _check(data, name, flow)
    return flow


def keep_default(data: dict, name: str) -> bool:
    """Whether registering a test command leaves the judging agent's verdict in place when the user did not say: in a
    loop with the orchestrator's review, an agent whose prompt we cannot turn into a test writer's one keeps judging."""
    flow, tab_id = _flow_of(data, name)
    steps, task = flow["steps"], task_file(tab_id)
    judges = _verdicts(steps, tab_id)
    if review_at(steps, tab_id) is None or not judges or steps[judges[0]].get("shell") is not None:
        return False
    prompt = steps[judges[0]].get("prompt")
    return _as_writer(prompt, task) == prompt


def set_test_command(data: dict, name: str, command: str, keep: bool | None = None) -> dict:
    """The loop flow `name` with `command` as its verdict (a new flow dict; `data` is not changed).

    An agent that judged: with `keep` the command judges before it and it goes on judging; without, it now writes the
    tests and the command's verdict follows it (`keep` None: keep_default). A command that judged gets the new command;
    an empty command takes the command out, and the agent after it (or else before it) judges. Only a loop with one
    verdict (the orchestrator's review aside, or a command and agent pair) whose return step stays the same: LoopError
    otherwise."""
    flow, tab_id = _flow_of(data, name)
    steps = flow["steps"]
    judges = _verdicts(steps, tab_id)
    pair = _pair(steps, judges)
    if len(judges) != 1 and not pair:
        raise LoopError(f"판정이 한 곳인 loop만 바꿀 수 있습니다 (orchestrator 검토는 세지 않음). {UNSAFE}")

    def target(items: list, at: int, back: str):
        j = fail_target([s.get("agent") for s in items], at, back)
        return None if j is None else items[j]

    at, task = judges[0], task_file(tab_id)
    judge, command = steps[at], (command or "").strip()
    back = judge["fail_to"]
    returns_to = target(steps, at, back)
    if returns_to is None:
        raise LoopError(UNSAFE)
    if judge.get("shell") is not None:
        if command:
            judge["run"] = command
        elif pair:  # the agent after it judges already
            rest = steps[:at] + steps[at + 1:]
            if target(rest, at, back) is not returns_to:
                raise LoopError(UNSAFE)
            flow["steps"] = rest
        else:
            before = steps[at - 1] if at else {}
            rest = steps[:at] + steps[at + 1:]
            if not before.get("agent") or target(rest, at - 1, back) is not returns_to:
                raise LoopError(f"agent가 판정하려면 돌려받는 agent({back}) 뒤에 판정할 다른 agent 단계가 있어야 합니다. {UNSAFE}")
            before["fail_to"] = back
            if "prompt" in before:
                before["prompt"] = _as_judge(before["prompt"], task)
            flow["steps"] = rest
    elif command:
        shells = list(data["tabs"][tab_id].get("shells") or {})
        if not shells:
            raise LoopError(f"테스트 명령을 실행할 쉘 창이 없습니다. 탭 '{tab_id}'에 쉘 창을 먼저 추가하세요")
        shell = {"shell": str(shells[0]), "run": command, "fail_to": back}
        if keep_default(data, name) if keep is None else keep:
            flow["steps"] = [*steps[:at], shell, *steps[at:]]
            if target(flow["steps"], at, back) is not returns_to or target(flow["steps"], at + 1, back) is not returns_to:
                raise LoopError(UNSAFE)
        else:
            flow["steps"] = [*steps[:at + 1], shell, *steps[at + 1:]]
            if target(flow["steps"], at + 1, back) is not returns_to:
                raise LoopError(UNSAFE)
            del judge["fail_to"]
            if "prompt" in judge:
                judge["prompt"] = _as_writer(judge["prompt"], task)
    _check(data, name, flow)
    return flow


def _as_writer(prompt, task: str):
    if not isinstance(prompt, str):
        return prompt
    for writer, judge in DEV_TEAM_PROMPTS:
        if prompt == judge.replace("{task}", task):
            return writer.replace("{task}", task)
    return prompt.replace(JUDGE_BODY.replace("{task}", task), WRITER_BODY.replace("{task}", task))


def _as_judge(prompt, task: str):
    if not isinstance(prompt, str):
        return prompt
    for writer, judge in DEV_TEAM_PROMPTS:
        if prompt == writer.replace("{task}", task):
            return judge.replace("{task}", task)
    return prompt.replace(WRITER_BODY.replace("{task}", task), JUDGE_BODY.replace("{task}", task))


def _prompt(task: str, agent: str, role, first: bool, judge: bool, back: bool) -> str:
    role = " ".join(str(role or "").split())
    who = f"{agent}(역할: {role})로서 " if role else f"{agent}로서 "
    if judge:
        text = who + JUDGE_BODY.replace("{task}", task)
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
    lines = [f"flow: {name} (탭 {flow['tab']})",
             "  순서: " + " → ".join(s.get("agent") or s.get("shell") for s in steps),
             f"  합격 판정: {who}" + (f" (명령: {judge['run']})" if judge.get("run") else ""),
             f"  불합격이면: {judge['fail_to']}",
             f"  최대 회차: {flow.get('rounds', DEFAULT_ROUNDS)}"]
    if review_at(steps, str(flow["tab"])) is not None:
        lines.insert(-1, f"  마지막 검토: {steps[-1]['agent']} (orchestrator가 변경을 읽고 판정)")
    return lines
