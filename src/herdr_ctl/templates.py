"""Team templates: one tab (its members, flows and role details) kept outside every project.

Saved from a project's saved config.yaml + role files, loaded into any project (settings UI) or used
to start a new one (`hctrl init --template`). A template is a copy: editing it later never changes
tabs already made from it.

File: config_home()/templates/<name>.yaml (user templates)
  version, name, description, saved_at, source: {project, tab}
  tab:    the tab's settings without project-bound keys (cwd, title, worktree, shell cwd, role_file)
  flows:  the tab's flows; `tab: "@tab"` marks a flow that was pinned to the tab
  roles:  {member: role file text}; the orchestrator is "@orch" (its name follows the tab id)

Three scopes: user (above), project (<project>/.herdr-flow/templates/<name>.yaml, can be committed and
shared with the team) and builtin. The same name in several scopes resolves user > project > builtin;
list_templates() returns all of them with `shadowed_by` set on the hidden ones.

Built-in templates ship inside the package (builtin_templates/*.yaml, read-only, readable from
hctrl.pyz too). A user template with the same name shadows the built-in one; deleting it brings
the built-in back.
"""
from __future__ import annotations

import copy
import re
import subprocess
import time
from importlib import resources
from pathlib import Path

import yaml

from .config import set_new_tab_permissions, str_keys
from .project import Project, config_home

VERSION = 1
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
ORCH = "@orch"
TAB_MARK = "@tab"
ORCH_STEP = "@orch"  # a step of the tab's orchestrator: its name follows the tab id
DROP_TAB_KEYS = ("cwd", "title", "worktree")


class TemplateError(ValueError):
    pass


def templates_dir() -> Path:
    return config_home() / "templates"


def builtin_dir():
    return resources.files("herdr_ctl") / "builtin_templates"


def _builtin_file(name: str):
    f = builtin_dir() / f"{name}.yaml"
    return f if f.is_file() else None


def builtin_names() -> list[str]:
    try:
        return sorted(f.name[:-5] for f in builtin_dir().iterdir() if f.name.endswith(".yaml"))
    except (FileNotFoundError, NotADirectoryError):
        return []


SCOPES = ("user", "project", "builtin")  # resolution order
WRITABLE = ("user", "project")
MAX_IMPORT = 1 << 20
SHARE_HINT = ("팀과 공유하려면 .gitignore의 '.herdr-flow/' 줄을 '.herdr-flow/*'로 바꾸고 "
              "'!.herdr-flow/templates/' 줄을 추가하세요 (그대로 '.herdr-flow/'면 예외가 먹지 않습니다)")


def project_dir(project: Project) -> Path:
    return project.flow_dir / "templates"


def _check_name(name) -> None:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise TemplateError("템플릿 이름: 영문 소문자로 시작, 소문자/숫자/_- 40자 이하")


def _check_scope(scope, writable: bool = False) -> str:
    if scope not in (WRITABLE if writable else SCOPES):
        raise TemplateError(f"범위(scope)는 {' | '.join(WRITABLE if writable else SCOPES)} 중 하나여야 합니다")
    return scope


def path_for(name: str, scope: str = "user", project: Project | None = None) -> Path:
    _check_name(name)
    if scope == "project":
        if project is None:
            raise TemplateError("project 범위 템플릿은 프로젝트가 필요합니다")
        return project_dir(project) / f"{name}.yaml"
    _check_scope(scope, writable=True)
    return templates_dir() / f"{name}.yaml"


def _file(name: str, scope: str, project: Project | None):
    """The template file of one scope (None when absent or the scope is unavailable)."""
    if scope == "builtin":
        return _builtin_file(name)
    if scope == "project" and project is None:
        return None
    p = path_for(name, scope, project)
    return p if p.exists() else None


def scopes_of(name: str, project: Project | None = None) -> list[str]:
    """Scopes that hold `name`, in priority order."""
    _check_name(name)
    return [sc for sc in SCOPES if _file(name, sc, project) is not None]


def git_ignored(project: Project, path: Path) -> bool | None:
    """True/False from `git check-ignore`; None when git or the repository is missing."""
    try:
        r = subprocess.run(["git", "-C", str(project.root), "check-ignore", "-q", str(path)], capture_output=True)
    except (FileNotFoundError, OSError):
        return None
    return {0: True, 1: False}.get(r.returncode)


def share_status(project: Project, path: Path) -> dict:
    """{git_ignored: True, hint} when a project template would not be committed (nothing without git)."""
    ign = git_ignored(project, path)
    if ign is None:
        return {}
    return {"git_ignored": ign, **({"hint": SHARE_HINT} if ign else {})}


def tab_flows(data: dict, tab_id: str) -> list[str]:
    """Flows that belong to a tab: pinned to it (`tab:`), or untabbed with every step on its members
    (the same rule as the settings UI's tab copy)."""
    t = (data.get("tabs") or {}).get(tab_id) or {}
    mine = set(t.get("agents") or {}) | set(t.get("shells") or {})
    if isinstance(t.get("orchestrator"), dict):
        mine.add(f"{tab_id.lower()}-orch")
    out = []
    for fname, f in (data.get("flows") or {}).items():
        if not isinstance(f, dict):
            continue
        if f.get("tab"):
            if isinstance(f["tab"], str) and f["tab"].lower() == tab_id.lower():  # as config.py resolves it
                out.append(fname)
            continue
        steps = f.get("steps") if isinstance(f.get("steps"), list) else []
        if steps and all(isinstance(s, dict) and (s.get("agent") or s.get("shell")) in mine for s in steps):
            out.append(fname)
    return out


def work_path_fix(old: str, new: str):
    """text → the same with what names the tab `old` renamed to `new` (other values as they are): the team work folder
    `.herdr-flow/work/<old>/` and the commands that take the tab (`hctrl loop <old>`, `hctrl task <old>`). The trailing
    slash and the end of the name keep `dev` from matching `dev-team`. Saving templates and renaming tabs share it."""
    before, after = f".herdr-flow/work/{old}/", f".herdr-flow/work/{new}/"
    command = re.compile(rf"(hctrl (?:loop (?:add |review )?|task )(?:--tab )?){re.escape(old)}(?![\w-])")

    def fix(x):
        if not isinstance(x, str) or old == new:
            return x
        return command.sub(lambda m: m.group(1) + new, x.replace(before, after))
    return fix


def rename_refs(text: str, names: dict[str, str]) -> str:
    """`text` with the member and flow names in `names` renamed: whole names only, in one pass (ui_page renameRefs)."""
    keys = sorted((k for k, v in names.items() if k and v != k), key=len, reverse=True)
    if not keys:
        return text
    found = re.compile(rf"(^|[^A-Za-z0-9_-])({'|'.join(map(re.escape, keys))})(?![A-Za-z0-9_-])")
    return found.sub(lambda m: m.group(1) + names[m.group(2)], text)


def fix_flow_paths(flow, fix) -> list[tuple[int, str, str]]:
    """Apply `fix` to a flow's step prompts and commands in place. Returns (step index, key, new text) of the changed."""
    changed = []
    for i, st in enumerate((flow.get("steps") or []) if isinstance(flow, dict) else []):
        if isinstance(st, dict):
            for key in ("prompt", "run"):
                if key in st and fix(st[key]) != st[key]:
                    st[key] = fix(st[key])
                    changed.append((i, key, st[key]))
    return changed


def _move_work(content: dict, old: str, new: str) -> dict:
    """{tab, flows, roles} with the work folder of `old` renamed to `new`'s in step prompts, commands and role texts:
    a template names its own folder, instantiate() turns it into the new tab's."""
    if not old or not new or old == new:
        return content
    fix = work_path_fix(old, new)
    flows = copy.deepcopy(content["flows"])
    for f in flows.values():
        fix_flow_paths(f, fix)
    return {**content, "flows": flows, "roles": {k: fix(v) for k, v in content["roles"].items()}}


def _rename_step_agent(flow: dict, old: str, new: str) -> None:
    for st in flow.get("steps") or []:
        if isinstance(st, dict) and st.get("agent") == old:
            st["agent"] = new


def build(project: Project, tab_id: str, name: str | None = None) -> dict:
    """Template content from the project's SAVED config.yaml and role files. `name`: the template it is saved as,
    whose work folder replaces the tab's."""
    data = str_keys(yaml.safe_load(project.config_path.read_text())) if project.config_path.exists() else None
    if not isinstance(data, dict) or not isinstance((data.get("tabs") or {}).get(tab_id), dict):
        raise TemplateError(f"저장된 설정에 탭 '{tab_id}'이 없습니다 (먼저 저장하세요)")
    tab = copy.deepcopy(data["tabs"][tab_id])
    for k in DROP_TAB_KEYS:
        tab.pop(k, None)
    for spec in (tab.get("shells") or {}).values():
        if isinstance(spec, dict):
            spec.pop("cwd", None)
    for spec in (tab.get("agents") or {}).values():
        if isinstance(spec, dict):
            spec.pop("role_file", None)
    flows = {}
    for fname in tab_flows(data, tab_id):
        f = copy.deepcopy(data["flows"][fname])
        if f.get("tab"):
            f["tab"] = TAB_MARK
        if isinstance(tab.get("orchestrator"), dict):
            _rename_step_agent(f, f"{tab_id.lower()}-orch", ORCH_STEP)
        flows[fname] = f
    content = {"tab": tab, "flows": flows, "roles": _role_texts(project, data, tab_id)}
    return _move_work(content, tab_id, name) if name else content


def _role_texts(project: Project, data: dict, tab_id: str) -> dict[str, str]:
    """Role files of the tab's orchestrator and agents, read from the raw config (works even when the
    config has errors such as a missing opencode binary)."""
    t = data["tabs"][tab_id]
    files = {}
    if isinstance(t.get("orchestrator"), dict):
        files[ORCH] = project.roles_dir / f"{tab_id.lower()}-orch.md"
    root = project.root.resolve()
    for name, spec in (t.get("agents") or {}).items():
        rf = spec.get("role_file") if isinstance(spec, dict) else None
        f = (project.root / rf).resolve() if isinstance(rf, str) and rf else project.roles_dir / f"{name}.md"
        if f.is_relative_to(root):  # never read outside the project
            files[str(name)] = f
    out = {}
    for key, f in files.items():
        try:
            if f.is_file():
                out[key] = f.read_text()
        except OSError:
            continue
    return out


def save(name: str, content: dict, source: dict | None = None, overwrite: bool = False,
         description: str = "", scope: str = "user", project: Project | None = None) -> Path:
    """Save a user or project template. A built-in of the same name counts as a conflict (it would be
    shadowed) unless overwrite."""
    _check_scope(scope, writable=True)
    p = path_for(name, scope, project)
    if (p.exists() or _builtin_file(name)) and not overwrite:
        raise FileExistsError(name)
    doc = {"version": VERSION, "name": name, "description": str(description or "").strip()[:200],
           "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": source or {}, **content}
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120))
    tmp.replace(p)
    return p


def _parse_file(src, label: str) -> dict:
    try:
        doc = yaml.safe_load(src.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise TemplateError(f"템플릿 '{label}'을 읽을 수 없습니다: {e}") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("tab"), dict):
        raise TemplateError(f"템플릿 '{label}' 형식이 잘못되었습니다 (tab이 없음)")
    flows = doc.get("flows") or {}
    roles = doc.get("roles") or {}
    if not isinstance(flows, dict) or not isinstance(roles, dict) \
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in roles.items()):
        raise TemplateError(f"템플릿 '{label}' 형식이 잘못되었습니다 (flows/roles)")
    return doc


def load(name: str, builtin: bool | None = None, scope: str | None = None,
         project: Project | None = None) -> dict:
    """The template by priority user > project > builtin, or from one `scope`. (builtin=True/False is the
    older switch: True = built-in only, False = user only.)"""
    _check_name(name)
    if scope is None and builtin is True:
        scope = "builtin"
    elif scope is None and builtin is False:
        scope = "user"
    if scope is not None:
        _check_scope(scope)
    order = (scope,) if scope else SCOPES
    found = next((sc for sc in order if _file(name, sc, project) is not None), None)
    if found is None:
        names = ", ".join(dict.fromkeys(t["name"] for t in list_templates(project))) or "없음"
        where = f" ({scope} 범위)" if scope else ""
        raise TemplateError(f"템플릿 '{name}'이 없습니다{where}. 저장된 템플릿: {names}")
    doc = _parse_file(_file(name, found, project), name)
    higher = [sc for sc in SCOPES[:SCOPES.index(found)] if _file(name, sc, project) is not None]
    return {"name": name, "description": str(doc.get("description") or ""), "saved_at": doc.get("saved_at"),
            "version": doc.get("version"), "source": doc.get("source") or {}, "builtin": found == "builtin",
            "scope": found, "shadowed_by": higher[0] if higher else None,
            "overrides_builtin": found != "builtin" and _builtin_file(name) is not None,
            "tab": doc["tab"], "flows": doc.get("flows") or {}, "roles": doc.get("roles") or {}}


def summary(t: dict) -> dict:
    tab = t["tab"]
    return {"name": t["name"], "description": t.get("description") or "", "saved_at": t.get("saved_at"),
            "source": t.get("source") or {}, "builtin": bool(t.get("builtin")),
            "scope": t.get("scope") or ("builtin" if t.get("builtin") else "user"),
            "shadowed_by": t.get("shadowed_by"),
            "overrides_builtin": bool(t.get("overrides_builtin")),
            "orch": isinstance(tab.get("orchestrator"), dict),
            "agents": list(tab.get("agents") or {}), "shells": list(tab.get("shells") or {}),
            "flows": list(t.get("flows") or {}), "roles": list(t.get("roles") or {})}


def list_templates(project: Project | None = None) -> list[dict]:
    """Every template of every scope: user (newest first), project (newest first), then built-ins. An
    entry hidden by a higher scope has `shadowed_by` set to that scope."""
    out = []
    for scope in ("user", "project"):
        d = templates_dir() if scope == "user" else (project_dir(project) if project else None)
        mine = []
        for p in d.glob("*.yaml") if d is not None and d.exists() else []:
            if not NAME_RE.match(p.stem):
                continue
            try:
                mine.append(summary(load(p.stem, scope=scope, project=project)))
            except TemplateError:
                continue  # a broken or foreign file: not offered
        mine.sort(key=lambda t: str(t.get("saved_at") or ""), reverse=True)
        out += mine
    for name in builtin_names():
        try:
            out.append(summary(load(name, scope="builtin")))
        except TemplateError:
            continue
    return out


BUILTIN_RO = "기본 템플릿은 바꾸거나 지울 수 없습니다 (탭으로 추가해 고친 뒤 템플릿으로 저장하세요)"


def _resolve_writable(name: str, scope: str | None, project: Project | None) -> str:
    """The scope a delete/rename acts on: given, else the highest scope that holds the name."""
    _check_name(name)
    if scope == "builtin":
        raise TemplateError(BUILTIN_RO)
    if scope is not None:
        return _check_scope(scope, writable=True)
    for sc in WRITABLE:
        if _file(name, sc, project) is not None:
            return sc
    raise TemplateError(BUILTIN_RO if _builtin_file(name) else f"템플릿 '{name}'이 없습니다")


def delete(name: str, scope: str | None = None, project: Project | None = None) -> None:
    """Delete a user/project template (default: the highest scope holding it); one that shadowed a
    lower scope brings that one back."""
    sc = _resolve_writable(name, scope, project)
    p = path_for(name, sc, project)
    if not p.exists():
        raise TemplateError(f"템플릿 '{name}'이 {sc} 범위에 없습니다")
    p.unlink()


def rename(old: str, new: str, scope: str | None = None, project: Project | None = None) -> None:
    sc = _resolve_writable(old, scope, project)
    src, dst = path_for(old, sc, project), path_for(new, sc, project)
    if not src.exists():
        raise TemplateError(f"템플릿 '{old}'이 {sc} 범위에 없습니다")
    if dst.exists() or _builtin_file(new):
        raise TemplateError(f"템플릿 '{new}'이 이미 있습니다")
    doc = yaml.safe_load(src.read_text())
    doc.update(_move_work({"flows": doc.get("flows") or {}, "roles": doc.get("roles") or {}}, old, new))
    doc["name"] = new
    dst.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120))
    src.unlink()


def copy_template(name: str, from_scope: str, to_scope: str, new_name: str | None = None,
                  project: Project | None = None, overwrite: bool = False) -> Path:
    """Copy between user and project (no moving); a built-in can be copied to either. FileExistsError on
    a name clash in the target scope."""
    _check_scope(from_scope)
    _check_scope(to_scope, writable=True)
    if from_scope == to_scope:
        raise TemplateError("같은 범위로는 복사할 수 없습니다 (user ↔ project, builtin → user/project)")
    t = load(name, scope=from_scope, project=project)
    target = new_name or name
    _check_name(target)
    content = _move_work({"tab": t["tab"], "flows": t["flows"], "roles": t["roles"]}, name, target)
    return save(target, content, source=t["source"], overwrite=overwrite, description=t["description"],
                scope=to_scope, project=project)


# ------------------------------------------------------------ export / import
_STR_SKIP = {"saved_at", "exported_at", "version"}
SCAN_PATTERNS = (
    ("절대경로", re.compile(r"(?<![\w.~-])(?:/home/|/Users/|/root/|[A-Za-z]:\\)[^\s'\"`)\]]*")),
    ("토큰", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                      r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,})")),
    ("긴 hex 문자열", re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")),
    ("긴 base64 문자열", re.compile(r"(?<![A-Za-z0-9+/_-])(?=[A-Za-z0-9+/]*[A-Za-z])(?=[A-Za-z0-9+/]*\d)"
                               r"[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/])")),
    ("이메일", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
)


def _strings(t: dict):
    """(where, text) for every text a template carries: role details, flow steps, tab settings."""
    for k, v in (t.get("roles") or {}).items():
        yield f"역할 상세 '{k}'", v
    for fname, f in (t.get("flows") or {}).items():
        for i, st in enumerate((f or {}).get("steps") or [], 1) if isinstance(f, dict) else []:
            if isinstance(st, dict):
                for key in ("prompt", "run"):
                    if isinstance(st.get(key), str):
                        yield f"flow '{fname}' {i}단계 {key}", st[key]
    for sect in ("orchestrator",):
        o = (t.get("tab") or {}).get(sect)
        if isinstance(o, dict):
            for key, v in o.items():
                if isinstance(v, str):
                    yield f"orchestrator {key}", v
    for name, spec in ((t.get("tab") or {}).get("agents") or {}).items():
        if isinstance(spec, dict):
            for key in ("role", "args"):
                if isinstance(spec.get(key), str):
                    yield f"agent '{name}' {key}", spec[key]
    if isinstance(t.get("description"), str):
        yield "설명", t["description"]


def _mask(x: str) -> str:
    return x if len(x) <= 12 else x[:6] + "…" + x[-2:]


def scan(t: dict) -> list[str]:
    """Warnings for things a shared template should not carry: absolute paths, token-like strings, e-mail
    addresses. Only warns: the caller decides."""
    out, seen = [], set()
    for where, text in _strings(t):
        for label, rx in SCAN_PATTERNS:
            for m in rx.finditer(text):
                key = (where, label, m.group(0))
                if key in seen:
                    continue
                seen.add(key)
                out.append(f"{where}: {label} {_mask(m.group(0)) if label != '절대경로' else m.group(0)}")
    return out


def export_text(name: str, scope: str | None = None, project: Project | None = None) -> tuple[str, list[str]]:
    """(YAML text for sharing, scan warnings). `source` is dropped (it names the author's project/tab),
    `exported_at` added, `version` kept."""
    t = load(name, scope=scope, project=project)
    doc = {"version": t.get("version") or VERSION, "name": t["name"], "description": t["description"],
           "saved_at": t["saved_at"], "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "tab": t["tab"], "flows": t["flows"], "roles": t["roles"]}
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120), scan(t)


_MEMBER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def parse_import(text: str) -> dict:
    """Validate shared template text (safe_load only, size limit, shape). The checked document, never
    stored here. TemplateError (Korean) on anything wrong."""
    if not isinstance(text, str) or not text.strip():
        raise TemplateError("가져올 내용이 비어 있습니다")
    if len(text.encode("utf-8")) > MAX_IMPORT:
        raise TemplateError(f"파일이 너무 큽니다 (최대 {MAX_IMPORT // 1024} KB)")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise TemplateError(f"YAML을 읽을 수 없습니다: {e}") from e
    if not isinstance(doc, dict):
        raise TemplateError("템플릿 형식이 잘못되었습니다 (최상위가 객체가 아님)")
    tab = doc.get("tab")
    if not isinstance(tab, dict):
        raise TemplateError("템플릿 형식이 잘못되었습니다 (tab이 없음)")
    for sect in ("agents", "shells"):
        members = tab.get(sect) or {}
        if not isinstance(members, dict) or not all(isinstance(k, str) and _MEMBER_RE.match(k)
                                                    and isinstance(v, (dict, type(None)))
                                                    for k, v in members.items()):
            raise TemplateError(f"템플릿 형식이 잘못되었습니다 (tab.{sect}: 이름은 소문자로 시작하는 영문/숫자/_-)")
    flows = doc.get("flows") or {}
    if not isinstance(flows, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in flows.items()):
        raise TemplateError("템플릿 형식이 잘못되었습니다 (flows)")
    for fname, f in flows.items():
        steps = f.get("steps") or []
        if not isinstance(steps, list) or not all(isinstance(st, dict) for st in steps):
            raise TemplateError(f"템플릿 형식이 잘못되었습니다 (flow '{fname}'의 steps)")
        if any(st.get("agent") == ORCH_STEP for st in steps) and not isinstance(tab.get("orchestrator"), dict):
            raise TemplateError("템플릿에 @orch 단계가 있는데 tab.orchestrator가 없습니다")
    roles = doc.get("roles") or {}
    if not isinstance(roles, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in roles.items()):
        raise TemplateError("템플릿 형식이 잘못되었습니다 (roles)")
    bad = [k for k in roles if k != ORCH and not _MEMBER_RE.match(k)]
    if bad:
        raise TemplateError(f"역할 상세 이름이 잘못되었습니다: {', '.join(map(str, bad[:3]))}")
    name = doc.get("name")
    if name is not None and not (isinstance(name, str) and NAME_RE.match(name)):
        raise TemplateError("템플릿 이름: 영문 소문자로 시작, 소문자/숫자/_- 40자 이하")
    return {"name": name, "description": str(doc.get("description") or "")[:200], "version": doc.get("version"),
            "saved_at": doc.get("saved_at"), "tab": tab, "flows": flows, "roles": roles}


def known_opencode_models() -> set[str] | None:
    """opencode model ids from the settings UI's disk cache (never runs opencode); None when unknown."""
    import json
    from .project import state_home
    try:
        d = json.loads((state_home() / "opencode-models.json").read_text())
        provs = d.get("providers")
        if isinstance(provs, dict) and provs:
            return {m for v in provs.values() if isinstance(v, list) for m in v if isinstance(m, str)}
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None


def preview(text: str, project: Project | None = None, models: set[str] | None = None) -> dict:
    """What importing `text` would bring, without saving anything: a summary, the shell steps (commands
    as written), warnings and the scopes that already hold the name."""
    doc = parse_import(text)
    t = {**doc, "name": doc["name"] or "", "builtin": False}
    shell_steps = [{"flow": fname, "step": i, "shell": st.get("shell"), "run": st.get("run")}
                   for fname, f in doc["flows"].items() for i, st in enumerate(f.get("steps") or [], 1)
                   if st.get("shell") is not None or "run" in st]
    tab = doc["tab"]
    agents = [{"name": n, "kind": (v or {}).get("kind"), "model": (v or {}).get("model")}
              for n, v in (tab.get("agents") or {}).items()]
    orch = tab.get("orchestrator") if isinstance(tab.get("orchestrator"), dict) else None
    warnings = []
    if doc["version"] != VERSION:
        warnings.append(f"템플릿 version {doc['version']}: 이 hctrl은 version {VERSION}을 씁니다 (그대로 가져와 보고 확인하세요)")
    known = models if models is not None else known_opencode_models()
    if known:
        for who, spec in [("orchestrator", orch), *[(a["name"], a) for a in agents]]:
            if isinstance(spec, dict) and spec.get("kind") == "opencode" and spec.get("model") \
                    and spec["model"] not in known:
                warnings.append(f"{who}: 이 PC의 opencode 모델 목록에 없는 모델입니다 ({spec['model']})")
    warnings += scan(t)
    name = doc["name"]
    conflicts = scopes_of(name, project) if name else []
    return {"name": name, "description": doc["description"], "version": doc["version"],
            "template": {"orch": ({"kind": orch.get("kind"), "model": orch.get("model")} if orch else None),
                         "agents": agents, "shells": list((tab.get("shells") or {})),
                         "flows": [{"name": fn, "steps": len(f.get("steps") or [])}
                                   for fn, f in doc["flows"].items()],
                         "roles": list(doc["roles"])},
            "shell_steps": shell_steps, "warnings": warnings, "conflicts": conflicts}


def commit_import(text: str, name: str | None = None, scope: str = "user", overwrite: bool = False,
                  project: Project | None = None) -> Path:
    """Save validated text as a user/project template. FileExistsError when the name is taken in that
    scope (or is a built-in) and not overwrite."""
    _check_scope(scope, writable=True)
    doc = parse_import(text)
    name = name or doc["name"]
    if not name:
        raise TemplateError("이름이 없습니다: 이름을 지정하세요")
    _check_name(name)
    content = {"tab": doc["tab"], "flows": doc["flows"], "roles": doc["roles"]}
    return save(name, _move_work(content, doc["name"], name),
                source={"imported": True}, overwrite=overwrite, description=doc["description"],
                scope=scope, project=project)


def update(name: str, scope: str, doc: dict, new_name: str | None = None,
           project: Project | None = None) -> Path:
    """Edit a user/project template in place: `doc` is the edited {tab, flows, roles, description}, checked
    with parse_import like a shared file. A new name saves under it, then removes the old file; FileExistsError
    when that name is taken in the scope (or is a built-in), nothing is overwritten. Keeps `source`."""
    _check_name(name)
    if scope == "builtin":
        raise TemplateError(BUILTIN_RO)
    _check_scope(scope, writable=True)
    old = load(name, scope=scope, project=project)
    new_name = new_name or name
    _check_name(new_name)
    text = yaml.safe_dump({k: doc.get(k) for k in ("description", "tab", "flows", "roles")}, allow_unicode=True,
                          sort_keys=False, width=120)
    checked = parse_import(text)
    content = {"tab": checked["tab"], "flows": checked["flows"], "roles": checked["roles"]}
    path = save(new_name, _move_work(content, name, new_name),
                source=old["source"], overwrite=new_name == name, description=checked["description"],
                scope=scope, project=project)
    if new_name != name:
        path_for(name, scope, project).unlink()
    return path


def instantiate(t: dict, tab_id: str) -> tuple[dict, dict, dict[str, str]]:
    """(tab, flows, role texts by member) for a NEW project: member names stay as saved
    (nothing to collide with); the orchestrator follows the tab id."""
    tab = copy.deepcopy(t["tab"])
    fix = work_path_fix(t["name"], tab_id)  # the team work folder and the commands naming the tab
    flows = {}
    for fname, f in (t.get("flows") or {}).items():
        f = copy.deepcopy(f)
        if f.get("tab") == TAB_MARK:
            f["tab"] = tab_id
        for st in f.get("steps") or []:
            if isinstance(st, dict):
                for key in ("prompt", "run"):
                    if key in st:
                        st[key] = fix(st[key])
        _rename_step_agent(f, ORCH_STEP, f"{tab_id.lower()}-orch")
        flows[fname] = f
    texts = {}
    for k, v in (t.get("roles") or {}).items():
        texts[f"{tab_id.lower()}-orch" if k == ORCH else k] = fix(v)
    set_new_tab_permissions(tab)  # what the template leaves out is decided now, for this machine
    return tab, flows, texts
