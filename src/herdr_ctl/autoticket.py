"""The user's answer to opencode 2.x's `hctrl auto on` confirmation, as a one-time ticket (docs/hctrl_single_window.md §3 I).

2.x matches its ask rules against the command text, so another spelling (`hctrl "auto" on`) runs without the dialog, and
a saved "Always allow" stops it for good. The command line hctrl receives is the same either way, so hctrl asks for proof
instead: the bridge sees the user allow the dialog and leaves a ticket, and `auto on` run from an opencode shell needs it.

The caller is told by its process, not by its pane: 2.x runs every shell in one shared service, whose HERDR_PANE_ID is
that of whoever started it (measured), and it gives each shell OPENCODE_SESSION_ID.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from .state import file_lock, read_json, write_json

TTL_S = 30.0    # the allowed command starts at once
WAIT_S = 5.0    # ...possibly before the bridge has seen the reply event
SESSION_ENV = "OPENCODE_SESSION_ID"


def _ancestors(max_depth: int = 30):
    """(command line, \\0 separated, environment) of each process above us (Linux /proc)."""
    pid = os.getppid()
    for _ in range(max_depth):
        if pid <= 1:
            return
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            command = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        except OSError:
            return
        try:
            raw = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            raw = b""
        yield command, dict(i.decode(errors="replace").partition("=")[::2] for i in raw.split(b"\0") if b"=" in i)
        try:
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            return


def opencode_shell(ancestors=None, environ=None, tty: bool | None = None) -> set | None:
    """None when we do not run under opencode; else the session ids our process and its parents carry.

    Under it: a parent is an opencode process (stripping variables does not hide that), or the variables are there and
    nobody is typing (a person's terminal that merely inherited them has a tty)."""
    environ = os.environ if environ is None else environ
    tty = sys.stdin is not None and sys.stdin.isatty() if tty is None else tty
    above = list(_ancestors() if ancestors is None else ancestors)
    envs = [environ, *(env for _, env in above)]
    ids = {env[SESSION_ENV] for env in envs if env.get(SESSION_ENV)}
    if any(_words(command) for command, _ in above) or (ids and not tty):
        return ids
    return None


def service_shell(ancestors=None, environ=None) -> set | None:
    """None unless the shared 2.x service is above us (`opencode serve`, or its pty daemon, which may outlive it); else
    the session ids carried below it. What it carries itself (and what is above it) is whoever started it: a shell
    inherits that too, so it says nothing about the caller."""
    environ = os.environ if environ is None else environ
    below = [environ]
    for command, env in (_ancestors() if ancestors is None else ancestors):
        words = _words(command)
        if words and ("serve" in words[1:] or os.path.basename(words[0]) == "opencode-pty"):
            return {e[SESSION_ENV] for e in below if e.get(SESSION_ENV)} - {env.get(SESSION_ENV)}
        below.append(env)
    return None


def left_service(ancestors=None, environ=None, tty: bool | None = None) -> bool:
    """A session id, no terminal and no opencode above: a process that may have left the service's process tree."""
    environ = os.environ if environ is None else environ
    tty = sys.stdin is not None and sys.stdin.isatty() if tty is None else tty
    above = list(_ancestors() if ancestors is None else ancestors)
    return bool(environ.get(SESSION_ENV)) and not tty and not any(_words(c) for c, _ in above)


def _words(command: str) -> list[str]:
    """The words of an opencode process's command line, else []."""
    words = command.split("\0")
    return words if os.path.basename(words[0]).startswith("opencode") else []


def ticket_rule(ctx, tab, ancestors=None) -> bool:
    """Does `auto on` from an opencode shell fall under the ticket rule? Not for a 1.x orchestrator: its guard plugin
    and its own dialog are the confirmation, as before. A version that cannot be read turns nothing on."""
    from .ocadapter import opencode_major
    from .orchestrator import ScopeError
    if tab.orchestrator.kind != "opencode":
        return True
    major = opencode_major(ctx.project)
    if major is None:
        raise ScopeError(MSG_NO_VERSION)
    # the shared 2.x service above us settles it: the `opencode` on PATH is the caller's to choose
    above = _ancestors() if ancestors is None else ancestors
    return major != 1 or any("serve" in _words(command)[1:] for command, _ in above)


def plain_auto_on(command: str) -> list[str] | None:
    """The arguments of a command line that is one plain, literal `hctrl auto on …` and nothing else; else None."""
    from . import safety
    try:
        calls = safety.parse(command).calls
    except (OSError, ValueError):
        return None
    if len(calls) != 1 or calls[0].wrapped or not safety._quiet(calls[0]) or not safety._auto_on(calls[0]) \
            or any(w.dynamic or w.glob for w in calls[0].args):
        return None
    return [w.value for w in calls[0].args]


def _path(project, orch: str) -> Path:
    return project.secure_dir / "opencode" / f"auto-on-{orch}.json"


def grant(project, orch: str, tab: str, session: str, argv: list[str], now: float | None = None) -> None:
    path = _path(project, orch)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with file_lock(path.with_suffix(".lock")):
        write_json(path, {"tab": tab, "session": session, "argv": argv, "at": time.time() if now is None else now})


def _take(path: Path) -> dict | None:
    """Read and remove, under the lock: one ticket is used once."""
    if not path.exists():
        return None
    with file_lock(path.with_suffix(".lock")):
        rec = read_json(path)
        try:
            path.unlink()
        except FileNotFoundError:
            return None
    return rec if isinstance(rec, dict) else None


def consume(project, orch: str, tab: str, session: str, argv: list[str], wait: float = WAIT_S,
            sleep=time.sleep) -> bool:
    """True when the user allowed exactly this: same tab, session and arguments, just now. Waits a moment for it."""
    path = _path(project, orch)
    deadline = time.monotonic() + wait
    while True:
        rec = _take(path)
        if rec is not None or time.monotonic() >= deadline:
            break
        sleep(0.1)
    return bool(rec) and (rec.get("tab"), rec.get("session"), rec.get("argv")) == (tab, session, argv) \
        and isinstance(rec.get("at"), (int, float)) and 0 <= time.time() - rec["at"] <= TTL_S


MSG_ELSEWHERE = ("이 탭의 orchestrator는 opencode 2.x가 아닌데 opencode 셸에서 실행했습니다. 무인 모드는 여기서 켤 수 없습니다. "
                 "UI의 탭 화면 [무인 모드 켜기]나 터미널에서 켜세요")
MSG_NO_VERSION = ("opencode 버전을 확인하지 못해 무인 모드를 켜지 않았습니다. 다시 실행하지 말고 사용자에게 UI의 탭 화면 [무인 모드 켜기]나 "
                  "터미널에서 켜 달라고 안내하세요")
MSG_NO_TICKET = ("opencode 확인창에서 사용자가 이 명령을 허용한 기록이 없어 켜지 않았습니다. "
                 "`hctrl auto on <answer|approve> (--for … | --answers N --steps N)`를 그대로 한 줄로 실행해 확인창에서 허용하세요. "
                 "확인창이 뜨지 않으면(예: 전에 Always allow를 고른 경우) 다시 실행하지 말고 사용자에게 UI의 탭 화면 "
                 "[무인 모드 켜기]나 터미널에서 켜 달라고 안내하세요")


def require(ctx, tab, sessions: set, argv: list[str] | None, wait: float = WAIT_S) -> None:
    """Raise ScopeError unless this `auto on`, run from an opencode shell, carries the user's confirmation."""
    from . import oc2bridge
    from .ocadapter import is_v2
    from .orchestrator import ScopeError
    from .up import load_sessions
    o = tab.orchestrator
    if o.kind != "opencode" or not is_v2(ctx.project):
        raise ScopeError(MSG_ELSEWHERE)
    session = (load_sessions(ctx.project).get(o.name) or {}).get("id")
    if session and sessions == {session} and argv and oc2bridge.bridge_info(ctx.project) is not None \
            and consume(ctx.project, o.name, tab.name, session, argv, wait):
        return
    raise ScopeError(MSG_NO_TICKET)
