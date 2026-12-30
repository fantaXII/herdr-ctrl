"""Actor detection and orchestrator limits (enforced by hctrl, not by the LLM)."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import TabCfg, orch_name
from .herdr import HerdrError
from .project import state_home
from .state import digest, file_lock, proc_start, read_json, same_process_alive, write_json


class LimitExceeded(Exception):
    pass


class ScopeError(Exception):
    pass


@dataclass
class Actor:
    kind: str  # "user" | "orch" | "agent" | "foreign"
    name: str | None = None
    tab: str | None = None
    unknown: str | None = None  # why the caller could not be told (then: an "agent", the least privilege)

    def __str__(self) -> str:
        return self.name or "user"


# ------------------------------------------------------------ pane registry
# Which herdr pane belongs to which project member. Kept in the private state home (outside every
# agent cwd), because .herdr-flow/state.json is writable by auto-edit agents: identity must not
# be derivable from files an agent can edit.
def registry_path() -> Path:
    return state_home() / "panes.json"


def _session_from_env(env: dict) -> str | None:
    if env.get("HERDR_SESSION"):
        return env["HERDR_SESSION"]
    m = re.search(r"/sessions/([^/]+)/", env.get("HERDR_SOCKET_PATH", ""))
    return m.group(1) if m else None


def _ancestor_envs(max_depth: int = 30):
    """Environments of our ancestor processes (Linux /proc). A process can drop a variable from
    its own environment (`env -u HERDR_PANE_ID hctrl ...`) but not from its parents'."""
    pid = os.getppid()
    for _ in range(max_depth):
        if pid <= 1:
            return
        try:
            raw = Path(f"/proc/{pid}/environ").read_bytes()
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return
        env = {}
        for item in raw.split(b"\0"):
            k, sep, v = item.partition(b"=")
            if sep:
                env[k.decode(errors="replace")] = v.decode(errors="replace")
        yield env
        try:
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            return


def pane_identity() -> tuple[str | None, str] | None:
    """(session, pane_id) of the herdr pane we run in: own env first, else nearest ancestor."""
    if os.environ.get("HERDR_PANE_ID"):
        return _session_from_env(os.environ), os.environ["HERDR_PANE_ID"]
    for env in _ancestor_envs():
        if env.get("HERDR_PANE_ID"):
            return _session_from_env(env), env["HERDR_PANE_ID"]
    return None


def _load_registry() -> dict:
    return read_json(registry_path()) or {}


def register_panes(ctx) -> None:
    """Record this project's members' panes (called by hctrl up/down); drops this project's stale rows."""
    root = str(ctx.project.root.resolve())
    session = ctx.cfg.session
    with file_lock(registry_path().with_suffix(".lock")):
        reg = {k: v for k, v in _load_registry().items() if v.get("root") != root}
        for name, rec in ctx.state["members"].items():
            m = ctx.cfg.member(name)
            if m is None or not rec.get("pane_id"):
                continue
            reg[f"{session}|{rec['pane_id']}"] = {"root": root, "member": name, "type": m.type, "tab": m.tab}
        write_json(registry_path(), reg)


def registered_member(session: str, pane: str) -> dict | None:
    return _load_registry().get(f"{session}|{pane}")


# A herdr server started from such a shell puts the service above every pane. Nothing tells a real herdr server from one
# an agent starts or names so, so that stays blocked and the message says how to get out.
UNKNOWN = ("이 opencode 셸이 어느 agent의 것인지 확인하지 못해 조회 명령만 됩니다 ({}). 사용자라면 터미널이나 UI에서 실행하고, "
           "터미널에서도 이 안내가 나오면 herdr를 일반 터미널에서 다시 띄우세요. agent라면 하려던 일을 결과에 적고 다른 일을 계속하세요")


def _unknown(why: str) -> Actor:
    return Actor("agent", "opencode(미확인)", None, UNKNOWN.format(why))


def _session_actor(ctx, sessions: set) -> Actor:
    """The caller in a shell of the shared 2.x service: by its session, never by its pane (which is that of whoever
    started the service). A subagent's session is its parent's agent."""
    from . import oc2, oc2bridge
    from .up import load_sessions
    if len(sessions) != 1:
        return _unknown("세션 id가 없거나 여러 개입니다")
    ours = {rec["id"]: name for name, rec in load_sessions(ctx.project).items()}
    sid = next(iter(sessions))
    found = sid if sid in ours else oc2bridge.owner_session(oc2.current_service(), sid, ours)
    m = ctx.cfg.member(ours[found]) if found else None
    if m is None or m.type == "shell":
        return _unknown("이 프로젝트에 등록된 세션이 아닙니다")
    return Actor("orch" if m.type == "orch" else "agent", m.name, m.tab)


def current_actor(ctx) -> Actor:
    """Who is calling hctrl? Decided by the herdr pane we run in, looked up in the private registry.

    - pane not managed by any hctrl project → a person (user)
    - pane managed by THIS project → that member (shell panes are people → user)
    - pane managed by ANOTHER project → "foreign": refused for anything privileged
    - a shell of opencode 2.x's shared service → by its session id instead (the pane means nothing there)
    """
    from . import autoticket
    sessions = autoticket.service_shell()
    if sessions is not None:
        return _session_actor(ctx, sessions)
    actor = _pane_actor(ctx)
    if actor.kind == "user" and autoticket.left_service():
        from .ocadapter import is_v2
        if is_v2(ctx.project):
            return _unknown("opencode 서비스에서 떨어져 나온 프로세스입니다")
    return actor


def _pane_actor(ctx) -> Actor:
    ident = pane_identity()
    if ident is None:
        return Actor("user")
    session, pane = ident
    entry = registered_member(session or ctx.cfg.session, pane)  # herdr panes carry HERDR_SESSION
    by_registry = _actor_from_entry(ctx, entry) if entry else Actor("user")
    # state.json (inside the project) can only ever make the caller MORE restricted: it covers
    # sessions started before the registry existed, and forging it gains nothing.
    by_state = Actor("user")
    if (session or ctx.cfg.session) == ctx.cfg.session:
        name = ctx.state.member_by_pane(pane)
        m = ctx.cfg.member(name) if name else None
        if m is not None and m.type != "shell":
            by_state = Actor("orch" if m.type == "orch" else "agent", m.name, m.tab)
    return max(by_registry, by_state, key=lambda a: _RANK[a.kind])


_RANK = {"user": 0, "orch": 1, "agent": 2, "foreign": 3}


def _actor_from_entry(ctx, entry: dict) -> Actor:
    if entry.get("root") != str(ctx.project.root.resolve()):
        return Actor("foreign", entry.get("member"), entry.get("tab"))
    if entry.get("type") == "shell":
        return Actor("user")
    m = ctx.cfg.member(entry.get("member") or "")
    if m is None:
        return Actor("agent", entry.get("member"), entry.get("tab"))  # removed from config: least privilege
    return Actor("orch" if m.type == "orch" else "agent", m.name, m.tab)


def _budget_path(ctx, tab: TabCfg):
    return ctx.project.secure_dir / f"ask-{tab.name}.json"


def _budget_lock(ctx, tab: TabCfg):
    return file_lock(_budget_path(ctx, tab).with_suffix(".lock"))


def start_ask(ctx, tab: TabCfg) -> None:
    with _budget_lock(ctx, tab):
        now = time.time()  # "asked": kept apart from "started", which a budget without a file also fills in
        write_json(_budget_path(ctx, tab), {"started": now, "steps": 0, "repeats": {}, "asked": now})


TAIL_BYTES = 4 << 20  # transcript tail scanned for the last user message


def claude_transcript(session_id: str) -> Path | None:
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    if not re.fullmatch(r"[0-9A-Za-z-]{8,80}", session_id or ""):
        return None
    try:
        return next(base.glob(f"*/{session_id}.jsonl"), None)
    except OSError:
        return None


def _user_text(row: dict) -> str | None:
    """Text of a message the user typed (not a tool result, not a meta/command line).

    A message typed while claude is busy is never a "user" row: claude queues it and records it as
    an attachment (type queued_command, origin human) when it absorbs it mid-turn."""
    att = row.get("attachment") if row.get("type") == "attachment" else None
    if isinstance(att, dict):
        if att.get("type") != "queued_command" or att.get("commandMode") != "prompt" \
                or (att.get("origin") or {}).get("kind") != "human":
            return None
        p = att.get("prompt")
        return p if isinstance(p, str) and p.strip() else None
    if row.get("type") != "user" or row.get("isMeta") or row.get("isCompactSummary"):
        return None  # (a compaction's summary is written as a user row: measured 2.1.316)
    c = (row.get("message") or {}).get("content")
    if isinstance(c, list):
        if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
            return None
        c = " ".join(x.get("text") or "" for x in c if isinstance(x, dict) and x.get("type") == "text")
    if not isinstance(c, str) or not c.strip():
        return None
    return c


_PASTED_RE = re.compile(r"\A\s*<pasted_content\b[^>]*>\s*(.*?)\s*(?:</pasted_content\b[^>]*>)?\s*\Z", re.S)


def unwrap_pasted(text: str) -> str:
    """claude shows a long multi-line input as `<pasted_content id=..>...</pasted_content ..>` (measured 2.1.316: the restart
    prompt of hctrl came back this way): the text inside is what was typed or sent."""
    m = _PASTED_RE.match(text)
    return m.group(1) if m else text


def _typed_by_user(text: str) -> bool:
    """hctrl's own prompts start with "[hctrl]" (also inside a pasted_content wrapper); claude's wrappers
    (<task-notification>, <command-name>, <bash-input>, ...) start with "<" — except pasted text, which is the user's
    instruction."""
    t = unwrap_pasted(text).lstrip()
    return not t.startswith("[hctrl]") and (not t.startswith("<") or text.lstrip().startswith("<pasted_content"))


def last_user_prompt(ctx, name: str) -> float | None:
    """When the user last typed a new instruction straight into orchestrator `name` (epoch), read
    from its claude transcript or opencode database (the conversation herdr reports for it). Prompts
    hctrl itself sends start with "[hctrl]" and do not count, and the orchestrator cannot write user
    turns, so this is a reset only the user can trigger."""
    try:
        a = ctx.h.agent_get(name)
    except (HerdrError, KeyError):
        return None
    sess = a.get("agent_session") if isinstance(a, dict) else None
    if not isinstance(sess, dict):
        return None
    if sess.get("agent") == "opencode":
        return opencode_last_user_prompt(str(sess.get("value") or ""))
    if sess.get("agent") == "agy":
        from . import agy
        return agy.last_user_prompt(str(sess.get("value") or ""))
    if sess.get("agent") != "claude":
        return None
    path = claude_transcript(str(sess.get("value") or ""))
    if path is None:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        text = _user_text(row) if isinstance(row, dict) else None
        if text is None or not _typed_by_user(text):
            continue
        try:
            return datetime.fromisoformat(str(row.get("timestamp")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def opencode_db() -> Path:
    """opencode's message store (opencode 1.x keeps it in SQLite under its data dir)."""
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "opencode" / "opencode.db"


def _typed_into_opencode(text: str) -> bool:
    """Stricter than claude: plugins (e.g. oh-my-opencode's "[SYSTEM DIRECTIVE: ...]" loops,
    "<system-reminder>" notices) add user-role text with no mark of their own, and an orchestrator
    could start such a loop itself. So text starting with "[" or "<" never counts ("[hctrl]" too)."""
    return not text.lstrip().startswith(("[", "<"))


def _opencode1_last_prompt(con, session_id: str) -> float | None:
    """opencode 1.x layout: message + part, role in message.data. Parts opencode adds itself are
    marked synthetic and do not count."""
    rows = con.execute(
        "SELECT m.id, m.time_created, p.data FROM message m JOIN part p ON p.message_id = m.id "
        "WHERE m.session_id = ? AND json_extract(m.data, '$.role') = 'user' "
        "ORDER BY m.time_created DESC, p.id LIMIT 2000", (session_id,)).fetchall()
    for _mid, created, data in rows:  # newest first; any typed part makes its message count
        try:
            part = json.loads(data)
        except ValueError:
            continue
        if not isinstance(part, dict) or part.get("type") != "text" or part.get("synthetic"):
            continue
        text = part.get("text")
        if isinstance(text, str) and text.strip() and _typed_into_opencode(text):
            try:
                return float(created) / 1000
            except (TypeError, ValueError):
                return None
    return None


def _opencode2_last_prompt(con, session_id: str) -> float | None:
    """opencode 2.x layout: session_message, type 'user' = typed text (data.text). Its own notices are
    type 'synthetic'; assistant/system/idle/compaction rows are not input."""
    rows = con.execute(
        "SELECT time_created, data FROM session_message WHERE session_id = ? AND type = 'user' "
        "ORDER BY time_created DESC LIMIT 2000", (session_id,)).fetchall()
    for created, data in rows:
        try:
            body = json.loads(data)
        except (TypeError, ValueError):
            continue
        text = body.get("text") if isinstance(body, dict) else None
        if isinstance(text, str) and text.strip() and _typed_into_opencode(text):
            try:
                return float(created) / 1000
            except (TypeError, ValueError):
                return None
    return None


def opencode_last_user_prompt(session_id: str) -> float | None:
    """When a person last typed into opencode session `session_id` (epoch), from opencode's database
    (read-only). 1.x and 2.x keep messages in different tables of the same file; session ids do not
    overlap, so both are tried (each tolerates its table missing) and the newer result wins."""
    if not re.fullmatch(r"ses_[0-9A-Za-z]{8,80}", session_id or ""):
        return None
    path = opencode_db()
    if not path.is_file():
        return None
    import sqlite3
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return None
    found = []
    try:
        for read in (_opencode1_last_prompt, _opencode2_last_prompt):
            try:
                found.append(read(con, session_id))
            except sqlite3.Error:
                continue
    finally:
        con.close()
    found = [t for t in found if t is not None]
    return max(found) if found else None


def _budget(ctx, tab: TabCfg) -> dict:
    """The tab's ask budget; a newer instruction typed into the orchestrator starts a fresh one
    (only `hctrl ask` used to, so talking to the orchestrator directly hit the limit after 2 hours)."""
    budget = read_json(_budget_path(ctx, tab)) or {"started": time.time(), "steps": 0, "repeats": {}}
    if tab.orchestrator is not None:
        typed = last_user_prompt(ctx, tab.orchestrator.name)
        if typed is not None and typed > float(budget.get("started") or 0):
            budget = {"started": typed, "steps": 0, "repeats": {}, **{k: v for k, v in budget.items() if k == "asked"}}
    return budget


# ------------------------------------------------------------ orchestrator job ledger
# When each job an orchestrator started with hctrl send/run was running. Kept in secure_dir: run.json
# lives under .herdr-flow/runs, which work agents can edit, so it must not decide the time limit.
JOB_LEDGER_KEEP_S = 7 * 86400
UNSTARTED_GRACE_S = 120.0  # a recorded job whose worker has not started yet still counts as waiting


def _ledger_path(project):
    return project.secure_dir / "orch-jobs.json"


def record_orch_job(ctx, actor: Actor, rec: dict) -> None:
    """Called by hctrl send/run after the job record exists. Only an orchestrator's jobs are kept."""
    if actor.kind != "orch":
        return
    path = _ledger_path(ctx.project)
    with file_lock(path.with_suffix(".lock")):
        jobs = read_json(path) or {}
        cut = time.time() - JOB_LEDGER_KEEP_S
        jobs = {k: v for k, v in jobs.items() if float(v.get("created") or 0) > cut}
        jobs.setdefault(rec["id"], {"orch": actor.name, "created": rec["created"], "spans": []})  # --continue: keep its spans
        write_json(path, jobs)


def orch_job_span(project, run_id: str, start: bool) -> None:
    """The worker of an orchestrator's job starts (start=True) or stops running it. Jobs not in the
    ledger (the user's own) are ignored."""
    path = _ledger_path(project)
    if not path.exists():
        return
    with file_lock(path.with_suffix(".lock")):
        jobs = read_json(path) or {}
        job = jobs.get(run_id)
        if job is None:
            return
        spans = job.setdefault("spans", [])
        now = time.time()
        if start:
            pid = os.getpid()
            spans.append({"start": now, "pid": pid, "pid_start": proc_start(pid)})
        elif spans and spans[-1].get("end") is None:
            spans[-1]["end"] = now
        else:
            return
        write_json(path, jobs)


def _orch_minutes(ctx, actor: Actor, started: float) -> float:
    """Minutes the orchestrator itself has used since `started`: wall time minus the time its own
    hctrl send/run jobs were running and the time it rested (idle/done, recorded by the hc tab watcher). A work agent busy on a long job must not use up the
    orchestrator's time limit (seen live: one 2-hour job, then every hctrl send was refused)."""
    now = time.time()
    spans = []
    for job in (read_json(_ledger_path(ctx.project)) or {}).values():
        if job.get("orch") != actor.name:
            continue
        runs = job.get("spans") or []
        if not runs and now - float(job.get("created") or 0) < UNSTARTED_GRACE_S:
            runs = [{"start": job.get("created"), "end": None, "unstarted": True}]
        for sp in runs:
            end = sp.get("end")
            if end is None and not sp.get("unstarted"):
                if not same_process_alive(sp.get("pid"), sp.get("pid_start")):
                    continue  # its worker died: nobody is working, so the orchestrator is not waiting
            lo = max(float(sp.get("start") or 0), started)
            hi = min(float(end if end is not None else now), now)
            if hi > lo:
                spans.append((lo, hi))
    from .progress import idle_spans  # the hc tab watcher's record of the orchestrator resting (idle/done): no watcher, no spans
    for lo, hi in idle_spans(ctx.project, actor.name):
        lo, hi = max(lo, started), min(hi, now)
        if hi > lo:
            spans.append((lo, hi))
    waited, cur_lo, cur_hi = 0.0, None, None
    for lo, hi in sorted(spans):  # union, so parallel jobs and idle time count once
        if cur_hi is None or lo > cur_hi:
            if cur_hi is not None:
                waited += cur_hi - cur_lo
            cur_lo, cur_hi = lo, hi
        else:
            cur_hi = max(cur_hi, hi)
    if cur_hi is not None:
        waited += cur_hi - cur_lo
    return max(0.0, now - started - waited) / 60


def check_scope(ctx, actor: Actor, targets: list[str]) -> None:
    """Who may give work to `targets` (send / run / loop). Uses no budget."""
    if actor.kind == "foreign":
        raise ScopeError("다른 프로젝트의 agent 창에서는 이 프로젝트를 조작할 수 없습니다")
    if actor.unknown:
        raise ScopeError(actor.unknown)
    if actor.kind == "agent":
        raise ScopeError("작업 agent는 hctrl send/run으로 다른 agent에게 지시할 수 없습니다")
    if actor.kind != "orch":
        return
    tab = ctx.cfg.tab(actor.tab)
    foreign = [t for t in targets if (ctx.cfg.member(t) is None or ctx.cfg.member(t).tab != tab.name)]
    if foreign:
        raise ScopeError(f"다른 탭의 agent에게는 지시할 수 없습니다: {', '.join(foreign)}")
    if actor.name in targets:
        raise ScopeError("orchestrator 자신에게는 지시할 수 없습니다")


def enforce(ctx, actor: Actor, targets: list[str], prompt: str | None) -> None:
    """Called before hctrl send/run. No-op for the user; checks scope + budget for an orchestrator."""
    check_scope(ctx, actor, targets)
    if actor.kind != "orch":
        return
    tab = ctx.cfg.tab(actor.tab)
    from . import unattended as ua
    path = _budget_path(ctx, tab)
    interval = ua.interval_state(ctx, tab)  # an `hctrl auto on` interval's own budget replaces the per-ask caps
    with _budget_lock(ctx, tab):  # parallel tool calls must not both pass the same budget check
        budget = _budget(ctx, tab)
        lim = tab.limits
        if not interval:
            minutes = _orch_minutes(ctx, actor, budget["started"])
            if budget["steps"] >= lim["max_steps_per_ask"]:
                _limit(ctx, tab, f"hctrl ask 1회당 지시 상한 {lim['max_steps_per_ask']}회에 도달했습니다")
            if minutes >= lim["max_minutes_per_ask"]:
                _limit(ctx, tab, f"hctrl ask 1회당 시간 상한 {lim['max_minutes_per_ask']}분에 도달했습니다")
        if prompt is not None:
            for t in targets:
                key = f"{t}:{digest(prompt.strip())}"
                if budget["repeats"].get(key, 0) >= lim["max_retries_per_agent"]:
                    _limit(ctx, tab, f"'{t}'에게 같은 지시를 {lim['max_retries_per_agent']}회 반복했습니다")
                budget["repeats"][key] = budget["repeats"].get(key, 0) + 1
        if interval:
            flood = ua.note_use(ctx, tab, "steps")
            if flood:
                _limit(ctx, tab, flood)
        budget["steps"] += 1
        write_json(path, budget)


def consume_answer(ctx, actor: Actor, tab: TabCfg) -> None:
    """Count one `hctrl answer` by an orchestrator against max_answers_per_ask (hctrl enforces it);
    inside an `hctrl auto on` interval its own budget and flood guard apply instead."""
    from . import unattended as ua
    interval = ua.interval_state(ctx, tab)
    path = _budget_path(ctx, tab)
    with _budget_lock(ctx, tab):
        budget = _budget(ctx, tab)
        used = budget.get("answers", 0)
        cap = ua.runtime_policy(ctx, tab)["max_answers_per_ask"]
        if not interval and used >= cap:
            _limit(ctx, tab, f"hctrl ask 1회당 답변 상한 {cap}회에 도달했습니다")
        if interval:
            flood = ua.note_use(ctx, tab, "answers")
            if flood:
                _limit(ctx, tab, flood)
        budget["answers"] = used + 1
        write_json(path, budget)


def guard(ctx, actor: Actor, command: str, targets: list[str] | None = None,
          budget: bool = False) -> None:
    """Gate for hctrl commands other than send/run. Users may do anything; work agents may only read;
    an orchestrator may act on its own tab only (optionally consuming its ask budget)."""
    if actor.kind == "user":
        return
    if actor.kind == "foreign":
        raise ScopeError(f"다른 프로젝트의 agent 창에서는 'hctrl {command}'를 사용할 수 없습니다")
    if actor.unknown:
        raise ScopeError(actor.unknown)
    if actor.kind == "agent":
        raise ScopeError(f"작업 agent는 'hctrl {command}'를 사용할 수 없습니다")
    if targets is None:
        raise ScopeError(f"orchestrator는 'hctrl {command}'를 사용할 수 없습니다 (사용자 전용)")
    if budget:
        enforce(ctx, actor, targets, None)
        return
    tab = ctx.cfg.tab(actor.tab)
    foreign = [t for t in targets if ctx.cfg.member(t) is None or ctx.cfg.member(t).tab != tab.name]
    if foreign:
        raise ScopeError(f"다른 탭 대상에는 'hctrl {command}'를 쓸 수 없습니다: {', '.join(foreign)}")


def _limit(ctx, tab: TabCfg, msg: str) -> None:
    ctx.h.notify(f"hctrl: 탭 {tab.name} orchestrator 상한", msg)
    raise LimitExceeded(msg + ". 사용자에게 상황을 보고하고 멈추세요. "
                        "(상한은 사용자가 orchestrator 창에 새 지시를 입력하거나 hctrl ask로 지시할 때 초기화됩니다)")


def ask(ctx, tab_name: str, text: str) -> None:
    tab = ctx.cfg.tab(tab_name)
    if tab is None:
        raise KeyError(f"탭 '{tab_name}'이 설정에 없습니다")
    if tab.orchestrator is None:
        raise RuntimeError(f"탭 '{tab.name}'에는 orchestrator가 없습니다 (orchestrator: none). "
                           f"정해진 순서 실행은 hctrl run <flow>를 쓰세요")
    from . import relay
    if relay.is_answer(text):  # typed into the window it would be taken for the user's answer there
        raise RuntimeError("답 형식의 글은 orchestrator 창에 보내지 않습니다. 터미널에서는 `hctrl answer <id> allow|deny|<번호>`를 쓰세요")
    name = orch_name(tab.name)
    from .up import clear_pending_brief, live_agent_status, pending_brief_path
    st = live_agent_status(ctx, name)  # adopts an orchestrator started by hand in its pane
    if st is None:
        raise RuntimeError(f"orchestrator '{name}'가 실행 중이 아닙니다 (hctrl restart {name})")
    if st == "blocked":
        raise RuntimeError(f"orchestrator '{name}'가 승인 대기 중입니다. 화면에서 먼저 처리하세요")
    if st not in ("idle", "done"):
        raise RuntimeError(f"orchestrator '{name}'가 작업 중({st})입니다. 끝난 뒤 다시 지시하세요")
    from .orchresume import draft_in_pane
    if draft_in_pane(ctx.h, (ctx.state.member(name) or {}).get("pane_id"), tab.orchestrator.kind):
        raise RuntimeError(f"orchestrator '{name}'의 입력창에 보내지 않은 글이 있습니다. 화면에서 보내거나 지운 뒤 다시 지시하세요")
    from . import ctxlimit
    if ctxlimit.broken(ctx, name, st):
        raise RuntimeError(f"orchestrator '{name}'의 대화가 context 한도로 망가졌습니다. 곧 새 대화로 재시작합니다(watcher). "
                           f"급하면 hctrl restart {name} --no-handoff")
    from . import fallback
    if fallback.record(ctx.project, name):  # a new request starts on the configured model again
        result = fallback.revert(ctx, name)
        if result == "reverted" and tab.orchestrator.kind == "claude":
            from .runner import wait_ready_grace
            wait_ready_grace(ctx, name)  # it was restarted
        elif result == "pending":
            print(f"[hctrl] {name}: 설정 모델로 되돌리지 못했습니다. 이번 지시는 fallback 모델이 처리하고, 쉬면 되돌립니다", file=sys.stderr)
    start_ask(ctx, tab)
    pb = pending_brief_path(ctx, name)
    if pb:
        text = f"[hctrl] 먼저 {pb} 파일을 읽고 그 역할과 규칙을 따르세요.\n\n{text}"
    try:
        ctx.h.agent_prompt(name, text, wait=False)
    except HerdrError as e:
        raise RuntimeError(f"orchestrator에게 전달 실패: {e}") from e
    if pb:
        clear_pending_brief(ctx, name)
