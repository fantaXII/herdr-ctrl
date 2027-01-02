"""An agy work agent's requests in the orchestrator's window. Its screen wraps and clips what it asks, so the agent gets
a folder that only holds hooks (`--add-dir`): before and after each tool they tell hctrl the call, word for word. A
dialog on the screen (agyresp) goes to the user only with the text of the call it belongs to.

The record only says which call a dialog is: what it says must be what the screen says (whitespace aside), so a made-up
record cannot make the user approve something else than what agy shows."""
from __future__ import annotations

import json
import shlex
import threading
import time
from pathlib import Path

from .project import state_home
from .selfcmd import PKG_PARENT, self_cmd
from .state import file_lock, read_json, write_json

VERSION = 1  # fingerprint of an agy work agent: one started without the hooks restarts once
HOOK_TIMEOUT_S = 20  # agy kills a hook after this
DEADLINE_S = 15.0  # the judgement is over by then, with room to print the answer
KEEP = 30  # a refused call gets no PostToolUse: old records leave by number
WRITE_TOOLS = ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content")
PATH_ARGS = ("Path", "TargetFile", "file_path", "AbsolutePath")
MSG_STATE = "[hctrl 거절] hctrl의 설정과 상태 파일은 agent가 고치지 않습니다. 다른 일을 계속하세요."


def calls_path(project, name: str) -> Path:
    return project.secure_dir / "agy-calls" / f"{name}.json"


def hooks_folder(project, name: str) -> Path:
    return project.secure_dir / "agy-tool-hooks" / name


def launch_args(ctx, m) -> list[str]:
    """Start flags of agy work agent `m`. Empty when the files cannot be written: its requests then stay at its window."""
    d = hooks_folder(ctx.project, m.name)
    hooks = d / ".agents" / "hooks.json"
    command = " ".join(shlex.quote(a) for a in (
        "env", f"PYTHONPATH={PKG_PARENT}", *self_cmd(), "--project", str(ctx.project.root), "_agy-tool", m.name))
    entry = {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT_S}]}
    try:
        calls_path(ctx.project, m.name).unlink(missing_ok=True)
        hooks.unlink(missing_ok=True)
        write_json(hooks, {"hctrl-calls": {"PreToolUse": [entry], "PostToolUse": [entry]}})
        hooks.chmod(0o400)
    except OSError:
        return []
    return ["--no-server", "--add-dir", str(d)]  # as measured: the hooks run below this process


def hook(ctx, name: str, payload: str, started: float | None = None) -> dict:
    """Body of `hctrl _agy-tool <name>`: record the call, then judge it like claude's and opencode's calls are judged
    (`safety`, `explicit.conclude`: a held or refused one is denied with what to do instead, and a held one goes on the
    hold list). {} = no opinion: agy's own permission dialog, if any, stays as it is (measured: an "allow" does not skip
    it). `started` (time.monotonic()) is when the process began: the whole hook keeps to DEADLINE_S of it, and a call
    that is not judged by then is held, never let through."""
    project = ctx.project
    data = json.loads(payload)
    call = data.get("toolCall")
    if not isinstance(call, dict) or not call.get("id"):
        return {}
    tool = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    path = calls_path(project, name)
    with file_lock(path.with_suffix(".lock")):
        calls = [c for c in read_json(path, []) if c.get("id") != call["id"]]
        if data.get("hookEventName") == "PreToolUse":
            calls.append({"id": call["id"], "tool": tool, "args": args, "at": time.time()})
        write_json(path, calls[-KEEP:])
    if data.get("hookEventName") != "PreToolUse":
        return {}
    if tool in WRITE_TOOLS:
        said = json.dumps(args, ensure_ascii=False)
        if str(state_home()) in said or str(project.secure_dir) in said:
            return {"decision": "deny", "reason": MSG_STATE}
        what = _path_of(args)
    elif tool == "run_command" and isinstance(args.get("CommandLine"), str):
        what = args["CommandLine"]
    else:
        return {}
    if not what:
        return {}
    message = _judge(ctx, name, data, tool in WRITE_TOOLS, what, started)
    return {"decision": "deny", "reason": message} if message else {}


def _judge(ctx, name: str, data: dict, is_file: bool, what: str, started: float | None) -> str | None:
    """What to refuse the call with, None to let it go on."""
    from . import explicit, safety
    from .up import member_cwd
    m = ctx.cfg.member(name)
    tab = ctx.cfg.tab(m.tab)
    cwd = data.get("cwd") or member_cwd(ctx, tab, m)
    exact = bool(data.get("cwd"))
    scope = explicit.scope_for(ctx, tab, m, cwd, cwd_exact=exact)
    box: list = []

    def work():
        try:
            verdict = safety.judge_tool("edit", {"file_path": what}, scope) if is_file else safety.judge(what, scope)
            box.append(("ok", explicit.conclude(ctx, tab, m, verdict, what, cwd, scope, cwd_exact=exact,
                                                shell=not is_file)))
        except BaseException as e:  # noqa: BLE001 - handed to the caller, which lets the call go and audits it
            box.append(("error", e))
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(max(0.5, DEADLINE_S - (time.monotonic() - (started if started is not None else time.monotonic()))))
    if not box:  # not judged in time (the user's words could not be read, git is slow): what is not known is held
        why = f"제한 시간({DEADLINE_S:.0f}초) 안에 판정하지 못했습니다"
        verdict = safety.Verdict(safety.HOLD, why, safety.MSG_HOLD.format(why=why), what[:200], "unknown")
        return explicit.conclude(ctx, tab, m, verdict, what, cwd, scope, cwd_exact=exact, shell=not is_file)
    kind, value = box[0]
    if kind == "error":
        raise value
    return value


def _bare(s) -> str:
    """Without whitespace: the screen breaks lines where the text has none."""
    return "".join(str(s).split())


def _path_of(args: dict) -> str:
    return next((str(args[k]).strip('"') for k in PATH_ARGS if args.get(k)), "")


def _request(c: dict, d: dict, limit: int) -> tuple[str, dict] | None:
    """(tool, input) of the common request, if call `c` is what dialog `d` asks."""
    args = c.get("args") or {}
    if d["kind"] == "choice":
        qs = args.get("questions")
        if c.get("tool") != "ask_question" or not isinstance(qs, list) or d["step"] != f"1/{len(qs)}" \
                or d.get("touched"):
            return None  # a question the person has begun to answer stays theirs
        first = qs[0]
        if _bare(first.get("question")) != _bare(d["question"]) \
                or [_bare(o) for o in first.get("options") or []] != [_bare(o) for o in d["options"]]:
            return None
        items = [{"question": str(q.get("question")), "multiSelect": bool(q.get("is_multi_select")),
                  "options": [{"label": str(o)} for o in q.get("options") or []]} for q in qs]
        if len({i["question"] for i in items}) != len(items) \
                or any(", " in o["label"] for i in items if i["multiSelect"] for o in i["options"]):
            return None
        return "AskUserQuestion", {"questions": items}
    if d["kind"] != "permission":
        return None
    if d["tool_name"] == "Bash":
        command = args.get("CommandLine")
        if c.get("tool") != "run_command" or _bare(command) != _bare(d["tool_input"]["command"]) \
                or len(str(command)) > limit:  # what cannot be shown whole is not approved from the window
            return None
        return "Bash", {"command": str(command)}
    path = _path_of(args)
    if c.get("tool") not in WRITE_TOOLS or _bare(path) != _bare(d["tool_input"]["file_path"]):
        return None
    rest = {k: v for k, v in args.items() if k not in PATH_ARGS and not k.startswith("tool")}
    ti = {"file_path": path, **rest}
    if len(json.dumps(ti, ensure_ascii=False, indent=1)) > limit:
        ti = {"file_path": path, "content": "(바뀌는 내용은 너무 길어 여기 보이지 않습니다. 보려면 agy 창에서 확인하세요)"}
    return d["tool_name"], ti


def match(project, name: str, d: dict, limit: int) -> tuple[str, str, dict] | None:
    """(call id, tool, input) of dialog `d`: the newest recorded call that says what the screen says; None when there is
    none, or two that differ only in what the screen cannot show."""
    found = [(c, r) for c in read_json(calls_path(project, name), []) if (r := _request(c, d, limit))]
    if not found or len({json.dumps(r, sort_keys=True) for _, r in found}) > 1:
        return None
    c, (tool, ti) = found[-1]
    return c["id"], tool, ti
