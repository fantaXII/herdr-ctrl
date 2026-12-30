"""opencode 2.x unattended mode: one resident bridge process per project (docs/opencode2-probe.md B, E5).

opencode 1.x asks hctrl through a plugin it loads. 2.x has one shared service and no per-agent plugin, so this
process sits outside: it subscribes to the service's event stream (`GET /api/event`, Basic auth from service.json)
and answers the requests of THIS project's opencode agents over REST.

A permission request of an auto/bypass/edit/readonly agent (not `ask`: those are the user's to approve, §3.4.5) is
first judged here, in every mode and also in a tab without an orchestrator (safety.py, docs/hctrl_nonstop.md §3.4.2): a
dangerous or protected call is rejected with what to do instead (a held one is put on the hold list); in an auto/bypass
agent everything else is answered "once" (nobody else would be asked). A subagent's session inherits its parent's rules,
so its requests are judged as the agent's it descends from. What is left of the requests of the other agents, and every
question, goes the old way: in an unattended tab `hctrl _oc-hook <agent>` (the
same common judgement as 1.x: unattended.run_hook, via ocadapter.OpenCodeV2) decides.

    POST /api/session/<sid>/permission/<id>/reply   {"decision": "once" | "reject"[, "message"]}   never "always"
    POST /api/session/<sid>/form/<id>/reply         {"answer": {"q0": "x", "q1": ["a", "b"]}}      (questions)
    DELETE /api/session/<sid>/form/<id>                                                            (reject a question)

An orchestrator's requests (and its subagents') are judged too, in every mode, and never go to `_oc-hook`. A readonly
one gets "once" for reads, plain hctrl calls and its handoff file, and a refusal with what to do for everything else
(§3.4.8, nothing is held); `hctrl auto on` by itself is left on the screen for the user's confirmation. A dangerous call
of an orchestrator that has workers is refused, not held.

Left alone, with the dialog on the screen for the user: another project's or the user's own sessions, an `ask`
orchestrator's session, an orchestrator's questions, a form that is not a question, and (edit/readonly/ask work agents)
whatever the judgement does not answer while the mode is off, or a "the user decides" verdict. 404/409 on a reply mean a person answered first.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from . import autoticket, oc2, safety
from .oc2 import OcError, Service
from .project import Project
from .selfcmd import PKG_PARENT, self_cmd
from .state import file_lock, proc_start, read_json, same_process_alive, write_json

EVENT_TYPES = ("permission.asked", "permission.replied", "form.created", "form.replied", "form.cancelled",
               "session.execution.failed", "session.step.failed", "session.retry.scheduled", "session.execution.interrupted",
               "session.execution.succeeded")
STREAM_TIMEOUT_S = 45.0   # no event and no heartbeat for this long: reconnect (a stuck connection must not hide requests)
IDLE_EXIT_S = 60.0        # nothing left to look after (no opencode work agent in an orchestrated tab) for this long: exit
HANDLED_KEEP = 2000       # request ids remembered, so a re-read of the pending list never decides one twice
FAILED_SLACK_S = 5.0      # the same failure recorded from the stream may carry an earlier time (a clock that stepped back)
START_WAIT_S = 5.0        # how long a new bridge has to record itself before it counts as not started
STREAM_FAIL_ALERT = 3     # consecutive failed connections before the user is told
REPLY_RETRY_S = 1.0
PENDING_RETRY_S = 10.0    # after a reply that could not be sent: read the open requests again this much later
PARENT_DEPTH = 10         # how far up a subagent's session is followed
CASCADE_S = 5.0          # an "always" resolves the other pending dialogs at once: those were not looked at
PARENT_TIMEOUT_S = 5.0    # read in the stream thread: keep it short
VERSION_CHECK_S = 10.0    # while connected: how often to look for a newer hctrl on disk
MSG_UNJUDGED = ("[hctrl 거절] hctrl이 이 요청을 판정하지 못해 실행하지 않았습니다. 같은 요청을 되풀이하지 말고 "
                "결과 파일에 적은 뒤 다른 일을 계속하세요.")
MSG_READONLY, MSG_AUTO_ALONE = safety.MSG_READONLY, safety.MSG_AUTO_ALONE
MSG_ACTION = ("[hctrl 거절] 무인으로 승인할 수 없는 요청입니다: {action}. 되풀이하지 말고 다른 방법으로 하거나 "
              "결과 파일에 적고 다른 일을 계속하세요.")


# ------------------------------------------------------------------- files
def _dir(project: Project) -> Path:
    return project.secure_dir / "opencode"


def lock_path(project: Project) -> Path:
    return _dir(project) / "oc2-bridge.lock"


def replaced_path(project: Project) -> Path:
    """The version a bridge last started its own replacement for."""
    return _dir(project) / "oc2-bridge.replaced"


def alert_path(project: Project) -> Path:
    """Present while the user has been told that the bridge does not start."""
    return _dir(project) / "oc2-bridge.failed"


def info_path(project: Project) -> Path:
    return _dir(project) / "oc2-bridge.json"


def log_path(project: Project) -> Path:
    return _dir(project) / "oc2-bridge.log"


def log(project: Project, text: str) -> None:
    try:
        p = log_path(project)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if p.exists() and p.stat().st_size > 500_000:
            os.replace(p, p.with_name(p.name + ".1"))
        with open(p, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


def bridge_info(project: Project) -> dict | None:
    """The record of a running bridge ({pid, start, version, ...}), or None (never started, or its process is gone)."""
    rec = read_json(info_path(project))
    if isinstance(rec, dict) and same_process_alive(rec.get("pid"), rec.get("start")):
        return rec
    return None


# ----------------------------------------------------------------- scope
def work_agents(cfg) -> list:
    """The opencode work agents of tabs that have an orchestrator: their questions and unattended approvals."""
    return [m for t in cfg.open_tabs if t.orchestrator is not None for m in t.agents if m.kind == "opencode"]


def orch_agents(cfg) -> list:
    """The opencode orchestrators: their LLM errors are recorded (for the watcher's auto-resume) and their permission
    requests judged (never their questions)."""
    return [t.orchestrator for t in cfg.open_tabs if t.orchestrator is not None and t.orchestrator.kind == "opencode"]


def plain_agents(cfg) -> list:
    """The opencode work agents of tabs without an orchestrator: only dangerous or protected calls are judged."""
    return [m for t in cfg.open_tabs if t.orchestrator is None for m in t.agents if m.kind == "opencode"]


def wanted(project: Project, cfg) -> bool:
    from .ocadapter import is_v2
    return cfg is not None and bool(work_agents(cfg) or orch_agents(cfg) or plain_agents(cfg)) and is_v2(project)


def owner_session(svc, sid: str, ours: dict) -> str | None:
    """The session of ours that `sid` is, or descends from (a subagent's): None when there is none or it cannot be read."""
    for _ in range(PARENT_DEPTH):
        if sid in ours:
            return sid
        if svc is None:
            return None
        try:
            res = svc.request("GET", f"/api/session/{sid}", timeout=PARENT_TIMEOUT_S)
        except OcError:
            return None
        info = res.get("data", res) if isinstance(res, dict) else None
        sid = info.get("parentID") if isinstance(info, dict) else None
        if not isinstance(sid, str) or not sid:
            return None
    return None


def session_map(project: Project, cfg) -> dict[str, str]:
    """{session id: agent name} of the sessions whose requests are judged (sessions.json, written when oc2 starts them):
    every opencode work agent, and every orchestrator but an `ask` one (its approvals are all the user's)."""
    from .up import load_sessions
    names = {m.name for m in [*work_agents(cfg), *plain_agents(cfg),
                              *(o for o in orch_agents(cfg) if o.permission != "ask")]}
    return {rec["id"]: name for name, rec in load_sessions(project).items() if name in names}


def llm_session_map(project: Project, cfg) -> dict[str, str]:
    """{session id: name} of every opencode work agent and orchestrator: only for recording (never for requests)."""
    from .up import load_sessions
    names = {m.name for m in [*work_agents(cfg), *orch_agents(cfg), *plain_agents(cfg)]}
    return {rec["id"]: name for name, rec in load_sessions(project).items() if name in names}


# ------------------------------------------------------------- the process
def _clean_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_") and k not in ("HC_ACTOR_PANE", "HC_PROJECT")}
    env["PYTHONPATH"] = str(PKG_PARENT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def _spawn_bridge(project: Project) -> subprocess.Popen:
    _dir(project).mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(log_path(project), "ab") as out:
        return subprocess.Popen([*self_cmd(), "--project", str(project.root), "_oc2-bridge"], stdin=subprocess.DEVNULL,
                                stdout=out, stderr=out, start_new_session=True, env=_clean_env(), close_fds=True)


def installed_version() -> str:
    from . import __version__, update
    return update.disk_version() or __version__


def ensure_bridge(ctx, spawn=None, terminate=None) -> str:
    """Make sure this project's bridge runs: "none" (nothing to look after), "running", "started", or "failed" (it was
    started but never came up). Idempotent and cheap (called at agent start, `hctrl auto on` and every watch round). A
    bridge of an older hctrl is replaced; the lock the bridge holds for its whole life keeps a second one from staying up,
    so a race here is harmless."""
    if not wanted(ctx.project, ctx.cfg):
        return "none"
    with file_lock(lock_path(ctx.project).with_suffix(".start")):
        info = bridge_info(ctx.project)
        if info is not None:
            if info.get("version") in (None, installed_version()):
                return "running"
            (terminate or _terminate)(info)
        proc = (spawn or _spawn_bridge)(ctx.project)  # looked up now, so a test can replace it
        if proc is not None and not _came_up(ctx.project, proc):
            return "failed"
    return "started"


def _came_up(project: Project, proc) -> bool:
    deadline = time.monotonic() + START_WAIT_S
    while time.monotonic() < deadline:
        if bridge_info(project) is not None:
            return True
        if proc.poll() not in (None, 0):  # 0: another bridge holds the lock and is about to record itself
            break
        time.sleep(0.05)
    return bridge_info(project) is not None


def ensure_or_alert(ctx) -> str | None:
    """ensure_bridge for agent start and the watch round: None when fine, else why not. The user is told once per
    outage: without a bridge an approval request of an opencode 2.x agent waits forever."""
    try:
        why = "bridge 프로세스가 올라오지 않았습니다" if ensure_bridge(ctx) == "failed" else None
    except Exception as e:  # noqa: BLE001 - whatever it was, the caller goes on
        why = str(e) or type(e).__name__
    flag = alert_path(ctx.project)
    try:
        if why is None:
            flag.unlink(missing_ok=True)
        elif not flag.exists():
            flag.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            flag.write_text(why, encoding="utf-8")
            log(ctx.project, f"bridge를 시작하지 못했습니다: {why}")
            ctx.h.notify("hctrl: opencode 승인 bridge를 시작하지 못했습니다",
                         f"{why}. 위험 명령 승인 요청에 답할 곳이 없어 agent가 멈출 수 있습니다. "
                         f"로그: {log_path(ctx.project)}")
    except Exception as e:  # noqa: BLE001 - a lost notice does not stop the caller
        log(ctx.project, f"bridge 알림 실패: {e}")
    return why


def _terminate(info: dict) -> None:
    import signal
    try:
        os.kill(int(info["pid"]), signal.SIGTERM)
    except (OSError, KeyError, ValueError, TypeError):
        return
    for _ in range(50):
        if not same_process_alive(info.get("pid"), info.get("start")):
            return
        time.sleep(0.1)


def _readonly_orch(m) -> bool:
    return m.type == "orch" and (m.permission or "readonly") == "readonly"


# ------------------------------------------------------------------ bridge
class Bridge:
    def __init__(self, project: Project, spawn_hook=None, sleep=time.sleep):
        self.project = project
        self.sleep = sleep
        self.spawn_hook = spawn_hook or self._spawn_hook
        self.svc: Service | None = None
        self.stop = threading.Event()
        self._lock = threading.Lock()
        self.inflight: dict[str, subprocess.Popen] = {}
        self.handled: set[str] = set()
        self._order: deque[str] = deque()
        self.threads: list[threading.Thread] = []
        self.judging: set[str] = set()    # permission requests being judged in a thread
        self.cancelled: set[str] = set()  # of those, the ones a person answered meanwhile
        self.asked: dict[str, tuple] = {}   # open `hctrl auto on` dialogs: request id -> (orch, tab, session, argv)
        self.replied: deque[str] = deque(maxlen=HANDLED_KEEP)  # answered by this process: never the user's yes
        self.always: dict[str, float] = {}  # session id -> when "always" was last chosen there
        self.connected = False            # the last connection attempt reached the event stream
        self.failures = 0                 # consecutive failed connections of the event stream
        self.unsent = False               # a request is still open because answering it failed
        self.roots: dict[str, str] = {}   # session id -> the session it descends from (itself: not a subagent's)
        self.replaced_by: str | None = None  # the newer hctrl this bridge ends for

    # ---- configuration (read fresh: the user edits config.yaml while this runs)
    def load(self):
        from .config import check_file
        cfg, _ = check_file(self.project.config_path)
        return cfg

    def ctx(self, cfg):
        from .herdr import Herdr
        from .state import State
        from .up import Ctx
        return Ctx(self.project, cfg, Herdr(session=cfg.session), State(self.project))

    # ---- events
    def feed(self, event: dict, cfg=None) -> None:
        """One event from the stream (or one pending request found on a (re)connect)."""
        cfg = cfg or self.load()
        if cfg is None or not isinstance(event, dict):
            return
        typ, data = event.get("type"), event.get("data")
        if not isinstance(data, dict):
            return
        directory = (event.get("location") or {}).get("directory")
        if typ == "permission.asked":
            self._note_auto_on(data, cfg)
        if typ == "permission.replied":
            self._grant_auto_on(data)
            self._cancel(data.get("requestID"))
        elif typ in ("form.replied", "form.cancelled"):
            self._cancel(data.get("id"))
        elif typ == "permission.asked":
            self._request("permission", data, directory, cfg)
        elif typ == "form.created":
            form = data.get("form")
            if isinstance(form, dict):
                self._request("question", form, directory, cfg)
        elif typ in ("session.execution.failed", "session.step.failed", "session.retry.scheduled"):
            self._record_llm(typ, data, cfg)
        elif typ == "session.execution.interrupted" and data.get("reason") == "user":
            self._record(data.get("sessionID"), {"type": "interrupted"}, cfg)
        elif typ == "session.execution.succeeded":
            self._record_turn_end(data.get("sessionID"), cfg)

    # ---- the user's yes to `hctrl auto on` (autoticket)
    def _note_auto_on(self, props: dict, cfg) -> None:
        """Remember an orchestrator's open dialog that asks to run one plain `hctrl auto on …`."""
        from .up import load_sessions
        rid, sid = props.get("id"), props.get("sessionID")
        if not isinstance(rid, str) or props.get("action") != "shell":
            return
        sessions = load_sessions(self.project)
        for o in orch_agents(cfg):
            if (sessions.get(o.name) or {}).get("id") == sid:
                argv = autoticket.plain_auto_on(self._tool_input(props)[0] or "")
                if argv:
                    self.asked[rid] = (o.name, o.tab, sid, argv)

    def _grant_auto_on(self, props: dict) -> None:
        rid, sid, reply = props.get("requestID"), props.get("sessionID"), props.get("reply")
        entry = self.asked.pop(rid, None) if isinstance(rid, str) else None
        cascade = False
        if reply == "always":
            cascade = time.monotonic() - self.always.get(sid, -CASCADE_S) < CASCADE_S
            self.always[sid] = time.monotonic()
        if entry is None or cascade or reply not in ("once", "always") or rid in self.replied or entry[2] != sid:
            return
        try:
            autoticket.grant(self.project, *entry)
            log(self.project, f"{entry[0]} permission {rid}: 사용자가 `hctrl auto on`을 허용")
        except OSError as e:
            log(self.project, f"{entry[0]} permission {rid}: 확인 표를 남기지 못했습니다 {e}")

    def _agent_of(self, props: dict, cfg) -> str | None:
        """The agent whose session this is, or (permission requests of a subagent) descends from."""
        sid = props.get("sessionID")
        if not isinstance(sid, str):
            return None
        ours = session_map(self.project, cfg)
        if sid in ours:
            return ours[sid]
        root = self._root(sid, ours)
        name = ours.get(root) if root else None
        if name is None or "action" in props:
            return name
        m = cfg.member(name)  # a subagent's question: ours only where the user can answer it in the orchestrator's window
        tab = cfg.tab(m.tab) if m else None
        return name if tab is not None and self._relays(cfg, tab, m) else None

    def _root(self, sid: str, ours: dict) -> str | None:
        """The session `sid` descends from: the first of ours going up, else the top one. None when it cannot be read
        now (nothing is remembered then, and the open requests are read again later)."""
        chain, cur = [], sid
        for _ in range(PARENT_DEPTH):
            if cur in ours:
                break
            if cur in self.roots:
                cur = self.roots[cur]
                break
            if self.svc is None:
                return None
            try:
                res = self.svc.request("GET", f"/api/session/{cur}", timeout=PARENT_TIMEOUT_S)
            except OcError as e:
                if e.status != 404:
                    log(self.project, f"세션 {cur} 조회 실패: {e}")
                    self.unsent = True
                return None
            info = res.get("data", res) if isinstance(res, dict) else None
            parent = info.get("parentID") if isinstance(info, dict) else None
            chain.append(cur)
            if not isinstance(parent, str) or not parent:
                break
            cur = parent
        for child in chain:
            self.roots[child] = cur
        return cur

    def _request(self, kind: str, props: dict, directory: str | None, cfg) -> None:
        rid, name = props.get("id"), self._agent_of(props, cfg)
        if not isinstance(rid, str) or name is None:
            return  # another project's or the user's own session: not ours to answer
        m = cfg.member(name)
        tab = cfg.tab(m.tab) if m else None
        if tab is None:
            return
        if kind == "question":
            if m.type == "orch":
                return  # the orchestrator asks the user
            if (props.get("metadata") or {}).get("kind") != "question" or (
                    self._mode(cfg, tab) == "off" and not self._relays(cfg, tab, m)):
                return  # the dialog stays on the screen (the same rule run_hook applies; saves a process)
        with self._lock:
            if rid in self.handled:
                return
            self.handled.add(rid)
            self._order.append(rid)
            while len(self._order) > HANDLED_KEEP:
                self.handled.discard(self._order.popleft())
            if kind == "permission":
                self.judging.add(rid)
        if directory is None:
            directory = (self.ctx(cfg).state.member(name) or {}).get("cwd")
        if kind == "question":
            if self._relays(cfg, tab, m):
                props = {**props, "hctrl_relay": True}
            t = threading.Thread(target=self._decide, args=(kind, props, directory, name), daemon=True)
        else:  # in its own thread: git and the message read must not hold up the other sessions
            t = threading.Thread(target=self._permission, args=(props, directory, name, cfg), daemon=True)
        self.threads = [x for x in self.threads if x.is_alive()]
        self.threads.append(t)
        t.start()

    def _mode(self, cfg, tab) -> str:
        from . import unattended as ua
        return ua.effective_mode(self.ctx(cfg), tab)

    def _relays(self, cfg, tab, m) -> bool:
        """May the user answer this agent's requests in the orchestrator's window?"""
        from . import relay
        return relay.active(self.ctx(cfg), tab, m)

    def _forget(self, rid: str) -> None:
        """Left unanswered on purpose: judge it again when it is read again (the mode may have changed by then)."""
        with self._lock:
            self.handled.discard(rid)

    # ---- the judgement of a permission request (§3.4.2)
    def _permission(self, props: dict, directory: str | None, name: str, cfg) -> None:
        rid, alone, res, tab, m = props["id"], True, None, None, None
        try:
            m = cfg.member(name)
            tab = cfg.tab(m.tab)
            auto = m.permission in ("auto", "bypass")
            alone = auto or _readonly_orch(m)  # nobody else is going to answer
            if m.permission != "ask":  # an ask agent's approvals are not ours to judge (§3.4.5)
                res = self._judge(props, directory, name, cfg, tab, m, auto)
        except Exception as e:  # noqa: BLE001 - never leave an auto agent waiting for an answer nobody gives
            log(self.project, f"{name} permission {rid}: 판정 실패 {type(e).__name__}: {e}")
            res = {"decision": "reject", "message": MSG_UNJUDGED} if alone else None
        finally:
            with self._lock:
                self.judging.discard(rid)
                cancelled = rid in self.cancelled
                self.cancelled.discard(rid)
        if cancelled:
            return  # a person answered on screen first
        if res is not None:
            self._reply("permission", props, name, res)
        elif tab is not None and tab.orchestrator is not None and m is not None and m.type != "orch" \
                and (self._relays(cfg, tab, m) or self._mode(cfg, tab) == "approve"):
            if self._relays(cfg, tab, m):
                props = {**props, "hctrl_relay": True, "hctrl_command": self._tool_input(props)[0]
                         if props.get("action") == "shell" else None}
            self._decide("permission", props, directory, name)  # someone else decides: the user or the unattended way
        else:
            self._forget(rid)

    def _tool_input(self, props: dict) -> tuple[str | None, str | None]:
        """(the whole command, workdir) of a shell request, from the tool call in its message (`resources` are split
        per sub command and lose `cd`, §9.9). (None, None) when it cannot be read."""
        src = props.get("source")
        if self.svc is None or not isinstance(src, dict) or not src.get("messageID"):
            return None, None
        try:
            res = self.svc.request("GET", f"/api/session/{props['sessionID']}/message/{src['messageID']}")
        except OcError as e:
            log(self.project, f"permission {props.get('id')} 메시지 조회 실패: {e}")
            return None, None
        msg = res.get("data", res) if isinstance(res, dict) else None
        for part in (msg.get("content") if isinstance(msg, dict) else None) or []:
            if isinstance(part, dict) and part.get("id") == src.get("id"):
                given = (part.get("state") or {}).get("input")
                if isinstance(given, dict) and isinstance(given.get("command"), str):
                    workdir = given.get("workdir")
                    return given["command"], workdir if isinstance(workdir, str) else None
        return None, None

    def _judge(self, props: dict, directory: str | None, name: str, cfg, tab, m, auto: bool) -> dict | None:
        """The reply to send, or None: nothing refuses it and it is not ours to approve."""
        from . import explicit, hold, safety
        from .up import member_cwd
        ctx = self.ctx(cfg)
        action = props.get("action")
        resources = [r for r in props.get("resources") or [] if isinstance(r, str) and r]
        session_dir = directory or member_cwd(ctx, tab, m)
        if action == "shell":
            command, workdir = self._tool_input(props)
            cwd = os.path.normpath(os.path.join(session_dir, os.path.expanduser(workdir or "."))) if command else None
            scope = explicit.scope_for(ctx, tab, m, cwd, cwd_exact=cwd is not None)
            texts = ([command] if command else []) + resources
            if command and safety.loads_env(command, scope):
                texts = [command]  # `. ./.env` on its own would be a read: the whole line is what is judged
            if not texts:
                raise ValueError("명령을 알 수 없습니다")
        elif action in ("read", "edit") and resources:
            command, cwd, texts = None, session_dir, resources
            scope = explicit.scope_for(ctx, tab, m, cwd)
        elif auto:
            return {"decision": "reject", "message": MSG_ACTION.format(action=action)}
        elif _readonly_orch(m):
            command, cwd, texts = None, session_dir, []
            scope = explicit.scope_for(ctx, tab, m, cwd)
        else:
            return None
        verdicts = [(safety.judge(t, scope) if action == "shell" else
                     safety.judge_tool(action, {"file_path": t}, scope), t) for t in texts]
        # the whole command's verdict first; among the parts a plain refusal before a hold (as within one command)
        blocked = [x for x in verdicts if x[0].kind in (safety.REFUSE, safety.HOLD)]
        if blocked and not (command and blocked[0][1] == command):
            blocked.sort(key=lambda x: x[0].kind != safety.REFUSE)
        with self._lock:
            if props["id"] in self.cancelled:
                return {}
        verdict, text = blocked[0] if blocked else verdicts[0] if verdicts else (safety.Verdict(safety.PASS), str(action))
        if m.type == "orch" and not blocked:
            verdict = self._orchestrator(ctx, tab, m, action, [command] if command else texts, session_dir, scope, verdict)
            if verdict is None:
                return None
        # an edit agent's session allows every other edit, so nobody else would be asked about one
        elif not (blocked or auto or (action == "edit" and (m.permission or "edit") == "edit")):
            return None
        message = explicit.conclude(ctx, tab, m, verdict, command or text, cwd or member_cwd(ctx, tab, m), scope,
                                    cwd_exact=cwd is not None, shell=action == "shell")
        return {"decision": "once"} if message is None else {"decision": "reject", "message": message}

    def _orchestrator(self, ctx, tab, m, action: str, texts: list, session_dir: str, scope, verdict):
        """An orchestrator's request that nothing dangerous or protected was found in: the verdict to answer with, or
        None to leave it on the screen (§3.4.8)."""
        from . import safety

        def refuse(message: str):
            return safety.Verdict(safety.REFUSE, "orchestrator", message, category="orchestrator")
        readonly = _readonly_orch(m)
        if action == "shell":
            kinds = [safety.orchestrator_command(t, scope) for t in texts]
            if "auto-mixed" in kinds or ("auto-on" in kinds and len(kinds) > 1):
                return refuse(MSG_AUTO_ALONE)
            if "auto-on" in kinds:
                return None  # the confirmation
            if readonly:
                # without workers it is the one that works: a push or deploy the user asked for goes through
                asked = not tab.agents and verdict.kind == safety.ALLOW and verdict.category in ("push", "deploy")
                return verdict if asked or all(k == "ok" for k in kinds) else refuse(MSG_READONLY)
        elif readonly:
            if action == "read" and texts:
                return verdict
            handoff = os.path.realpath(ctx.project.handoff_dir / f"{m.name}.md")
            if action == "edit" and texts and all(os.path.realpath(os.path.join(session_dir, t)) == handoff for t in texts):
                return verdict
            return refuse(MSG_READONLY)
        if m.permission in ("auto", "bypass") or action == "edit":
            return verdict  # its session runs everything else: nobody else would be asked
        return None

    def _spawn_hook(self, name: str, payload: str) -> subprocess.Popen:
        cmd = [*self_cmd(), "--project", str(self.project.root), "_oc-hook", name]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                env=_clean_env())
        return proc

    def _decide(self, kind: str, props: dict, directory: str | None, name: str) -> None:
        rid = props["id"]
        payload = json.dumps({"kind": kind, "properties": props, "directory": directory}, ensure_ascii=False)
        try:
            proc = self.spawn_hook(name, payload)
            with self._lock:
                self.inflight[rid] = proc
            out, _ = proc.communicate(payload)
            with self._lock:
                alive = self.inflight.pop(rid, None) is not None
            if not alive:
                return  # a person answered on screen first: the hook was stopped, nothing to send
            res = json.loads((out or "").strip() or "{}")
        except Exception as e:  # noqa: BLE001 - never lose the bridge to one request; the dialog stays
            with self._lock:
                self.inflight.pop(rid, None)
            log(self.project, f"{name} {kind} {rid}: {e}")
            return
        if isinstance(res, dict) and res:
            self._reply(kind, props, name, res)

    def _cancel(self, rid) -> None:
        with self._lock:
            if isinstance(rid, str) and rid in self.judging:
                self.cancelled.add(rid)
            proc = self.inflight.pop(rid, None) if isinstance(rid, str) else None
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass
        if isinstance(rid, str) and rid not in self.replied:
            self._answered_elsewhere(rid)

    # ---- requests the user answers in the orchestrator's window
    def _relayed(self, rid: str) -> list[dict]:
        from . import unattended as ua
        return [q for q in ua.all_questions(self.project) if q.get("request_id") == rid]

    def _close_relayed(self, q: dict, reason: str, tell: bool) -> None:
        """End the record. `tell`: the orchestrator's window names it (the user had answered, or must go elsewhere)."""
        from . import unattended as ua

        def close(c):
            if c.get("status") == "expired":
                return False
            c.update(status="expired", closed_reason=reason, **({"at_window": True} if tell else {}))
        cur = ua.update(self.project, q["id"], close)
        if cur and cur.get("closed_reason") == reason:
            ua.audit(self.project, "handled_on_screen", cur, via="bridge")

    def _answered_elsewhere(self, rid: str) -> None:
        """Answered or cancelled at the agent's screen. A form's own reply also comes back as this event: by then the
        record says `resolved` and is left alone."""
        from . import relay
        for q in self._relayed(rid):
            if q["status"] in ("pending", "answered"):
                self._close_relayed(q, relay.handled_reason(q["agent"]), q["status"] == "answered")

    def _reply(self, kind: str, props: dict, name: str, res: dict) -> None:
        sid, rid, svc = props["sessionID"], props["id"], self.svc
        if svc is None:
            return
        if kind == "permission":
            self.replied.append(rid)
        try:
            if kind == "permission":
                decision = res.get("decision")
                if decision not in ("once", "reject"):  # "always" (a permanent rule) is never sent
                    return
                body = {"decision": decision}
                if decision == "reject" and res.get("message"):
                    body["message"] = res["message"]
                try:
                    svc.request("POST", f"/api/session/{sid}/permission/{rid}/reply", body)
                except OcError as e:
                    if e.status in (404, 409):
                        raise
                    self.sleep(REPLY_RETRY_S)
                    svc.request("POST", f"/api/session/{sid}/permission/{rid}/reply", body)
            elif isinstance(res.get("answer"), dict):
                svc.request("POST", f"/api/session/{sid}/form/{rid}/reply", {"answer": res["answer"]})
            elif res.get("cancel"):
                svc.request("DELETE", f"/api/session/{sid}/form/{rid}")
            else:
                return
            log(self.project, f"{name} {kind} {rid}: 응답 {res.get('decision') or ('답변' if 'answer' in res else '거절')}")
        except OcError as e:
            from . import relay
            typed = [q for q in self._relayed(rid) if q["status"] == "resolved" and q.get("answered_by") == "user"]
            if e.status in (404, 409):
                log(self.project, f"{name} {kind} {rid}: 사람이 먼저 처리했습니다 ({e.status})")
                for q in typed:
                    self._close_relayed(q, relay.handled_reason(name), True)
            else:
                log(self.project, f"{name} {kind} {rid}: 응답 실패 {e}")
                for q in typed:  # not asked again: the window says where to answer
                    self._close_relayed(q, f"전달하지 못했습니다. {name} 창에서 답해 주세요", True)
                if not typed:
                    self._forget(rid)  # still open: read and answered again shortly
                    self.unsent = True

    def _record_llm(self, typ: str, data: dict, cfg) -> None:
        """What an LLM failure looked like (hctrl's auto-resume reads it through OpenCodeV2.llm_status)."""
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        if not err:
            return
        rec = {"type": "retry" if typ == "session.retry.scheduled" else "error",
               "name": err.get("type"), "message": err.get("message"), "statusCode": err.get("status"),
               "isRetryable": typ == "session.retry.scheduled" or err.get("retryAfterMs") is not None}
        if typ == "session.execution.failed":
            rec["final"] = True  # opencode gave up (a step.failed may still be retried)
        self._record(data.get("sessionID"), rec, cfg)

    def _record_turn_end(self, sid, cfg) -> None:
        """An orchestrator's turn "succeeded": record `done`, or the stall when it holds reasoning and neither an answer
        nor a tool call (work agents need neither: a turn without a result file is resumed anyway)."""
        name = llm_session_map(self.project, cfg).get(sid) if isinstance(sid, str) else None
        if name is None or name not in {m.name for m in orch_agents(cfg)} or self.svc is None:
            return
        try:
            res = self.svc.request("GET", f"/api/session/{sid}/message")
        except OcError as e:
            log(self.project, f"{name} message read: {e}")
            return
        answers = [m for m in (res.get("data") if isinstance(res, dict) else None) or []
                   if isinstance(m, dict) and m.get("type") == "assistant"]
        if not answers:
            return
        last = max(answers, key=lambda m: (m.get("time") or {}).get("created") or 0)
        parts = [p for p in last.get("content") or [] if isinstance(p, dict)]
        kinds = {p.get("type") for p in parts if p.get("type") != "text" or str(p.get("text") or "").strip()}
        # finish=length (cut off by the output limit while thinking) is the same stall as stop
        if last.get("finish") in ("stop", "length") and "reasoning" in kinds and not kinds & {"text", "tool"}:
            from .ocadapter import THINK_STALL
            self._record(sid, {"type": "stall", "name": THINK_STALL, "message": "생각만 하고 답 없이 끝남"}, cfg)
        else:
            self._record(sid, {"type": "done"}, cfg)

    def _record(self, sid, rec: dict, cfg) -> None:
        name = llm_session_map(self.project, cfg).get(sid) if isinstance(sid, str) else None
        if name is None:
            return
        rec = {"ts": time.time(), **rec}
        from .ocadapter import OpenCodeV2
        path = OpenCodeV2().llm_path(self.project, name)
        try:
            cur = read_json(path) or {"events": []}
            cur["events"] = [*(cur.get("events") or []), rec][-20:]
            write_json(path, cur)
        except OSError as e:
            log(self.project, f"{name} llm record: {e}")

    # ---- the connection
    def missed_failures(self, svc: Service, cfg) -> None:
        """A turn that failed while nothing listened (after a reboot, before hctrl ran) sends no event again: read it from
        the conversation and record it with the time it FAILED, so the watcher's lookback applies as to any other record."""
        for sid, name in llm_session_map(self.project, cfg).items():
            try:
                info = svc.request("GET", f"/api/session/{sid}")
                if not isinstance(info, dict) or (info.get("data") or info).get("outcome") != "failed":
                    continue
                res = svc.request("GET", f"/api/session/{sid}/message")
            except OcError:
                continue
            msgs = [m for m in (res.get("data") if isinstance(res, dict) else None) or [] if isinstance(m, dict)]
            if not msgs:
                continue
            last = max(msgs, key=lambda m: (m.get("time") or {}).get("created") or 0)
            err, created = last.get("error"), (last.get("time") or {}).get("created")
            if last.get("type") != "idle" or last.get("outcome") != "failed" or not isinstance(err, dict) or not created:
                continue  # something came after the failure (a new turn), or it cannot be told what failed
            at = created / 1000
            if self._recorded(name, at):
                continue
            self._record(sid, {"ts": at, "type": "error", "name": err.get("type"), "message": err.get("message"),
                               "statusCode": err.get("status"), "isRetryable": err.get("retryAfterMs") is not None,
                               "final": True}, cfg)
            log(self.project, f"{name}: 연결이 없는 동안의 LLM 실패를 기록했습니다 ({err.get('type')} {err.get('status') or ''})")

    def _recorded(self, name: str, at: float) -> bool:
        """Is the failure of time `at` already known: anything newer, or that same final error from the stream."""
        from .ocadapter import OpenCodeV2
        cur = read_json(OpenCodeV2().llm_path(self.project, name))
        events = [e for e in (cur.get("events") if isinstance(cur, dict) else None) or [] if isinstance(e, dict)]
        return any(e.get("ts", 0) >= at or (e.get("final") and e.get("ts", 0) >= at - FAILED_SLACK_S) for e in events)

    def pending(self, svc: Service, cfg) -> None:
        """Requests that are already open when we (re)connect: asked before the bridge ran, or while the stream was down."""
        found, complete = set(), True
        for sid in session_map(self.project, cfg):
            for kind, path in (("permission", "permission"), ("question", "form")):
                try:
                    res = svc.request("GET", f"/api/session/{sid}/{path}")
                except OcError:
                    complete = False
                    continue
                for item in (res.get("data") if isinstance(res, dict) else None) or []:
                    if isinstance(item, dict):
                        found.add(item.get("id"))
                        self._request(kind, item, None, cfg)
        # a subagent's requests belong to a session we do not know: the list per folder has them
        for directory in self._folders(cfg):
            for kind, path in (("permission", "/api/permission/request"), ("question", "/api/form")):
                try:
                    res = svc.request("GET", path, query={"location[directory]": directory})
                except OcError:
                    complete = False
                    continue
                for item in (res.get("data") if isinstance(res, dict) else None) or []:
                    if isinstance(item, dict):
                        found.add(item.get("id"))
                        self._request(kind, item, directory, cfg)
        if complete:  # what is open there is all there is: a record of anything else was answered while we were away
            from . import unattended as ua
            for q in ua.pending(self.project):
                if q.get("request_id") and q["request_id"] not in found:
                    self._answered_elsewhere(q["request_id"])

    def _folders(self, cfg) -> list[str]:
        """The folders our agents' sessions work in (a subagent's session is created in its parent's)."""
        from .up import member_cwd
        names = set(session_map(self.project, cfg).values())
        if not names:
            return []
        ctx, out = self.ctx(cfg), []
        for name in sorted(names):
            m = cfg.member(name)
            rec = ctx.state.member(name) or {}
            out.append(rec.get("cwd") or member_cwd(ctx, cfg.tab(m.tab), m))
        return list(dict.fromkeys(out))

    def stream(self, svc: Service, cfg) -> None:
        """Connect, handle what is open, then read events until the stream ends or goes quiet."""
        import base64
        import urllib.request
        query = "&".join(f"types={t}" for t in EVENT_TYPES)
        req = urllib.request.Request(svc.url + "/api/event?" + query)
        req.add_header("Authorization", "Basic " + base64.b64encode(f"opencode:{svc.password}".encode()).decode())
        req.add_header("Accept", "text/event-stream")
        try:
            resp = urllib.request.urlopen(req, timeout=STREAM_TIMEOUT_S)
        except OSError as e:
            raise OcError(f"이벤트 스트림에 연결하지 못했습니다: {e}") from e
        with resp:
            self.connected, self.failures = True, 0
            self.pending(svc, cfg)
            self.missed_failures(svc, cfg)
            checked, retried = time.monotonic(), time.monotonic()
            for raw in resp:
                if self.stop.is_set():
                    return
                if self.unsent and time.monotonic() - retried >= PENDING_RETRY_S:
                    retried, self.unsent = time.monotonic(), False
                    self.pending(svc, self.load() or cfg)
                if time.monotonic() - checked >= VERSION_CHECK_S:  # heartbeats keep this loop going
                    checked = time.monotonic()
                    if self._newer() is not None:
                        return  # run() ends for the new version; the new bridge reads what is open
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue  # heartbeats (": heartbeat") and blank separators
                try:
                    event = json.loads(line[5:].strip())
                except ValueError:
                    continue
                self.feed(event)

    def run(self, max_rounds: int | None = None) -> None:
        """Until stopped, idle for IDLE_EXIT_S, or replaced by a newer hctrl."""
        backoff, idle_since, rounds = 1.0, None, 0
        own = _own_version()
        while not self.stop.is_set() and (max_rounds is None or rounds < max_rounds):
            rounds += 1
            cfg = self.load()
            if cfg is None or not wanted(self.project, cfg):
                idle_since = idle_since or time.time()
                if time.time() - idle_since >= IDLE_EXIT_S:
                    log(self.project, "맡을 opencode 2.x 작업 agent가 없어 끝냅니다")
                    return
                self.sleep(5.0)
                continue
            idle_since = None
            installed = self._newer()
            if installed is not None:
                log(self.project, f"hctrl가 {own} → {installed}로 바뀌어 새 버전으로 교체합니다")
                self.replaced_by = installed
                return
            rec = oc2.read_service()
            if rec is None:
                self._stream_failed(cfg)
                self.sleep(min(backoff, 30.0))
                backoff = min(backoff * 2, 30.0)
                continue
            self.svc = Service(rec["url"], rec.get("password"))
            self.connected = False
            try:
                self.stream(self.svc, cfg)
                backoff = 1.0
            except (OcError, OSError) as e:
                log(self.project, f"스트림 끊김: {e}")
                if not self.connected:
                    self._stream_failed(cfg)
                self.sleep(min(backoff, 30.0))
                backoff = min(backoff * 2, 30.0)

    def _newer(self) -> str | None:
        """The hctrl version on disk when this bridge should make way for it."""
        installed = installed_version()
        if installed == _own_version():
            return None
        tried = read_json(replaced_path(self.project))
        # a replacement for this very version already ran and still sees it as newer: keep answering, do not loop
        return None if isinstance(tried, dict) and tried.get("to") == installed else installed

    def _stream_failed(self, cfg) -> None:
        self.failures += 1
        if self.failures != STREAM_FAIL_ALERT:
            return  # once per outage: a connection resets the count
        try:
            self.ctx(cfg).h.notify("hctrl: opencode 서비스에 연결하지 못합니다. 위험 명령 승인이 멈출 수 있습니다",
                                   f"{self.project.name} · 로그: {log_path(self.project)}")
        except Exception as e:  # noqa: BLE001
            log(self.project, f"연결 실패 알림 실패: {e}")


def _own_version() -> str:
    from . import __version__
    return __version__


def run_bridge(project: Project) -> int:
    """`hctrl _oc2-bridge`: take the project's lock (one bridge per project), record ourselves, run."""
    _dir(project).mkdir(parents=True, exist_ok=True, mode=0o700)
    lockf = open(lock_path(project), "a")
    try:
        fcntl.flock(lockf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0  # another bridge already looks after this project
    write_json(info_path(project), {"pid": os.getpid(), "start": proc_start(os.getpid()), "version": _own_version(),
                                    "started": time.time()})
    log(project, f"bridge 시작 (pid {os.getpid()}, hctrl {_own_version()})")
    bridge = Bridge(project)
    import signal
    def on_term(*a):  # the main thread sits in a blocking read of the stream: leave it (the finally below cleans up)
        bridge.stop.set()
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, on_term)
    try:
        bridge.run()
    finally:
        for proc in list(bridge.inflight.values()):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            info_path(project).unlink()
        except OSError:
            pass
        log(project, "bridge 끝")
    if bridge.replaced_by is not None:
        lockf.close()  # the lock must be free before the new one tries it
        try:
            write_json(replaced_path(project), {"to": bridge.replaced_by, "at": time.time()})
            _spawn_bridge(project)
        except OSError as e:
            log(project, f"새 bridge를 띄우지 못했습니다: {e}")
    return 0
