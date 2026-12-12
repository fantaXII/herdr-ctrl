"""A turn that failed on the configured model goes on in the SAME conversation on `fallback_model` (docs/llm-fallback.md).

Shared by whoever sees the failure (runner.py for work agents; the orchestrator's resume can use it the same way):
`target()` says whether and to what to switch, `switch()` does it per kind, `revert()` goes back.

- claude: the conversation is restarted with `--resume <id> --model <fallback>` (§2.6). Overload (529/500) is claude's own
  `fallbackModel` setting (statusline.claude_settings), hctrl does nothing for it. Without a configured `model` there is
  nothing to return to, so hctrl does not switch such an agent.
- opencode 2.x: the session's model is changed through the service API (oc2.switch_model). 1.x and agy: not supported.

What is in force is kept per agent in the private state home (agents cannot write it), until reverted. Any ordinary start
of the agent uses the configured model again and drops the record (up.start_agent)."""
from __future__ import annotations

import json
import re
import time

from .state import LockBusy, read_json, write_json

# claude's screen says "API Error" for everything: only these are worth another model. A request the API refuses
# (400, invalid request, content policy, too long) would be refused by the other model too.
TRANSIENT_RE = re.compile(r"\b429\b|\b5\d\d\b|overloaded|rate[ _-]?limit|too many requests|ECONNREFUSED|ECONNRESET|ETIMEDOUT|"
                          r"fetch failed|Unable to connect|접속자가 너무 많|잠시 후 다시", re.I)
REFUSED_RE = re.compile(r"\b400\b|invalid[_ -]request|content[_ -](?:policy|filter)|prompt is too long", re.I)


class Unavailable(Exception):
    """The switch could not be tried (nothing was touched): the caller goes on as without a fallback model."""


class SwitchFailed(Exception):
    """The switch was tried and the agent is not on the fallback model in its conversation."""


# ------------------------------------------------------------- the record
def _path(project, name: str):
    return project.secure_dir / "fallback" / f"{name}.json"


def record(project, name: str) -> dict | None:
    rec = read_json(_path(project, name))
    return rec if isinstance(rec, dict) and rec.get("to") else None


def _save(project, name: str, rec: dict) -> None:
    path = _path(project, name)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json(path, rec)


def update(project, name: str, **changes) -> None:
    rec = record(project, name)
    if rec is not None:
        _save(project, name, {**rec, **changes})


def clear(project, name: str) -> None:
    _path(project, name).unlink(missing_ok=True)


def note(project, name: str) -> str | None:
    """For `hctrl status`."""
    rec = record(project, name)
    if rec is None:
        return None
    return f"fallback 중: {rec['to']}" + (" (원래 모델로 복귀 대기)" if rec.get("pending") else "")


# ------------------------------------------------------------- whether
def kind_of(project, m) -> str | None:
    """"claude" / "opencode" when hctrl can switch this member's conversation, else None."""
    if m is None or not m.is_agent:
        return None
    if m.kind == "claude":
        return "claude"
    if m.kind == "opencode":
        from .ocadapter import is_v2
        return "opencode" if is_v2(project) else None
    return None


def _session_id(project, name: str) -> str | None:
    from .up import load_sessions
    rec = load_sessions(project).get(name)
    return rec.get("id") if isinstance(rec, dict) else None


def _service():
    from . import oc2
    svc = oc2.current_service()
    if svc is None:
        raise Unavailable("opencode 서비스를 찾지 못했습니다")
    return svc


def _provider(ctx, m) -> str | None:
    if m.model and "/" in m.model:
        return m.model.split("/", 1)[0]
    from . import oc2
    sid = _session_id(ctx.project, m.name)
    try:
        cur = oc2.session_model(_service(), sid) if sid else None
    except (Unavailable, oc2.OcError):
        return None
    return cur["providerID"] if cur else None


def target(ctx, name: str, error: str, reason: str, extra_patterns: list[str] | None = None) -> str | None:
    """The model to go on with after `error` ('limit'|'retry'|'auth') of agent `name`, or None: keep the usual handling.
    limit: at once (opencode: not to the same provider, whose quota is the one used up). claude: its 5-hour and most weekly
    limits are the account's, not one model's, so the other model is tried and, when it is limited too, the caller waits for
    the reset instead of failing.
    retry: the CLI's own retries are over when hctrl sees it. auth: never (the user has to fix it)."""
    m = ctx.cfg.member(name)
    kind = kind_of(ctx.project, m)
    fb = m.fallback_model if kind else None
    if not fb or fb == m.model or error not in ("limit", "retry"):
        return None
    if kind == "claude":
        if not m.model:
            return None
        if error == "retry":
            extra = any(re.search(re.escape(p), reason, re.I) for p in extra_patterns or [])
            if REFUSED_RE.search(reason) or not (extra or TRANSIENT_RE.search(reason)):
                return None
    elif error == "limit" and _provider(ctx, m) == fb.split("/", 1)[0]:
        return None
    return fb


# ------------------------------------------------------------- switch / revert
def switch(ctx, name: str, to: str, lock_owner: str | None = None, extra: dict | None = None) -> None:
    """Move agent `name`'s conversation to model `to`. The caller then tells it to go on. `extra` is kept in the record.
    LockBusy (the claude restart could not take the lock) is let through: nothing was touched."""
    m = ctx.cfg.member(name)
    base = {"to": to, "from": m.model, "at": time.time(), **(extra or {})}
    if m.kind == "claude":
        from .watch import restart
        if not _session_id(ctx.project, name) and not _live_session(ctx, name):
            raise Unavailable("이어 갈 대화를 찾지 못했습니다")
        try:
            res = restart(ctx, name, handoff=False, wait_working=False, resume=True, tell=False, lock_owner=lock_owner, model=to)
        except LockBusy:
            raise
        except Exception as e:  # noqa: BLE001 - whatever stops the restart
            raise SwitchFailed(f"재시작하지 못했습니다: {e}") from e
        if "(대화 유지)" not in res:
            raise SwitchFailed(f"같은 대화로 이어 시작하지 못했습니다: {res}")
        _save(ctx.project, name, {**base, "kind": "claude"})
        return
    from . import oc2
    sid, obj = _session_id(ctx.project, name), oc2.model_object(to)
    if not sid or obj is None:
        raise Unavailable("이어 갈 대화를 찾지 못했습니다")
    svc = _service()
    try:
        before = oc2.session_model(svc, sid)
        oc2.switch_model(svc, sid, obj)
    except oc2.OcError as e:
        raise Unavailable(f"모델을 바꾸지 못했습니다: {e}") from e
    _save(ctx.project, name, {**base, "kind": "opencode", "session": sid, "set": obj, "before": before})


def _live_session(ctx, name: str) -> bool:
    from .up import live_session
    return bool(live_session(ctx, name))


def _same(a: dict, b: dict) -> bool:
    return a.get("id") == b.get("id") and a.get("providerID") == b.get("providerID") and \
        (not b.get("variant") or a.get("variant") == b.get("variant"))


def revert(ctx, name: str, lock_owner: str | None = None) -> str | None:
    """Back to the configured model. None: nothing was switched. "reverted"; "kept": the user chose another model since
    (opencode), which is left alone; "pending": it cannot be done now (the agent is busy, or the call failed), the record
    stays and the next use of the agent tries again."""
    from . import unattended as ua
    rec = record(ctx.project, name)
    if rec is None:
        return None
    m = ctx.cfg.member(name)
    tab = ctx.cfg.tab_of(name) if m else None
    who = {"agent": name, "tab": tab.name if tab else "?"}
    role = {"role": "orchestrator"} if m is not None and m.type == "orch" else {}

    def pending(why: str) -> str:
        if not rec.get("pending"):
            _save(ctx.project, name, {**rec, "pending": True})
            ua.audit(ctx.project, "llm_fallback_revert", who, model=rec["to"], result="pending", reason=why[:200], **role)
        return "pending"

    def done(result: str) -> str:
        clear(ctx.project, name)
        ua.audit(ctx.project, "llm_fallback_revert", who, model=rec["to"], to=m.model if m else None, result=result, **role)
        return result

    if m is None:
        clear(ctx.project, name)
        return None
    if rec.get("kind") == "claude":
        from .herdr import READY_STATES, agent_status
        from .watch import restart
        st = agent_status(ctx.h, name)
        if st is None:
            return done("reverted")  # not running: its next start uses the configured model
        if st not in READY_STATES:
            return pending(f"agent 상태 {st}")
        try:
            restart(ctx, name, handoff=False, wait_working=False, resume=True, tell=False, lock_owner=lock_owner)
        except Exception as e:  # noqa: BLE001 - tried again at the next use
            return pending(str(e))
        return done("reverted")  # (start_agent dropped the record already)
    from . import oc2
    sid = _session_id(ctx.project, name)
    if sid != rec.get("session"):
        return done("reverted")  # another conversation: it was made with the configured model
    try:
        svc = _service()
        cur = oc2.session_model(svc, sid)
        if cur and not _same(cur, rec.get("set") or {}):
            return done("kept")
        back = oc2.model_object(m.model) or rec.get("before")
        if not back:
            return done("kept")
        oc2.switch_model(svc, sid, back)
    except (Unavailable, oc2.OcError) as e:
        return pending(str(e))
    return done("reverted")


# ------------------------------------------------------------- claude's record of the turn
def claude_turn_failed(ctx, name: str, since: float) -> bool | None:
    """Did the newest turn of claude agent `name` since `since` end in an API error? None: its transcript cannot tell.
    The screen of a restarted claude replays the old error, so after a switch the screen alone proves nothing."""
    from .ctxlimit import _row_time, row_at_or_after
    from .herdr import HerdrError
    from .orchestrator import TAIL_BYTES, claude_transcript
    try:
        sess = ctx.h.agent_get(name).get("agent_session")
    except (HerdrError, KeyError, AttributeError):
        return None
    path = claude_transcript(str(sess.get("value") or "")) if isinstance(sess, dict) else None
    if path is None:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            lines = f.read().splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") not in ("user", "assistant") or row.get("isSidechain"):
            continue
        at = _row_time(row)
        return bool(row.get("isApiErrorMessage")) and row_at_or_after(at, since)
    return None
