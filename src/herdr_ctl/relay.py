"""Requests of claude work agents answered by the user in the claude orchestrator's window (docs/hctrl_single_window.md §3 D).

A request "for the user" is a hook question (``unattended`` store) with ``to == "user"``. hctrl itself writes the list the
user reads and reads the answer from what the user typed (the orchestrator's UserPromptSubmit hook): the model neither
copies the request nor passes the answer on. The whole message must be an answer; anything else is an ordinary message.
"""
from __future__ import annotations

import json
import os
import re
import time

from . import agywin, octui
from . import unattended as ua
from .config import orch_name
from .herdr import HerdrError, agent_status
from .state import file_lock, read_json, same_process_alive, write_json

VERSION = 1  # fingerprint of a claude orchestrator: one started without the prompt hook restarts once
HOOK_TIMEOUT_S = 30
SHOW_MAX, SHOW_TAIL, APPROVAL_MAX = 1200, 300, 6000
NOTICE = ("[hctrl] 사용자에게 알릴 것(답을 기다리는 요청이나 처리 결과)이 있습니다. 내용은 hctrl이 이 창에 보여 줍니다. "
          "당신은 답하거나 실행하지 말고 창을 확인해 달라고만 짧게 알리세요.")
# what a scheduled prompt would arrive as is a user prompt: the orchestrator must not be able to schedule an answer
SCHEDULE_TOOLS = "CronCreate|ScheduleWakeup|RemoteTrigger"

_ID = r"q\d{4,}"
_SPLIT_RE = re.compile(rf"\s*[,\n]\s*(?={_ID})")
_PICK = r"\d{1,3}(?:[ \t]*\+[ \t]*\d{1,3})*[ \t]*번"  # `2번`, several of one question: `1+3번`
_PICKS = rf"{_PICK}(?:[ \t]+{_PICK})*"                  # one per question, in order: `1번 3번`
_CHOICE_RE = re.compile(rf"(?P<id>{_ID})[ \t]*(?P<n>{_PICKS})(?:[ \t]*:[ \t]*(?P<why>[^\n]*))?")
_TEXT_RE = re.compile(rf"(?P<id>{_ID})[ \t]*:[ \t]*(?P<text>[^\n]+)")
_BARE_RE = re.compile(rf"(?P<n>{_PICKS})(?:[ \t]*:[ \t]*(?P<why>[^\n]*))?")


def active(ctx, tab, member) -> bool:
    """May requests of claude work agent `member` be answered in the orchestrator's window? The running orchestrator
    must have been started with the prompt hook (the record of its last start, not today's config)."""
    if not window(ctx, tab):
        return False
    if member.kind == "opencode":  # 2.x: the project's bridge carries the request and the answer; 1.x: its plugin
        from .ocadapter import WINDOW_ADAPTER, opencode_major
        major = opencode_major(ctx.project)
        if member.type != "agent" or major not in (1, 2):
            return False
        return major == 2 or (ctx.state.data.get("applied") or {}).get(member.name, {}).get("oc", 0) >= WINDOW_ADAPTER
    if member.kind == "agy":  # its screen is read by the watcher (agyresp), its hooks say what a dialog asks (agywork)
        return (member.type == "agent" and ua.effective_mode(ctx, tab) == "off"  # unattended mode: as it was
                and bool((ctx.state.data.get("applied") or {}).get(member.name, {}).get("agyw")))
    return member.kind == "claude"


def window(ctx, tab) -> bool:
    """Does the tab's orchestrator window take the user's answers: a claude orchestrator started with the prompt hook,
    or an opencode one whose plugin is running (octui)?"""
    o = tab.orchestrator if tab else None
    if o is None or (o.kind or "claude") not in ("claude", "opencode", "agy"):
        return False
    if not (ctx.state.data.get("applied") or {}).get(o.name, {}).get("relay"):
        return False
    if o.kind == "agy":
        return agywin.ready(ctx.project, o.name) is not None
    return (o.kind or "claude") == "claude" or octui.ready(ctx.project, o.name) is not None


def windowed(project, tab: str) -> bool:
    """``window`` for wording, where only the project is at hand."""
    from .state import State
    try:
        rec = (State(project).data.get("applied") or {}).get(orch_name(tab), {})
        name = orch_name(tab)
        if "agy" in rec:
            return bool(rec.get("relay")) and agywin.ready(project, name) is not None
        return bool(rec.get("relay")) and ("ocask" not in rec or octui.ready(project, name) is not None)
    except (OSError, ValueError, AttributeError):
        return False


def hold_how(project, tab: str, hid: str) -> str:
    """What the user does about a held command."""
    if windowed(project, tab):
        return f"orchestrator 창에 `{hid} 실행` 또는 `{hid} 버리기`"
    return f"hctrl hold run {hid}"


def waiting(project, tab: str) -> list[dict]:
    return [q for q in ua.pending(project, tab) if q.get("to") == "user"]


def _picks(text: str) -> tuple:
    """`1번 1+3번` -> ((1,), (1, 3))"""
    return tuple(tuple(int(n) for n in re.findall(r"\d+", part)) for part in re.findall(_PICK, text))


def questions(q: dict) -> list[tuple[str, list[str], bool]]:
    """[(question, numbered choices, several may be picked)] of a request; an approval is one unnamed question."""
    if q["kind"] == "text":
        return []
    if q["kind"] == "permission":
        if q.get("tool_name") == "ExitPlanMode":
            return [("", ["계획 승인(진행)", "계획 계속(거절)"], False)]
        return [("", ["허용(이번 한 번)", "거절"], False)]
    if q["kind"] == "approval":
        return [("", q["tool_input"]["options"], False)]
    return [(str(i.get("question")), [str(o.get("label")) for o in i.get("options") or []], bool(i.get("multiSelect")))
            for i in (q.get("tool_input") or {}).get("questions") or []]


def example(q: dict) -> str:
    """The answer to type, with the id."""
    if q["kind"] == "text":
        return f"{q['id']}: 답"
    return f"{q['id']} " + " ".join("1+2번" if multi and len(opts) > 1 else "1번" for _, opts, multi in questions(q))


SCHEDULE_REFUSAL = "[hctrl 거절] 사용자의 답처럼 보이는 글은 예약할 수 없습니다. 답은 사용자가 직접 씁니다."


def answerlike(tool_input: dict) -> bool:
    asked = tool_input.get("prompt")
    return isinstance(asked, str) and is_answer(asked)


def is_answer(text: str) -> bool:
    """Would hctrl take this, typed into the orchestrator's window, as the user's word?"""
    from . import relayhold
    return parse(text) is not None or relayhold.parse(text) is not None


# ------------------------------------------------------------------ the list
def _clean(text: str) -> str:
    """Agent-made text: no control characters (they could redraw the window)."""
    return "".join(c if c in "\n\t" or c.isprintable() else "?" for c in text)


def _body(q: dict) -> str:
    ti = q.get("tool_input") or {}
    if q.get("tool_name") == "Bash":
        return str(ti.get("command"))
    if q.get("tool_name") == "ExitPlanMode":
        return str(ti.get("plan") or "")
    return json.dumps(ti, ensure_ascii=False, indent=1)


def _kind_label(q: dict) -> str:
    if q["kind"] == "approval":
        return "승인 요청"
    if q["kind"] == "text":
        return "질문 (글로 답)"
    if q["kind"] == "choice":
        return "선택 질문"
    name = q.get("tool_name") or "?"
    if name == "Bash":
        return "셸 명령 승인"
    if name == "ExitPlanMode":
        return "계획 승인"
    return f"{_clean(name)} 승인"


def render(project, qs: list[dict]) -> str:
    out = [f"[hctrl] 답을 기다리는 요청 {len(qs)}건"]
    for q in qs:
        out.append(f"{q['id']} · {q['agent']} · {_kind_label(q)}")
        if q.get("cwd"):
            out.append(f"  폴더: {_clean(str(q['cwd']))}")
        asked = questions(q)
        body = "" if q["kind"] == "choice" else _clean(str(q.get("question")) if q["kind"] in ("text", "approval")
                                                       else _body(q))
        limit = APPROVAL_MAX if q["kind"] == "approval" else SHOW_MAX  # what is approved is shown whole if it can be
        if len(body) > limit:
            body = (f"{body[:limit - SHOW_TAIL]}\n… (줄임. 전문: {ua.questions_dir(project) / (q['id'] + '.json')}) …\n"
                    f"{body[-SHOW_TAIL:]}")
        out += [f"  │ {line}" for line in body.splitlines()]  # quoted: a line of it never looks like a request
        for i, (question, opts, multi) in enumerate(asked, 1):
            if q["kind"] == "choice":
                head = f"질문 {i}" if len(asked) > 1 else "질문"
                out.append(f"  {head}{' (복수 선택)' if multi else ''}:")
                out += [f"  │ {line}" for line in _clean(question)[:SHOW_MAX].splitlines()]
            out.append("  " + " / ".join(f"{n}번 {_clean(o)}" for n, o in enumerate(opts, 1)))
        if q["kind"] == "text":
            out.append(f"  답 예: `{example(q)}` (콜론 뒤의 글이 그대로 전달됩니다. 한 줄만)")
        elif len(asked) > 1 or asked[0][2]:
            out.append(f"  답 예: `{example(q)}`" + (" (질문 순서대로" if len(asked) > 1 else " (")
                       + (", 여러 개 고르기는 1+3번)" if any(a[2] for a in asked) else ")"))
    out.append(f"답: 메시지에 `{example(qs[0])}`처럼 답만 쓰세요 (여러 건은 쉼표로, 거절 이유는 `… 2번: 이유`)."
               + (" agent 창에서 직접 답해도 됩니다." if any(q["kind"] in ("choice", "permission") for q in qs) else ""))
    return "\n".join(out)


def _shown_path(project, tab: str):
    return project.secure_dir / f"relay-{tab}.json"


def at_window(project, tab: str) -> list[dict]:
    """Requests whose wait ran out and that the orchestrator's window has not named yet."""
    return [q for q in ua.all_questions(project) if q["tab"] == tab and q.get("at_window") and not q.get("window_shown")]


def show(project, tab: str) -> str | None:
    """The list to show now (remembered: a bare `2번` answers only what was shown), None when nothing waits."""
    qs = waiting(project, tab)
    write_json(_shown_path(project, tab), [[q["id"], q["created"]] for q in qs])
    out = [render(project, qs)] if qs else []
    for q in qs:
        if q["kind"] == "approval" and not q.get("shown"):  # an answer counts only after this
            ua.update(project, q["id"], lambda c: c.update(shown=time.time()))
    out += [f"[hctrl] {name} 창에서 기다립니다. 그 창에서 답해 주세요"
            for name, rec in sorted(read_json(_stuck_path(project, tab), {}).items()) if rec.get("told")]
    for q in at_window(project, tab):
        out.append(f"[hctrl] {q['id']}: {q['closed_reason']}")
        ua.update(project, q["id"], lambda c: c.update(window_shown=time.time()))
    from . import relayhold
    out += relayhold.listing(project, tab, with_open=bool(out))
    return "\n".join(out) or None


# ------------------------------------------------------------------- answers
def parse(text: str):
    """What the user typed: None = an ordinary message, a str = an answer that is wrong (why), else
    [(question id or None for a bare number, picks or None for a text answer, reason / text)]."""
    t = (text or "").strip()
    if not t or t.startswith(("[hctrl]", "<")):
        return None
    bare = _BARE_RE.fullmatch(t)
    if bare:
        return [(None, _picks(bare["n"]), (bare["why"] or "").strip())]
    if "\n" in t and re.match(rf"{_ID}[ \t]*:", t) and not all(
            _CHOICE_RE.fullmatch(p) or _TEXT_RE.fullmatch(p) for p in _SPLIT_RE.split(t)):
        return "여러 줄 답은 받지 않습니다. 한 줄로 `q0012: 답`처럼 써 주세요"
    parts = _SPLIT_RE.split(t)
    out = []
    for p in parts:
        m = _CHOICE_RE.fullmatch(p)
        if m:
            out.append((m["id"], _picks(m["n"]), (m["why"] or "").strip()))
            continue
        m = _TEXT_RE.fullmatch(p)
        if m:
            out.append((m["id"], None, m["text"].strip()))
    if len(out) == len(parts):
        return out
    if out and all(re.match(_ID, p) for p in parts):
        return "형식이 틀린 답이 섞여 있습니다"
    return None


def _decide(q: dict, picks: tuple, why: str) -> dict | str:
    """The stored answer for `picks` (one tuple of numbers per question) of request q, or why it is not one."""
    asked = questions(q)
    if picks is None or q["kind"] == "text":
        if picks is None and q["kind"] == "text":
            return {"text": why[:ua.MAX_TEXT]}
        return f"{q['id']}: 이 형식의 답을 받지 않는 요청입니다 (예: `{example(q)}`)"
    if len(picks) != len(asked):
        return f"{q['id']}은 질문이 {len(asked)}개인데 답이 {len(picks)}개입니다 (예: `{example(q)}`)"
    for (_, opts, multi), chosen in zip(asked, picks):
        if len(chosen) > 1 and not multi:
            return f"{q['id']}: 하나만 고르는 질문에 여러 번호를 썼습니다"
        if len(set(chosen)) != len(chosen):
            return f"{q['id']}: 같은 번호를 두 번 썼습니다"
        for n in chosen:
            if not 1 <= n <= len(opts):
                return f"{q['id']}에는 {n}번이 없습니다"
    if q["kind"] == "approval":
        if picks[0] == (2,):
            return {"decision": "deny", "reason": why[:ua.MAX_TEXT]}
        return f"{q['id']}: 이유는 2번에만 붙일 수 있습니다" if why else {"decision": "allow"}
    if q["kind"] == "permission" and picks[0] == (2,):
        return {"decision": "deny", "reason": why[:ua.MAX_TEXT] or "사용자가 거절했습니다. 다른 방법을 쓰거나 결과 파일에 보고하세요"}
    if why:
        return f"{q['id']}: 이유는 거절에만 붙일 수 있습니다"
    if q["kind"] == "permission":
        return {"decision": "allow"}
    return {"decision": "allow", "answers": {question: ", ".join(opts[n - 1] for n in chosen)
                                             for (question, opts, _), chosen in zip(asked, picks)}}


def _which(qs: list[dict]) -> str:
    return (f"어느 요청인지 `{example(qs[0])}`처럼 적어 주세요" if qs else "번호만 쓰는 답을 받을 요청이 없습니다")


def _disarm(project, tab: str) -> None:
    """Something other than an answer reached the window: a bare number no longer means the list shown before."""
    if read_json(_shown_path(project, tab), []):
        write_json(_shown_path(project, tab), [])


ASKED_RE = re.compile(r"[?？]|\d[ \t]*번|^[ \t]*(?:[1-9][.)]|[①-⑨])[ \t]", re.MULTILINE)


def _asked_something(transcript: str | None) -> bool:
    """Did the orchestrator's last reply put a question or numbered choices to the user (then `1번` answers that)?
    False also when the transcript cannot be read: the context given with the list asks the model not to."""
    if not transcript:
        return False
    try:
        with open(transcript, "rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - (1 << 20)))
            lines = f.read().splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            rec = json.loads(line)
            if rec.get("type") != "assistant" or rec.get("isSidechain"):
                continue
            text = "\n".join(c["text"] for c in rec["message"]["content"] if c.get("type") == "text")
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if text.strip():
            return bool(ASKED_RE.search(text))
    return False


def _resolve(project, tab: str, items: list) -> list[tuple[dict, dict]] | str:
    """Every item checked against what is open now: [(question, answer)], or the first reason against (nothing goes)."""
    if items[0][0] is None:
        shown = read_json(_shown_path(project, tab), [])
        now = waiting(project, tab)
        if len(shown) != 1 or [[q["id"], q["created"]] for q in now] != shown:
            return _which(now)
        items = [(now[0]["id"], *items[0][1:])]
    if len({i[0] for i in items}) != len(items):
        return "같은 요청을 두 번 썼습니다"
    out = []
    for qid, n, why in items:
        try:
            q = ua.load(project, qid)
        except KeyError:
            return f"{qid}: 없는 요청입니다"
        if q["tab"] != tab:
            return f"{qid}: 다른 탭의 요청입니다"
        if q["status"] != "pending":
            return f"{qid}: {q.get('closed_reason') or '이미 처리됐습니다'}"
        if q.get("to") != "user":
            return f"{qid}: orchestrator가 답하는 요청입니다"
        if q["kind"] == "approval" and not q.get("shown"):
            return f"{qid}: 아직 내용을 보여 드리지 않았습니다. 아래 목록을 보고 다시 답해 주세요"
        if (q.get("request_id") or q.get("oc_request")) and not same_process_alive(q.get("hook_pid"), q.get("hook_start")):
            return f"{qid}: 지금은 전달할 수 없습니다. {q['agent']} 창에서 답해 주세요"  # no bridge: left as it is
        answer = _decide(q, n, why)
        if isinstance(answer, str):
            return answer
        out.append((q, answer))
    return out


def deliver(project, tab: str, items: list) -> list[dict] | str:
    """All of the answers or none: every question is locked, checked again, then written. Returns the answered
    questions, or why nothing was."""
    got = _resolve(project, tab, items)
    if isinstance(got, str):
        return got
    locks = []
    try:
        for q, _ in sorted(got, key=lambda x: x[0]["id"]):
            lock = file_lock((ua.questions_dir(project) / f"{q['id']}.json").with_suffix(".lock"))
            lock.__enter__()
            locks.append(lock)
        now = []
        for q, answer in got:
            cur = read_json(ua.questions_dir(project) / f"{q['id']}.json") or {}
            if cur.get("status") != "pending" or cur.get("to") != "user" or cur.get("created") != q["created"]:
                return f"{q['id']}: 이미 처리됐습니다"
            now.append((cur, answer))
        for cur, answer in now:
            cur.update(status="answered", answer=answer, answered_by="user", answered_at=time.time())
            ua.save(project, cur)
    finally:
        for lock in reversed(locks):
            lock.__exit__(None, None, None)
    for cur, answer in now:
        ua.audit(project, "answered", cur, by="user", answer=answer, what=ua.describe(cur)[:200], via="orchestrator")
    return [cur for cur, _ in now]


PASS_ON = "평소처럼 처리하세요"
NO_QUESTION = " 이 턴에서 사용자에게 번호로 고르는 질문을 하지 마세요."


def interrupted(project, tab: str) -> None:
    """Something else went into the window: a bare `1번` and a dangerous hold's confirmation no longer count."""
    from . import relayhold
    _disarm(project, tab)
    relayhold.forget(project, tab)


def take(project, tab: str, prompt: str, transcript: str | None = None, ctx=None,
         asked: bool | None = None) -> tuple[str | None, str] | None:
    """A prompt typed into the orchestrator's window: (what to show the user, what to tell the model), or None when
    it is none of hctrl's business. A bare `1번` counts only as the very next thing after the list was shown."""
    from . import relayhold
    t = (prompt or "").strip()
    if t.startswith("[hctrl]"):
        if t != NOTICE:
            relayhold.forget(project, tab)
        text = show(project, tab)
        if t != NOTICE:  # another notice: the model works on it and may ask the user something of its own
            _disarm(project, tab)
        if text is None:
            return None
        return text, "hctrl이 답을 기다리는 요청·보류 목록을 사용자에게 보여 줬습니다. 당신은 답하거나 실행하지 마세요." + NO_QUESTION
    from . import relayhold
    held = relayhold.take(ctx, tab, t) if ctx else None
    if held is not None:
        _disarm(project, tab)
        return held
    items = parse(t)
    if items is None:
        _disarm(project, tab)
        relayhold.forget(project, tab)  # something else came between: a dangerous item is shown again
        return None
    if isinstance(items, list) and items[0][0] is None:
        armed = bool(read_json(_shown_path(project, tab), []))
        if not armed or (_asked_something(transcript) if asked is None else asked):
            _disarm(project, tab)
            qs = waiting(project, tab)
            if not qs:  # it answers the orchestrator itself
                return None
            why = _which(qs)
            return (f"[hctrl] 아무것도 전달하지 않았습니다. {why}",
                    f"사용자의 이 글은 기다리는 요청에 전달되지 않았습니다({why}). 당신이 물은 것에 대한 답이면 {PASS_ON}.")
    relayhold.forget(project, tab)
    done = items if isinstance(items, str) else deliver(project, tab, items)
    if isinstance(done, str):
        listing = show(project, tab)
        return (f"[hctrl] 아무것도 전달하지 않았습니다. {done}" + (f"\n{listing}" if listing else ""),
                f"사용자의 답은 전달되지 않았습니다({done}). 이유와 목록은 화면에 보여 줬습니다. 대신 답하거나 명령을 실행하지 마세요."
                + NO_QUESTION)
    for q in done:
        if q["kind"] == "approval":
            relayhold.start_approval(ctx, tab, q["id"])
    lines = [f"{q['id']} → {q['agent']}: "
             + {"allow": "허용/선택", "deny": "거절", None: "답 전달"}[q["answer"].get("decision")] for q in done]
    rest = show(project, tab)
    return ("[hctrl] 전달했습니다. " + ", ".join(lines) + (f"\n{rest}" if rest else ""),
            "이 글은 hctrl이 이미 처리했습니다: " + ", ".join(lines) + ". 다시 전달하거나 명령을 실행하지 마세요. "
            "기다리던 run이 있으면 hctrl wait로 이어 보세요." + NO_QUESTION)


# ----------------------------------------------- answered at the agent's window
def handled_reason(agent: str) -> str:
    return f"{agent} 창에서 이미 처리됐습니다"


def marker(project, agent: str):
    """Exists while `agent` has had a request: the PostToolUse hook's shell line starts hctrl only then."""
    return project.secure_dir / "relay-open" / agent


def _same_call(q: dict, tool: str, tool_input: dict) -> bool:
    if q.get("tool_name") != tool:
        return False
    asked = q.get("tool_input") or {}
    if tool == "AskUserQuestion":  # the answers are added to the input afterwards
        return asked.get("questions") == tool_input.get("questions")
    return tool == "ExitPlanMode" or asked == tool_input  # one plan dialog at a time; claude reads the plan itself


def tool_ran(project, agent: str, payload: str) -> str | None:
    """PostToolUse(Failure) of a claude work agent: the call ran, so a request still waiting for it was answered at
    the agent's own window; close it (the waiting hook ends). claude gives the request no call id, so it is told by
    tool and input: a request hctrl answered takes its own call's notice first, and with several alike waiting none
    is closed. Returns the closed id."""
    data = json.loads(payload)
    tool, given = data.get("tool_name"), data.get("tool_input")
    if not isinstance(given, dict):
        return None
    alike = [q for q in ua.all_questions(project)
             if q["agent"] == agent and q["kind"] != "text" and _same_call(q, tool, given)]
    for q in alike:
        if q["status"] in ("answered", "resolved") and not q.get("ran") \
                and (q.get("answer") or {}).get("decision") == "allow":
            ua.update(project, q["id"], lambda c: c.update(ran=time.time()))
            return None
    open_ = [q for q in alike if q["status"] == "pending"]
    if len(open_) != 1:
        return None

    def close(c):
        if c.get("status") != "pending":
            return False
        c.update(status="expired", closed_reason=handled_reason(agent))
    cur = ua.update(project, open_[0]["id"], close)
    if not cur or cur.get("closed_reason") != handled_reason(agent):
        return None
    ua.audit(project, "handled_on_screen", cur, via="PostToolUse")
    return cur["id"]


class CallWatch:
    """Has the call a claude dialog asks about already got its result? Read from the conversation's own record
    (`transcript_path` of the hook): a call refused (or interrupted) at the agent's window leaves a result there, which
    neither herdr's status (refused before `blocked` was seen) nor PostToolUse (only a call that ran) tells. A call that
    had its result when the watch began is an earlier one. Anything unreadable or unmatched says no: the request stays."""

    TAIL = 4 * 1024 * 1024

    def __init__(self, transcript, tool: str, tool_input: dict):
        self.path = transcript if isinstance(transcript, str) and transcript else None
        self.asked = {"tool_name": tool, "tool_input": tool_input}
        self.size = -1
        self.before = self._calls()[0] if self.path else set()

    def _calls(self) -> tuple[set, set]:
        """(ids of matching calls with a result, ids of those without)."""
        calls, results = set(), set()
        try:
            with open(self.path, "rb") as f:
                self.size = f.seek(0, 2)
                f.seek(max(0, self.size - self.TAIL))
                lines = f.read().splitlines()
        except OSError:
            return set(), set()
        for raw in lines:
            try:
                content = json.loads(raw)["message"]["content"]
            except (ValueError, KeyError, TypeError):
                continue
            for part in content if isinstance(content, list) else []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool_result":
                    results.add(part.get("tool_use_id"))
                elif part.get("type") == "tool_use" and isinstance(part.get("input"), dict) \
                        and _same_call(self.asked, part.get("name"), part["input"]):
                    calls.add(part.get("id"))
        return calls & results, calls - results

    def decided(self) -> bool:
        if not self.path:
            return False
        try:
            if os.path.getsize(self.path) == self.size:
                return False
        except OSError:
            return False
        done, open_ = self._calls()
        return bool(done - self.before) and not open_  # several alike still waiting: it cannot be told which


# --------------------------------------------------------------------- hooks
def prompt_hook(ctx, agent: str, payload: str) -> str:
    """Body of the claude orchestrator's hooks (`hctrl _prompt-hook`): what to print, "" for nothing."""
    data = json.loads(payload)
    m = ctx.cfg.member(agent)
    tab = ctx.cfg.tab(m.tab) if m else None
    if m is None or tab is None or m.type != "orch" or m.kind != "claude":
        return ""
    if data.get("hook_event_name") == "PreToolUse":
        if not answerlike(data.get("tool_input") or {}):
            return ""
        return json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": SCHEDULE_REFUSAL}},
            ensure_ascii=False)
    # only the orchestrator's own pane: a prompt fed to this hook from another agent's shell is not the user's
    pane = (ctx.state.member(agent) or {}).get("pane_id")
    if data.get("hook_event_name") != "UserPromptSubmit" or not pane or os.environ.get("HERDR_PANE_ID") != pane:
        return ""
    got = take(ctx.project, tab.name, str(data.get("prompt") or ""), data.get("transcript_path"), ctx=ctx)
    if got is None:
        return ""
    message, context = got
    return json.dumps({"systemMessage": message, "hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit", "additionalContext": context}}, ensure_ascii=False)


# ------------------------------------------- windows hctrl cannot answer for
STUCK_AFTER_S = 15  # a request the hook is about to record also shows as `blocked`


def _stuck_path(project, tab: str):
    return project.secure_dir / f"relay-stuck-{tab}.json"


def _scan_stuck(ctx, tab) -> list[str]:
    """Agents of the tab that sit at a dialog with no request behind it (login, folder trust, a CLI's own approval):
    records them and returns those the window has not been told of. Forgotten once they stop being `blocked`."""
    path = _stuck_path(ctx.project, tab.name)
    old = read_json(path, {})
    on = ua.effective_mode(ctx, tab) != "off"
    now, new = {}, []
    for m in tab.agents:
        mine = [q for q in ua.all_questions(ctx.project) if q["agent"] == m.name and q["kind"] != "text"]
        try:
            blocked = agent_status(ctx.h, m.name) == "blocked" or (not on and m.kind == "agy" and _agy_waits(ctx, m.name))
        except HerdrError:
            if m.name in old:
                now[m.name] = old[m.name]
            continue
        if not blocked:
            for q in mine:
                if q.get("at_window") and not q.get("cleared"):
                    ua.update(ctx.project, q["id"], lambda c: c.update(cleared=time.time()))
            continue
        # listed as a request, the orchestrator's to answer, or already named when its wait ran out
        if any(q["status"] == "pending" and (on or q.get("to") == "user") for q in mine) \
                or any(q.get("at_window") and not q.get("cleared") for q in mine):
            continue
        rec = old.get(m.name) or {"since": time.time()}
        now[m.name] = rec
        if not rec.get("told") and time.time() - rec["since"] >= STUCK_AFTER_S:
            new.append(m.name)
    if now != old:
        write_json(path, now)
    return new


# -------------------------------------------------------------------- notice
def _tell_opencode(ctx, tab, name: str, new: list, stuck: list, held: list) -> list[str]:
    """The list goes to the plugin's file, not into the window: no model turn, whatever the orchestrator is doing. A
    plugin that no longer runs cannot show it: the user is told where the requests wait."""
    ids = [q["id"] for q in new] + stuck + held
    if window(ctx, tab):
        if stuck:
            path = _stuck_path(ctx.project, tab.name)
            recs = read_json(path, {})
            for agent in stuck:
                recs.setdefault(agent, {"since": time.time()})["told"] = True
            write_json(path, recs)
        text = show(ctx.project, tab.name)
        if text:
            octui.publish(ctx.project, name, text)
        if held:
            from . import relayhold
            relayhold.noticed(ctx.project, tab.name, held)
    else:
        if not new:
            return []
        try:
            ctx.h.notify("hctrl: 답을 기다립니다", f"{name} 창의 창구가 멈췄습니다. 각 agent 창에서 답하거나 "
                         f"hctrl restart {name} 하세요 ({', '.join(ids)})")
        except HerdrError:
            return []
    for q in new:
        ua.update(ctx.project, q["id"], lambda c: c.update(told=time.time()))
    return [f"[hctrl watch] {name}: 사용자 답 대기 알림 ({', '.join(ids)})"]


def _skip_survey(ctx, name: str, pane: str) -> bool:
    """agy's feedback question would keep every notice waiting (the line above it reads as unsent text): skip it."""
    from . import agy
    try:
        if agent_status(ctx.h, name) == "working" or not agy.survey_popup(ctx.h.pane_read(pane, lines=40, source="visible")):
            return False
        ctx.h.pane_send_text(pane, "0")
    except HerdrError:
        return False
    return True


def _agy_waits(ctx, name: str) -> bool:
    """herdr calls only agy's shell dialog `blocked`: its other dialogs and the trust screen are read from the screen."""
    from . import agy
    pane = (ctx.state.member(name) or {}).get("pane_id")
    if not pane:
        return False
    screen = ctx.h.pane_read(pane, lines=60, source="visible")
    return agy.parse_dialog(screen) is not None or agy.trust_prompt(screen)


def notify(ctx) -> list[str]:
    """Watcher: a new request -> one line into the orchestrator's window, which makes its hook show the list. Waits
    while the orchestrator works or the user has unsent text there. Returns lines to show."""
    from . import relayhold
    from .orchresume import draft_in_pane
    said = []
    for tab in ctx.cfg.open_tabs:
        if tab.orchestrator is None:
            continue
        new = [q for q in waiting(ctx.project, tab.name) + at_window(ctx.project, tab.name) if not q.get("told")]
        stuck = _scan_stuck(ctx, tab) if window(ctx, tab) else []
        held = relayhold.news(ctx.project, tab.name) if window(ctx, tab) else []
        if not new and not stuck and not held:
            continue
        name = orch_name(tab.name)
        pane = (ctx.state.member(name) or {}).get("pane_id")
        if tab.orchestrator.kind == "opencode" and (ctx.state.data.get("applied") or {}).get(name, {}).get("relay"):
            said += _tell_opencode(ctx, tab, name, new, stuck, held)
            continue
        if pane and tab.orchestrator.kind == "agy" and _skip_survey(ctx, name, pane):
            continue  # the notice goes in on the next round
        try:
            if not pane or agent_status(ctx.h, name) not in ("idle", "done") \
                    or draft_in_pane(ctx.h, pane, tab.orchestrator.kind or "claude"):
                continue
            if stuck:  # recorded first: the hook that the notice wakes lists them
                path = _stuck_path(ctx.project, tab.name)
                recs = read_json(path, {})
                for agent in stuck:
                    recs.setdefault(agent, {"since": time.time()})["told"] = True
                write_json(path, recs)
            ctx.h.agent_prompt(name, NOTICE, wait=False)
            if held:
                relayhold.noticed(ctx.project, tab.name, held)
        except HerdrError:
            if stuck:
                for agent in stuck:
                    recs[agent].pop("told", None)
                write_json(path, recs)
            continue  # next round
        for q in new:
            ua.update(ctx.project, q["id"], lambda c: c.update(told=time.time()))
        said.append(f"[hctrl watch] {name}: 사용자 답 대기 알림 ({', '.join([q['id'] for q in new] + stuck + held)})")
    return said
