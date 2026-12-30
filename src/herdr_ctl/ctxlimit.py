"""An agent (work agent or orchestrator) whose conversation the context limit broke: how to tell, and what the new conversation is told.

Measured in docs/opencode-context-probe.md and docs/context-limit-probe-claude-agy.md. The agent CLIs deal with a
too-long conversation themselves (opencode and claude compact and retry; opencode even reports the first overflow while it
recovers), so a single overflow error is no reason to act. `dead()` says "this conversation cannot go on" only when
the CLI itself gave up, or when the last thing that happened is an overflow and it stayed that way for CTX_SETTLE_S:

- opencode 1.x: the plugin's record (`<agent>-llm.json`). A final marker (`final: true`: the compaction itself overflowed,
  or the plugin cut an endless overflow/compaction loop) counts at once. Without it, the newest record is a
  `ContextOverflowError` with no `done` after it and the agent has been idle/done since CTX_SETTLE_S.
- opencode 2.x: the bridge's `final` error (`execution.failed`): `compaction.failed` or `provider.invalid-request` (400) whose
  message is an overflow. A `compaction.failed` for another reason (the summary did not fit its template) is not.
- claude: the last user/assistant row of its transcript is an API-error answer ("Prompt is too long", "Request too
  large") and nothing followed it for CTX_SETTLE_S while the agent is idle/done.
- agy and the rest: never (not measured).

The same judgement serves a tab's ORCHESTRATOR (orchctx.py restarts it): its records are the same plugin (1.x) and bridge (2.x)
files, its transcript the same claude jsonl. llm_status stays None for these errors on purpose, so orchresume never types
"continue" into such a conversation."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

CTX_SETTLE_S = 20.0
CTX_LOOP_MAX = 5  # plugin: overflow errors in a row without a normal answer before it cuts the turn (ocadapter.RECORD_JS)
GIT_LINES = 40
READY = ("idle", "done")

# What the providers and the CLIs say when the request does not fit (docs: opencode-context-probe 2.1, claude probe A1).
CONTEXT_RE = re.compile(
    r"prompt is too long|prompt too long|context[_ -]?length[_ -]?exceeded|maximum context length|exceeds? (?:the )?(?:model'?s )?context window|"
    r"input token count.{0,40}exceeds|input is too long|request[_ ]too[_ ]large|request exceeds the maximum allowed|"
    r"too large to compact|cannot be reduced further|context window exceeds|context limit reached|model_context_window_exceeded|"
    r"reduce the length of the messages|exceed(?:s|ed)? context limit", re.I)
RESTART_NOTICE = ("[hctrl] 이전 대화가 context 한도를 넘어 새 대화로 다시 시작했습니다. 이전 대화 내용은 없습니다. "
                  "작업 폴더 상태를 확인하고 이어서 하세요. 이미 한 일은 반복하지 마세요.")
GIVEUP_MSG = "새 대화에서도 context 한도 초과 — 모델 한도/brief 크기 확인 필요"
OFF_MSG = "context 한도 초과로 대화를 이어 갈 수 없습니다 (정책 llm_context_restart: false)"


class _Lazy:
    """herdr's status, asked only when a record or transcript row already says there is something to judge (the runner's
    status polls are counted by its tests, and most checks find nothing)."""

    def __init__(self, status):
        self._s, self._done = status, not callable(status)

    def get(self):
        if not self._done:
            self._s, self._done = self._s(), True
        return self._s


def settle_s() -> float:
    return float(os.environ.get("HC_CTX_SETTLE_S", CTX_SETTLE_S))


def is_overflow(text) -> bool:
    return isinstance(text, str) and CONTEXT_RE.search(text) is not None


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _last_record(rec, since: float) -> dict | None:
    """The newest error/done/interrupted/stall record at or after `since`."""
    events = rec.get("events") if isinstance(rec, dict) else None
    last = [e for e in events or [] if isinstance(e, dict) and e.get("type") in ("error", "done", "interrupted", "stall")
            and e.get("ts", 0) >= since]
    return last[-1] if last else None


def _opencode(ctx, name: str, since: float, status: str | None, now: float):
    from .ocadapter import adapter_for
    ad = adapter_for(ctx.project)
    if ad is None or not hasattr(ad, "llm_path"):
        return None, None
    e = _last_record(_read_json(ad.llm_path(ctx.project, name)), since)
    if e is None or e.get("type") != "error":
        return None, None  # nothing, or the turn ended normally / was stopped after it
    msg = str(e.get("message") or "")
    if getattr(ad, "major", 1) >= 2:
        n = str(e.get("name") or "")
        if not e.get("final") or status.get() == "working":
            return None, None
        if n == "compaction.failed" or n == "provider.invalid-request" or e.get("statusCode") == 400:
            if is_overflow(msg):
                return f"context 한도 초과 (opencode 2.x {n}: {msg[:120]})", None
        return None, None
    if e.get("name") != "ContextOverflowError":
        return None, None
    if e.get("final"):  # the compaction overflowed too, or the plugin cut an endless loop
        return ("context 한도 초과: " + ("무한 반복을 끊음" if e.get("loop") else "compaction도 실패") + f" ({msg[:120]})"), None
    if status.get() not in READY:
        return None, None  # still working on it (opencode compacts and retries by itself)
    left = float(e.get("ts", 0)) + settle_s() - now
    if left > 0:
        return None, left
    return f"context 한도 초과 (opencode 1.x: {msg[:120]}, {settle_s():g}초 동안 복구되지 않음)", None


ROW_TIME_SLACK = 0.001  # a transcript row's timestamp has millisecond resolution (truncated): a row written right after `since` can read up to 1 ms earlier


def row_at_or_after(at: float | None, since: float) -> bool:
    return at is not None and at + ROW_TIME_SLACK >= since


def _row_time(row: dict) -> float | None:
    try:
        return datetime.fromisoformat(str(row.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _row_text(row: dict) -> str:
    m = row.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    if isinstance(c, str):
        return c
    return " ".join(str(p.get("text") or "") for p in c or [] if isinstance(p, dict))


def _claude(ctx, name: str, since: float, status: str | None, now: float):
    from .herdr import HerdrError
    from .orchestrator import TAIL_BYTES, claude_transcript
    try:
        a = ctx.h.agent_get(name)
    except (HerdrError, KeyError):
        return None, None
    sess = a.get("agent_session") if isinstance(a, dict) else None
    path = claude_transcript(str((sess or {}).get("value") or "")) if isinstance(sess, dict) else None
    if path is None:
        return None, None
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            lines = f.read().splitlines()
    except OSError:
        return None, None
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") not in ("user", "assistant") or row.get("isSidechain"):
            continue
        # the newest turn row decides: a user row after the error (a new prompt) or a normal answer means it went on
        if row.get("type") != "assistant" or not row.get("isApiErrorMessage"):
            return None, None
        text = _row_text(row)
        at = _row_time(row)
        if not row_at_or_after(at, since) or not is_overflow(text):
            return None, None
        if status.get() not in READY:
            return None, None
        left = at + settle_s() - now
        if left > 0:
            return None, left
        return f"context 한도 초과 (claude: {text[:120]})", None
    return None, None


def check(ctx, name: str, since: float, status, now: float | None = None):
    """(reason, wait_s) (`status`: a herdr status or a callable returning it): reason when the conversation of work agent `name` cannot go on; else wait_s = how long until a
    candidate (an overflow that may still be recovering) turns into a reason, or None when there is none."""
    now = time.time() if now is None else now
    status = _Lazy(status)
    m = ctx.cfg.member(name)
    if m is None or not m.is_agent:
        return None, None
    if m.kind == "opencode":
        return _opencode(ctx, name, since, status, now)
    if m.kind == "claude":
        return _claude(ctx, name, since, status, now)
    return None, None


def dead(ctx, name: str, since: float, status, now: float | None = None) -> str | None:
    return check(ctx, name, since, status, now)[0]


def git_status_lines(root: Path, limit: int = GIT_LINES) -> list[str]:
    try:
        p = subprocess.run(["git", "-C", str(root), "status", "--short"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    if p.returncode != 0:
        return []
    lines = p.stdout.splitlines()
    return lines[:limit] + ([f"... (외 {len(lines) - limit}줄)"] if len(lines) > limit else [])


def new_conversation_prompt(text: str, out: Path, prev: Path | None, git_lines: list[str], brief: str | None = None,
                            safety_note: str = "") -> str:
    """The first instruction of the new conversation: notice, the step's own instruction unchanged, the result file, and
    what the working folder looks like (`git status --short`, capped) with the path of a partial result. No file content:
    it must not make the new conversation overflow again."""
    parts = []
    if brief:
        parts.append(f"[hctrl] 먼저 {brief} 파일을 읽고 그 역할과 규칙을 따르세요.")
    parts += [RESTART_NOTICE, "", text, "", f"[hctrl] 작업이 끝나면 결과 요약을 이 파일에 쓰세요: {out}"]
    if prev:
        parts.append(f"[hctrl] 이전 단계 결과: {prev}" + (f" — {safety_note}" if safety_note else ""))
    try:
        partial = out.exists() and out.stat().st_size > 0
    except OSError:
        partial = False
    if partial:
        parts.append(f"[hctrl] 이전 대화가 쓰던 부분 결과 파일이 있습니다(내용은 붙이지 않음): {out}")
    if git_lines:
        parts.append("[hctrl] 작업 폴더의 변경 (git status --short):")
        parts.extend(git_lines)
    else:
        parts.append("[hctrl] 작업 폴더에 git 변경이 없거나 git 상태를 읽지 못했습니다.")
    return "\n".join(parts)


# ---------------------------------------------------------------- the orchestrator's new conversation
HUMAN_MAX = 3  # the user's last requests quoted to the new conversation
HUMAN_BYTES = 4096  # ... in total
WORK_FILES = 5
JOBS_MAX = 8
QUESTIONS_MAX = 5
USER_NOTICE = ("[hctrl] 이전 대화가 context 한도를 넘어 새 대화로 다시 시작했습니다. 이전 대화 내용은 없습니다. 아래를 확인하고 "
               "하던 일을 이어서 하세요. 이미 끝난 일이면 결과만 확인해 사용자에게 보고하세요. 같은 지시를 작업자에게 중복으로 보내지 마세요.")
ORCH_GIVEUP_MSG = "새 대화에서도 context 한도 초과 — 자동 재시작을 멈춥니다. 모델 한도/brief 크기를 확인하고 창에서 이어 가세요"
ORCH_OFF_MSG = "context 한도 초과로 대화를 이어 갈 수 없습니다 (정책 llm_context_restart: false) — 창에서 새 대화로 시작하세요 (hctrl restart <이름> --no-handoff)"


BLOCKED_WAIT_S = 10.0


def wait_unblocked(h, name: str, limit_s: float | None = None) -> None:
    """opencode 1.x shows `blocked` for a moment after the final overflow error is recorded (measured live: the plugin's marker is
    written while herdr still says blocked, ~0.5 s before idle), and `watch.restart` refuses a blocked agent that may be waiting for
    an approval. Give that moment time to pass; a state that stays blocked (2.x) is restart's own business (`stuck`)."""
    from .herdr import HerdrError, agent_status
    end = time.time() + (BLOCKED_WAIT_S if limit_s is None else limit_s)
    while time.time() < end:
        try:
            if agent_status(h, name) != "blocked":
                return
        except HerdrError:
            return
        time.sleep(0.5)


def _typed(text: str, kind: str) -> bool:
    from .orchestrator import _typed_by_user, _typed_into_opencode
    return _typed_into_opencode(text) if kind == "opencode" else _typed_by_user(text)


def _iso(value) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _claude_human(sid: str, whole: bool = False) -> list[tuple] | None:
    from .orchestrator import TAIL_BYTES, _user_text, claude_transcript
    path = claude_transcript(sid)
    if path is None:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            start = max(0, f.tell() - TAIL_BYTES)
            f.seek(start)
            lines = f.read().splitlines()
            out = _claude_rows(lines, _user_text)
            if whole and start and not out:  # the last thing typed is further back than the tail
                f.seek(0)
                out = _claude_rows(f, _user_text)
    except OSError:
        return None
    return out


def _claude_rows(lines, user_text) -> list[tuple]:
    out = []
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("isSidechain"):  # a subagent's prompt is written by the agent
            continue
        t = user_text(row)
        if t is not None and _typed(t, "claude"):
            out.append((_iso(row.get("timestamp")), t.strip()))
    return out


def _ms(value) -> float | None:
    return value / 1000 if isinstance(value, (int, float)) else None


def _opencode_v1_human(sid: str) -> list[tuple] | None:
    """What a person typed into the session (opencode.db, read-only): parts opencode added itself are synthetic."""
    import re
    import sqlite3
    from .orchestrator import opencode_db
    if not re.fullmatch(r"ses_[0-9A-Za-z]{8,80}", sid or ""):
        return None
    path = opencode_db()
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute(
                "SELECT m.id, p.data, m.time_created FROM message m JOIN part p ON p.message_id = m.id "
                "WHERE m.session_id = ? AND json_extract(m.data, '$.role') = 'user' "
                "ORDER BY m.time_created DESC, m.id, p.id LIMIT 400", (sid,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    by: dict[str, list[str]] = {}
    order: list[str] = []
    when: dict[str, float | None] = {}
    for mid, data, created in rows:
        try:
            part = json.loads(data)
        except ValueError:
            continue
        if not isinstance(part, dict) or part.get("type") != "text" or part.get("synthetic") or part.get("ignored") \
                or not isinstance(part.get("text"), str):
            continue
        if mid not in by:
            order.append(mid)
            when[mid] = _ms(created)
        by.setdefault(mid, []).append(part["text"])
    texts = [(when[m], "".join(by[m]).strip()) for m in reversed(order)]  # oldest first
    return [(at, t) for at, t in texts if t and _typed(t, "opencode")]


def _v2_text(m: dict) -> str:
    c = m.get("text", m.get("content", m.get("parts")))
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(str(p.get("text") or "") if isinstance(p, dict) else str(p) for p in c if not isinstance(p, dict) or p.get("type") in (None, "text"))
    return ""


def _opencode_v2_human(sid: str, whole: bool = False) -> list[tuple] | None:
    from . import oc2
    svc = oc2.current_service()
    if svc is None or not sid:
        return None
    try:
        res = svc.request("GET", f"/api/session/{sid}/message")
    except oc2.OcError:
        return None
    msgs = [m for m in (res.get("data") if isinstance(res, dict) else res) or [] if isinstance(m, dict) and m.get("type") == "user"]
    msgs.sort(key=lambda m: (m.get("time") or {}).get("created") or 0)
    texts = [(_ms((m.get("time") or {}).get("created")), _v2_text(m).strip()) for m in msgs]
    out = [(at, t) for at, t in texts if t and _typed(t, "opencode")]
    if whole and not out and isinstance(res, dict) and res.get("cursor"):
        return None  # only a page was read (newest first): what was typed is further back
    return out


def _agy_human(cid: str) -> list[tuple] | None:
    from . import agy
    from .orchestrator import TAIL_BYTES
    path = agy.transcript_path(cid)
    if path is None:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            lines = f.read().splitlines()
    except OSError:
        return None
    out = []
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        t = agy.user_text(row)
        if t is not None and _typed(t, "claude"):
            out.append((_iso(row.get("created_at")), t.strip()))
    return out


def human_messages(ctx, name: str, whole: bool = False) -> list[tuple] | None:
    """What a person typed into `name`'s CURRENT conversation as [(epoch or None, text)], oldest first; None when it cannot
    be read. Read from the conversation's own record: claude jsonl, opencode 1.x database, opencode 2.x service, agy
    transcript. The text is as recorded (claude's `<pasted_content>` wrapper stays). hctrl's own prompts ("[hctrl]", and
    the slash commands it sent) and the CLIs' wrappers are not the person's. `whole`: look past the tail that is normally
    read when it holds nothing typed."""
    from . import explicit
    from .herdr import HerdrError
    try:
        a = ctx.h.agent_get(name)
    except (HerdrError, KeyError):
        return None
    sess = a.get("agent_session") if isinstance(a, dict) else None
    if not isinstance(sess, dict):
        return None
    sid, kind = str(sess.get("value") or ""), sess.get("agent")
    if kind == "claude":
        out = _claude_human(sid, whole)
    elif kind == "opencode":
        from .ocadapter import adapter_for
        ad = adapter_for(ctx.project)
        out = _opencode_v2_human(sid, whole) if getattr(ad, "major", 1) >= 2 else _opencode_v1_human(sid)
    elif kind == "agy":
        out = _agy_human(sid)
    else:
        return None
    return None if out is None else explicit.not_sent(ctx.project, name, out)


def human_texts(ctx, name: str) -> list[str] | None:
    """The texts of human_messages, without claude's paste wrapper."""
    from .orchestrator import unwrap_pasted
    msgs = human_messages(ctx, name)
    return None if msgs is None else [unwrap_pasted(t).strip() for _, t in msgs]


def quote_requests(texts: list[str] | None) -> list[str]:
    """The last HUMAN_MAX requests, HUMAN_BYTES in all (newest first in the budget, shown oldest first); a cut is marked."""
    if texts is None:
        return ["[hctrl] 사용자의 마지막 요청을 이전 대화 기록에서 읽지 못했습니다. 아래 작업 상태로 판단하고, 확실하지 않으면 사용자에게 무엇을 하던 중이었는지 물으세요."]
    if not texts:
        return ["[hctrl] 이전 대화 기록에 사용자가 직접 친 글이 없습니다."]
    picked, left, cut = [], HUMAN_BYTES, len(texts) > HUMAN_MAX
    for t in reversed(texts[-HUMAN_MAX:]):
        if left <= 0:
            cut = True
            break
        raw = t.encode()
        if len(raw) > left:
            t, cut = raw[:left].decode(errors="ignore"), True
        left -= min(len(raw), left)
        picked.append(t)
    head = f"[hctrl] 사용자가 마지막으로 한 요청 (이전 대화 기록에서 읽음, 오래된 것부터 {len(picked)}건" + (", 일부는 잘림" if cut else "") + "):"
    return [head] + [f"--- 요청 {i} ---\n{t}" for i, t in enumerate(reversed(picked), 1)]


def work_files(project, tab: str, limit: int = WORK_FILES) -> list[str]:
    d = project.flow_dir / "work" / tab
    found = []
    try:
        for p in d.rglob("*"):
            if p.is_file():
                found.append((p.stat().st_mtime, p))
            if len(found) > 400:
                break
    except OSError:
        pass
    found.sort(key=lambda x: -x[0])
    return [f"{p.relative_to(project.root) if p.is_relative_to(project.root) else p} ({time.strftime('%m-%d %H:%M', time.localtime(t))})"
            for t, p in found[:limit]]


def job_lines(project, orch: str, limit: int = JOBS_MAX) -> list[str]:
    """The jobs/runs this orchestrator started (its ledger + the actor in run.json): id, status, result files; a run that
    says running while its worker is gone needs `hctrl resume <id>`."""
    from .orchestrator import _ledger_path
    from .runner import list_runs
    from .state import read_json, same_process_alive
    ledger = read_json(_ledger_path(project)) or {}
    mine = {k for k, v in ledger.items() if isinstance(v, dict) and v.get("orch") == orch}
    runs = [r for r in list_runs(project) if r.get("id") in mine or r.get("actor") == orch]
    runs.sort(key=lambda r: float(r.get("created") or 0))
    live = [r for r in runs if r.get("status") in ("pending", "running", "question")]
    rest = [r for r in runs if r not in live]
    out = []
    for r in (rest[-3:] + live)[-limit:]:
        steps = r.get("steps") or []
        outs = [str(s.get("out")) for s in steps if s.get("out")][:3]
        line = f"{r.get('id')} ({r.get('flow')}) {r.get('status')} 단계 {int(r.get('current') or 0) + 1}/{len(steps)}"
        if "round" in r:
            line += f" {r['round']}/{r['rounds']}회차"
        if outs:
            line += " 결과 파일: " + ", ".join(outs)
        if r in live and r.get("pid") and not same_process_alive(r["pid"], r.get("pid_start")):
            line += f" — 실행 프로세스가 없습니다: `hctrl resume {r.get('id')}` 필요"
        out.append(line)
    return out


def question_lines(project, tab: str, limit: int = QUESTIONS_MAX) -> list[str]:
    from . import unattended as ua
    try:
        qs = ua.pending(project, tab)
    except OSError:
        return []
    lines = [f"{q['id']} ({q.get('agent')}): {' '.join(ua.describe(q).split())[:120]}" for q in qs[:limit]]
    return lines + ([f"... (외 {len(qs) - limit}건)"] if len(qs) > limit else [])


def orch_prompt(human: list[str] | None, files: list[str], jobs: list[str], questions: list[str], git_lines: list[str],
                brief: str | None = None, reviews: list[str] | tuple = ()) -> str:
    """The first instruction of the orchestrator's new conversation: notice, the user's last requests (quoted, capped), and
    only paths and one-line summaries of the working state. No file content: it must not overflow the new conversation."""
    parts = []
    if brief:
        parts.append(f"[hctrl] 먼저 {brief} 파일을 읽고 그 역할과 규칙을 따르세요.")
    parts += [USER_NOTICE, "", *quote_requests(human), ""]
    parts.append("[hctrl] 탭 작업 폴더의 최근 수정 파일 (내용은 붙이지 않음):" if files else "[hctrl] 탭 작업 폴더에 파일이 없습니다.")
    parts += [f"- {f}" for f in files]
    parts.append("[hctrl] 이 orchestrator가 시작한 job/run (최근):" if jobs else "[hctrl] 이 orchestrator가 시작한 job/run이 없습니다.")
    parts += [f"- {j}" for j in jobs]
    parts.append("[hctrl] 답을 기다리는 질문 (`hctrl pending`):" if questions else "[hctrl] 답을 기다리는 질문이 없습니다.")
    parts += [f"- {q}" for q in questions]
    if reviews:  # also loops the user started: no job of this orchestrator's lists them
        parts.append("[hctrl] 당신의 검토를 기다리는 loop (변경을 다 읽고 답합니다):")
        parts += [f"- {r}" for r in reviews]
    parts.append("[hctrl] 작업 폴더의 변경 (git status --short):" if git_lines else "[hctrl] 작업 폴더에 git 변경이 없거나 git 상태를 읽지 못했습니다.")
    parts += git_lines
    return "\n".join(parts)


def broken(ctx, name: str, status, now: float | None = None) -> bool:
    """Is `name`'s conversation dead, or an overflow that may still turn dead (opencode/claude compact by themselves for
    CTX_SETTLE_S)? Anything told to it now would fail the same way, so notices are held back (watch._tell_orchestrator)."""
    reason, wait = check(ctx, name, time.time() - 600.0, status, now)
    return reason is not None or wait is not None
