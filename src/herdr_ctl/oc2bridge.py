"""opencode 2.x unattended mode: one resident bridge process per project (docs/opencode2-probe.md B, E5).

opencode 1.x asks hctrl through a plugin it loads. 2.x has one shared service and no per-agent plugin, so this
process sits outside: it subscribes to the service's event stream (`GET /api/event`, Basic auth from service.json),
and for a permission or question request of one of THIS project's opencode work agents it asks
`hctrl _oc-hook <agent>` (the same common judgement as 1.x: unattended.run_hook, via ocadapter.OpenCodeV2) and answers
over REST:

    POST /api/session/<sid>/permission/<id>/reply   {"decision": "once" | "reject"[, "message"]}   never "always"
    POST /api/session/<sid>/form/<id>/reply         {"answer": {"q0": "x", "q1": ["a", "b"]}}      (questions)
    DELETE /api/session/<sid>/form/<id>                                                            (reject a question)

Everything it is not sure about is left alone, and the dialog on the screen stays for the user: another project's or the
user's own sessions, an orchestrator's session, an action hctrl does not decide, a form that is not a question, a tab whose
mode is off, a "the user decides" verdict. 404/409 on a reply mean a person answered first.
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

from . import oc2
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


# ------------------------------------------------------------------- files
def _dir(project: Project) -> Path:
    return project.secure_dir / "opencode"


def lock_path(project: Project) -> Path:
    return _dir(project) / "oc2-bridge.lock"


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
    """The opencode work agents of tabs that have an orchestrator: the only sessions the bridge answers for."""
    return [m for t in cfg.open_tabs if t.orchestrator is not None for m in t.agents if m.kind == "opencode"]


def orch_agents(cfg) -> list:
    """The opencode orchestrators: the bridge only RECORDS their LLM errors (for the watcher's auto-resume); it never
    answers their permissions or questions."""
    return [t.orchestrator for t in cfg.open_tabs if t.orchestrator is not None and t.orchestrator.kind == "opencode"]


def plain_agents(cfg) -> list:
    """The opencode work agents of tabs without an orchestrator: recorded like the orchestrators, never answered."""
    return [m for t in cfg.open_tabs if t.orchestrator is None for m in t.agents if m.kind == "opencode"]


def wanted(project: Project, cfg) -> bool:
    from .ocadapter import is_v2
    return cfg is not None and bool(work_agents(cfg) or orch_agents(cfg) or plain_agents(cfg)) and is_v2(project)


def session_map(project: Project, cfg) -> dict[str, str]:
    """{session id: agent name} of this project's opencode work agents (sessions.json, written when oc2 starts them)."""
    from .up import load_sessions
    names = {m.name for m in work_agents(cfg)}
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


def _spawn_bridge(project: Project) -> None:
    _dir(project).mkdir(parents=True, exist_ok=True, mode=0o700)
    out = open(log_path(project), "ab")
    subprocess.Popen([*self_cmd(), "--project", str(project.root), "_oc2-bridge"], stdin=subprocess.DEVNULL, stdout=out,
                     stderr=out, start_new_session=True, env=_clean_env(), close_fds=True)


def installed_version() -> str:
    from . import __version__, update
    return update.disk_version() or __version__


def ensure_bridge(ctx, spawn=None, terminate=None) -> str:
    """Make sure this project's bridge runs: "none" (nothing to look after), "running", or "started". Idempotent and cheap
    (called at agent start, `hctrl auto on` and every watch round). A bridge of an older hctrl is replaced; the lock the
    bridge holds for its whole life keeps a second one from staying up, so a race here is harmless."""
    if not wanted(ctx.project, ctx.cfg):
        return "none"
    with file_lock(lock_path(ctx.project).with_suffix(".start")):
        info = bridge_info(ctx.project)
        if info is not None:
            if info.get("version") in (None, installed_version()):
                return "running"
            (terminate or _terminate)(info)
        (spawn or _spawn_bridge)(ctx.project)  # looked up now, so a test can replace it
    return "started"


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
        if typ == "permission.replied":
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

    def _agent_of(self, props: dict, cfg) -> str | None:
        sid = props.get("sessionID")
        return session_map(self.project, cfg).get(sid) if isinstance(sid, str) else None

    def _request(self, kind: str, props: dict, directory: str | None, cfg) -> None:
        rid, name = props.get("id"), self._agent_of(props, cfg)
        if not isinstance(rid, str) or name is None:
            return  # another project's, the user's own, or an orchestrator's session: not ours to answer
        if kind == "question" and (props.get("metadata") or {}).get("kind") != "question":
            return
        m = cfg.member(name)
        tab = cfg.tab(m.tab) if m else None
        from . import unattended as ua
        mode = ua.effective_mode(self.ctx(cfg), tab) if tab else "off"
        if mode == "off" or (kind == "permission" and mode != "approve"):
            return  # the dialog stays on the screen (the same rule run_hook applies; saves a process)
        with self._lock:
            if rid in self.handled:
                return
            self.handled.add(rid)
            self._order.append(rid)
            while len(self._order) > HANDLED_KEEP:
                self.handled.discard(self._order.popleft())
        if directory is None:
            directory = (self.ctx(cfg).state.member(name) or {}).get("cwd")
        t = threading.Thread(target=self._decide, args=(kind, props, directory, name), daemon=True)
        self.threads.append(t)
        t.start()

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
            proc = self.inflight.pop(rid, None) if isinstance(rid, str) else None
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass

    def _reply(self, kind: str, props: dict, name: str, res: dict) -> None:
        sid, rid, svc = props["sessionID"], props["id"], self.svc
        if svc is None:
            return
        try:
            if kind == "permission":
                decision = res.get("decision")
                if decision not in ("once", "reject"):  # "always" (a permanent rule) is never sent
                    return
                body = {"decision": decision}
                if decision == "reject" and res.get("message"):
                    body["message"] = res["message"]
                svc.request("POST", f"/api/session/{sid}/permission/{rid}/reply", body)
            elif isinstance(res.get("answer"), dict):
                svc.request("POST", f"/api/session/{sid}/form/{rid}/reply", {"answer": res["answer"]})
            elif res.get("cancel"):
                svc.request("DELETE", f"/api/session/{sid}/form/{rid}")
            else:
                return
            log(self.project, f"{name} {kind} {rid}: 응답 {res.get('decision') or ('답변' if 'answer' in res else '거절')}")
        except OcError as e:
            if e.status in (404, 409):
                log(self.project, f"{name} {kind} {rid}: 사람이 먼저 처리했습니다 ({e.status})")
            else:
                log(self.project, f"{name} {kind} {rid}: 응답 실패 {e}")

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
        for sid in session_map(self.project, cfg):
            for kind, path in (("permission", "permission"), ("question", "form")):
                try:
                    res = svc.request("GET", f"/api/session/{sid}/{path}")
                except OcError:
                    continue
                for item in (res.get("data") if isinstance(res, dict) else None) or []:
                    if isinstance(item, dict):
                        self._request(kind, item, None, cfg)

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
            self.pending(svc, cfg)
            self.missed_failures(svc, cfg)
            for raw in resp:
                if self.stop.is_set():
                    return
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
            if installed_version() != own:
                log(self.project, f"hctrl가 {own} → {installed_version()}로 바뀌어 새 버전으로 교체되도록 끝냅니다")
                return
            rec = oc2.read_service()
            if rec is None:
                self.sleep(min(backoff, 30.0))
                backoff = min(backoff * 2, 30.0)
                continue
            self.svc = Service(rec["url"], rec.get("password"))
            try:
                self.stream(self.svc, cfg)
                backoff = 1.0
            except (OcError, OSError) as e:
                log(self.project, f"스트림 끊김: {e}")
                self.sleep(min(backoff, 30.0))
                backoff = min(backoff * 2, 30.0)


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
    return 0
