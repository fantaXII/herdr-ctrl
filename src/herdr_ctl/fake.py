"""In-memory stand-in for :class:`herdr_ctl.herdr.Herdr` used by unit tests.

Shell panes really execute commands (``bash -c``) so shell steps, nonces and
exit codes are exercised for real. Agent behaviour is scripted through
``on_prompt`` callbacks.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from typing import Callable

from .herdr import HerdrError


@dataclass
class FPane:
    pane_id: str
    tab_id: str
    workspace_id: str
    cwd: str
    env: dict = field(default_factory=dict)
    label: str | None = None
    output: str = ""
    zoomed: bool = False
    viewport_rows: int | None = 40  # `pane get`'s scroll.viewport_rows
    busy: bool = False  # a non-agent foreground command is running
    stray: str | None = None  # an agent CLI running here that herdr has not registered (e.g. "claude")
    stray_ctrl_c: int = 0
    typed: str = ""  # text typed with pane_send_text, not yet submitted
    exports: dict = field(default_factory=dict)  # `export K=V` lines run in this shell


@dataclass
class FAgent:
    name: str
    kind: str
    pane_id: str
    args: list
    status: str = "idle"
    prompts: list = field(default_factory=list)
    keys: list = field(default_factory=list)
    env: dict = field(default_factory=dict)  # what the CLI process was started with


class FakeHerdr:
    def __init__(self, session: str | None = "fake"):
        self.session = session
        self.sessions: dict[str, str] = {}
        self.workspaces: dict[str, dict] = {}
        self.tabs: dict[str, dict] = {}
        self.panes: dict[str, FPane] = {}
        self.agents: dict[str, FAgent] = {}
        self.notifications: list[tuple[str, str]] = []
        self.calls: list[tuple] = []
        self.worktrees: dict[str, dict] = {}
        # name -> callable(agent, text) -> new status ("done"/"blocked"/...) or None
        self.on_prompt: dict[str, Callable] = {}
        self.default_on_prompt: Callable | None = None
        self.start_status: dict[str, str] = {}  # name -> status after start (e.g. blocked)
        # name -> callable(args) -> True: the CLI starts, then quits at once (e.g. a broken resume)
        self.quits_on_start: dict[str, Callable] = {}
        self.background_patterns = [r"herdr_ctl\.cli\b.*\swatch\b"]  # regexes
        self.shell_name: str | None = "bash"  # what pane_shell_name reports for every pane
        self.git_worktrees = False  # True: worktree_create/remove run real git (tests with a repo)
        self._n = 0

    def _id(self) -> int:
        self._n += 1
        return self._n

    # sessions -------------------------------------------------------------
    def session_list(self):
        return [{"name": n, "status": s, "directory": "", "socket": ""} for n, s in self.sessions.items()]

    def session_running(self, name):
        return self.sessions.get(name) == "running"

    def start_server(self, name, log_path=None, wait_s=10.0):
        self.calls.append(("start_server", name))
        self.sessions[name] = "running"

    def session_stop(self, name):
        self.sessions[name] = "stopped"

    def session_delete(self, name):
        self.sessions.pop(name, None)

    def reload_agent_manifests(self) -> None:
        pass

    # workspaces -------------------------------------------------------------
    def workspace_list(self):
        return [dict(w) for w in self.workspaces.values()]

    def workspace_create(self, cwd, label, env=None):
        wid = f"w{self._id()}"
        self.workspaces[wid] = {"workspace_id": wid, "label": label, "cwd": cwd}
        tab = self._new_tab(wid, "1", cwd, env)
        pane = self._new_pane(tab["tab_id"], wid, cwd, env)
        self.calls.append(("workspace_create", label))
        return {"workspace": dict(self.workspaces[wid]), "tab": dict(tab), "root_pane": self._pane_dict(pane)}

    def workspace_close(self, workspace_id):
        for t in [t for t in self.tabs.values() if t["workspace_id"] == workspace_id]:
            self.tab_close(t["tab_id"])
        self.workspaces.pop(workspace_id, None)

    # tabs -----------------------------------------------------------------
    def _new_tab(self, wid, label, cwd, env):
        tid = f"{wid}:t{self._id()}"
        self.tabs[tid] = {"tab_id": tid, "workspace_id": wid, "label": label}
        return self.tabs[tid]

    def tab_list(self, workspace_id=None):
        return [dict(t) for t in self.tabs.values() if not workspace_id or t["workspace_id"] == workspace_id]

    def tab_create(self, workspace_id, label, cwd, env=None):
        if workspace_id not in self.workspaces:
            raise HerdrError("not_found", workspace_id)
        tab = self._new_tab(workspace_id, label, cwd, env)
        pane = self._new_pane(tab["tab_id"], workspace_id, cwd, env)
        self.calls.append(("tab_create", label))
        return {"tab": dict(tab), "root_pane": self._pane_dict(pane)}

    def tab_rename(self, tab_id, label):
        self.tabs[tab_id]["label"] = label

    def tab_close(self, tab_id):
        for p in [p for p in self.panes.values() if p.tab_id == tab_id]:
            self.pane_close(p.pane_id)
        self.tabs.pop(tab_id, None)

    # panes ----------------------------------------------------------------
    def _new_pane(self, tid, wid, cwd, env):
        pid = f"{wid}:p{self._id()}"
        self.panes[pid] = FPane(pid, tid, wid, cwd, dict(env or {}))
        return self.panes[pid]

    def _pane_dict(self, p: FPane):
        return {"pane_id": p.pane_id, "tab_id": p.tab_id, "workspace_id": p.workspace_id,
                "cwd": p.cwd, "label": p.label}

    def _pane(self, pane_id) -> FPane:
        if pane_id not in self.panes:
            raise HerdrError("pane_not_found", pane_id)
        return self.panes[pane_id]

    def pane_list(self, workspace_id=None):
        return [self._pane_dict(p) for p in self.panes.values()
                if not workspace_id or p.workspace_id == workspace_id]

    def pane_get(self, pane_id):
        p = self._pane(pane_id)
        scroll = {} if p.viewport_rows is None else {"scroll": {"viewport_rows": p.viewport_rows}}
        return {**self._pane_dict(p), **scroll}

    def pane_split(self, pane_id, direction, cwd, ratio=None, env=None):
        src = self._pane(pane_id)
        p = self._new_pane(src.tab_id, src.workspace_id, cwd, env)
        self.calls.append(("pane_split", pane_id, direction))
        return self._pane_dict(p)

    def pane_rename(self, pane_id, label):
        self._pane(pane_id).label = label

    def pane_run(self, pane_id, command):
        p = self._pane(pane_id)
        self.calls.append(("pane_run", pane_id, command))
        p.output += f"$ {command}\n"
        if exported := re.match(r"\s*export (\w+)=('[^']*'|[^\s;]*)", command):
            p.exports[exported[1]] = "".join(shlex.split(exported[2]))
        if any(re.search(pat, command) for pat in self.background_patterns):
            p.busy = True  # long-running (e.g. hctrl watch): recorded, not executed
            return
        if not os.path.isdir(p.cwd):
            return  # fake worktrees have no folder: recorded, not run (a real pane would be there)
        proc = subprocess.run(["bash", "-c", command], cwd=p.cwd, capture_output=True, text=True)
        p.output += proc.stdout + proc.stderr

    def pane_wait_output(self, pane_id, regex, timeout_ms=None):
        p = self._pane(pane_id)
        for line in p.output.splitlines():
            if re.search(regex, line):
                return {"matched_line": line, "pane_id": pane_id}
        raise HerdrError("timeout", f"no match for {regex}")

    def pane_read(self, pane_id, lines=80, source="recent-unwrapped", ansi=False):
        text = "\n".join(self._pane(pane_id).output.splitlines()[-lines:])
        return text if ansi else re.sub(r"\x1b\[[0-9;]*m", "", text)

    def pane_zoom(self, pane_id):
        p = self._pane(pane_id)
        p.zoomed = not p.zoomed
        return {"zoom": {"changed": True}}

    def pane_close(self, pane_id):
        self.panes.pop(pane_id, None)
        for n in [n for n, a in self.agents.items() if a.pane_id == pane_id]:
            self.agents.pop(n)

    def pane_send_keys(self, pane_id, *keys):
        self.calls.append(("pane_send_keys", pane_id, keys))
        p = self._pane(pane_id)
        if keys and keys[-1].lower() == "enter":
            self._enter(pane_id)
        if p.stray and "ctrl+c" in keys:  # ctrl+c presses in a row quit an agent CLI
            p.stray_ctrl_c += 1
            if p.stray_ctrl_c >= 2:
                p.stray, p.stray_ctrl_c = None, 0

    def pane_send_text(self, pane_id, text):
        self.calls.append(("pane_send_text", pane_id, text))
        self._pane(pane_id).typed += text

    def _enter(self, pane_id):
        """Enter after typed text: the agent on this pane gets it as a prompt (blocked or not), like a person typing."""
        p = self._pane(pane_id)
        text, p.typed = p.typed, ""
        a = next((a for a in self.agents.values() if a.pane_id == pane_id), None)
        if not text or a is None:
            return
        a.prompts.append(text)
        p.output += text + "\n"
        self.calls.append(("typed_prompt", a.name, text))
        cb = self.on_prompt.get(a.name) or self.default_on_prompt
        a.status = (cb(a, text) if cb else None) or "done"

    def pane_shell_idle(self, pane_id):
        p = self._pane(pane_id)
        return not p.busy and not p.stray and not any(a.pane_id == pane_id for a in self.agents.values())

    def pane_foreground_pids(self, pane_id):
        return list(getattr(self, "foreground_pids", {}).get(pane_id, []))

    def pane_foreground_names(self, pane_id):
        p = self._pane(pane_id)
        names = [p.stray] if p.stray else []
        names += [a.kind for a in self.agents.values() if a.pane_id == pane_id]
        return names

    def pane_shell_name(self, pane_id):
        self._pane(pane_id)
        return self.shell_name

    def pane_agent_argv(self, pane_id, kind):
        self._pane(pane_id)
        a = next((a for a in self.agents.values() if a.pane_id == pane_id and a.kind == kind), None)
        return list(a.args) if a else None

    def pane_agent_env(self, pane_id, kind):
        self._pane(pane_id)
        a = next((a for a in self.agents.values() if a.pane_id == pane_id and a.kind == kind), None)
        return dict(a.env) if a else None

    # agents ---------------------------------------------------------------
    def _agent(self, target) -> FAgent:
        if target in self.agents:
            return self.agents[target]
        for a in self.agents.values():
            if a.pane_id == target:
                return a
        raise HerdrError("agent_not_found", target)

    def agent_list(self):
        return [{"name": a.name, "agent": a.kind, "agent_status": a.status, "pane_id": a.pane_id}
                for a in self.agents.values()]

    def agent_get(self, target):
        a = self._agent(target)
        info = {"name": a.name, "agent": a.kind, "agent_status": a.status, "pane_id": a.pane_id}
        if a.name not in self.no_session:
            info["agent_session"] = {"agent": a.kind, "kind": "id", "value": f"fake-{a.name}-session"}
        return info

    def agent_start(self, name, kind, pane_id, args=None, timeout_ms=60000):
        p = self._pane(pane_id)
        if getattr(self, "busy_starts", {}).get(name, 0) > 0:  # real herdr: a shell that is still starting up
            self.busy_starts[name] -= 1
            self.calls.append(("agent_start_busy", name))
            raise HerdrError("agent_pane_busy", f"agent target pane {pane_id} is not an available shell")
        if not self.pane_shell_idle(pane_id):
            raise HerdrError("pane_not_available", pane_id)
        if name in self.agents:
            raise HerdrError("name_in_use", name)
        status = self.start_status.get(name, "idle")
        self.agents[name] = FAgent(name, kind, p.pane_id, list(args or []), status, env=self._shell_env(p.pane_id))
        self.calls.append(("agent_start", name, kind, pane_id, tuple(args or [])))
        if self.quits_on_start.get(name, lambda a: False)(list(args or [])):
            del self.agents[name]
            return {"agent": {"name": name, "agent": kind, "agent_status": "idle", "pane_id": pane_id}}
        if status == "blocked":
            raise HerdrError("agent_not_ready", f"agent {name} is blocked during startup")
        return {"agent": self.agent_get(name)}

    drop_prompts: dict = {}  # name -> how many next prompts the TUI drops (still starting up)

    def agent_prompt(self, target, text, wait=True, timeout_ms=None):
        a = self._agent(target)
        if a.status == "blocked":
            raise HerdrError("agent_blocked", target)
        if self.drop_prompts.get(a.name):
            self.drop_prompts = dict(self.drop_prompts, **{a.name: self.drop_prompts[a.name] - 1})
            self.calls.append(("agent_prompt_dropped", a.name, text))
            raise HerdrError("agent_prompt_stalled", "no observed working state")
        from .draft import remember_sent
        remember_sent(self.session, text)
        a.prompts.append(text)
        self._pane(a.pane_id).output += text + "\n"  # a delivered prompt shows on screen
        self.calls.append(("agent_prompt", a.name, text))
        cb = self.on_prompt.get(a.name) or self.default_on_prompt
        new = cb(a, text) if cb else "done"
        a.status = new or "done"
        if a.status == "timeout":
            a.status = "working"
            raise HerdrError("timeout", "prompt wait timed out")
        if a.status == "stalled":
            a.status = "idle"
            raise HerdrError("agent_prompt_stalled", "no observed working state")
        return {"agent": self.agent_get(a.name)}

    def agent_wait(self, target, until=None, timeout_ms=None):
        a = self._agent(target)
        wanted = until or ["idle", "done", "blocked"]
        if a.status in wanted:
            return {"agent": self.agent_get(a.name)}
        if a.status == "working":
            a.status = "idle"  # simulate the turn finishing
            if a.status in wanted:
                return {"agent": self.agent_get(a.name)}
        raise HerdrError("timeout", f"{target} still {a.status}")

    def agent_rename(self, target, name):
        a = self._agent(target)
        if name in self.agents and self.agents[name] is not a:
            raise HerdrError("name_in_use", name)
        self.agents.pop(a.name if a.name is not None else "#" + a.pane_id)
        a.name = name
        self.agents[name] = a
        self.calls.append(("agent_rename", target, name))

    def agent_send_keys(self, target, *keys):
        a = self._agent(target)
        a.keys.extend(keys)
        if "esc" in keys or "ctrl+c" in keys:
            if a.status == "working":
                a.status = "idle"

    def agent_read(self, target, lines=60):
        return ""

    def kill_agent(self, name):
        """Test helper: the agent process exits; pane stays at a shell prompt."""
        self.agents.pop(name, None)

    def hand_start(self, pane_id, kind):
        """Test helper: someone typed the agent CLI into the pane's shell. herdr detects it, but it
        has no name (only `agent start` names one)."""
        a = FAgent(None, kind, pane_id, [], env=self._shell_env(pane_id))
        self.agents["#" + pane_id] = a
        return a

    def server_restore(self, name):
        """Test helper: herdr's own restore after a server restart continued agent `name`'s
        conversation with its native resume command only (`claude --resume <id>`, `opencode --session
        <id>`), in a new shell without what was exported in the old one."""
        a = self.agents[name]
        a.args = ["--session" if a.kind == "opencode" else "--resume", f"fake-{name}-session"]
        self._pane(a.pane_id).exports.clear()
        a.env = self._shell_env(a.pane_id)
        return a

    def _shell_env(self, pane_id) -> dict:
        p = self._pane(pane_id)
        return {**p.env, **p.exports}

    no_session: set = frozenset()  # agent names herdr reports no conversation for (a new, empty one)

    # misc ---------------------------------------------------------------
    integrations = {"claude": "current", "opencode": "current"}

    def integration_status(self):
        return dict(self.integrations)

    def notify(self, title, body="", sound="request"):
        self.notifications.append((title, body))

    def worktree_create(self, workspace_id, cwd, branch, base, label):
        path = cwd + f"/../wt-{branch.replace('/', '-')}"
        if self.git_worktrees:  # a real `git worktree add`, like herdr
            subprocess.run(["git", "-C", cwd, "worktree", "add", "-b", branch, path, *([base] if base else [])],
                           check=True, capture_output=True)
            path = os.path.realpath(path)
        res = self.workspace_create(path, label)
        wid = res["workspace"]["workspace_id"]
        self.worktrees[wid] = {"branch": branch, "base": base, "path": path}
        return res

    def worktree_open(self, cwd, path, label):
        """Like herdr 0.9.5: the worktree outlives its workspace; a workspace already on the folder (even a plain
        one) is relabelled, becomes the worktree's, and answers with its active (here: newest) tab."""
        real = os.path.realpath(path)
        old = next((k for k, v in self.worktrees.items() if os.path.realpath(v["path"]) == real), None)
        if old is None:
            raise HerdrError("worktree_not_found", "worktree path not found")
        self.calls.append(("worktree_open", label))
        wid = next((w["workspace_id"] for w in self.workspaces.values() if os.path.realpath(w["cwd"]) == real), None)
        if wid is None:
            res = {**self.workspace_create(path, label), "already_open": False}
            wid = res["workspace"]["workspace_id"]
        else:
            self.workspaces[wid]["label"] = label
            tab = self.tab_list(wid)[-1]
            pane = next(p for p in self.pane_list(wid) if p["tab_id"] == tab["tab_id"])
            res = {"workspace": dict(self.workspaces[wid]), "tab": tab, "root_pane": pane, "already_open": True}
        self.worktrees[wid] = self.worktrees.pop(old)
        return res

    def worktree_remove(self, workspace_id, force=False):
        if workspace_id in self.workspaces and workspace_id not in self.worktrees:
            raise HerdrError("not_linked_worktree", "workspace is not a Herdr-managed worktree checkout")
        wt = self.worktrees.pop(workspace_id, None)
        if self.git_worktrees and wt:
            r = subprocess.run(["git", "-C", wt["path"], "worktree", "remove", *(["--force"] if force else []),
                                wt["path"]], capture_output=True, text=True)
            if r.returncode:
                raise HerdrError("worktree_remove_failed", r.stderr.strip())
        self.workspace_close(workspace_id)
