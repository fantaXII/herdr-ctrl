"""The user's answers typed into an agy orchestrator's window. agy gets a folder that only holds hooks (`--add-dir`):
before each model call they ask ``hctrl _agy-prompt`` about what was typed, before each tool whether it may run.

Another process can add "typed" text to the same conversation (`agy -p --conversation`), and its hooks run there. So a
hook call counts only when the agy above it is the one the orchestrator pane's shell started; and a text counts once,
when it is a new row of the conversation's own record."""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from datetime import datetime
from pathlib import Path

from . import agy
from .project import state_home
from .herdr import HerdrError
from .state import file_lock, proc_start, read_json, same_process_alive, write_json
from .selfcmd import PKG_PARENT, self_cmd

VERSION = 1  # fingerprint of an agy orchestrator: one started without the hooks restarts once
HOOK_TIMEOUT_S = 30
FRESH_S = 120  # a row older than this is not what was just typed
TYPED_KEEP, TYPED_KEEP_S = 200, 7 * 24 * 3600
PRINT_FLAGS = ("-p", "--print", "--prompt")
WRITE_TOOLS = ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content")
AGY_INTO_A_CONVERSATION = re.compile(
    r"(?:^|[\s;&|(/'\"])agy(?=\s)[^;&|\n]*\s(?:-p|--print|--prompt|--conversation|-r|--resume|-c|--continue)(?=[\s=]|$)")
MSG_AGY = "[hctrl 거절] 다른 agy로 대화에 글을 넣는 명령은 쓸 수 없습니다. 다른 agent에게 시킬 일은 hctrl send를 쓰세요."
MSG_UNJUDGED = "[hctrl 거절] 이 명령을 판정하지 못했습니다. hctrl 내부 명령과 상태 폴더는 쓸 수 없습니다."
MSG_AGAIN = "[hctrl] 방금 친 글인지 확인하지 못해 아무것도 전달하지 않았습니다. 다시 써 주세요."


def folder(project, orch: str) -> Path:
    """hctrl's records of the window: outside what agy is given."""
    return project.secure_dir / "agy-win" / orch


def hooks_folder(project, orch: str) -> Path:
    """What `--add-dir` gives agy (it becomes one of its work folders): the hook file only, read only."""
    return project.secure_dir / "agy-hooks" / orch


def command(ctx, m) -> str:
    return " ".join(shlex.quote(a) for a in (
        "env", f"PYTHONPATH={PKG_PARENT}", *self_cmd(), "--project", str(ctx.project.root), "_agy-prompt", m.name))


def launch_args(ctx, m) -> list[str]:
    """Extra start flags of agy orchestrator `m`; writes the hooks they load. `--no-server`: the hooks then run below
    this very process. Empty when the files cannot be written: the window is just off."""
    d = hooks_folder(ctx.project, m.name)
    hooks = d / ".agents" / "hooks.json"
    entry = {"type": "command", "command": command(ctx, m), "timeout": HOOK_TIMEOUT_S}
    try:
        (folder(ctx.project, m.name) / "ready.json").unlink(missing_ok=True)
        hooks.unlink(missing_ok=True)
        write_json(hooks, {"hctrl-window": {
            "PreInvocation": [entry], "PreToolUse": [{"matcher": "*", "hooks": [entry]}]}})
        hooks.chmod(0o400)
    except OSError:
        return []
    return ["--no-server", "--add-dir", str(d)]


def ready(project, orch: str) -> dict | None:
    """The record of the running agy whose hooks have reached hctrl, else None."""
    rec = read_json(folder(project, orch) / "ready.json", None)
    if not isinstance(rec, dict):
        return None
    if not isinstance(rec.get("pid"), int) or not same_process_alive(rec["pid"], rec.get("start")):
        return None
    return rec


def typed_only(project, orch: str) -> set[str] | None:
    """As octui.typed_only: hashes of what was typed into the window, while its hooks run. None: judge as before."""
    if ready(project, orch) is None:
        return None
    return {r.get("hash") for r in read_json(folder(project, orch) / "typed.json", [])}


def _process(pid: int) -> tuple[int, list[str]] | None:
    """(parent pid, argv) of `pid`."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            argv = f.read().decode("utf-8", "replace").split("\0")[:-1]
        return int(stat[stat.rindex(")") + 2:].split()[1]), argv
    except (OSError, ValueError, IndexError):
        return None


def pane_agy(ctx, m, start: int) -> int | None:
    """The pid of the agy that ran this hook, when it is the one the orchestrator pane's shell runs. Between them there
    may only be the shell agy runs the hook's own command with, and both are in agy's session: what a tool of the model
    starts has a terminal and a session of its own, which nothing can leave for agy's."""
    pane = (ctx.state.member(m.name) or {}).get("pane_id")
    if not pane or os.environ.get("HERDR_PANE_ID") != pane:
        return None
    p = _process(start)
    pid = start
    if p and p[1][1:] == ["-c", command(ctx, m)] and os.path.basename(p[1][0]) in ("sh", "dash", "bash"):
        pid = p[0]
        p = _process(pid)
    if p is None:
        return None
    parent, argv = p
    if not argv or os.path.basename(argv[0]) != "agy" or any(a.split("=", 1)[0] in PRINT_FLAGS for a in argv[1:]):
        return None
    try:
        if os.getsid(start) != os.getsid(pid):
            return None
        if parent != ctx.h.pane_shell_pid(pane) or pid not in ctx.h.pane_foreground_pids(pane):
            return None
    except (OSError, HerdrError):
        return None
    return pid


def current_conversation(project, orch: str) -> str | None:
    """The conversation the running agy shows, as its status line was last told (only the TUI draws one)."""
    from . import statusline
    data = read_json(statusline.data_path(project, orch), None)
    cid = data.get("conversation_id") if isinstance(data, dict) else None
    return cid if isinstance(cid, str) and cid else None


# ------------------------------------------------------------- the conversation
def _rows(cid: str) -> list[dict] | None:
    path = agy.transcript_path(cid)
    if path is None:
        return None
    out = []
    try:
        with open(path, "rb") as f:
            for raw in f:
                try:
                    row = json.loads(raw)
                except ValueError:
                    row = None
                out.append(row if isinstance(row, dict) else {})
    except OSError:
        return None
    return out


def _new_row(project, orch: str, cid: str, text: str) -> tuple[bool, list[dict]] | None:
    """Is `text` a row of the record not handled yet? (yes/handled before, rows); None when that cannot be told."""
    rows = _rows(cid)
    if rows is None:
        return None
    at = next((i for i in range(len(rows) - 1, -1, -1) if (agy.user_text(rows[i]) or "").strip() == text), None)
    if at is None:
        return None
    path = folder(project, orch) / "seen.json"
    with file_lock(path.with_suffix(".lock")):
        seen = read_json(path, {})
        if at <= seen.get(cid, -1):
            return False, rows
        try:
            when = datetime.fromisoformat(str(rows[at].get("created_at")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
        if time.time() - when > FRESH_S:
            return None
        seen[cid] = at
        write_json(path, seen)
    return True, rows


def _last_reply(rows: list[dict]) -> str:
    for row in reversed(rows):
        if row.get("source") == "MODEL" and row.get("type") == "PLANNER_RESPONSE":
            content = row.get("content")
            if isinstance(content, str) and content.strip():
                return content
    return ""


def _record(project, orch: str, text: str) -> None:
    from .explicit import _hash
    path = folder(project, orch) / "typed.json"
    with file_lock(path.with_suffix(".lock")):
        now = time.time()
        kept = [r for r in read_json(path, []) if now - r.get("at", 0) < TYPED_KEEP_S]
        kept.append({"hash": _hash(text), "at": now})  # never the text itself
        write_json(path, kept[-TYPED_KEEP:])


# ------------------------------------------------------------------- the hooks
def _guard(ctx, m, call: dict) -> dict:
    """PreToolUse: no `hctrl _…`, no writing hctrl's private state, no agy that types into a conversation. Anything
    else is left to agy's own permission rules."""
    from . import octui
    name, args = str(call.get("name") or ""), call.get("args") if isinstance(call.get("args"), dict) else {}
    if name == "run_command":
        command = str(args.get("CommandLine") or "")
        if AGY_INTO_A_CONVERSATION.search(command):
            return {"decision": "deny", "reason": MSG_AGY}
        got = octui.guard(ctx, m.name, json.dumps({"tool": "bash", "args": {"command": command}}))
    elif name in WRITE_TOOLS:
        got = octui.guard(ctx, m.name, json.dumps({"tool": "write", "args": args}))
    else:
        return {}
    return {"decision": "deny", "reason": got["refuse"]} if got.get("refuse") else {}


def hook(ctx, agent: str, payload: str, parent: int) -> dict:
    """Body of `hctrl _agy-prompt <orch>`: what the hook prints ({} = no opinion)."""
    from . import relay, relayhold
    data = json.loads(payload)
    m = ctx.cfg.member(agent)
    tab = ctx.cfg.tab(m.tab) if m else None
    if tab is None or m.type != "orch" or m.kind != "agy":
        return {}
    if isinstance(data.get("toolCall"), dict):
        try:
            return _guard(ctx, m, data["toolCall"])
        except Exception:  # noqa: BLE001 - what clearly reaches for hctrl's own is refused without a judgement
            said = json.dumps(data["toolCall"], ensure_ascii=False)
            if any(x in said for x in ("_agy-", str(ctx.project.secure_dir), str(state_home()))):
                return {"decision": "deny", "reason": MSG_UNJUDGED}
            raise
    pid = pane_agy(ctx, m, parent)
    if pid is None:
        return {}
    text = str(data.get("lastUserInput") or "").strip()
    cid = str(data.get("conversationId") or "")
    if cid != current_conversation(ctx.project, agent):  # not the conversation in this window
        return _shown(MSG_AGAIN, None, False) if data.get("invocationNum") == 0 and relay.is_answer(text) else {}
    write_json(folder(ctx.project, agent) / "ready.json", {"pid": pid, "start": proc_start(pid), "at": time.time()})
    if not text or not relay.window(ctx, tab):
        return {}
    first = data.get("invocationNum") == 0
    got_row = _new_row(ctx.project, agent, cid, text)
    if got_row is None:
        relay.interrupted(ctx.project, tab.name)
        return _shown(MSG_AGAIN, None, first) if first and relay.is_answer(text) else {}
    new, rows = got_row
    if not new:
        return {}
    notice = text.startswith("[hctrl]")
    if not notice:
        _record(ctx.project, agent, text)
    asked = None
    if re.match(r"\d", text):  # a number without an id
        asked = bool(relay.ASKED_RE.search(_last_reply(rows)))
    got = relay.take(ctx.project, tab.name, text, ctx=ctx, asked=asked)
    if got is None:
        return {}
    message, context = got
    end = first and relay.PASS_ON not in context and (not notice or text == relay.NOTICE)
    return _shown(message, context, end)


def _shown(message: str, context: str | None, end: bool) -> dict:
    steps: list[dict] = [{"errorMessage": {"userMessage": message}}]
    if end:
        return {"injectSteps": steps, "terminationBehavior": "terminate"}
    if context:
        steps.append({"systemMessage": {"systemMessage": context}})
    return {"injectSteps": steps}
