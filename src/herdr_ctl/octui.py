"""The window of an opencode orchestrator (docs/hctrl_single_window.md): a TUI plugin takes Enter before opencode does,
asks ``hctrl _oc-prompt`` whether what was typed answers hctrl, and shows hctrl's lists without the model.

Proof that a person typed it: the call comes from the plugin's own process (the opencode in the orchestrator's pane)
with a token only that process holds. Everything lives under the private state folder, which agents may not write."""
from __future__ import annotations

import hashlib
import json
import os
import pkgutil
import re
import shlex
import shutil
import sqlite3
import time
from pathlib import Path

from .herdr import HerdrError
from .state import file_lock, read_json, same_process_alive, write_json

VERSION = 1  # fingerprint of an opencode orchestrator: one started without the plugin restarts once
ENV = {1: "OPENCODE_TUI_CONFIG", 2: "OPENCODE_CLI_CONFIG_CONTENT"}
TYPED_KEEP_S, TYPED_KEEP = 24 * 3600.0, 500
SHELL_LINE_WAIT_MS = 5000
PAGE = 20  # messages of one page of the 2.x service's answer that is surely not cut


def folder(project, orch: str) -> Path:
    return project.secure_dir / "oc-tui" / orch


def ready(project, orch: str) -> dict | None:
    """The plugin's own record, while the opencode that wrote it lives (a restored or restarted pane has none)."""
    rec = read_json(folder(project, orch) / "ready.json")
    if not isinstance(rec, dict) or not same_process_alive(rec.get("pid"), rec.get("start")):
        return None
    return rec


# ------------------------------------------------------------------ install
def user_plugins_v2() -> list[str] | None:
    """The plugins of the user's cli.json (read only; OPENCODE_CLI_CONFIG_CONTENT replaces that list, so they go along).
    None = a form hctrl does not know: the window stays off rather than dropping one."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"
    if (base / "cli.jsonc").exists():
        return None
    try:
        text = (base / "cli.json").read_text()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    plugins = data.get("plugins", []) if isinstance(data, dict) else None
    if not isinstance(plugins, list) or not all(isinstance(p, str) and p for p in plugins):
        return None
    return [str((base / p).resolve()) if p.startswith(("./", "../")) else p for p in plugins]


def _major(project) -> int | None:
    from .ocadapter import opencode_major
    return opencode_major(project)


def supported(project) -> bool:
    """Would a start now load the plugin?"""
    major = _major(project)
    if major not in ENV or "oc-tui" not in os.environ.get(ENV[major], "oc-tui"):  # the user's own setting stays
        return False
    return major != 2 or user_plugins_v2() is not None


def prepare(ctx, m) -> tuple[str, str] | None:
    """Write this start's plugin files: (variable, value) the pane's shell needs, None when the window stays off."""
    from .selfcmd import PKG_PARENT, self_cmd
    project = ctx.project
    base = folder(project, m.name)
    shutil.rmtree(base, ignore_errors=True)
    if not supported(project):
        return None
    major = _major(project)
    plugin = base / "plugin"
    plugin.mkdir(parents=True, mode=0o700)
    cfg = {"cmd": [*self_cmd(), "--project", str(project.root), "_oc-prompt", m.name, "--major", str(major)], "pypath": str(PKG_PARENT),
           "ready": str(base / "ready.json"), "list": str(base / "list.json"), "answer": str(base / "answer.json")}
    core = pkgutil.get_data("herdr_ctl", "octui_js/core.js").decode()
    (plugin / "core.js").write_text(core.replace("__CFG__", json.dumps(cfg, ensure_ascii=False)))
    (plugin / "tui.js").write_bytes(pkgutil.get_data("herdr_ctl", f"octui_js/v{major}.js"))
    (plugin / "package.json").write_text('{"type":"module"}\n')
    if major == 1:  # merged by opencode with the user's tui.json
        path = base / "tui.json"
        write_json(path, {"plugin": [str(plugin / "tui.js")]})
        return ENV[1], str(path)
    return ENV[2], json.dumps({"plugins": [*user_plugins_v2(), str(plugin)]})


def arm(ctx, m, pane_id: str) -> None:
    """Before `agent start`: put the variable into the pane's shell. Whatever fails, the window is just off."""
    from .up import POSIX_SHELLS
    try:
        had = folder(ctx.project, m.name).exists()
        env = prepare(ctx, m)
        major = _major(ctx.project)
        if env is None and not (had and major in ENV):
            return
        if os.path.basename(ctx.h.pane_shell_name(pane_id) or "").lstrip("-") not in POSIX_SHELLS:
            return
        line = f"export {env[0]}={shlex.quote(env[1])}" if env else f"unset {ENV[major]}"
        nonce = f"{time.time_ns()}"
        ctx.h.pane_run(pane_id, f" {line}; printf '%s%s\\n' __HC_TUI_ {nonce}")
        ctx.h.pane_wait_output(pane_id, f"__HC_TUI_{nonce}", timeout_ms=SHELL_LINE_WAIT_MS)
    except (HerdrError, OSError) as e:
        print(f"[hctrl] {m.name}: 창구 plugin을 걸지 못했습니다: {e}")


# ------------------------------------------------------------- what is shown
def publish(project, orch: str, text: str) -> None:
    write_json(folder(project, orch) / "list.json", {"seq": time.time_ns(), "text": text})


# -------------------------------------------------------------- what was typed
def _record(project, orch: str, text: str) -> None:
    from .explicit import _hash
    path = folder(project, orch) / "typed.json"
    with file_lock(path.with_suffix(".lock")):
        now = time.time()
        rows = [r for r in read_json(path, []) if now - r.get("at", 0) < TYPED_KEEP_S]
        rows.append({"hash": _hash(text), "at": now})  # never the text itself
        write_json(path, rows[-TYPED_KEEP:])


def typed_only(project, orch: str) -> set[str] | None:
    """Hashes of what was typed into `orch`'s window when only that may count as the user's words (opencode 2.x with the
    plugin: its conversation also holds what was put in over the service's API). None: judge as before."""
    if ready(project, orch) is None or _major(project) != 2:
        return None
    return {r.get("hash") for r in read_json(folder(project, orch) / "typed.json", [])}


def _pane_process(ctx, m, pid: int) -> bool:
    """Is `pid` the opencode hctrl runs in the orchestrator's pane (not its shell, not a tool's child)?"""
    pane = (ctx.state.member(m.name) or {}).get("pane_id")
    if not pane or os.environ.get("HERDR_PANE_ID") != pane:
        return False
    try:
        return pid in ctx.h.pane_foreground_pids(pane)
    except HerdrError:
        return False


def _last_reply(ctx, sid: str) -> str | None:
    """The text of the orchestrator's last reply, "" when the conversation has none, None when that cannot be told (no
    service, a database error, a shape hctrl does not know)."""
    if not sid:
        return ""  # the first screen: no conversation yet
    if not re.fullmatch(r"ses_[0-9A-Za-z]{8,80}", sid):
        return None
    major = _major(ctx.project)
    if major == 2:
        from . import oc2
        svc = oc2.current_service()
        try:
            res = svc.request("GET", f"/api/session/{sid}/message") if svc else None
        except oc2.OcError:
            return None
        msgs = res.get("data") if isinstance(res, dict) else None
        if not isinstance(msgs, list) or not all(isinstance(m, dict) for m in msgs):
            return None
        made = lambda m: (m.get("time") or {}).get("created") or 0  # noqa: E731
        for m in sorted((m for m in msgs if m.get("type") == "assistant"), key=made, reverse=True):
            parts = m.get("content")
            if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
                return None
            texts = [p.get("text") for p in parts if p.get("type") == "text"]
            if not all(isinstance(x, str) for x in texts):
                return None
            if "".join(texts).strip():
                return "\n".join(texts)
        return "" if len(msgs) < PAGE else None  # a full page without one: it may be further back
    if major != 1:
        return None
    from .orchestrator import opencode_db
    try:
        con = sqlite3.connect(f"{opencode_db().resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            if con.execute("SELECT 1 FROM session WHERE id = ?", (sid,)).fetchone() is None:
                return None
            row = con.execute(
                "SELECT json_extract(p.data,'$.text') FROM message m JOIN part p ON p.message_id = m.id WHERE "
                "m.session_id = ? AND json_extract(m.data,'$.role') = 'assistant' AND json_extract(p.data,'$.type') = 'text' "
                "ORDER BY m.time_created DESC, p.id DESC LIMIT 1", (sid,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    if row is None:
        return ""
    return row[0] if isinstance(row[0], str) else None


def prompt(ctx, agent: str, payload: str, parent: int) -> dict:
    """Body of `hctrl _oc-prompt <orch>`: {"eat": false} lets opencode have the Enter, {"eat": true, "show": …} takes it."""
    from . import relay, relayhold
    data = json.loads(payload)
    text, token = data.get("text"), data.get("token")
    m = ctx.cfg.member(agent)
    if m is None or m.type != "orch" or m.kind != "opencode" or not isinstance(text, str) or not isinstance(token, str):
        return {"eat": False}
    rec = ready(ctx.project, agent)
    if rec is None or rec.get("pid") != parent or rec.get("token") != hashlib.sha256(token.encode()).hexdigest() \
            or not _pane_process(ctx, m, parent):
        return {"eat": False}
    tab = ctx.cfg.tab(m.tab)
    if tab is None or not relay.window(ctx, tab):
        return {"eat": False}
    stripped = text.strip()
    # the plugin's own memory: a list is on the screen and no other Enter came after it (its note of one runs apart)
    fresh = data.get("fresh") is True
    if stripped.startswith("[hctrl]"):  # hctrl's own line goes to the model: nothing is taken or shown for it
        relay.interrupted(ctx.project, tab.name)
        return {"eat": False}
    if not fresh:
        relayhold.forget(ctx.project, tab.name)  # a dangerous hold is shown again before it runs
    asked = False
    if re.match(r"\d", stripped):  # a number without an id
        reply = _last_reply(ctx, data.get("sid") or "") if fresh else None
        asked = reply is None or bool(relay.ASKED_RE.search(reply))  # unread is not "asked nothing"
    answer = folder(ctx.project, agent) / "answer.json"
    nonce = str(data.get("nonce") or "")
    if relay.parse(text) is not None or relayhold.parse(text) is not None:
        write_json(answer, {"nonce": nonce})  # if this process is cut off from here on, the plugin says so
    got = relay.take(ctx.project, tab.name, text, ctx=ctx, asked=asked)
    if got is None:
        write_json(answer, {"nonce": nonce, "pass": True})
        _record(ctx.project, agent, stripped)
        return {"eat": False}
    out = f"> {stripped}\n{got[0]}" if got[0] else f"> {stripped}"
    write_json(answer, {"nonce": nonce, "show": out})
    return {"eat": True, "show": out}


# ------------------------------------------------------ opencode 1.x's tools
def guard(ctx, agent: str, payload: str) -> dict:
    """`hctrl _oc-guard <orch>`: opencode 1.x runs the model's tools as children of the very process whose word is taken,
    so its plugin asks before each one: no `hctrl _…`, no writing hctrl's private state."""
    from . import explicit, safety
    from .project import state_home
    from .up import member_cwd
    data = json.loads(payload)
    m = ctx.cfg.member(agent)
    tab = ctx.cfg.tab(m.tab) if m else None
    if tab is None:
        return {}
    tool, args = str(data.get("tool") or ""), data.get("args") if isinstance(data.get("args"), dict) else {}
    private = (str(ctx.project.secure_dir), str(state_home()))
    if tool == "bash":
        cwd = member_cwd(ctx, tab, m)
        v = safety.judge(str(args.get("command") or ""), explicit.scope_for(ctx, tab, m, cwd))
        if v.kind == safety.REFUSE and (v.category in ("internal", "pane") or (
                v.category == "config" and any(p in v.message for p in private))):
            return {"refuse": v.message}
    elif tool in ("edit", "write", "patch", "apply_patch", "multiedit"):
        named = json.dumps(args, ensure_ascii=False)
        if "oc-tui" in named or any(p in named for p in private):
            return {"refuse": safety.MSG_CONFIG.format(what="hctrl 상태 폴더")}
    return {}
