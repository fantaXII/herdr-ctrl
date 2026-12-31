"""Thin wrapper over the `herdr` CLI.

Every control command of herdr returns one JSON document on stdout:
``{"id": ..., "result": {...}}`` on success or ``{"id": ..., "error": {"code", "message"}}``.
This module turns those into Python dicts / HerdrError and is the only place
that spawns the herdr binary, so tests can swap it for ``FakeHerdr``.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from typing import Any, Callable

# Variables herdr injects into managed panes. They point at the *current*
# session's socket, so they must be removed when we target another session.
HERDR_ENV_VARS = (
    "HERDR_ENV",
    "HERDR_SOCKET_PATH",
    "HERDR_PANE_ID",
    "HERDR_TAB_ID",
    "HERDR_WORKSPACE_ID",
)

AGENT_KINDS = (
    "pi claude codex gemini cursor devin agy cline omp mastracode opencode copilot "
    "kimi kiro droid amp grok hermes kilo qodercli qwen letta maki muse"
).split()

READY_STATES = ("idle", "done")

# `herdr integration status` lists integrations under their own names: the same as the agent kind, except for these
# (compared on herdr 0.9.5: every listed integration is also an `agent start --kind` value but antigravity-cli, whose kind is agy)
INTEGRATION_NAMES = {"agy": "antigravity-cli"}


def integration_name(kind: str) -> str:
    return INTEGRATION_NAMES.get(kind, kind)


# herdr errors that mean a prompt was never delivered: waiting for its result would be pointless.
# Anything else (agent_prompt_stalled, timeout, cli_failed, a killed `herdr agent prompt`, unknown codes) may
# come after delivery, so callers keep watching the agent instead of giving up (runner._prompt, watch.collect_handoff).
PROMPT_NOT_DELIVERED = frozenset({"agent_not_found", "pane_not_found", "not_found", "pane_not_available",
                                  "herdr_not_found", "agent_not_ready"})


class HerdrError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def clean_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    for key in HERDR_ENV_VARS + ("HC_CD_FILE",):  # HC_CD_FILE: the shell-init wrapper's, not the panes'
        env.pop(key, None)
    return env


def server_env() -> dict[str, str]:
    """Env for a new herdr server: no herdr pane context and no parent Claude session markers
    (otherwise agents started inside it inherit e.g. CLAUDE_CODE_CHILD_SESSION)."""
    env = clean_env()
    for key in list(env):
        if key == "CLAUDECODE" or key.startswith("CLAUDE_CODE_"):
            env.pop(key)
    return env


def _parse(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    if start >= 0:
        # Pretty-printed (multi-line) JSON followed by extra hint lines.
        try:
            return json.JSONDecoder().raw_decode(text, start)[0]
        except json.JSONDecodeError:
            pass
    # Some commands print a trailing hint line; take the last JSON line.
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def _proc_strings(pid, name: str) -> list[str] | None:
    """The NUL-separated entries of /proc/<pid>/<name> (None when it cannot be read)."""
    try:
        with open(f"/proc/{int(pid)}/{name}", "rb") as f:
            parts = f.read().decode(errors="replace").split("\0")
    except (OSError, TypeError, ValueError):
        return None
    if parts and parts[-1] == "":
        parts.pop()
    return parts


UNKNOWN_VIEWPORT_LINES = 30


def read_screen(h, pane_id: str, lines: int = 80) -> str:
    """The end of a pane's screen, never more rows than its viewport: asked for more, herdr 0.9.5 scrolls an idle
    full-screen agent to collect its history, and the window the user looks at jumps (or drifts, when they scrolled up).
    When the viewport size is not known, `visible` is read, which never does that."""
    try:
        rows = h.pane_get(pane_id)["scroll"]["viewport_rows"]
    except (HerdrError, KeyError, TypeError):
        rows = None
    if not isinstance(rows, int) or rows < 1:
        return h.pane_read(pane_id, lines=min(lines, UNKNOWN_VIEWPORT_LINES), source="visible")
    return h.pane_read(pane_id, lines=min(lines, rows))


class Herdr:
    """Real herdr client. ``session=None`` means "the inherited/default session"."""

    def __init__(self, session: str | None = None, binary: str | None = None,
                 runner: Callable[..., subprocess.CompletedProcess] | None = None):
        self.session = session
        self.binary = binary or os.environ.get("HC_HERDR_BIN") or shutil.which("herdr") or "herdr"
        self._run = runner or subprocess.run

    # ------------------------------------------------------------------ core
    def _base(self) -> list[str]:
        cmd = [self.binary]
        if self.session:
            cmd += ["--session", self.session]
        return cmd

    def _env(self) -> dict[str, str]:
        return clean_env() if self.session else dict(os.environ)

    def call(self, *args: str, timeout: float | None = None) -> dict[str, Any]:
        cmd = self._base() + [str(a) for a in args]
        try:
            proc = self._run(cmd, capture_output=True, text=True, env=self._env(), timeout=timeout)
        except FileNotFoundError as exc:
            raise HerdrError("herdr_not_found", str(exc)) from exc
        except subprocess.TimeoutExpired as exc:
            raise HerdrError("timeout", f"herdr {' '.join(args)} timed out") from exc
        data = _parse(proc.stdout)
        if data is None and proc.returncode != 0:
            data = _parse(proc.stderr or "")  # herdr reports errors as JSON on stderr
        if isinstance(data, dict) and "error" in data:
            err = data["error"] or {}
            if not isinstance(err, dict):
                raise HerdrError("error", str(err))
            raise HerdrError(err.get("code", "error"), err.get("message", ""))
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "").strip()
            raise HerdrError("cli_failed", msg or f"exit {proc.returncode}")
        if isinstance(data, dict):
            return data.get("result", data)
        return {}

    def text(self, *args: str) -> str:
        cmd = [self.binary] + [str(a) for a in args]
        proc = self._run(cmd, capture_output=True, text=True, env=clean_env())
        if proc.returncode != 0:
            raise HerdrError("cli_failed", (proc.stderr or proc.stdout).strip())
        return proc.stdout

    # -------------------------------------------------------------- sessions
    def session_list(self) -> list[dict[str, str]]:
        out = self.text("session", "list")
        rows = []
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                rows.append({"name": parts[0], "status": parts[1],
                             "directory": parts[2] if len(parts) > 2 else "",
                             "socket": parts[3] if len(parts) > 3 else ""})
        return rows

    def session_running(self, name: str) -> bool:
        return any(r["name"] == name and r["status"] == "running" for r in self.session_list())

    def start_server(self, name: str, log_path: str | None = None, wait_s: float = 10.0) -> None:
        """Start a named session's server without a TUI (verified on herdr 0.9.1)."""
        log = open(log_path, "ab") if log_path else subprocess.DEVNULL
        subprocess.Popen([self.binary, "--session", name, "server"], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, env=server_env(), start_new_session=True)
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if self.session_running(name):
                return
            time.sleep(0.3)
        raise HerdrError("server_start_failed", f"session {name} did not start within {wait_s}s")

    def session_stop(self, name: str) -> None:
        self.text("session", "stop", name)

    def session_delete(self, name: str) -> None:
        self.text("session", "delete", name)

    def reload_agent_manifests(self) -> None:
        try:
            self.text("server", "reload-agent-manifests")
        except HerdrError:
            pass

    # ------------------------------------------------------------ workspaces
    def workspace_list(self) -> list[dict]:
        return self.call("workspace", "list").get("workspaces", [])

    def workspace_create(self, cwd: str, label: str, env: dict[str, str] | None = None) -> dict:
        args = ["workspace", "create", "--cwd", cwd, "--label", label, "--no-focus"]
        for k, v in (env or {}).items():
            args += ["--env", f"{k}={v}"]
        return self.call(*args)

    def workspace_close(self, workspace_id: str) -> None:
        self.call("workspace", "close", workspace_id)

    # ------------------------------------------------------------------ tabs
    def tab_list(self, workspace_id: str | None = None) -> list[dict]:
        args = ["tab", "list"] + (["--workspace", workspace_id] if workspace_id else [])
        return self.call(*args).get("tabs", [])

    def tab_create(self, workspace_id: str, label: str, cwd: str,
                   env: dict[str, str] | None = None) -> dict:
        args = ["tab", "create", "--workspace", workspace_id, "--label", label, "--cwd", cwd, "--no-focus"]
        for k, v in (env or {}).items():
            args += ["--env", f"{k}={v}"]
        return self.call(*args)

    def tab_close(self, tab_id: str) -> None:
        self.call("tab", "close", tab_id)

    def tab_rename(self, tab_id: str, label: str) -> None:
        self.call("tab", "rename", tab_id, label)

    # ----------------------------------------------------------------- panes
    def pane_list(self, workspace_id: str | None = None) -> list[dict]:
        args = ["pane", "list"] + (["--workspace", workspace_id] if workspace_id else [])
        return self.call(*args).get("panes", [])

    def pane_get(self, pane_id: str) -> dict:
        return self.call("pane", "get", pane_id).get("pane", {})

    def pane_split(self, pane_id: str, direction: str, cwd: str, ratio: float | None = None,
                   env: dict[str, str] | None = None) -> dict:
        args = ["pane", "split", pane_id, "--direction", direction, "--cwd", cwd, "--no-focus"]
        if ratio is not None:
            args += ["--ratio", f"{ratio:.3f}"]
        for k, v in (env or {}).items():
            args += ["--env", f"{k}={v}"]
        return self.call(*args)["pane"]

    def pane_rename(self, pane_id: str, label: str) -> None:
        self.call("pane", "rename", pane_id, label)

    def pane_run(self, pane_id: str, command: str) -> None:
        self.call("pane", "run", pane_id, command)

    def pane_wait_output(self, pane_id: str, regex: str, timeout_ms: int | None = None) -> dict:
        args = ["pane", "wait-output", pane_id, "--regex", regex, "--source", "recent-unwrapped"]
        if timeout_ms is not None:
            args += ["--timeout", str(int(timeout_ms))]
        return self.call(*args)

    def _raw(self, *args: str) -> str:
        """Commands that print plain text (e.g. `read`), honouring the session."""
        cmd = self._base() + [str(a) for a in args]
        try:
            proc = self._run(cmd, capture_output=True, text=True, env=self._env())
        except FileNotFoundError as exc:
            raise HerdrError("herdr_not_found", str(exc)) from exc
        if proc.returncode != 0:
            data = _parse(proc.stderr or "") or _parse(proc.stdout or "")
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                raise HerdrError(data["error"].get("code", "error"), data["error"].get("message", ""))
            raise HerdrError("cli_failed", (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}")
        return proc.stdout

    def pane_read(self, pane_id: str, lines: int = 80, source: str = "recent-unwrapped", ansi: bool = False) -> str:
        # `read` prints plain text, not JSON (herdr 0.9.1); `ansi` keeps the colour/dim escape sequences
        return self._raw("pane", "read", pane_id, "--source", source, "--lines", str(lines),
                         *(["--format", "ansi"] if ansi else []))

    def pane_zoom(self, pane_id: str) -> dict:
        return self.call("pane", "zoom", pane_id, "--toggle")

    def pane_close(self, pane_id: str) -> None:
        self.call("pane", "close", pane_id)

    def pane_send_keys(self, pane_id: str, *keys: str) -> None:
        self.call("pane", "send-keys", pane_id, *keys)

    def pane_send_text(self, pane_id: str, text: str) -> None:
        """Type literal text into the pane (no Enter): the way to talk to a TUI that herdr reports as `blocked`."""
        self.call("pane", "send-text", pane_id, text)

    def pane_shell_idle(self, pane_id: str) -> bool:
        """True when the pane's shell itself is in the foreground (no command/agent running)."""
        info = self.call("pane", "process-info", "--pane", pane_id).get("process_info", {})
        procs = info.get("foreground_processes") or []
        if info.get("shell_pid") is None or info.get("foreground_process_group_id") is None:
            return False  # unknown is not idle
        return info.get("foreground_process_group_id") == info.get("shell_pid") or not procs

    def pane_foreground_names(self, pane_id: str) -> list[str]:
        """Names of the pane's foreground processes other than its shell (e.g. ["claude"])."""
        info = self.call("pane", "process-info", "--pane", pane_id).get("process_info", {})
        return [p.get("name") or "" for p in info.get("foreground_processes") or []
                if p.get("pid") != info.get("shell_pid")]

    def pane_shell_pid(self, pane_id: str) -> int | None:
        return self.call("pane", "process-info", "--pane", pane_id).get("process_info", {}).get("shell_pid")

    def pane_foreground_pids(self, pane_id: str) -> list[int]:
        """Pids of the pane's foreground processes other than its shell."""
        info = self.call("pane", "process-info", "--pane", pane_id).get("process_info", {})
        return [p["pid"] for p in info.get("foreground_processes") or []
                if p.get("pid") and p.get("pid") != info.get("shell_pid")]

    def pane_agent_argv(self, pane_id: str, kind: str) -> list[str] | None:
        """Arguments the agent CLI `kind` running in the pane's foreground was started with
        (without the program name). None when it is not running there or they cannot be read
        (herdr on another machine, no /proc)."""
        p = self._pane_agent_process(pane_id, kind)
        if p is None:
            return None
        argv = p.get("argv")
        if not isinstance(argv, list):
            argv = _proc_strings(p.get("pid"), "cmdline")
        return None if argv is None else [str(a) for a in argv[1:]]

    def pane_agent_env(self, pane_id: str, kind: str) -> dict[str, str] | None:
        """Environment the agent CLI `kind` running in the pane's foreground was started with.
        None when it is not running there or it cannot be read (herdr on another machine, no /proc)."""
        p = self._pane_agent_process(pane_id, kind)
        entries = None if p is None else _proc_strings(p.get("pid"), "environ")
        if not entries:
            return None
        return dict(e.split("=", 1) for e in entries if "=" in e)

    def _pane_agent_process(self, pane_id: str, kind: str) -> dict | None:
        info = self.call("pane", "process-info", "--pane", pane_id).get("process_info", {})
        return next((p for p in info.get("foreground_processes") or []
                     if p.get("pid") != info.get("shell_pid") and p.get("name") == kind), None)

    # ---------------------------------------------------------------- agents
    def agent_list(self) -> list[dict]:
        return self.call("agent", "list").get("agents", [])

    def pane_shell_name(self, pane_id: str) -> str | None:
        """The name of the pane's shell (e.g. "bash"), when herdr reports it."""
        info = self.call("pane", "process-info", "--pane", pane_id).get("process_info", {})
        for p in info.get("foreground_processes") or []:
            if p.get("pid") == info.get("shell_pid"):
                return p.get("name")
        comm = _proc_strings(info.get("shell_pid"), "comm")  # a command runs: the shell is not in the foreground
        return comm[0].strip() if comm else None

    def agent_get(self, target: str) -> dict:
        return self.call("agent", "get", target)["agent"]

    def agent_start(self, name: str, kind: str, pane_id: str, args: list[str] | None = None,
                    timeout_ms: int = 60000) -> dict:
        cmd = ["agent", "start", name, "--kind", kind, "--pane", pane_id, "--timeout", str(timeout_ms)]
        if args:
            cmd += ["--"] + list(args)
        return self.call(*cmd)

    def agent_prompt(self, target: str, text: str, wait: bool = True,
                     timeout_ms: int | None = None) -> dict:
        from .draft import remember_sent  # here: draft imports this module
        remember_sent(self.session, text)
        args = ["agent", "prompt", target, text]
        if wait:
            args.append("--wait")
        if timeout_ms is not None:
            args += ["--timeout", str(int(timeout_ms))]
        return self.call(*args)

    def agent_wait(self, target: str, until: list[str] | None = None,
                   timeout_ms: int | None = None) -> dict:
        args = ["agent", "wait", target]
        for state in until or []:
            args += ["--until", state]
        if timeout_ms is not None:
            args += ["--timeout", str(int(timeout_ms))]
        return self.call(*args)

    def agent_rename(self, target: str, name: str) -> None:
        self.call("agent", "rename", target, name)

    def agent_send_keys(self, target: str, *keys: str) -> None:
        self.call("agent", "send-keys", target, *keys)

    def agent_read(self, target: str, lines: int = 60) -> str:
        return self._raw("agent", "read", target, "--source", "recent-unwrapped", "--lines", str(lines))

    # ---------------------------------------------------------- misc / other
    def integration_status(self) -> dict[str, str]:
        """kind -> status word (e.g. 'current', 'not'), from `herdr integration status`."""
        out = self.text("integration", "status")
        res = {}
        for line in out.splitlines():
            if ":" in line:
                kind, rest = line.split(":", 1)
                res[kind.split()[0].strip()] = rest.strip().split(" ")[0]
        return res

    def notify(self, title: str, body: str = "", sound: str = "request") -> None:
        try:
            self.call("notification", "show", title, "--body", body, "--sound", sound)
        except HerdrError:
            pass  # notifications are best-effort

    def worktree_create(self, workspace_id: str, cwd: str, branch: str, base: str | None,
                        label: str) -> dict:
        # herdr accepts --workspace OR --cwd (mutually exclusive); the repo cwd is explicit.
        args = ["worktree", "create", "--cwd", cwd, "--branch", branch, "--label", label, "--no-focus"]
        if base:
            args += ["--base", base]
        return self.call(*args)

    def worktree_open(self, cwd: str, path: str, label: str) -> dict:
        """Open an existing worktree as a worktree workspace (`workspace create` on its folder makes a plain one:
        no sidebar mark, and `worktree remove` refuses it). `already_open` true: a workspace was already on it, and
        `tab`/`root_pane` are then that workspace's ACTIVE ones, not new ones (herdr 0.9.5)."""
        return self.call("worktree", "open", "--cwd", cwd, "--path", path, "--label", label, "--no-focus")

    def worktree_remove(self, workspace_id: str, force: bool = False) -> None:
        args = ["worktree", "remove", "--workspace", workspace_id]
        if force:
            args.append("--force")
        self.call(*args)


def agent_status(h: Herdr, name: str) -> str | None:
    """Live status of a named agent or None when no such live agent exists."""
    for a in h.agent_list():
        if a.get("name") == name:
            return a.get("agent_status")
    return None
