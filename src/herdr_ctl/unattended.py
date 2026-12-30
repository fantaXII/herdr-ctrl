"""Unattended mode (PLAN.md §10): questions from work agents answered by the tab's orchestrator.

Three kinds of question share one store (``<secure_dir>/questions/<qid>.json``):

- ``text``       the agent wrote ``## QUESTION`` as the first line of its result file (runner)
- ``choice``     claude AskUserQuestion, intercepted by the PermissionRequest hook
- ``permission`` claude tool approval, intercepted by the PermissionRequest hook (approve mode)

The store lives outside every agent cwd: acceptEdits auto-approves writes inside the cwd, so a
work agent could otherwise forge its own answer. Hook output is restricted to allow/deny (plus
validated AskUserQuestion answers); permanent permission rules are never emitted.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

from . import prefilter, safety
from .config import UNATTENDED, orch_name
from .project import Project, state_home
from .selfcmd import self_cmd
from .state import file_lock, lock_holder, proc_start, read_json, same_process_alive, write_json

KINDS = ("text", "choice", "permission", "approval")  # approval: relayapprove
OPEN = ("pending", "answered")
QUESTION_HEAD_RE = re.compile(r"^\s*#{1,6}\s*QUESTION\b", re.IGNORECASE)
HOOK_EVENT = "PermissionRequest"
PERM_HOOK_TIMEOUT_S = 7 * 24 * 3600  # the user may be away for days; claude documents no upper limit
PRE_VERSION = 2  # the PreToolUse hook's part of a claude fingerprint
# the pre-filter's own limit < the `timeout` around it < claude's hook timeout: a hook claude gives up on lets the call
# run, so the judgement must end in a refusal before that (measured times: docs/hctrl_nonstop.md §9.10)
PRE_LIMIT_S, PRE_OUTER_S, PRE_HOOK_TIMEOUT_S = 45, 50, 60
MAX_TEXT = 4000
SAFETY_ANSWER = "(답은 orchestrator 또는 사용자가 보낸 것입니다)"
FILE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
              "NotebookEdit": "notebook_path"}
# Mentioning any of these sends a permission request straight to the user (deterministic, before
# any LLM judgement): hctrl's own control plane must never be operated through an agent's tool call.
SENSITIVE = (".herdr-flow", ".claude", "herdr", "settings.json", "settings.local.json", ".local/state",
             "xdg_state_home")
HC_CMD_RE = re.compile(r"(^|[\s;&|`($/\"'])hctrl([\s\"';|&)]|$)")
DENY_WORDS = ("deny", "no", "reject", "거절", "거부")
ALLOW_WORDS = ("allow", "yes", "approve", "허용", "승인")


def poll_s() -> float:
    return float(os.environ.get("HC_QUESTION_POLL_S", 0.5))


def hook_grace_s() -> float:
    """herdr reports `blocked` about when the hook starts; give the hook this long to register."""
    return float(os.environ.get("HC_HOOK_GRACE_S", 5))


# ------------------------------------------------------------------- store
def questions_dir(project: Project) -> Path:
    return project.secure_dir / "questions"


def audit_path(project: Project) -> Path:
    return project.secure_dir / "answers.jsonl"


def audit(project: Project, event: str, q: dict | None = None, **extra) -> None:
    entry = {"ts": time.time(), "event": event}
    if q:
        entry.update({k: q.get(k) for k in ("id", "kind", "agent", "tab", "run", "tool_name")})
    entry.update(extra)
    path = audit_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _new_qid(project: Project) -> str:
    d = questions_dir(project)
    d.mkdir(parents=True, exist_ok=True)
    n = len(list(d.glob("q*.json"))) + 1
    while True:
        qid = f"q{n:04d}"
        try:
            fd = os.open(d / f"{qid}.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return qid
        except FileExistsError:
            n += 1


def create(project: Project, kind: str, agent: str, tab: str, **fields) -> dict:
    assert kind in KINDS
    q = {"id": _new_qid(project), "kind": kind, "agent": agent, "tab": tab, "status": "pending",
         "created": time.time(), "run": None, "step": None, "question": None, "tool_name": None,
         "tool_input": None, "answer": None, "answered_by": None, "hook_pid": None,
         "hook_start": None}
    q.update(fields)
    save(project, q)
    return q


def save(project: Project, q: dict) -> None:
    write_json(questions_dir(project) / f"{q['id']}.json", q)


def update(project: Project, qid: str, fn) -> dict | None:
    """Read-modify-write one question under its lock. `fn(q)` mutates q in place and may return
    False to skip saving. Returns the (possibly updated) question, or None if it does not exist."""
    path = questions_dir(project) / f"{qid}.json"
    with file_lock(path.with_suffix(".lock")):
        q = read_json(path)
        if not q:
            return None
        if fn(q) is not False:
            save(project, q)
        return q


def load(project: Project, qid: str) -> dict:
    if not re.fullmatch(r"q\d{4,}", qid or ""):
        raise KeyError(f"질문 id 형식이 아닙니다: {qid!r} (예: q0001)")
    q = read_json(questions_dir(project) / f"{qid}.json")
    if not q:
        raise KeyError(f"질문 '{qid}'이 없습니다 (hctrl pending)")
    return refresh(project, q)


def refresh(project: Project, q: dict) -> dict:
    """An open hook question whose hook process died can no longer be answered: expire it."""
    if q.get("status") in OPEN and q.get("hook_pid") and not q.get("request_id") and \
            not same_process_alive(q["hook_pid"], q.get("hook_start")):
        def expire(c):
            if c.get("status") not in OPEN:
                return False
            c.update(status="expired", closed_reason="훅이 끝났습니다 (화면에서 처리됐거나 시간 초과)")
        q = update(project, q["id"], expire) or q
    return q


def all_questions(project: Project) -> list[dict]:
    d = questions_dir(project)
    if not d.exists():
        return []
    out = []
    for p in sorted(d.glob("q*.json")):
        q = read_json(p)
        if q and q.get("id"):
            out.append(refresh(project, q))
    return out


def pending(project: Project, tab: str | None = None) -> list[dict]:
    return [q for q in all_questions(project)
            if q["status"] == "pending" and (tab is None or q["tab"] == tab)]


def open_hook_question(project: Project, agent: str) -> dict | None:
    for q in all_questions(project):
        if q["agent"] == agent and q["kind"] != "text" and q["status"] in OPEN:
            return q
    return None


def expire_for_run(project: Project, run_id: str, reason: str) -> None:
    def expire(c):
        if c.get("status") not in OPEN:
            return False
        c.update(status="expired", closed_reason=reason)
    for q in all_questions(project):
        if q.get("run") == run_id and q["status"] in OPEN:
            update(project, q["id"], expire)


def describe(q: dict) -> str:
    """One-paragraph human/LLM-readable description of a question (content is data, not orders)."""
    if q["kind"] in ("text", "approval"):
        return (q.get("question") or "").strip()
    if q["kind"] == "choice":
        lines = []
        for i, item in enumerate((q.get("tool_input") or {}).get("questions") or [], 1):
            opts = " / ".join(f"{n}. {o.get('label')}" for n, o in enumerate(item.get("options") or [], 1))
            multi = " (복수 선택)" if item.get("multiSelect") else ""
            lines.append(f"{item.get('question')}{multi}: {opts}")
        return "\n".join(lines)
    ti = q.get("tool_input") or {}
    if q.get("tool_name") == "Bash":
        return f"Bash: {ti.get('command')}" + (f"  ({ti.get('description')})" if ti.get("description") else "")
    path = ti.get(FILE_TOOLS.get(q.get("tool_name") or "", ""), None)
    if path:
        return f"{q.get('tool_name')}: {path}"
    return f"{q.get('tool_name')}: {json.dumps(ti, ensure_ascii=False)[:300]}"


# ------------------------------------------------------------ runtime mode
# The mode that is IN EFFECT lives only in <secure_dir>/unattended-<tab>.json, outside every agent cwd.
# config.yaml (agent-editable under acceptEdits) is just the start default: it is copied here ONLY by
# paths that only the user can run (`hctrl up`, whose guard refuses agents, and the UI's save), see
# sync_baseline, and never read by the hook, the runner or `hctrl answer` — otherwise a work agent could
# edit it and raise its own tab's mode. NOT by agent start/restart: an orchestrator can run
# `hctrl restart <worker>`, so a worker that edits config.yaml and exits would get itself restarted
# into the higher mode. The same goes for the policy values that guard approvals (deny list, answer cap):
# they are snapshotted here too ("policy"), so editing config.yaml cannot drop a deny entry.
MAX_INTERVAL_S = 24 * 3600
DEFAULT_INTERVAL_S = 3600
CLI_MODES = {"answer": "questions", "questions": "questions", "approve": "approve"}


def mode_path(project: Project, tab: str) -> Path:
    return project.secure_dir / f"unattended-{tab}.json"


def _mode_lock(project: Project, tab: str):
    return file_lock(mode_path(project, tab).with_suffix(".lock"))


def read_mode(project: Project, tab: str) -> dict | None:
    st = read_json(mode_path(project, tab))
    return st if isinstance(st, dict) else None


MODE_ORDER = {"off": 0, "questions": 1, "approve": 2}


def policy_snapshot(tab) -> dict:
    return {"deny": list(tab.policy.get("deny") or []), "max_answers_per_ask": tab.policy["max_answers_per_ask"]}


def runtime_policy(ctx, tab) -> dict:
    """deny list and answer cap IN FORCE: the user-synced snapshot in the runtime file. A file from before
    snapshots existed (no "policy" key) falls back to config."""
    st = read_mode(ctx.project, tab.name) or {}
    pol = st.get("policy")
    return pol if isinstance(pol, dict) else policy_snapshot(tab)


def sync_baseline(ctx, tab) -> dict | None:
    """Copy config's start mode (only while the runtime file is still the config's own) and policy snapshot
    into the runtime file. ONLY for paths the user alone can run: `hctrl up` (guarded) and the UI save.
    NEVER from agent start/restart (an orchestrator may run `hctrl restart <worker>`). Returns what changed
    for the caller to show: {"mode": (before, after) | None, "deny_removed": [...]}."""
    if tab.orchestrator is None:
        return None
    snap = policy_snapshot(tab)
    with _mode_lock(ctx.project, tab.name):
        st = read_mode(ctx.project, tab.name)
        before = (st or {}).get("mode") or "off"
        mode_changed = st is None or (st.get("set_by") == "config" and st.get("mode") != tab.unattended)
        old_deny = list(((st or {}).get("policy") or {}).get("deny") or [])
        if st is None:
            st = {"mode": tab.unattended, "set_by": "config", "interval": False, "since": time.time()}
        elif mode_changed:
            st = {"mode": tab.unattended, "set_by": "config", "interval": False, "since": time.time()}
        elif st.get("policy") == snap:
            return None
        st["policy"] = snap
        write_json(mode_path(ctx.project, tab.name), st)
    changed = {"mode": (before, tab.unattended) if mode_changed and before != tab.unattended else None,
               "deny_removed": [d for d in old_deny if d not in snap["deny"]]}
    return changed if changed["mode"] or changed["deny_removed"] else None


def _interval_over(st: dict, now: float) -> str | None:
    if not st.get("interval") or st.get("mode") == "off":
        return None
    if st.get("until") and now > st["until"]:
        return "시간 기준 종료" if st.get("kind") == "time" else "안전 상한 24시간 도달"
    for what, label in (("answers", "답변"), ("steps", "지시")):
        cap = (st.get("budget") or {}).get(what)
        if cap is not None and (st.get("used") or {}).get(what, 0) >= cap:
            return f"{label} 횟수 {cap}회 소진"
    return None


def effective_mode(ctx, tab) -> str:
    """The unattended mode in force right now: off | questions | approve. A finished interval ends
    here (recorded, notified, its waiting questions go to the user)."""
    if tab is None or tab.orchestrator is None:
        return "off"
    st = read_mode(ctx.project, tab.name)
    if not st:
        return "off"
    why = _interval_over(st, time.time())
    if why:
        end_interval(ctx, tab, why)
        st = read_mode(ctx.project, tab.name) or {}
    mode = st.get("mode")
    return mode if mode in UNATTENDED else "off"


def interval_state(ctx, tab) -> dict | None:
    """The running `hctrl auto on` interval, or None (config start default or off)."""
    if effective_mode(ctx, tab) == "off":
        return None
    st = read_mode(ctx.project, tab.name)
    return st if st and st.get("interval") else None


def expire_tab_questions(project: Project, tab: str, reason: str, include_answered: bool = False) -> int:
    n = 0
    for q in all_questions(project):
        if q["tab"] != tab or q["kind"] == "text" or q["status"] not in (OPEN if include_answered else ("pending",)):
            continue  # text questions stay for a person: hctrl answer + hctrl resume
        done = {}

        def fn(c):
            if c.get("status") not in (OPEN if include_answered else ("pending",)):
                return False
            if c.get("status") == "pending" and c.get("to") == "user":
                return False  # already the user's: it keeps waiting
            if c.get("status") == "pending" and c.get("relayable"):
                _to_user(c)  # answered in the orchestrator's window from now on
            else:
                c.update(status="expired", closed_reason=reason)
            done["x"] = True
        update(project, q["id"], fn)
        n += bool(done)
    return n


def _to_user(c: dict) -> None:
    c["to"] = "user"
    c.pop("seen_at", None)


def end_interval(ctx, tab, reason: str, by: str = "system", include_answered: bool = False) -> bool:
    """Turn the tab's mode off. Fires once (compare-and-swap under the lock): audit `mode`, notify,
    and the tab's waiting questions go to the user."""
    with _mode_lock(ctx.project, tab.name):
        st = read_mode(ctx.project, tab.name)
        if not st or st.get("mode") not in ("questions", "approve"):
            return False
        write_json(mode_path(ctx.project, tab.name),
                   {"mode": "off", "set_by": by, "interval": False, "since": time.time(),
                    "ended": {"reason": reason, "prev": st}, **({"policy": st["policy"]} if st.get("policy") else {})})
    audit(ctx.project, "mode", None, tab=tab.name, mode="off", prev=st.get("mode"), reason=reason, by=by,
          interval_since=st.get("since"))
    n = expire_tab_questions(ctx.project, tab.name, f"무인 모드 off ({reason})", include_answered)
    try:
        ctx.h.notify(f"hctrl: {tab.name} 무인 모드 꺼짐 ({reason})",
                     f"요약: hctrl auto off · 대기 질문 {n}개는 사용자가 처리하세요")
    except Exception:  # noqa: BLE001 - the UI server may have no live session to notify through
        pass
    refresh_title(ctx)
    return True


def refresh_title(ctx) -> None:
    """Put/remove the "[무인 …]" tag on the orchestrator tab right after a switch. Silent without herdr or a live tab."""
    try:
        from .up import sync_mode_titles
        sync_mode_titles(ctx)
    except Exception:  # noqa: BLE001 - a display detail
        pass


def human_span(sec: float) -> str:
    sec = int(round(sec))
    if sec >= 3600 and sec % 3600 == 0:
        return f"{sec // 3600}시간"
    if sec >= 3600:
        return f"{sec // 3600}시간 {sec % 3600 // 60}분"
    return f"{max(1, sec // 60)}분" if sec >= 60 else f"{sec}초"


def mode_summary(ctx, tab) -> str:
    """'무인 approve · 남은 42분' / '무인 answer · 남은 답변 12 · 지시 8' for `hctrl status`; '' when off."""
    mode = effective_mode(ctx, tab)
    if mode == "off":
        return ""
    st = read_mode(ctx.project, tab.name) or {}
    label = "approve" if mode == "approve" else "answer"
    if not st.get("interval"):
        return f"무인 {label} (시작 기본 모드)"
    if st.get("kind") == "time":
        return f"무인 {label} · 남은 {human_span(max(0.0, st['until'] - time.time()))}"
    b, u = st.get("budget") or {}, st.get("used") or {}
    left = [f"{nm} {max(0, b[k] - u.get(k, 0))}" for k, nm in (("answers", "답변"), ("steps", "지시")) if b.get(k) is not None]
    return f"무인 {label} · 남은 " + " · ".join(left)


def start_interval(ctx, tab, by: str, mode: str, for_s: float | None = None, answers: int | None = None,
                   steps: int | None = None, flood_guard: bool = True) -> dict:
    """`hctrl auto on`: time basis (for_s) XOR count basis (answers/steps). The policy values are
    snapshotted, so a later config edit cannot loosen a running interval."""
    assert mode in ("questions", "approve")
    now = time.time()
    pol = tab.policy
    kind = "time" if for_s is not None else "count"
    st = {"mode": mode, "set_by": by, "interval": True, "kind": kind, "since": now,
          "until": now + (for_s if kind == "time" else MAX_INTERVAL_S),
          "budget": {"answers": answers, "steps": steps}, "used": {"answers": 0, "steps": 0},
          "policy": runtime_policy(ctx, tab),  # deny list / answer cap as the user last synced them, not config's live text
          "answer_timeout": pol["answer_timeout"], "answer_work_timeout": pol["answer_work_timeout"],
          "flood_guard": pol.get("flood_guard") if flood_guard else None,
          "flood": {"answers": [], "steps": []}}
    with _mode_lock(ctx.project, tab.name):
        write_json(mode_path(ctx.project, tab.name), st)
    audit(ctx.project, "mode", None, tab=tab.name, mode=mode, by=by, kind=kind,
          until=st["until"], budget=st["budget"], flood_guard=st["flood_guard"])
    return st


def note_use(ctx, tab, what: str) -> str | None:
    """Count one orchestrator answer/step inside a running interval (flood guard + budget). Returns
    the reason when the flood guard tripped (the interval is over and the caller must refuse the action);
    an exhausted budget just ends the interval at the next effective_mode()."""
    if what not in ("answers", "steps"):
        raise ValueError(what)
    flood_reason = None
    with _mode_lock(ctx.project, tab.name):
        st = read_mode(ctx.project, tab.name)
        if not st or not st.get("interval") or st.get("mode") == "off":
            return None
        now = time.time()
        used = st.setdefault("used", {"answers": 0, "steps": 0})
        used[what] = used.get(what, 0) + 1
        fg = st.get("flood_guard")
        if fg:
            fl = st.setdefault("flood", {"answers": [], "steps": []})
            keep = [t for t in fl.get(what, []) if now - t < fg["window"]] + [now]
            fl[what] = keep
            if len(keep) > fg["max"]:
                flood_reason = (f"폭주 감지: {int(fg['window'] // 60) or 1}분 안에 {'답변' if what == 'answers' else '지시'}"
                                f" {fg['max']}회 초과")
        write_json(mode_path(ctx.project, tab.name), st)
    if flood_reason:
        end_interval(ctx, tab, flood_reason, by="flood-guard")
    return flood_reason


def orch_permission_refusal(ctx, tab, actor_kind: str = "user") -> str | None:
    """Reason `hctrl auto on` is refused. bypass: for everyone (it skips the dialog and every guard). auto: only when
    the orchestrator itself asks, because the auto-mode classifier may let bypass forms of the command
    (/usr/bin/hctrl, python3 -m herdr_ctl.cli) through without the confirmation dialog. config.yaml is
    agent-editable, so the running process's own arguments count as well."""
    from .config import DANGEROUS_ARGS
    o = tab.orchestrator
    if actor_kind == "orch":
        kind = o.kind or "claude"
        if kind == "opencode":
            # opencode with an adapter gets the ask rules for `hctrl auto on` (1.x: permission.bash + guard plugin; 2.x: the
            # session's permissions); an unsupported or unknown version, or an orchestrator started before they existed, cannot confirm
            from .ocadapter import adapter_for
            ad = adapter_for(ctx.project)
            if ad is None or not ad.orch_can_confirm(ctx, o):
                return "opencode orchestrator는 확인창을 띄울 수 없습니다 (지원하지 않는 버전이거나 재시작 전)"
        elif kind != "claude":
            # only claude and opencode 1.x get a rule that puts a confirmation dialog in front of `hctrl auto on`
            return f"{kind} orchestrator는 확인창을 띄울 수 없습니다"
    bad = ("bypass", "auto") if actor_kind == "orch" else ("bypass",)
    if o.permission in bad:
        return f"설정(permission: {o.permission})"
    rec = ctx.state.member(o.name) or {}
    try:
        argv = ctx.h.pane_agent_argv(rec["pane_id"], o.kind) if rec.get("pane_id") and o.kind else None
    except Exception:  # noqa: BLE001
        argv = None
    if argv:
        if any(a in DANGEROUS_ARGS for a in argv):
            return "실행 중인 프로세스의 인자 (bypass)"
        mode = argv[argv.index("--permission-mode") + 1] if "--permission-mode" in argv[:-1] else None
        if actor_kind == "orch" and ((mode == "auto" and not _guarded_process(ctx, o, argv))
                                     or (o.kind == "opencode" and "--auto" in argv)):
            return "실행 중인 프로세스의 인자 (auto mode)"
    return None


def _guarded_process(ctx, o, argv: list) -> bool:
    """Is the orchestrator's `auto` the one hctrl gives a readonly claude orchestrator, behind its hooks? Both the
    record of the last start and the process's own settings file must say so."""
    if not (ctx.state.data.get("applied") or {}).get(o.name, {}).get("guard"):  # the start's record, not today's config
        return False
    given = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--settings"]
    return bool(given) and os.path.realpath(given[-1]) == os.path.realpath(ctx.project.secure_dir / "hooks" / f"{o.name}.json")


def orch_bypass(ctx, tab) -> str | None:  # kept for callers that only care about bypass
    return orch_permission_refusal(ctx, tab, "user")


def auto_on(ctx, tab, by: str, mode_word: str, for_text=None, answers: int | None = None,
            steps: int | None = None, flood_guard: bool = True, actor_kind: str = "user", argv: list | None = None) -> dict:
    """`hctrl auto on` (also the UI's button, run as the user). Raises ValueError/ScopeError."""
    from .config import parse_duration
    from .orchestrator import ScopeError
    if mode_word not in CLI_MODES:
        raise ValueError("모드는 answer 또는 approve입니다")
    if (answers is not None or steps is not None) and for_text is not None:
        raise ValueError("끝나는 기준은 하나만 고르세요: 시간(--for) 또는 횟수(--answers/--steps)")
    from . import autoticket
    shell = autoticket.opencode_shell()
    if shell is not None and not autoticket.ticket_rule(ctx, tab):
        shell = None  # a 1.x orchestrator: judged as before
    if shell is not None:  # an opencode shell is a model's, whoever the pane variables say it is
        actor_kind = "orch"
    why = orch_permission_refusal(ctx, tab, actor_kind)
    if why:
        if "bypass" in why or "permission: bypass" in why:
            raise ScopeError(f"orchestrator 권한이 bypass라 무인 모드를 켤 수 없습니다 ({why}). bypass는 확인창과 안전장치를 모두 건너뜁니다")
        if "확인창을 띄울 수 없습니다" in why:
            raise ScopeError(f"{tab.orchestrator.kind} orchestrator는 확인창을 띄울 수 없어 무인 모드를 직접 켤 수 없습니다. "
                             "UI의 탭 화면이나 터미널의 hctrl auto on으로 켜세요")
        raise ScopeError(f"orchestrator 권한이 auto라 orchestrator 창에서는 무인 모드를 켤 수 없습니다 ({why}). "
                         "auto 모드는 확인창 없이 실행되는 우회 형태를 허용할 수 있습니다. UI의 탭 화면이나 터미널의 `hctrl auto on`으로 켜세요")
    for v, nm in ((answers, "--answers"), (steps, "--steps")):
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 1):
            raise ValueError(f"{nm}는 1 이상의 정수여야 합니다")
    for_s = None
    if answers is None and steps is None:
        for_s = parse_duration(for_text) if for_text is not None else float(DEFAULT_INTERVAL_S)
        if for_s is None or not 60 <= for_s <= MAX_INTERVAL_S:
            raise ValueError("--for는 1분 이상 24시간 이하여야 합니다 (예: 90m, 6h)")
    if shell is not None:  # last: a one-time ticket is not spent on a command that fails anyway
        autoticket.require(ctx, tab, shell, argv)
    st = start_interval(ctx, tab, by, CLI_MODES[mode_word], for_s=for_s, answers=answers, steps=steps,
                        flood_guard=flood_guard)
    span = human_span(for_s) if for_s is not None else " · ".join(
        f"{nm} {v}회" for v, nm in ((answers, "답변"), (steps, "지시")) if v is not None)
    try:
        ctx.h.notify(f"hctrl: {tab.name} 무인 모드 켜짐 ({'approve' if CLI_MODES[mode_word] == 'approve' else 'answer'}, {span})",
                     "끄기: hctrl auto off (UI의 탭 화면 [끄기])")
    except Exception:  # noqa: BLE001
        pass
    refresh_title(ctx)
    try:  # opencode 2.x answers through the project's bridge process: make sure it runs now
        from .oc2bridge import ensure_or_alert
        ensure_or_alert(ctx)
    except Exception:  # noqa: BLE001 - the mode is on either way; the watch round starts it again
        pass
    return st


def read_audit(project: Project) -> list[dict]:
    rows = []
    try:
        for line in audit_path(project).read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except FileNotFoundError:
        pass
    return rows


def auto_off(ctx, tab, by: str, who: str) -> list[str]:
    """`hctrl auto off`: lines to print (the interval's summary)."""
    st = read_mode(ctx.project, tab.name) or {}
    since = float(st.get("since") or 0)
    effective_mode(ctx, tab)  # a finished interval is closed the usual way first
    waiting = pending(ctx.project, tab=tab.name)  # still open now: `off` hands them to the user
    done = end_interval(ctx, tab, f"{who}가 껐습니다", by=by, include_answered=True)
    if not done:
        since = float(((read_mode(ctx.project, tab.name) or {}).get("ended") or {}).get("prev", {}).get("since") or 0)
        waiting = pending(ctx.project, tab=tab.name)
    head = f"탭 {tab.name}: 무인 모드를 껐습니다" if done else f"탭 {tab.name}: 이미 off입니다 (직전 구간 요약)"
    from .runner import list_runs
    names = {m.name for m in tab.members}
    runs = [r for r in list_runs(ctx.project) if r.get("status") in ("running", "question", "blocked")
            and any((s.get("agent") or s.get("shell")) in names for s in r.get("steps", []))]
    return [head] + summarize(read_audit(ctx.project), waiting, tab.name, since, runs=runs)


def _fmt_left(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 3600}시간 {sec % 3600 // 60}분" if sec >= 3600 else f"{sec // 60}분 {sec % 60}초"


def progress_lines(ctx, tab) -> dict:
    """{agent: '마지막 변화 N분 전'} for the tab's working agents (screen sampled on demand)."""
    from . import progress
    try:
        table = progress.sample(ctx.project, ctx.cfg, ctx.h, ctx.state)
        live = {a["name"]: a.get("agent_status") for a in ctx.h.agent_list() if a.get("name")}
    except Exception:  # noqa: BLE001 - a display detail
        return {}
    out = {}
    for m in tab.agents + ([tab.orchestrator] if tab.orchestrator else []):
        ln = progress.line(table, m.name, live.get(m.name))
        if ln:
            out[m.name] = ln
    return out


def status_data(ctx, tab) -> dict:
    """What the user (UI) or orchestrator sees about the tab's unattended mode right now."""
    mode = effective_mode(ctx, tab)
    st = read_mode(ctx.project, tab.name) or {}
    now = time.time()
    out = {"mode": mode, "interval": bool(mode != "off" and st.get("interval")), "start_mode": tab.unattended,
           "set_by": st.get("set_by"), "pending": len(pending(ctx.project, tab=tab.name)),
           "ended": (st.get("ended") or {}).get("reason") if mode == "off" else None,
           "bypass": orch_bypass(ctx, tab), "progress": progress_lines(ctx, tab)}
    if out["interval"]:
        b, u = st.get("budget") or {}, st.get("used") or {}
        out.update(kind=st.get("kind"), left_s=max(0, st["until"] - now), budget=b, used=u, flood_guard=st.get("flood_guard"),
                   answer_timeout=st.get("answer_timeout"), answer_work_timeout=st.get("answer_work_timeout"))
    return out


def status_lines(ctx, tab) -> list[str]:
    d = status_data(ctx, tab)
    out = [f"탭 {tab.name}: 무인 모드 {d['mode']}"]
    if d["interval"]:
        b, u = d["budget"], d["used"]
        if d["kind"] == "time":
            out.append(f"  구간: 시간 기준, 남은 시간 {_fmt_left(d['left_s'])} (사용: 답변 {u.get('answers', 0)}회, 지시 {u.get('steps', 0)}회)")
        else:
            left = [f"{k_} {b[k] - u.get(k, 0)}회 남음" for k, k_ in (("answers", "답변"), ("steps", "지시")) if b.get(k) is not None]
            out.append(f"  구간: 횟수 기준, {', '.join(left)} (안전 상한까지 {_fmt_left(d['left_s'])})")
        fg = d["flood_guard"]
        out.append("  폭주 감지: " + (f"{int(fg['window'] // 60)}분 {fg['max']}회" if fg else "꺼짐"))
        out.append(f"  답변 대기 {int(d['answer_timeout'])}초 / 답변 작성 {int(d['answer_work_timeout'])}초 (켤 때의 정책)")
        out.append(f"  켠 쪽: {d['set_by']}")
    elif d["mode"] != "off":
        out.append("  설정 파일의 시작 기본 모드입니다 (구간이 아님: 지시/답변 1회당 상한이 적용됩니다)")
    elif d["ended"]:
        out.append(f"  마지막 종료 사유: {d['ended']} ({d['set_by']})")
    for name, ln in d["progress"].items():
        out.append(f"  진행 신호: {name} working · {ln}")
    qs = pending(ctx.project, tab=tab.name)
    out.append(f"  대기 중인 질문: {len(qs)}개" + "".join(f"\n    {q['id']} [{q['kind']}] {q['agent']}" for q in qs))
    return out


def answer_limits(ctx, tab) -> tuple[float, float]:
    """(answer_timeout, answer_work_timeout) in force: the interval's snapshot, else the config policy."""
    st = interval_state(ctx, tab)
    if st:
        return float(st["answer_timeout"]), float(st["answer_work_timeout"])
    return float(tab.policy["answer_timeout"]), float(tab.policy["answer_work_timeout"])


def idle_grace_s() -> float:
    """An orchestrator that went idle/done without answering a question it has seen: this long, then the user."""
    return float(os.environ.get("HC_ORCH_IDLE_S", 60))


def mark_seen(project: Project, qids) -> None:
    """The orchestrator looked at these questions (hctrl pending / wait): start the answer-writing phase."""
    for qid in qids:
        def fn(c):
            if c.get("status") != "pending" or c.get("seen_at"):
                return False
            c["seen_at"] = time.time()
        q = update(project, qid, fn)
        if q and q.get("seen_at"):
            audit(project, "seen", q)


class AnswerClock:
    """Two-phase answer time (PLAN 2-6). check(q) -> (phase, reason, final) once the question's time is up.
    확인: created -> seen_at, `answer_timeout`. 작성: seen_at -> answer, `answer_work_timeout`.
    Running out of time is NOT the end (final=False): the user is told once (escalate_late) and the question
    keeps waiting, so a late answer from the orchestrator is still delivered (whoever comes first: a person on
    the screen or `hctrl answer`). final=True: an orchestrator that has seen the question and then sits
    idle/done for `idle_grace_s` without answering — nobody is going to answer, the user takes over."""

    def __init__(self, ctx, tab):
        self.ctx, self.tab = ctx, tab
        self.idle_since: float | None = None

    def check(self, q: dict) -> tuple[str, str, bool] | None:
        from .herdr import HerdrError, agent_status
        t1, t2 = answer_limits(self.ctx, self.tab)
        now = time.time()
        seen = q.get("seen_at")
        if not seen:
            if now >= q["created"] + t1:
                return "확인", "답변 시간 초과 (orchestrator가 질문을 확인하지 않음)", False
            return None
        try:
            st = agent_status(self.ctx.h, orch_name(self.tab.name))
        except HerdrError:
            st = None
        if st in ("idle", "done"):
            self.idle_since = self.idle_since or now
            if now - self.idle_since >= idle_grace_s():
                return "작성", "orchestrator가 답하지 않고 끝났습니다 → 사용자", True
        else:
            self.idle_since = None
        if now >= seen + t2:
            return "작성", "답변 작성 시간 초과", False
        return None


def escalate_late(ctx, tab, q: dict, phase: str) -> bool:
    """The answer time is up: tell the user ONCE and keep the question open (PLAN A, late answers)."""
    done = {}

    def fn(c):
        if c.get("status") != "pending" or c.get("escalated_at"):
            return False
        c["escalated_at"] = time.time()
        done["x"] = True
    cur = update(ctx.project, q["id"], fn)
    if not done:
        return False
    audit(ctx.project, "escalated", cur, phase=phase, late=True)
    try:
        ctx.h.notify(f"hctrl: 질문 {q['id']}: orchestrator 답변이 늦습니다",
                     f"{q.get('agent')}: 화면에서 직접 처리해도 되고, orchestrator가 답하면 자동으로 이어집니다")
    except Exception:  # noqa: BLE001
        pass
    return True


def summarize(rows: list[dict], open_qs: list[dict], tab: str, since: float, until: float | None = None,
              runs: list[dict] | None = None) -> list[str]:
    """Readable summary of one unattended interval from audit rows (pure: same rows, same text)."""
    rs = [r for r in rows if r.get("ts", 0) >= since and (until is None or r["ts"] <= until)
          and (r.get("tab") == tab)]
    ans = [r for r in rs if r["event"] == "answered" and r.get("by") not in (None, "user")]
    allow = [r for r in ans if (r.get("answer") or {}).get("decision") == "allow"]
    deny = [r for r in ans if (r.get("answer") or {}).get("decision") == "deny"]
    esc = [r for r in rs if r["event"] == "escalated" and not r.get("late")]  # policy hand-overs (late ones are below)
    late = [r for r in rs if r["event"] == "late_answer"]
    tmo = [r for r in rs if r["event"] == "timeout"]
    scr = [r for r in rs if r["event"] == "handled_on_screen"]
    out = [f"무인 구간 요약 (탭 {tab})",
           f"- orchestrator가 답한 질문: {len(ans)}개 (허용/선택 {len(allow)}, 거절 {len(deny)}, 텍스트 {len(ans) - len(allow) - len(deny)})"]
    for r in allow + deny:
        d = (r.get("answer") or {}).get("decision") or "text"
        out.append(f"    · {r.get('id')} {d}: {r.get('what') or r.get('tool_name') or r.get('kind')}")
    out.append(f"- 사용자에게 넘긴 요청: {len(esc)}개")
    for r in esc:
        out.append(f"    · {r.get('agent')} {r.get('tool_name')}: {r.get('reason')}")
    out.append(f"- 시간 초과로 넘어간 질문: {len(tmo)}개" + (f" (화면에서 직접 처리 {len(scr)}개)" if scr else ""))
    out.append(f"- 아직 대기 중인 질문: {len(open_qs)}개")
    for q in open_qs:
        out.append(f"    · {q['id']} [{q['kind']}] {q['agent']}: {(describe(q) or '-')[:120]}")
    if late:
        out.append(f"- 늦은 답으로 처리: {len(late)}건")
        for r in late:
            out.append(f"    · {r.get('id')} ({r.get('by')}): 알림 뒤 {int(r.get('waited_s', 0)) // 60}분 만에 답")
    retries = [r for r in rs if r["event"] == "llm_retry"]
    ended = [r for r in rs if r["event"] in ("llm_giveup", "llm_auth")]
    if retries or ended:
        out.append(f"- LLM 오류 자동 재개: {len(retries)}회")
        for r in retries:
            out.append(f"    · {r.get('agent')} {r.get('n')}번째: {r.get('reason')}")
        for r in ended:
            out.append(f"    · {r.get('agent')} " + ("인증 오류로 중단" if r["event"] == "llm_auth" else "재개 횟수 소진") + f": {r.get('reason')}")
    stalls = [r for r in rs if r["event"] == "stall"]
    if stalls:
        out.append(f"- 멈춤 의심 알림: {len(stalls)}회")
        for r in stalls:
            out.append(f"    · {r.get('agent')}: working인데 화면이 {int(r.get('for_s', 0)) // 60}분째 그대로")
    if runs:
        out.append(f"- 진행 중인 run: {len(runs)}개")
        for r in runs:
            out.append(f"    · {r['id']} {r.get('flow')}: {r['status']}")
    return out


# ------------------------------------------------------------------ policy
def work_roots(ctx, tab) -> list[Path]:
    roots = [ctx.project.root.resolve()]
    wt = (ctx.state["worktrees"].get(tab.name) or {}).get("cwd")
    if wt:
        roots.append(Path(wt).resolve())
    return roots


def _inside(path: Path, roots: list[Path]) -> bool:
    return any(path == r or r in path.parents for r in roots)


def policy_escalation(ctx, tab, tool_name: str, tool_input: dict, cwd: str | None) -> str | None:
    """Reason the request must go to the user, or None when the orchestrator may decide."""
    text = json.dumps(tool_input, ensure_ascii=False)
    low = text.lower()
    plain = "\n".join(_strings(tool_input)).lower()
    for d in runtime_policy(ctx, tab).get("deny") or []:
        if d.lower() in low or d.lower() in plain:
            return f"정책 deny 목록 '{d}'"
    if re.search(r"(~|\$home|\$\{home\})/\.local", plain):
        return "홈 아래 상태 폴더 접근"
    for p in {str(ctx.project.secure_dir), str(state_home())}:
        if p.lower() in low or p.lower() in plain:
            return "hctrl 상태 저장소 접근"
    if tool_name == "Bash" and HC_CMD_RE.search(str(tool_input.get("command") or "")):
        return "hctrl 명령 실행"
    key = FILE_TOOLS.get(tool_name)
    target = None
    if key:
        raw = tool_input.get(key)
        if not raw:
            return "대상 경로가 없습니다"
        base = Path(cwd) if cwd else ctx.project.root
        target = (base / os.path.expanduser(str(raw))).resolve()
        if not _inside(target, work_roots(ctx, tab)):
            return f"작업 폴더 밖 경로: {target}"
    scrubbed = low
    if target is not None and _is_result_file(ctx, target):
        # the step's own result file (hctrl tells the agent to write it); run.json etc. stay protected
        scrubbed = scrubbed.replace(str(raw).lower(), "<out>").replace(str(target).lower(), "<out>")
    for r in sorted({str(r).lower() for r in work_roots(ctx, tab)}, key=len, reverse=True):
        scrubbed = scrubbed.replace(r, "<root>")  # the project's own path may contain e.g. "herdr"
    for s in SENSITIVE:
        if s in scrubbed:
            return f"hctrl/에이전트 설정 관련 항목('{s}')"
    return None


FLOW_REASON_KEY = "('.herdr-flow')"
FLOW_PATH_RE = re.compile(r"\.herdr-flow/(?:work|runs)/[^\s'\"`;&|<>()$]*", re.IGNORECASE)  # an absolute prefix stays: policy reads it
AUTO_DENY_MAX, AUTO_DENY_WINDOW_S = 3, 600
AUTO_DENY_MSG = ("[hctrl 자동 거절] 셸 명령에 .herdr-flow 경로를 넣지 마세요. 그 아래 작업·결과 파일은 셸이 아니라 "
                 "Read 도구로 읽으세요. (무인 모드라 hctrl이 사용자 승인을 기다리지 않고 거절했습니다)")


def _scrub_flow_paths(v):
    """tool_input with every .herdr-flow/work|runs/... path (no `..`) replaced by a plain word."""
    def sub(m):
        return "<flow>" if ".." not in m.group(0).split("/") else m.group(0)
    if isinstance(v, str):
        return FLOW_PATH_RE.sub(sub, v)
    if isinstance(v, dict):
        return {k: _scrub_flow_paths(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_scrub_flow_paths(x) for x in v]
    return v


def flow_path_only(ctx, tab, tool: str, tinput: dict, cwd: str | None, why: str) -> bool:
    """True when `why` (from policy_escalation) is the .herdr-flow item alone and every mention in this shell
    command is a path under .herdr-flow/work/ or .herdr-flow/runs/: the agent is told to use Read instead."""
    if tool != "Bash" or FLOW_REASON_KEY not in why or not isinstance(tinput.get("command"), str):
        return False
    return policy_escalation(ctx, tab, tool, _scrub_flow_paths(tinput), cwd) is None


def recent_auto_denies(project: Project, agent: str, now: float | None = None) -> int:
    now = time.time() if now is None else now
    return sum(1 for r in read_audit(project)
               if r.get("event") == "auto_denied" and r.get("agent") == agent
               and now - float(r.get("ts") or 0) <= AUTO_DENY_WINDOW_S)


def _strings(v) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [s for x in v.values() for s in _strings(x)]
    if isinstance(v, list):
        return [s for x in v for s in _strings(x)]
    return []


def _is_result_file(ctx, target: Path) -> bool:
    runs = ctx.project.runs_dir.resolve()
    d = target.parent
    if re.fullmatch(r"round-\d+", d.name):  # a loop run keeps each round in its own folder
        d = d.parent
    return d.parent == runs and re.fullmatch(r"step-\d+\.(md|log)", target.name) is not None


# ----------------------------------------------------------------- answers
def _choice_answers(q: dict, text: str, json_answers: str | None) -> dict:
    items = (q.get("tool_input") or {}).get("questions") or []
    if not items:
        raise ValueError("선택지 정보가 없는 질문입니다")
    if json_answers:
        try:
            raw = json.loads(json_answers)
        except json.JSONDecodeError as e:
            raise ValueError(f"--json 해석 실패: {e}") from e
        if not isinstance(raw, dict):
            raise ValueError("--json은 {\"질문\": \"선택지\"} 객체여야 합니다")
    else:
        if len(items) != 1:
            raise ValueError("질문이 여러 개입니다. --json '{\"질문\": \"선택지\"}'로 답하세요")
        raw = {items[0].get("question"): text}
    answers = {}
    by_q = {i.get("question"): i for i in items}
    if set(raw) != set(by_q):
        raise ValueError("모든 질문에 정확히 답해야 합니다: " + " / ".join(map(str, by_q)))
    for qtext, val in raw.items():
        item = by_q[qtext]
        labels = [o.get("label") for o in item.get("options") or []]
        parts = [p.strip() for p in str(val).split(",")] if item.get("multiSelect") else [str(val).strip()]
        chosen = []
        for p in parts:
            if p.isdigit() and 1 <= int(p) <= len(labels):
                chosen.append(labels[int(p) - 1])
            elif p in labels:
                chosen.append(p)
            else:
                raise ValueError(f"'{p}'는 '{qtext}'의 선택지가 아닙니다 (선택지: {', '.join(labels)})")
        if not chosen:
            raise ValueError(f"'{qtext}'에 선택이 없습니다")
        answers[qtext] = ", ".join(chosen)
    return answers


def parse_answer(q: dict, text: str, json_answers: str | None = None) -> dict:
    text = (text or "").strip()
    first, _, rest = text.partition(" ")
    if q["kind"] == "text":
        if not text:
            raise ValueError("답이 비어 있습니다")
        return {"text": text[:MAX_TEXT]}
    if first.lower() in DENY_WORDS:
        return {"decision": "deny", "reason": rest.strip() or "orchestrator가 거절했습니다. 다른 방법을 쓰거나 결과 파일에 보고하세요"}
    if q["kind"] == "permission":
        if first.lower() in ALLOW_WORDS and not rest.strip():
            return {"decision": "allow"}
        raise ValueError("권한 요청에는 'allow' 또는 'deny [사유]'로 답하세요")
    return {"decision": "allow", "answers": _choice_answers(q, text, json_answers)}


def answer(ctx, actor, qid: str, text: str, json_answers: str | None = None) -> dict:
    from .orchestrator import ScopeError, consume_answer
    q = load(ctx.project, qid)
    if q["kind"] == "approval":  # only what the user types in the window carries it out
        raise ScopeError(f"{qid}은 사용자가 orchestrator 창에 `{qid} 1번`처럼 답하는 요청입니다")
    if q["status"] != "pending":
        raise RuntimeError(f"질문 {qid}은 이미 {q['status']} 상태입니다"
                           + (f" ({q['closed_reason']})" if q.get("closed_reason") else ""))
    tab = ctx.cfg.tab(q["tab"])
    if actor.unknown:
        raise ScopeError(actor.unknown)
    if actor.kind in ("agent", "foreign"):
        raise ScopeError("작업 agent는 질문에 답할 수 없습니다")
    if actor.kind == "orch":
        if tab is None or actor.tab != tab.name:
            raise ScopeError("다른 탭의 질문에는 답할 수 없습니다")
        if q.get("to") == "user" and not (q["kind"] == "text" and effective_mode(ctx, tab) != "off"):  # the user types it; the prompt hook delivers it without the model
            raise ScopeError(f"{qid}은 사용자가 답할 요청입니다. 직접 답하지 마세요. 사용자가 이 창에 "
                             f"`{qid} 1번`이라고 답하면 됩니다")
        mode = effective_mode(ctx, tab)
        if mode == "off":
            raise ScopeError(f"탭 {tab.name}의 무인 모드가 off입니다. 사용자가 답해야 합니다")
        if q["kind"] == "permission" and mode != "approve":
            raise ScopeError("권한 승인은 unattended: approve일 때만 orchestrator가 답할 수 있습니다")
    try:
        parsed = parse_answer(q, text, json_answers)
    except ValueError as e:
        raise RuntimeError(str(e)) from e
    if actor.kind == "orch":
        consume_answer(ctx, actor, tab)
    state = {}

    def apply(c):  # compare-and-swap: only a still-pending question takes the answer
        state["was"] = c.get("status")
        if c.get("status") != "pending":
            return False
        c.update(status="answered", answer=parsed, answered_by=str(actor), answered_at=time.time())
    q = update(ctx.project, qid, apply)
    if q is None or state.get("was") != "pending":
        raise RuntimeError(f"질문 {qid}은 이미 {state.get('was')} 상태입니다")
    audit(ctx.project, "answered", q, by=str(actor), answer=parsed, what=describe(q)[:200])
    if q.get("escalated_at"):  # the user was told it was late; the answer came anyway and is delivered
        audit(ctx.project, "late_answer", q, by=str(actor), waited_s=time.time() - q["escalated_at"])
    return q


# -------------------------------------------------------------------- hook
HOOK_VERSION = 3  # 3: PostToolUse, 7 days. part of the claude work agents' fingerprint: agents started without the always-on hook restart once


# ---- orchestrator side (PLAN 2-4): the confirmation dialog for `hctrl auto on` and the /hctrl:auto command
# permissions.ask beats --allowedTools 'Bash(hctrl:*)' in every permission mode (probe j0003 P1/P2). One literal prefix per command
# name: `hctrl auto on ...`. No rule has a `*` before `auto` (it matches any text, so `hctrl send x "... auto on ..."`, an instruction
# that merely mentions it, would stop at a dialog). Every other shape (`hctrl --project P auto on`, `hctrl auto --tab X on approve`) is
# refused by cmd_auto itself for an orchestrator (cli.orch_auto_on_form_ok), so it needs no rule. A pane finds its project without
# --project (cli.project_from_pane), so an orchestrator never needs it.
ASK_RULES = ["Bash(hctrl auto on:*)", "Bash(herdr_ctl auto on:*)"]
# a guarded orchestrator runs in auto mode: these keep a file write at a dialog even when the PreToolUse hook does not run
FILE_ASK_RULES = ["Write", "Edit", "NotebookEdit"]
AUTO_COMMAND = """---
description: 무인 모드를 켭니다 (hctrl auto on). 인자 예: approve 6h, answer 3h, approve 답변 50회 지시 40회
argument-hint: "[answer|approve] [1h|3h|6h|답변 N회 지시 N회]"
disable-model-invocation: true
---
사용자가 `/hctrl:auto`를 직접 실행했습니다. 무인 모드를 켜는 일만 합니다. 인자: $ARGUMENTS

1. 필요한 값을 정합니다.
   - 모드: `answer`(작업 agent의 질문에만 대신 답) 또는 `approve`(질문과 권한 승인 모두).
   - 끝나는 기준은 하나만: 시간(`--for 1h`, 최대 24h) 또는 횟수(`--answers N --steps N`, 답변 N회·지시 N회).
   - 인자에 모드와 기준이 모두 있으면 질문 없이 2단계로 갑니다. 예: `approve 6h` → `hctrl auto on approve --for 6h`,
     `answer 답변 50회 지시 40회` → `hctrl auto on answer --answers 50 --steps 40`.
   - 일부만 있거나 인자가 없으면 모자란 것만 AskUserQuestion **한 번**(질문 2개)으로 묻습니다.
     모드: answer / approve. 끝나는 기준: 1시간(추천) / 3시간 / 6시간 (사용자가 직접 입력하면 시간, 예 90m·12h, 또는 "답변 N회, 지시 N회").
2. `hctrl auto on <모드> (--for <시간> | --answers N --steps N)`를 **한 번만** 실행합니다.
   실행 전에 "확인창이 뜹니다. 화면에서 허용해 주세요"라고 알립니다. 확인창은 hctrl이 아니라 사용자가 처리합니다.
   거절되거나 오류가 나면 다시 시도하지 말고 그대로 보고합니다. 오류가 "권한이 auto"나 "bypass" 때문이라면
   이 창에서는 켤 수 없습니다. 사용자에게 "UI의 탭 화면 [무인 모드 켜기]나 터미널의 `hctrl auto on …`으로 켜세요"라고
   안내하고 끝냅니다 (다른 경로로 우회하지 않습니다).
3. `hctrl auto`를 실행해 결과(모드, 남은 시간이나 예산, 폭주 감지)를 짧게 보고합니다.
4. 이 명령에서는 그 밖의 명령을 실행하지 않습니다.
"""


def plugin_dir(ctx) -> Path:
    """<secure_dir>/plugin: plugin `hctrl` with the user-only command /hctrl:auto (disable-model-invocation)."""
    d = ctx.project.secure_dir / "plugin"
    (d / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (d / "commands").mkdir(exist_ok=True)
    write_json(d / ".claude-plugin" / "plugin.json",
               {"name": "hctrl", "version": "1.0.0", "description": "hctrl: 무인 모드 켜기 (/hctrl:auto)"})
    cmd = d / "commands" / "auto.md"
    if not cmd.exists() or cmd.read_text() != AUTO_COMMAND:
        cmd.write_text(AUTO_COMMAND)
    return d


def hook_wanted(tab, m) -> bool:
    """Every claude work agent of a tab with an orchestrator gets the hook (it answers "pass" when the mode is off)."""
    return m.type == "agent" and m.kind == "claude" and tab is not None and tab.orchestrator is not None


def _perm_hook(ctx, m) -> dict:
    """The PermissionRequest hook of claude work agent `m`. Installed whatever the mode is: `hctrl auto on` switches the
    mode later without a restart, and run_hook decides per request from the runtime mode file."""
    env, hctrl = _hctrl_sh(ctx, "_perm-hook", m.name)
    return {"type": "command", "command": f"{env} {hctrl}", "timeout": PERM_HOOK_TIMEOUT_S}


def _ran_hook(ctx, m) -> dict:
    """PostToolUse(Failure) of a claude work agent: closes a request answered at its own window (relay.tool_ran). The
    shell line starts hctrl only for an agent that has had one."""
    from . import relay
    env, hctrl = _hctrl_sh(ctx, "_ran-hook", m.name)
    mark = shlex.quote(str(relay.marker(ctx.project, m.name)))
    return {"type": "command", "command": f"[ -e {mark} ] || exit 0; {env} {hctrl} || true",
            "timeout": relay.HOOK_TIMEOUT_S}


def pre_wanted(m) -> bool:
    """The PreToolUse hook (dangerous and protected calls, §3.4.3): every claude orchestrator, and every claude work agent
    with or without one. Not `ask`: those approvals are the user's (§3.4.5)."""
    return m.kind == "claude" and (m.type == "orch" or (m.type == "agent" and m.permission != "ask"))


def _hctrl_sh(ctx, *words) -> tuple[str, str]:
    """(PYTHONPATH assignment, hctrl command line) for a shell hook."""
    src = str(Path(__file__).resolve().parent.parent)
    # in front of, not instead of, the PYTHONPATH the agent inherited (a guard/sitecustomize there must stay)
    return (f"PYTHONPATH={shlex.quote(src)}${{PYTHONPATH:+:$PYTHONPATH}}",
            shlex.join([*self_cmd(), "--project", str(ctx.project.root), *words]))


def pre_hook_command(ctx, m) -> str:
    """One `sh` line that does not depend on the pre-filter being there: a filter that is missing, breaks or hangs leaves
    the shell to block what holds a built-in candidate word; everything else passes (a failing hook lets a call run)."""
    from .explicit import prefilter_path
    env, hctrl = _hctrl_sh(ctx, "_safety-hook", m.name)
    python = shlex.quote(sys.executable)
    orch = m.type == "orch"
    fallback = safety.candidate_regex() + ("|hctrl|herdr_ctl|auto" if orch else "")
    run = f"{python} {shlex.quote(str(prefilter_path(ctx.project)))} {'--shell-all ' if orch else ''}{PRE_LIMIT_S} {hctrl}"
    message = ("[hctrl 거절] 명령 판정기를 실행하지 못해 위험할 수 있는 명령은 실행하지 않았습니다. "
               "결과 파일에 적고 다른 일을 계속하세요.")
    return (f'i=$(cat); T=; command -v timeout >/dev/null && T="timeout {PRE_OUTER_S}"; '
            f'printf %s "$i" | {env} $T {run}; r=$?; [ $r = 0 ] && exit 0; [ $r = {prefilter.BLOCKED} ] && exit 2; '
            f'printf %s "${{i#*\\"tool_name\\":}}" | grep -qE {shlex.quote(fallback)} || exit 0; '
            f'echo {shlex.quote(message)} >&2; exit 2')


ORCH_JUDGE_LIMIT_S = 50  # under PRE_HOOK_TIMEOUT_S: a hook claude gives up on lets the call run
ORCH_JUDGE_PASS, ORCH_JUDGE_SCREEN = "hctrl-pass", "hctrl-screen"  # said out loud: no output means the judge broke
ORCH_BROKEN = ("[hctrl 거절] hctrl의 판정기를 실행하지 못해 이 도구를 실행하지 않았습니다. 다른 도구도 막힐 수 있습니다. "
               "같은 호출을 되풀이하지 말고 사용자에게 알리세요.")


def _deny(event: str, message: str) -> str:
    out = {"hookEventName": event}
    if event == "PreToolUse":
        out.update(permissionDecision="deny", permissionDecisionReason=message)
    else:
        out["decision"] = {"behavior": "deny", "message": message}
    return json.dumps({"hookSpecificOutput": out}, ensure_ascii=False)


def _allow_dialog() -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}})


def orch_hook_command(ctx, m, event: str) -> str:
    """The `sh` line of a guarded orchestrator's hook `event` ("pre" | "dialog"). It passes on only the answers it
    knows from a judge that exited 0. Anything else (crash, hang, no python, odd output) blocks the call (PreToolUse,
    exit 2) or refuses the dialog (PermissionRequest): in auto mode a hook that merely fails lets the call run."""
    env, hctrl = _hctrl_sh(ctx, "_orch-hook", event, m.name)
    kill = ORCH_JUDGE_LIMIT_S + 5
    run = (f'T=; W=; command -v timeout >/dev/null && T="timeout -k 5 {ORCH_JUDGE_LIMIT_S}"; '
           f'judge() {{ printf %s "$i" | {env} $T {hctrl} & p=$!; '
           f'[ -n "$T" ] || {{ (sleep {kill}; kill -9 $p) >/dev/null 2>&1 & W=$!; }}; '  # no timeout(1): macOS
           f'wait $p; r=$?; [ -n "$W" ] && kill $W 2>/dev/null; return $r; }}; ')

    def passes(*patterns: str) -> str:
        return "|".join(patterns) + ") printf '%s\\n' \"$o\"; exit 0;;"

    start = 'i=$(cat); ' + run + 'o=$(judge); r=$?; case "$r:$o" in '
    if event == "pre":
        head = '0:{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", '
        return (f'{start}"0:{ORCH_JUDGE_PASS}") exit 0;; {passes(shlex.quote(head) + "*" + shlex.quote("}}"))} esac; '
                f'echo {shlex.quote(ORCH_BROKEN)} >&2; exit 2')
    head = '0:{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "deny", '
    known = passes(shlex.quote("0:" + _allow_dialog()), shlex.quote(head) + "*" + shlex.quote("}}}"))
    return (f'{start}"0:{ORCH_JUDGE_SCREEN}") exit 0;; {known} esac; '
            f'printf \'%s\\n\' {shlex.quote(_deny("PermissionRequest", ORCH_BROKEN))}; exit 0')


def build_claude_settings(ctx, tab, m) -> Path | None:
    """The one writer of claude agent `m`'s `--settings` file (hooks/<name>.json): every key hctrl needs, side by side.
    None when it needs none. statusline.claude_settings adds statusLine / fallbackModel to it."""
    data: dict = {}
    if hook_wanted(tab, m):
        data["hooks"] = {HOOK_EVENT: [{"matcher": "*", "hooks": [_perm_hook(ctx, m)]}]}
        if tab.orchestrator.kind in (None, "claude", "agy"):
            ran = [{"matcher": "*", "hooks": [_ran_hook(ctx, m)]}]
            data["hooks"].update(PostToolUse=ran, PostToolUseFailure=ran)
    if m.guarded_orch:  # every tool: what may run is told apart by the judge, not by the matcher
        data["hooks"] = {event: [{"matcher": "*", "hooks": [
            {"type": "command", "command": orch_hook_command(ctx, m, word), "timeout": PRE_HOOK_TIMEOUT_S}]}]
            for event, word in (("PreToolUse", "pre"), ("PermissionRequest", "dialog"))}
    elif pre_wanted(m):
        from .explicit import write_deploy_commands
        write_deploy_commands(ctx.project, ctx.cfg.deploy_commands)
        data.setdefault("hooks", {})["PreToolUse"] = [{"matcher": safety.CLAUDE_TOOLS, "hooks": [
            {"type": "command", "command": pre_hook_command(ctx, m), "timeout": PRE_HOOK_TIMEOUT_S}]}]
    if m.type == "orch" and m.kind == "claude" and tab is not None:  # the user's answers typed into this window
        from . import relay
        env, hctrl = _hctrl_sh(ctx, "_prompt-hook", m.name)
        entry = {"type": "command", "command": f"{env} {hctrl} || true", "timeout": relay.HOOK_TIMEOUT_S}
        hooks = data.setdefault("hooks", {})
        hooks["UserPromptSubmit"] = [{"hooks": [entry]}]
        if not m.guarded_orch:  # a guarded one's judge sees every tool already (orch_hook asks relay there)
            hooks.setdefault("PreToolUse", []).append({"matcher": relay.SCHEDULE_TOOLS, "hooks": [entry]})
    if m.type == "orch" and m.kind == "claude":
        data["permissions"] = {"ask": ASK_RULES + (FILE_ASK_RULES if m.guarded_orch else [])}
    if not data:
        return None
    path = ctx.project.secure_dir / "hooks" / f"{m.name}.json"
    write_json(path, data)
    return path


def safety_hook(ctx, agent: str, payload: str) -> str:
    """claude PreToolUse body (`hctrl _safety-hook`): the deny to print, or "" (never an "allow": that would skip the
    user's own permission settings). Raises when it cannot judge; the pre-filter then blocks the call."""
    from . import explicit
    from .up import member_cwd
    data = json.loads(payload)
    tool, given = data["tool_name"], data["tool_input"]
    m = ctx.cfg.member(agent)
    tab = ctx.cfg.tab(m.tab)
    cwd = data.get("cwd") or member_cwd(ctx, tab, m)
    scope = explicit.scope_for(ctx, tab, m, cwd)
    verdict = safety.judge_tool(tool, given, scope)
    command = given.get("command") if tool in ("Bash", "Monitor") else None
    if m.type == "orch" and command and verdict.kind not in (safety.REFUSE, safety.HOLD):
        verdict = safety.claude_auto_on(tool, command) or verdict
    what = command or str(given.get("file_path") or given.get("notebook_path") or given.get("path") or "")
    message = explicit.conclude(ctx, tab, m, verdict, what, cwd, scope, shell=command is not None)
    if message is None:
        return ""
    return _deny("PreToolUse", message)


def orch_hook(ctx, agent: str, event: str, payload: str) -> str:
    """A guarded orchestrator's hook body (`hctrl _orch-hook pre|dialog`): always one line that `orch_hook_command`
    knows. Raises when it cannot judge."""
    from . import explicit
    from .up import member_cwd
    data = json.loads(payload)
    tool, given = data["tool_name"], data["tool_input"]
    m = ctx.cfg.member(agent)
    tab = ctx.cfg.tab(m.tab)
    cwd = data.get("cwd") or member_cwd(ctx, tab, m)
    scope = explicit.scope_for(ctx, tab, m, cwd)
    verdict = safety.claude_orchestrator(tool, given, scope, str(ctx.project.handoff_dir / f"{m.name}.md"))
    command = given["command"] if isinstance(given.get("command"), str) else None
    what = command or str(given.get("file_path") or given.get("notebook_path") or given.get("path") or tool)
    message = explicit.conclude(ctx, tab, m, verdict, what, cwd, scope, shell=command is not None)
    if event == "pre":
        from . import relay
        if message is None and tool in relay.SCHEDULE_TOOLS.split("|") and relay.answerlike(given):
            return _deny("PreToolUse", relay.SCHEDULE_REFUSAL)
        return ORCH_JUDGE_PASS if message is None else _deny("PreToolUse", message)
    if message is None:
        if verdict.category == "handoff":
            return _allow_dialog()
        if verdict.category == "screen":
            return ORCH_JUDGE_SCREEN
        message = safety.MSG_DIALOG
        try:  # permission_mode "default" here: auto mode was not available to this process (model or settings)
            audit(ctx.project, "orch_dialog_denied", agent=m.name, tab=tab.name, tool=tool,
                  permission_mode=data.get("permission_mode"), command=what[:500])
        except OSError as e:
            print(f"[hctrl] {m.name} audit: {e}", file=sys.stderr)
    return _deny("PermissionRequest", message)


def _output(q: dict) -> str:
    ans = q["answer"] or {}
    if ans.get("decision") == "allow":
        dec = {"behavior": "allow"}
        if q.get("tool_name") == "ExitPlanMode":  # a bare allow leaves the plan dialog open (measured, claude 2.1.358)
            dec["updatedInput"] = q["tool_input"] or {}
        if q["kind"] == "choice":
            ti = q["tool_input"] or {}
            dec["updatedInput"] = {"questions": ti.get("questions"), "answers": ans["answers"]}
    else:
        dec = {"behavior": "deny", "message": f"[hctrl {q['answered_by']}] {ans.get('reason') or '거절됨'}"}
    return json.dumps({"hookSpecificOutput": {"hookEventName": HOOK_EVENT, "decision": dec}},
                      ensure_ascii=False)


def _valid_choice_input(ti: dict) -> bool:
    items = ti.get("questions") if isinstance(ti, dict) else None
    if not isinstance(items, list) or not items:
        return False
    for i in items:
        if not isinstance(i, dict) or not isinstance(i.get("question"), str):
            return False
        opts = i.get("options")
        if not isinstance(opts, list) or not opts or not all(isinstance(o, dict) and o.get("label") for o in opts):
            return False
    return True


def run_hook(ctx, agent: str, payload: str, sleep=time.sleep, kinds: tuple = ("claude",)) -> str:
    """PermissionRequest hook body. Returns the JSON to print, or "" to fall through to the
    normal dialog (the user). Never raises: any doubt falls through to the user."""
    from .herdr import HerdrError, agent_status
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return ""
    if not isinstance(data, dict) or data.get("hook_event_name") != HOOK_EVENT:
        return ""
    m = ctx.cfg.member(agent)
    tab = ctx.cfg.tab(m.tab) if m else None
    if m is None or tab is None or m.type != "agent" or m.kind not in kinds:
        return ""
    mode = effective_mode(ctx, tab)
    from . import relay
    relayable = relay.active(ctx, tab, m)  # the user may answer in the orchestrator's window
    if mode == "off" and not relayable:
        return ""
    pane = os.environ.get("HERDR_PANE_ID")
    rec = ctx.state.member(agent) or {}
    if pane and rec.get("pane_id") and pane != rec["pane_id"]:
        return ""  # someone ran `hctrl _perm-hook <other agent>` by hand: not that agent's dialog
    tool = data.get("tool_name")
    tinput = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if tool == "AskUserQuestion":
        if not _valid_choice_input(tinput):
            return ""
        kind = "choice"
        to = "user" if mode == "off" else "orch"
    else:
        if not isinstance(tool, str) or (mode != "approve" and not relayable):
            return ""
        kind = "permission"
        # user_only: a request an orchestrator is never asked to decide (opencode: another action, several commands)
        decides = mode == "approve" and not data.get("user_only")
        if data.get("user_only") and not relayable:
            return ""
        to = "orch" if decides else "user"
        why = policy_escalation(ctx, tab, tool, tinput, data.get("cwd")) if decides else None
        if why and flow_path_only(ctx, tab, tool, tinput, data.get("cwd"), why) \
                and recent_auto_denies(ctx.project, agent) < AUTO_DENY_MAX:
            audit(ctx.project, "auto_denied", {"agent": agent, "tab": tab.name, "tool_name": tool}, reason=why)
            dec = {"behavior": "deny", "message": AUTO_DENY_MSG}
            return json.dumps({"hookSpecificOutput": {"hookEventName": HOOK_EVENT, "decision": dec}},
                              ensure_ascii=False)
        if why:
            audit(ctx.project, "escalated", {"agent": agent, "tab": tab.name, "tool_name": tool}, reason=why)
            if not relayable:
                ctx.h.notify(f"hctrl: {agent} 승인 요청 → 사용자", f"{why}. 화면에서 직접 처리하세요")
                return ""
            to = "user"
    holder = lock_holder(ctx.project, agent) or {}
    watch = relay.CallWatch(data.get("transcript_path"), tool, tinput)  # before the request can be seen and refused
    if relayable:
        mark = relay.marker(ctx.project, agent)
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
    # opencode 2.x: the request outlives the bridge and this process, so its record does too and is taken up again
    request_id = data.get("request_id") if relayable else None
    parent = os.getppid()
    mine_now = {"hook_pid": os.getpid(), "hook_start": proc_start(os.getpid())}
    earlier = next((x for x in all_questions(ctx.project) if x.get("request_id") == request_id and x["agent"] == agent
                    and x["status"] in OPEN), None) if request_id else None
    # one write only: once the record exists it can be answered at any moment
    text = describe({"kind": kind, "tool_name": tool, "tool_input": tinput})
    if earlier:
        q = update(ctx.project, earlier["id"], lambda c: c.update(mine_now)) or earlier
    else:
        q = create(ctx.project, kind, agent, tab.name, tool_name=tool, tool_input=tinput, question=text,
                   run=holder.get("owner"), to=to, relayable=relayable, cwd=data.get("cwd"), **mine_now,
                   **({"request_id": request_id} if request_id else {}),
                   **({"oc_request": data["oc_request"]} if data.get("oc_request") else {}))
        audit(ctx.project, "asked", q)
        how = (f"orchestrator 창에서 답하세요 ({q['id']})" if to == "user"
               else f"답: hctrl answer {q['id']} … (orchestrator 또는 사용자)")
        ctx.h.notify(f"hctrl: 질문 {q['id']} ({agent})", f"{q['question'][:200]}\n{how}")
    clock = AnswerClock(ctx, tab)
    grace_end = q["created"] + hook_grace_s()
    seen_blocked = False
    out: dict = {}
    timed_out: list = []

    def deliver(c):
        if c.get("status") != "answered":
            return False
        out["json"] = _output(c)
        c["status"] = "resolved"

    def close(reason):
        def fn(c):
            if c.get("status") != "pending":
                return False
            c.update(status="expired", closed_reason=reason)
        return fn

    while True:
        if os.getppid() != parent:
            if not request_id:  # the agent that asked has ended or was restarted: its dialog is gone
                update(ctx.project, q["id"], close(f"{agent}이(가) 끝나 이 요청은 닫혔습니다"))
            return ""  # the bridge is gone: the record waits for the next one
        cur = update(ctx.project, q["id"], deliver) or {}
        if "json" in out:
            audit(ctx.project, "delivered", cur)
            return out["json"]
        if cur.get("status") != "pending":
            return ""
        mine = cur.get("to") == "user"  # the user's: no mode and no clock ends the wait
        now_mode = effective_mode(ctx, tab)  # re-read every round: `hctrl auto off` ends the wait at once
        if not mine and (now_mode == "off" or (kind == "permission" and now_mode != "approve")):
            if relayable:
                update(ctx.project, q["id"], lambda c: _to_user(c) if c.get("status") == "pending" else False)
                continue
            cur = update(ctx.project, q["id"], close("무인 모드 off" if now_mode == "off" else "무인 모드 변경")) or {}
            if cur.get("status") == "expired":
                audit(ctx.project, "mode_closed", cur, reason=cur.get("closed_reason"))
                return ""
            continue  # it was answered meanwhile: deliver it
        if relayable and time.time() >= q["created"] + PERM_HOOK_TIMEOUT_S - 60:
            # end before claude ends us: the dialog stays, and the orchestrator's window says where it is
            def give_up(c):
                if c.get("status") != "pending":
                    return False
                c.update(status="expired", closed_reason=f"대기 시간이 지났습니다. {agent} 창에서 답해 주세요", at_window=True)
            cur = update(ctx.project, q["id"], give_up) or {}
            if cur.get("at_window"):
                audit(ctx.project, "timeout", cur, phase="훅 제한 시간")
                ctx.h.notify(f"hctrl: 질문 {q['id']} 시간 초과", f"{agent} 창에서 답해 주세요")
                return ""
            continue
        res = None if mine else clock.check(cur)
        if res:
            if res[2] and relayable:
                update(ctx.project, q["id"], lambda c: _to_user(c) if c.get("status") == "pending" else False)
                continue
            if res[2]:
                timed_out = res[:2]  # the orchestrator saw it and went idle: nobody will answer
                break
            if not cur.get("escalated_at"):
                escalate_late(ctx, tab, cur, res[0])  # once; keeps waiting
        if time.time() >= grace_end and not request_id:  # (2.x: the bridge sees an answer at the screen itself)
            try:
                st = agent_status(ctx.h, agent)
            except HerdrError:
                st = "blocked"
            seen_blocked = seen_blocked or st == "blocked"
            if watch.decided() or (seen_blocked and st is not None and st != "blocked"):  # a human answered on screen
                cur = update(ctx.project, q["id"], close(relay.handled_reason(agent) if relayable
                                                         else "화면에서 직접 처리됨")) or {}
                if cur.get("status") == "expired":
                    audit(ctx.project, "handled_on_screen", cur)
                    return ""
                continue  # it was answered meanwhile: deliver it
        sleep(poll_s())
    phase, why = timed_out
    cur = update(ctx.project, q["id"], close(why)) or {}
    if cur.get("status") == "answered":  # answered right at the deadline: still deliver
        cur = update(ctx.project, q["id"], deliver) or {}
        if "json" in out:
            audit(ctx.project, "delivered", cur)
            return out["json"]
    if cur.get("status") == "expired":
        audit(ctx.project, "timeout", cur, phase=phase)
        ctx.h.notify(f"hctrl: 질문 {q['id']} 시간 초과", f"{agent}: 화면에서 직접 처리하세요")
    return ""
