"""`hctrl init`: interactive config.yaml generation (followed by an automatic check)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import yaml

from . import loopgen
from .config import (DEFAULT_AGENT_NAMES, DEFAULT_ROLES, DEFAULT_SHELL_NAME, NAME_RE, TAB_RE, check_data,
                     format_issues, next_tab_id, set_new_tab_permissions, str_keys, unique_name)
from .herdr import AGENT_KINDS
from .project import Project, ensure_gitignore

Ask = Callable[[str], str]


def _q(ask: Ask, prompt: str, default: str = "", validate: Callable[[str], str | None] | None = None) -> str:
    while True:
        shown = f"{prompt} [{default}] > " if default else f"{prompt} > "
        ans = ask(shown).strip() or default
        err = validate(ans) if validate else None
        if not err:
            return ans
        print(f"  ✘ {err}")


def _yes(ask: Ask, prompt: str, default: bool = True) -> bool:
    ans = ask(f"{prompt} [{'Y/n' if default else 'y/N'}] > ").strip().lower()
    return default if not ans else ans.startswith("y")


def _kind_model(ask: Ask, prompt: str, default: str) -> tuple[str, str | None]:
    def v(ans):
        kind = ans.split("/", 1)[0].strip()
        return None if kind in AGENT_KINDS else f"지원 kind: {', '.join(AGENT_KINDS)}"
    ans = _q(ask, f"{prompt} (종류/모델, 예: claude/sonnet, opencode/anthropic/claude-sonnet-5-5)", default, v)
    kind, _, model = ans.partition("/")
    return kind.strip(), (model.strip() or None)


def ask_tab(ask: Ask, existing: set[str], used_names: set[str], default: str | None = None) -> tuple[str, dict]:
    taken = {e.lower() for e in existing}

    def valid(a: str) -> bool:
        return bool(TAB_RE.match(a)) and a.lower() not in taken and a != "_hc"
    if not (default and valid(default)):
        default = next_tab_id(existing)
    name = _q(ask, "탭 이름", default,
              lambda a: None if valid(a) else "영문 또는 숫자로 시작, 영문/숫자/_- (기존 탭과 중복 불가, 대소문자 무시)")
    tab: dict = {}
    if _yes(ask, "orchestrator(지휘 LLM)를 둘까요?", True):
        kind, model = _kind_model(ask, "  orchestrator", "claude/opus")
        orch: dict = {"kind": kind}
        if model:
            orch["model"] = model
        goal = _q(ask, "  프로젝트 목표 한 줄 (선택)")
        if goal:
            orch["goal"] = goal
        tab["orchestrator"] = orch
        tab["role_update"] = _q(ask, "  orchestrator의 역할 변경 정책 (confirm/auto/off)", "confirm",
                                lambda a: None if a in ("confirm", "auto", "off") else "confirm/auto/off")
        mode = _q(ask, "  무인 모드: 작업 agent의 질문/승인에 orchestrator가 답함 (off/questions/approve)", "off",
                  lambda a: None if a in ("off", "questions", "approve") else "off/questions/approve")
        if mode != "off":
            tab["unattended"] = mode
    else:
        tab["orchestrator"] = "none"
    n = int(_q(ask, "작업 agent 수", "2", lambda a: None if a.isdigit() and 0 <= int(a) <= 8 else "0~8"))
    agents = {}
    for i in range(1, n + 1):
        slot = min(i - 1, len(DEFAULT_ROLES) - 1)
        default_name = unique_name(DEFAULT_AGENT_NAMES[slot], used_names)  # coder, tester, ... (coder2 if taken)
        aname = _q(ask, f"  agent {i} 이름", default_name,
                   lambda a: None if NAME_RE.match(a) and a not in used_names else "소문자 시작, 중복 불가")
        used_names.add(aname)
        kind, model = _kind_model(ask, f"  {aname}", "claude/sonnet" if i % 2 else "opencode")
        role = _q(ask, f"  {aname} 역할 한 줄", DEFAULT_ROLES[slot])
        a: dict = {"kind": kind}
        if model:
            a["model"] = model
        a["role"] = role
        agents[aname] = a
    tab["agents"] = agents
    test = None
    if _yes(ask, "빌드/테스트용 쉘 창을 추가할까요?", True):
        sname = _q(ask, "  쉘 이름", unique_name(DEFAULT_SHELL_NAME, used_names),
                   lambda a: None if NAME_RE.match(a) and a not in used_names else "소문자 시작, 중복 불가")
        used_names.add(sname)
        test = _q(ask, "  테스트 명령 (비우면 tester가 판정)")
        tab["shells"] = {sname: {}}
    set_new_tab_permissions(tab)
    tab["_test"] = (list(tab.get("shells", {}) or [None])[0], test)
    return name, tab


def default_flow(tab_name: str, tab: dict, flows: dict | None = None) -> dict | None:
    """The loop flow a new tab starts with. With a test command and a shell the command judges and a FAIL goes back to
    the first agent; else the last agent judges and a FAIL goes back to the one before it. None: nothing to loop."""
    agents = list(tab["agents"])
    shell, test = tab["_test"]
    if shell and test and agents:
        order, judge, back = [*agents, shell], shell, agents[0]
    elif len(agents) > 1:
        order, judge, back, test = agents, agents[-1], agents[-2], None
    else:
        return None
    data = {**build_config("session", {tab_name: tab}, {}), "flows": flows or {}}
    name, flow = loopgen.build_flow(data, tab_name, order, judge, back, run=test)
    if isinstance(tab.get("orchestrator"), dict):  # it reviews what the loop changed, as the last step
        flow = loopgen.set_orch_review({**data, "flows": {**data.get("flows", {}), name: flow}}, name, True)
    return {name: flow}


def build_config(session: str, tabs: dict[str, dict], flows: dict) -> dict:
    clean_tabs = {}
    for name, t in tabs.items():
        clean_tabs[name] = {k: v for k, v in t.items() if not k.startswith("_")}
    data = {"session": session, "tabs": clean_tabs}
    if flows:
        data["flows"] = flows
    return data


HEADER = """# herdr_ctl 설정 (hctrl init 또는 hctrl ui가 생성). 수정하면 다음 hctrl 명령 실행 시 자동 검사됩니다.
# 상세 역할: .herdr-flow/roles/<agent>.md (hctrl role <agent> --edit)
"""


def write_config(project: Project, data: dict) -> Path:
    project.ensure_dirs()
    text = HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120)
    project.config_path.write_text(text)
    ensure_gitignore(project.root)
    return project.config_path


def run_init(project: Project, ask: Ask = input, add_tab: str | None = None, which=None) -> bool:
    """Interactive init. Returns True when the written config has no errors."""
    existing: dict = {}
    if project.config_path.exists():
        try:
            existing = str_keys(yaml.safe_load(project.config_path.read_text())) or {}
            if not isinstance(existing, dict):
                raise ValueError("최상위가 객체가 아닙니다")
            for key in ("tabs", "flows"):
                if not isinstance(existing.get(key) or {}, dict):
                    raise ValueError(f"'{key}'가 객체가 아닙니다")
        except (yaml.YAMLError, ValueError) as e:
            existing = {}
            if add_tab is not None:
                print(f"✘ {project.config_path}를 읽을 수 없습니다: {e}\n  파일을 고친 뒤(hctrl check) 다시 실행하세요")
                return False
        if add_tab is None and not _yes(ask, f"{project.config_path}가 이미 있습니다. 덮어쓸까요?", False):
            return False
    if add_tab is not None and existing:
        session = existing.get("session") or project.name
        tabs = dict(existing.get("tabs") or {})
        flows = dict(existing.get("flows") or {})
    else:
        session = _q(ask, "세션(프로젝트) 이름", project.name,
                     lambda a: None if re.match(r"^[A-Za-z0-9_.-]+$", a) else "영문/숫자/._-")
        tabs, flows = {}, {}
    def used_names() -> set[str]:
        return {n for t in tabs.values() if isinstance(t, dict)
                for n in list(t.get("agents") or {}) + list(t.get("shells") or {})}

    new_flows: dict[str, list[str]] = {}  # tabs created in this session -> flows generated for them

    def add_one(default: str | None, flow_prompt: str) -> None:
        name, tab = ask_tab(ask, set(tabs), used_names(), default)
        new_flows[name] = []
        gen = default_flow(name, tab, flows)
        if gen and _yes(ask, flow_prompt, True):
            flows.update(gen)
            new_flows[name] = list(gen)
        tabs[name] = tab

    first_default = add_tab or None
    while True:
        add_one(first_default, "기본 loop flow(통과할 때까지 반복)를 만들까요?")
        first_default = None
        if add_tab is not None or not _yes(ask, "탭을 더 추가할까요?", False):
            break
    while True:
        data = build_config(session, tabs, flows)
        if add_tab is not None and existing.get("deploy_commands"):
            data["deploy_commands"] = existing["deploy_commands"]
        kw = {"which": which} if which else {}
        cfg, issues = check_data(data, root=project.root, **kw)
        write_config(project, data)
        print(f"✔ {project.config_path} 생성")
        print("검사 중... " + format_issues(issues).splitlines()[-1])
        errors = [i for i in issues if i.level == "error"]
        for i in issues:
            print("  " + str(i))
        if not errors:
            for tab_name, made in new_flows.items():
                for fname in made:
                    print(f"loop '{fname}' 실행: {loopgen.task_file(tab_name)}에 목표와 `## 완료 기준`을 쓴 뒤 hctrl loop {tab_name}")
            return True

        def owner(i) -> str | None:
            # the new tab an error belongs to (its tab section or one of its generated flows)
            parts = i.path.split(".")
            if parts[0] == "tabs" and len(parts) > 1 and parts[1] in new_flows:
                return parts[1]
            if parts[0] == "flows" and len(parts) > 1:
                return next((t for t, fl in new_flows.items() if parts[1].split("[")[0] in fl), None)
            return None
        bad_tabs = {owner(i) for i in errors} - {None}
        if not bad_tabs:
            print("  ✘ 새로 입력한 탭 밖의 오류입니다. config.yaml을 직접 고친 뒤 hctrl check로 확인하세요")
            return False
        if not _yes(ask, "오류가 있는 탭을 다시 입력할까요?", True):
            return False
        for bt in sorted(bad_tabs):
            del tabs[bt]
            for fname in new_flows.pop(bt):
                flows.pop(fname, None)
            print(f"--- 탭 {bt} 다시 입력 ---")
            add_one(bt, "기본 loop flow를 만들까요?")


def run_init_template(project: Project, name: str, ask: Ask = input, which=None) -> bool:
    """`hctrl init --template <name>`: a new config.yaml with the template's tab (tab id = template
    name), its flows and its role details. Nothing to ask except overwriting an existing config."""
    from . import roles, templates
    try:
        t = templates.load(name, project=project)
    except templates.TemplateError as e:
        print(f"✘ {e}")
        return False
    if project.config_path.exists() and \
            not _yes(ask, f"{project.config_path}가 이미 있습니다. 템플릿으로 덮어쓸까요?", False):
        return False
    tab_id = name[:25].rstrip("-_")  # tab ids: 25 chars (TAB_RE); template names start with a letter
    tab, flows, texts = templates.instantiate(t, tab_id)
    session = re.sub(r"[^A-Za-z0-9_.-]", "-", project.name) or "project"
    data = build_config(session, {tab_id: tab}, flows)
    kw = {"which": which} if which else {}
    _, issues = check_data(data, root=project.root, **kw)
    write_config(project, data)
    members = ([f"{tab_id.lower()}-orch"] if isinstance(tab.get("orchestrator"), dict) else []) \
        + list(tab.get("agents") or {}) + list(tab.get("shells") or {})
    print(f"✔ {project.config_path} 생성 (템플릿 {name}: {', '.join(members)})")
    made = [m for m, text in texts.items() if roles.write_role_text(project, m, text, reason=f"템플릿 {name}")]
    if made:
        print(f"✔ 역할 상세 {len(made)}개 생성 ({project.roles_dir})")
    print("검사 중... " + format_issues(issues).splitlines()[-1])
    for i in issues:
        print("  " + str(i))
    return not any(i.level == "error" for i in issues)
