"""opencode 2.x unattended mode: the bridge (oc2bridge.py), the 2.x adapter and the shared judgement path."""
import fcntl
import json
import signal
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from herdr_ctl import explicit, safety
from herdr_ctl import ocadapter as oa
from herdr_ctl import oc2, oc2bridge
from herdr_ctl import unattended as ua
from herdr_ctl.oc2bridge import Bridge
from herdr_ctl.up import update_sessions
from conftest import make_ctx, make_project

PASSWORD = "pw"
CFG = """
session: projB
tabs:
  X:
    orchestrator: { kind: claude, model: opus }
    unattended: @MODE@
    agents:
      w1: { kind: opencode, model: zai/glm-4.7, role: "구현" }
      w2: { kind: opencode, model: zai/glm-4.7, role: "테스트" }
      c1: { kind: claude, model: sonnet }
  Y:
    orchestrator: none
    agents:
      y1: { kind: opencode, model: zai/glm-4.7 }
      y2: { kind: opencode, model: zai/glm-4.7, permission: auto }
      y3: { kind: opencode, model: zai/glm-4.7, permission: bypass }
"""


WAIT_S = 30  # the longest a test waits for something that must happen: ample on a loaded machine


def wait_until(cond):
    end = time.monotonic() + WAIT_S
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)
    assert cond()


class FakeStream:
    """The 2.x service's event stream and reply endpoints. `script[k]` is what connection k sends (events, seconds to
    wait, or a condition: heartbeats until it holds, like the real service); the connection closes afterwards. Replies
    are recorded and answered with `reply_status`."""

    def __init__(self):
        self.script: list[list] = [[]]
        self.connections = 0
        self.replies: list[tuple[str, str, object]] = []
        self.reply_status = 204
        self.pending = {"permission": {}, "form": {}}  # session -> [items] for the (re)connect hydration
        self.sessions: dict = {}  # session -> info (its last turn's outcome)
        self.messages: dict = {}  # session -> [messages]
        self.folder_pending: list = []  # open requests of every session of the folder
        self.folder_forms: list = []
        self.tool_messages: dict = {}  # message id -> one message (the tool call of a permission request)
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _auth(self):
                import base64
                ok = self.headers.get("Authorization") == "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode()
                if not ok:
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                return ok

            def do_GET(self):
                if not self._auth():
                    return
                path = self.path.split("?")[0]
                if path == "/api/event":
                    k = me.connections
                    me.connections += 1
                    me.last_query = self.path
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b'data: {"type":"server.connected","data":{}}\n\n: heartbeat\n\n')
                    self.wfile.flush()
                    for item in (me.script[k] if k < len(me.script) else []):
                        if isinstance(item, (int, float)):
                            time.sleep(item)
                        elif callable(item):
                            end = time.monotonic() + WAIT_S
                            while not item() and time.monotonic() < end:
                                self.wfile.write(b'data: {"type":"server.heartbeat","data":{}}\n\n')
                                self.wfile.flush()
                                time.sleep(0.05)
                        else:
                            self.wfile.write(b"data: " + json.dumps(item).encode() + b"\n\n")
                            self.wfile.flush()
                    return
                parts = path.split("/")[3:]
                found = None
                if path == "/api/permission/request":
                    parts, found = [], me.folder_pending
                elif path == "/api/form":
                    parts, found = [], me.folder_forms
                if len(parts) == 3 and parts[1] == "message":
                    found = me.tool_messages.get(parts[2])
                elif parts and parts[1:] == ["message"]:
                    found = me.messages.get(parts[0], [])
                elif len(parts) == 1 and parts[0] in me.sessions:
                    found = me.sessions[parts[0]]
                elif len(parts) == 2 and parts[1] in ("permission", "form"):
                    found = me.pending[parts[1]].get(parts[0], [])
                if found is not None:
                        body = json.dumps({"data": found}).encode()
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _write(self):
                if not self._auth():
                    return
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                me.replies.append((self.command, self.path, body))
                self.send_response(me.reply_status)
                payload = b"" if me.reply_status == 204 else json.dumps({"_tag": "X", "message": "gone"}).encode()
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            do_POST = do_DELETE = _write

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


class FakeHook:
    """Stands for `hctrl _oc-hook <agent>`: what it prints is chosen per request id; may block until released."""

    def __init__(self):
        self.out: dict = {}          # request id -> output (str); default "{}"
        self.gate: dict = {}         # request id -> threading.Event to wait for
        self.seen: list[tuple[str, dict]] = []
        self.killed: list[str] = []
        self.started = threading.Event()
        self.running = 0
        self.max_running = 0
        self._lock = threading.Lock()

    def __call__(self, name, payload):
        data = json.loads(payload)
        rid = data["properties"]["id"]
        hook = self

        class Proc:
            def communicate(self, text):
                with hook._lock:
                    hook.seen.append((name, data))
                    hook.running += 1
                    hook.max_running = max(hook.max_running, hook.running)
                hook.started.set()
                gate = hook.gate.get(rid)
                if gate is not None:
                    gate.wait(WAIT_S)
                with hook._lock:
                    hook.running -= 1
                return hook.out.get(rid, "{}"), None

            def kill(self):
                hook.killed.append(rid)
                if rid in hook.gate:
                    hook.gate[rid].set()
        return Proc()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x/opencode", "version": "2.4.3", "major": 2})
    monkeypatch.setattr(oc2bridge, "installed_version", oc2bridge._own_version)
    s = FakeStream()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    d = tmp_path / "xdg-state" / "opencode"
    d.mkdir(parents=True)
    (d / "service.json").write_text(json.dumps({"url": s.url, "password": PASSWORD}))
    project = make_project(tmp_path, CFG.replace("@MODE@", "approve"), name="projB")
    ctx = make_ctx(project)
    ua.sync_baseline(ctx, ctx.cfg.tab("X"))  # the config's start mode -> runtime state: approve
    update_sessions(project, lambda r: r.update({"w1": {"agent": "opencode", "id": "ses_w1"},
                                                  "w2": {"agent": "opencode", "id": "ses_w2"},
                                                  "x-orch": {"agent": "claude", "id": "ses_orch0"},
                                                  "y1": {"agent": "opencode", "id": "ses_y1"},
                                                  "y2": {"agent": "opencode", "id": "ses_y2"},
                                                  "y3": {"agent": "opencode", "id": "ses_y3"}}))
    hook = FakeHook()
    bridge = Bridge(project, spawn_hook=hook, sleep=lambda s: None)
    bridge.svc = oc2.Service(s.url, PASSWORD)
    s.hook, s.bridge, s.ctx, s.project = hook, bridge, ctx, project
    yield s
    s.httpd.shutdown()


def perm(rid, sid="ses_w1", action="shell", resources=("echo hi",)):
    return {"id": f"per_{rid}", "sessionID": sid, "action": action, "resources": list(resources), "save": ["echo *"]}


def asked(p, directory="/work"):
    return {"type": "permission.asked", "location": {"directory": directory}, "data": p}


def form(rid, sid="ses_w1", kind="question", fields=None):
    fields = fields or [{"key": "q0", "title": "color", "description": "Which color?", "type": "string",
                         "options": [{"value": "red", "label": "red"}, {"value": "blue", "label": "blue"}], "custom": True}]
    return {"id": f"frm_{rid}", "sessionID": sid, "title": "Questions", "metadata": {"kind": kind}, "fields": fields}


def created(f):
    return {"type": "form.created", "location": {"directory": "/work"}, "data": {"form": f}}


def drive(env, events):
    """Run one connection that delivers `events`, then wait for the decisions to finish."""
    env.script = [[]] * env.connections + [events]  # this connection's events (earlier connections are done)
    cfg = env.bridge.load()
    env.bridge.stream(env.bridge.svc, cfg)
    for t in list(env.bridge.threads):
        t.join(WAIT_S)  # judging runs git: seconds on a loaded machine


def replies(env):
    return [(m, p.split("/api/session/")[1], b) for m, p, b in env.replies]


# --------------------------------------------------------------- permissions
def test_permission_once_and_reject_with_message(env):
    env.hook.out["per_a"] = json.dumps({"decision": "once"})
    env.hook.out["per_b"] = json.dumps({"decision": "reject", "message": "lint는 허용되지 않습니다"})
    drive(env, [asked(perm("a")), asked(perm("b", resources=("make lint",)))])
    got = {p: b for m, p, b in replies(env)}
    assert got["ses_w1/permission/per_a/reply"] == {"decision": "once"}
    assert got["ses_w1/permission/per_b/reply"] == {"decision": "reject", "message": "lint는 허용되지 않습니다"}
    name, data = next(x for x in env.hook.seen if x[1]["properties"]["id"] == "per_a")  # judged in any order
    assert name == "w1" and data["kind"] == "permission" and data["directory"] == "/work"
    assert data["properties"]["resources"] == ["echo hi"]
    assert "types=permission.asked" in env.last_query and env.last_query.count("types=") == len(oc2bridge.EVENT_TYPES)


def test_always_is_never_sent(env):
    env.hook.out["per_a"] = json.dumps({"decision": "always"})  # whatever the hook printed: not forwarded
    env.hook.out["per_b"] = json.dumps({"decision": "once"})
    drive(env, [asked(perm("a")), asked(perm("b"))])
    assert [b["decision"] for m, p, b in replies(env)] == ["once"]
    assert not any("always" in json.dumps(b) for m, p, b in replies(env))


def test_the_user_decides_means_no_answer_at_all(env):
    env.hook.out["per_a"] = "{}"
    env.hook.out["per_b"] = ""
    drive(env, [asked(perm("a")), asked(perm("b"))])
    assert env.replies == [] and len(env.hook.seen) == 2


def test_only_this_projects_work_agents_are_answered(env):
    env.hook.out.update({k: json.dumps({"decision": "once"}) for k in ("per_other", "per_orch", "per_user", "per_y1", "per_ok")})
    drive(env, [asked(perm("other", sid="ses_somebody_elses")),   # another project / the user's own session
                asked(perm("orch", sid="ses_orch0")),             # the orchestrator's session
                asked(perm("y1", sid="ses_y1")),                  # a tab without an orchestrator: no unattended mode
                asked(perm("ok", sid="ses_w2"))])
    assert [(n, d["properties"]["id"]) for n, d in env.hook.seen] == [("w2", "per_ok")]
    assert [p for m, p, b in replies(env)] == ["ses_w2/permission/per_ok/reply"]


def test_mode_off_spawns_nothing(env):
    ua.end_interval(env.ctx, env.ctx.cfg.tab("X"), "test") if ua.interval_state(env.ctx, env.ctx.cfg.tab("X")) else None
    st = ua.read_mode(env.project, "X")
    st["mode"] = "off"
    ua.write_json(ua.mode_path(env.project, "X"), st)
    drive(env, [asked(perm("a")), created(form("q"))])
    assert env.hook.seen == [] and env.replies == []


def test_answer_mode_only_takes_questions(env):
    st = ua.read_mode(env.project, "X")
    st["mode"] = "questions"
    ua.write_json(ua.mode_path(env.project, "X"), st)
    env.hook.out["frm_q"] = json.dumps({"answer": {"q0": "red"}})
    drive(env, [asked(perm("a")), created(form("q"))])
    assert [d["kind"] for n, d in env.hook.seen] == ["question"]


def test_human_first_is_recorded_not_an_error(env):
    env.hook.out["per_a"] = json.dumps({"decision": "once"})
    env.reply_status = 404  # PermissionNotFoundError: a person answered on the screen first
    drive(env, [asked(perm("a"))])
    assert len(env.replies) == 1
    assert "사람이 먼저 처리했습니다 (404)" in oc2bridge.log_path(env.project).read_text()


def test_a_screen_answer_stops_the_waiting_hook(env):
    gate = env.hook.gate["per_a"] = threading.Event()
    env.hook.out["per_a"] = json.dumps({"decision": "once"})
    # the person answers once the hook is waiting
    drive(env, [asked(perm("a")), lambda: env.hook.seen,
                {"type": "permission.replied", "data": {"sessionID": "ses_w1", "requestID": "per_a", "reply": "once"}}])
    assert env.hook.killed == ["per_a"] and env.replies == []  # nothing sent after the person's answer
    gate.set()


def test_duplicate_requests_are_decided_once(env):
    env.hook.out["per_a"] = json.dumps({"decision": "once"})
    env.pending["permission"]["ses_w1"] = [perm("a")]  # the same request is also found when connecting
    drive(env, [asked(perm("a")), asked(perm("a"))])
    assert len(env.hook.seen) == 1 and len(env.replies) == 1


def test_two_requests_are_decided_at_the_same_time(env):
    for r in ("a", "b"):
        env.hook.gate[f"per_{r}"] = threading.Event()
        env.hook.out[f"per_{r}"] = json.dumps({"decision": "once"})
    env.script = [[asked(perm("a")), asked(perm("b", sid="ses_w2"))]]
    t = threading.Thread(target=lambda: env.bridge.stream(env.bridge.svc, env.bridge.load()))
    t.start()
    wait_until(lambda: env.hook.running == 2)
    assert env.hook.running == 2  # neither waits for the other (run_hook may wait minutes for the orchestrator)
    for g in env.hook.gate.values():
        g.set()
    t.join(WAIT_S)
    for th in env.bridge.threads:
        th.join(WAIT_S)
    assert len(env.replies) == 2


def test_requests_open_before_connecting_are_handled(env):
    env.hook.out["per_old"] = json.dumps({"decision": "once"})
    env.hook.out["frm_oldq"] = json.dumps({"answer": {"q0": "blue"}})
    env.pending["permission"]["ses_w1"] = [perm("old")]
    env.pending["form"]["ses_w2"] = [form("oldq", sid="ses_w2")]
    drive(env, [])
    assert sorted(p for m, p, b in replies(env)) == ["ses_w1/permission/per_old/reply", "ses_w2/form/frm_oldq/reply"]


# ----------------------------------------------------------------- questions
def test_question_single_and_multiselect_answers(env):
    multi = form("m", fields=[
        {"key": "q0", "title": "color", "description": "Which color?", "type": "string",
         "options": [{"value": "red", "label": "red"}, {"value": "blue", "label": "blue"}]},
        {"key": "q1", "title": "fruits", "description": "Which fruits?", "type": "multiselect",
         "options": [{"value": "apple", "label": "apple"}, {"value": "cherry", "label": "cherry"}]}])
    env.hook.out["frm_s"] = json.dumps({"answer": {"q0": "blue"}})
    env.hook.out["frm_m"] = json.dumps({"answer": {"q0": "red", "q1": ["apple", "cherry"]}})
    drive(env, [created(form("s")), created(multi)])
    got = {p: b for m, p, b in replies(env)}
    assert got["ses_w1/form/frm_s/reply"] == {"answer": {"q0": "blue"}}
    assert got["ses_w1/form/frm_m/reply"] == {"answer": {"q0": "red", "q1": ["apple", "cherry"]}}
    common = [d for n, d in env.hook.seen if d["properties"]["id"] == "frm_m"][0]
    assert common["kind"] == "question" and common["properties"]["fields"][1]["type"] == "multiselect"


def test_question_rejection_deletes_the_form(env):
    env.hook.out["frm_s"] = json.dumps({"cancel": True})
    drive(env, [created(form("s"))])
    assert replies(env) == [("DELETE", "ses_w1/form/frm_s", None)]


def test_other_kinds_of_form_stay_with_the_user(env):
    drive(env, [created(form("x", kind="credential"))])
    assert env.hook.seen == [] and env.replies == []


# ------------------------------------------------------------ the connection
def test_the_stream_is_reconnected_and_a_service_restart_is_followed(env, monkeypatch, tmp_path):
    env.hook.out["per_a"] = json.dumps({"decision": "once"})
    env.hook.out["per_b"] = json.dumps({"decision": "once"})
    env.script = [[asked(perm("a"))], [asked(perm("b"))]]  # each connection ends: the bridge connects again
    env.bridge.run(max_rounds=2)
    for t in list(env.bridge.threads):
        t.join(WAIT_S)
    assert env.connections == 2 and sorted(p for m, p, b in replies(env)) == [
        "ses_w1/permission/per_a/reply", "ses_w1/permission/per_b/reply"]
    # the service restarted on another port: service.json is read again at the next connection
    s2 = FakeStream()
    s2.script = [[asked(perm("c"))]]
    env.hook.out["per_c"] = json.dumps({"decision": "once"})
    (tmp_path / "xdg-state" / "opencode" / "service.json").write_text(json.dumps({"url": s2.url, "password": PASSWORD}))
    env.bridge.run(max_rounds=1)
    for t in list(env.bridge.threads):
        t.join(WAIT_S)
    assert [p for m, p, b in replies(s2)] == ["ses_w1/permission/per_c/reply"]
    s2.httpd.shutdown()


def test_no_service_waits_with_a_backoff(env, tmp_path):
    (tmp_path / "xdg-state" / "opencode" / "service.json").unlink()
    slept = []
    env.bridge.sleep = slept.append
    env.bridge.run(max_rounds=4)
    assert slept == [1.0, 2.0, 4.0, 8.0]


def test_bridge_exits_when_there_is_nothing_to_look_after(env, monkeypatch):
    monkeypatch.setattr(oc2bridge, "IDLE_EXIT_S", 0.0)
    env.project.config_path.write_text(CFG.replace("@MODE@", "approve").replace("kind: opencode", "kind: claude"))
    env.bridge.run()  # returns instead of looping


def test_a_newer_hctrl_ends_the_bridge_so_it_is_replaced(env, monkeypatch):
    monkeypatch.setattr(oc2bridge, "installed_version", lambda: "99.0.0")
    env.bridge.run()  # returns at once
    assert "새 버전으로 교체" in oc2bridge.log_path(env.project).read_text()
    assert env.connections == 0


def test_one_bridge_per_project(env):
    import fcntl
    oc2bridge._dir(env.project).mkdir(parents=True, exist_ok=True)
    lock = open(oc2bridge.lock_path(env.project), "a")
    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # a running bridge holds this
    assert oc2bridge.run_bridge(env.project) == 0 and oc2bridge.bridge_info(env.project) is None  # the second one gives up
    lock.close()


def test_ensure_bridge_starts_replaces_and_reuses(env, monkeypatch):
    spawned = []

    def spawn(project):
        spawned.append(1)
        oc2bridge.write_json(oc2bridge.info_path(project), {"pid": __import__("os").getpid(), "start": None,
                                                              "version": oc2bridge._own_version()})
    assert oc2bridge.ensure_bridge(env.ctx, spawn=spawn) == "started" and len(spawned) == 1
    assert oc2bridge.ensure_bridge(env.ctx, spawn=spawn) == "running" and len(spawned) == 1  # idempotent
    monkeypatch.setattr(oc2bridge, "installed_version", lambda: "99.0.0")  # hctrl was updated: replace
    stopped = []
    assert oc2bridge.ensure_bridge(env.ctx, spawn=spawn, terminate=stopped.append) == "started"
    assert len(stopped) == 1 and len(spawned) == 2


def test_ensure_bridge_has_nothing_to_do_without_opencode_work_agents(tmp_path, monkeypatch):
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "2.4.3", "major": 2})
    ctx = make_ctx(make_project(tmp_path, CFG.replace("@MODE@", "approve").replace("kind: opencode", "kind: claude"), name="projC"))
    assert oc2bridge.ensure_bridge(ctx, spawn=lambda p: pytest.fail("no bridge needed")) == "none"
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "1.19.4", "major": 1})  # 1.x: plugins, no bridge
    ctx = make_ctx(make_project(tmp_path / "o", CFG.replace("@MODE@", "approve"), name="projD"))
    assert oc2bridge.ensure_bridge(ctx, spawn=lambda p: pytest.fail("1.x has no bridge")) == "none"


def test_llm_failures_are_recorded_for_the_auto_resume(env):
    err = {"type": "ProviderError", "message": "Overloaded", "status": 529}
    drive(env, [{"type": "session.execution.failed", "data": {"sessionID": "ses_w1", "error": err}},
                {"type": "session.retry.scheduled", "data": {"sessionID": "ses_w2", "attempt": 2, "error": err}},
                {"type": "session.step.failed", "data": {"sessionID": "ses_nobody", "error": err}}])
    ad = oa.OpenCodeV2()
    assert ad.llm_status(env.project, "w1", 0) == ("retry", "ProviderError 529 Overloaded")  # 5xx
    assert ad.llm_status(env.project, "w2", 0) is None  # a retry notice alone is no failure yet
    rec = json.loads(ad.llm_path(env.project, "w2").read_text())
    assert rec["events"][0]["type"] == "retry" and rec["events"][0]["statusCode"] == 529
    assert not ad.llm_path(env.project, "nobody").exists()
    drive(env, [{"type": "session.execution.failed",
                 "data": {"sessionID": "ses_w1", "error": {"type": "AuthError", "message": "bad key", "status": 401}}}])
    assert ad.llm_status(env.project, "w1", 0)[0] == "auth"


def failed_turn(env, sid, at, error=None, after=()):
    """A conversation whose last turn failed at `at` (the shape measured on 2.4.6: an `idle` message ends each turn)."""
    error = error or {"type": "provider.rate-limit", "message": "too many", "status": 429}
    env.sessions[sid] = {"id": sid, "outcome": "failed"}
    env.messages[sid] = [{"type": "user", "time": {"created": int((at - 3) * 1000)}},
                         {"type": "idle", "outcome": "failed", "error": error, "time": {"created": int(at * 1000)}}, *after]


def events_of(env, name):
    path = oa.OpenCodeV2().llm_path(env.project, name)
    return json.loads(path.read_text())["events"] if path.exists() else []


def test_a_failure_nothing_listened_to_is_recorded_on_connect_with_its_own_time(env):
    at = time.time() - 120
    failed_turn(env, "ses_w1", at)
    drive(env, [])
    drive(env, [])  # the next reconnect does not record it again
    [e] = events_of(env, "w1")
    assert e["type"] == "error" and e["statusCode"] == 429 and e["final"] and abs(e["ts"] - at) < 0.01
    assert oa.OpenCodeV2().llm_status(env.project, "w1", at - 1)[0] == "retry"
    assert oa.OpenCodeV2().llm_status(env.project, "w1", at + 1) is None  # older than what is looked for


def test_a_failure_already_heard_from_the_stream_is_not_added(env):
    err = {"type": "provider.rate-limit", "message": "too many", "status": 429}
    drive(env, [{"type": "session.execution.failed", "data": {"sessionID": "ses_w1", "error": err}}])
    [live] = events_of(env, "w1")
    failed_turn(env, "ses_w1", live["ts"] + 0.8)  # recorded live under a clock that then read earlier
    drive(env, [])
    assert events_of(env, "w1") == [live]


def test_only_a_failure_that_ends_the_conversation_is_recorded(env):
    now = time.time()
    failed_turn(env, "ses_w1", now - 60, after=[{"type": "user", "time": {"created": int(now * 1000)}}])  # a new turn runs
    failed_turn(env, "ses_w2", now - 60)
    env.sessions["ses_w2"]["outcome"] = "succeeded"
    failed_turn(env, "ses_nobody", now - 60)
    drive(env, [])
    assert not events_of(env, "w1") and not events_of(env, "w2") and not events_of(env, "nobody")


# -------------------------------------------------------------- the adapter
OPTS = [{"value": "red", "label": "red", "description": "Red"}, {"value": "blue", "label": "blue"}]


def test_to_common_permissions():
    ad = oa.OpenCodeV2()
    assert ad.to_common("permission", {"action": "shell", "resources": ["ls -la"]}, "/w") == {
        "hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": "ls -la"}, "cwd": "/w"}
    assert ad.to_common("permission", {"action": "edit", "resources": ["src/a.py"]}, "/w")["tool_input"] == {"file_path": "src/a.py"}
    for bad in ({"action": "read", "resources": [".env"]}, {"action": "browser", "resources": ["x"]},
                {"action": "external_directory", "resources": ["/etc"]}, {"action": "shell", "resources": []},
                {"action": "shell", "resources": ["a", "b"]}, {"action": "shell", "resources": [""]},
                {"action": "shell"}, {"action": "skill", "resources": ["x"]}):
        assert ad.to_common("permission", bad, "/w") is None


def test_to_common_question_form():
    ad = oa.OpenCodeV2()
    f = form("1", fields=[{"key": "q0", "title": "color", "description": "Which color?", "type": "string", "options": OPTS},
                          {"key": "q1", "title": "fruits", "description": "Which?", "type": "multiselect", "options": OPTS}])
    c = ad.to_common("question", f, "/w")
    assert c["tool_name"] == "AskUserQuestion" and c["cwd"] == "/w"
    q0, q1 = c["tool_input"]["questions"]
    assert q0["question"] == "Which color?" and q0["header"] == "color" and q0["multiSelect"] is False
    assert [o["label"] for o in q0["options"]] == ["red", "blue"] and q1["multiSelect"] is True
    assert ad.to_common("question", form("2", kind="other"), "/w") is None
    assert ad.to_common("question", form("3", fields=[{"key": "q0", "type": "string"}]), "/w") is None  # free text
    assert ad.to_common("question", {"metadata": {"kind": "question"}, "fields": []}, "/w") is None


def claude_decision(behavior, **extra):
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": behavior, **extra}}})


def test_from_decision():
    ad = oa.OpenCodeV2()
    assert ad.from_decision("permission", claude_decision("allow")) == {"decision": "once"}
    assert ad.from_decision("permission", claude_decision("deny")) == {"decision": "reject"}
    assert ad.from_decision("permission", claude_decision("deny", message="no")) == {"decision": "reject", "message": "no"}
    assert ad.from_decision("permission", "") == {} and ad.from_decision("permission", "garbage") == {}
    props = form("1", fields=[
        {"key": "q0", "description": "Which color?", "type": "string", "options": [{"value": "r", "label": "red"}]},
        {"key": "q1", "description": "Which?", "type": "multiselect",
         "options": [{"value": "a", "label": "apple"}, {"value": "c", "label": "cherry"}]}])
    qs = [{"question": "Which color?"}, {"question": "Which?"}]
    ok = claude_decision("allow", updatedInput={"questions": qs, "answers": {"Which color?": "red", "Which?": "apple, cherry"}})
    assert ad.from_decision("question", ok, props) == {"answer": {"q0": "r", "q1": ["a", "c"]}}  # label -> value
    assert ad.from_decision("question", claude_decision("deny"), props) == {"cancel": True}
    assert ad.from_decision("question", ok, form("2")) == {}  # question count does not match the form: user decides
    assert ad.from_decision("question", claude_decision("allow", updatedInput={"questions": qs, "answers": {}}), props) == {}


def test_handle_hook_translates_through_the_common_judgement(env, monkeypatch):
    seen = []

    def fake_run_hook(ctx, agent, payload, sleep=None, kinds=("claude",)):
        seen.append((agent, json.loads(payload), kinds))
        return claude_decision("allow")
    monkeypatch.setattr(ua, "run_hook", fake_run_hook)
    out = oa.handle_hook(env.ctx, "w1", json.dumps({"kind": "permission", "properties": perm("a"), "directory": "/w"}))
    assert json.loads(out) == {"decision": "once"}
    assert seen[0][0] == "w1" and seen[0][1]["tool_name"] == "Bash" and seen[0][2] == ("opencode",)
    # an action hctrl does not decide goes to the user and is audited, never to run_hook
    seen.clear()
    out = oa.handle_hook(env.ctx, "w1", json.dumps({"kind": "permission", "properties": perm("r", action="read",
                                                                                              resources=(".env",)), "directory": "/w"}))
    assert json.loads(out) == {} and seen == []


# ------------------------------------------------- capable / support / config
def test_unattended_capable_follows_the_bridge_session(env):
    w1, c1 = env.ctx.cfg.member("w1"), env.ctx.cfg.member("c1")
    assert oa.unattended_capable(env.ctx, w1) and oa.unattended_capable(env.ctx, c1)
    update_sessions(env.project, lambda r: r.pop("w1"))
    assert not oa.unattended_capable(env.ctx, w1)  # no session of its own yet


def test_orchestrator_confirmation_needs_its_session(env, monkeypatch):
    cfg_text = CFG.replace("@MODE@", "approve").replace("orchestrator: { kind: claude, model: opus }",
                                                         "orchestrator: { kind: opencode, model: zai/glm-4.7 }")
    ctx = make_ctx(make_project(env.project.root.parent / "o2", cfg_text, name="projE"))
    tab = ctx.cfg.tab("X")
    assert "확인창을 띄울 수 없습니다" in ua.orch_permission_refusal(ctx, tab, "orch")  # not started: no ask rules yet
    update_sessions(ctx.project, lambda r: r.update({tab.orchestrator.name: {"agent": "opencode", "id": "ses_o"}}))
    assert ua.orch_permission_refusal(ctx, tab, "orch") is None  # the session carries the ask rules (oc2.permissions_for)
    assert ua.orch_permission_refusal(ctx, tab, "user") is None


def test_fingerprint_has_no_plugin_marker_for_2x(env):
    from herdr_ctl.up import fingerprint
    assert "oc" not in fingerprint(env.project, env.ctx.cfg.member("w1"))  # the bridge needs no agent restart


def test_2x_rules_tell_the_orchestrator_to_run_the_command_itself(env):
    from herdr_ctl.roles import _auto_on_lines
    o = env.ctx.cfg.tab("X").orchestrator
    o.kind, o.permission = "opencode", "readonly"
    text = _auto_on_lines(env.project, o)[0]
    assert "/hctrl:auto" not in text.replace("/hctrl:auto가", "") and "확인창이 뜨고" in text and "한 번만" in text
    o.permission = "auto"
    assert "거부됩니다" in _auto_on_lines(env.project, o)[0]


def test_auto_permission_is_refused_in_an_unattended_tab():
    from herdr_ctl.config import check_data
    data = {"session": "s", "tabs": {"T": {"orchestrator": {"kind": "claude"}, "unattended": "approve",
                                           "agents": {"a": {"kind": "opencode", "permission": "auto"}}}}}
    _, issues = check_data(data, which=lambda k: "/bin/x")
    assert any("opencode auto" in i.message and "2.x는 모두 허용 규칙" in i.message and i.level == "error" for i in issues)


# ------------------------------------------------------ progress: the 2.x screen
def test_2x_screen_animation_is_masked_for_the_no_progress_digest(monkeypatch):
    from herdr_ctl.progress import screen_digest
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "2.4.3", "major": 2})
    body = "  ┃  Write a story\n     The lighthouse stood alone.\n"
    one = body + "     ⠙ Thinking…\n  ┃  Build · GLM-4.7 Z.AI\n   ⬝⬝⬝⬝⬝⬝⬝⬝ esc interrupt            11.2K (5%) · $0.01\n"
    two = body + "     ⠹ Thinking…\n  ┃  Build · GLM-4.7 Z.AI\n   ■⬝⬝⬝⬝⬝⬝⬝ esc interrupt            11.4K (5%) · $0.02\n"
    assert screen_digest(one, "opencode") == screen_digest(two, "opencode")  # only the animation moved: no progress
    three = two.replace("stood alone.", "stood alone and watched.")
    assert screen_digest(three, "opencode") != screen_digest(two, "opencode")  # new text is progress
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "1.19.4", "major": 1})
    assert screen_digest(one, "opencode") == screen_digest(two, "opencode")  # 1.x shows `⠦ Thinking` too


def test_sigterm_ends_a_bridge_that_is_blocked_reading_the_stream(env, monkeypatch):
    """`ensure_bridge` replaces an old bridge with SIGTERM: it must leave its blocking read and clean up."""
    import os
    import signal
    env.script = [[30]]  # the connection stays open and silent
    old = signal.getsignal(signal.SIGTERM)
    timer = threading.Timer(1.0, lambda: os.kill(os.getpid(), signal.SIGTERM))
    try:
        timer.start()
        with pytest.raises(SystemExit) as e:
            oc2bridge.run_bridge(env.project)
    finally:
        timer.cancel()
        signal.signal(signal.SIGTERM, old)
    assert e.value.code == 0 and env.connections == 1
    assert oc2bridge.bridge_info(env.project) is None and "bridge 끝" in oc2bridge.log_path(env.project).read_text()


def test_llm_payloads_as_seen_live_on_2_4_3(env):
    """The real events (P3 live): an auth failure arrives twice (step and execution), a user's Esc is `aborted`."""
    auth = {"type": "provider.auth", "message": "token expired or incorrect", "status": 401,
            "response": {"body": "{\"error\":{\"code\":\"401\",\"message\":\"token expired or incorrect\"}}"}}
    ad = oa.OpenCodeV2()
    drive(env, [{"type": "session.step.failed", "data": {"sessionID": "ses_w1", "assistantMessageID": "msg_1", "error": auth,
                                                         "snapshot": "9e0f", "files": []}},
                {"type": "session.execution.failed", "data": {"sessionID": "ses_w1", "error": auth}}])
    assert ad.llm_status(env.project, "w1", 0) == ("auth", "provider.auth 401 token expired or incorrect")
    assert len(json.loads(ad.llm_path(env.project, "w1").read_text())["events"]) == 2  # both are kept; the reading is the same
    drive(env, [{"type": "session.step.failed", "data": {"sessionID": "ses_w2", "assistantMessageID": "msg_2",
                                                         "error": {"type": "aborted", "message": "Step interrupted"}}}])
    assert ad.llm_status(env.project, "w2", 0) is None  # the user pressed Esc: nothing for the auto-resume to do


# ------------------------------------------- orchestrator: LLM errors are recorded, requests are not answered
def orch_env(env):
    """env with an opencode orchestrator (session ses_orch) on tab X."""
    text = CFG.replace("@MODE@", "approve").replace("orchestrator: { kind: claude, model: opus }",
                                                    "orchestrator: { kind: opencode, model: zai/glm-4.7 }")
    env.project.config_path.write_text(text)
    update_sessions(env.project, lambda r: r.update({"x-orch": {"agent": "opencode", "id": "ses_orch"}}))
    return oa.OpenCodeV2()


def test_orchestrator_llm_errors_are_recorded(env):
    ad = orch_env(env)
    err = {"type": "provider.rate-limit", "message": "too many requests", "status": 429}
    drive(env, [{"type": "session.retry.scheduled", "data": {"sessionID": "ses_orch", "attempt": 1, "error": err}},
                {"type": "session.execution.failed", "data": {"sessionID": "ses_orch", "error": err}}])
    rec = json.loads(ad.llm_path(env.project, "x-orch").read_text())["events"]
    assert [e["type"] for e in rec] == ["retry", "error"] and rec[1]["statusCode"] == 429
    assert ad.llm_status(env.project, "x-orch", 0) == ("retry", "provider.rate-limit 429 too many requests")
    assert oc2bridge.wanted(env.project, env.bridge.load())


def test_an_orchestrators_questions_stay_on_the_screen(env):
    orch_env(env)
    env.hook.out["per_w"] = json.dumps({"decision": "once"})
    drive(env, [created(form("o", sid="ses_orch")), asked(perm("w", sid="ses_w1"))])
    assert [p for m, p, b in replies(env)] == ["ses_w1/permission/per_w/reply"]
    assert [n for n, d in env.hook.seen] == ["w1"]


def test_bridge_is_wanted_for_an_opencode_orchestrator_with_claude_workers(tmp_path, monkeypatch):
    monkeypatch.setattr(oa, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "2.4.3", "major": 2})
    text = CFG.replace("@MODE@", "approve").replace("kind: opencode", "kind: claude").replace(
        "orchestrator: { kind: claude, model: opus }", "orchestrator: { kind: opencode, model: zai/glm-4.7 }")
    ctx = make_ctx(make_project(tmp_path, text, name="projF"))
    assert oc2bridge.wanted(ctx.project, ctx.cfg) and not oc2bridge.work_agents(ctx.cfg)


# ------------------------------------------- dangerous and protected calls (docs/hctrl_nonstop.md §3.4.2)
AUTO = "ses_y2"  # auto permission, a tab without an orchestrator (mode off)


@pytest.fixture
def safe(env, monkeypatch):
    """`env` with a git work tree as the project and the fake herdr behind the bridge (notices are recorded there)."""
    import subprocess

    monkeypatch.setattr(safety, "GIT_TIMEOUT_S", WAIT_S)
    monkeypatch.setattr(explicit, "READ_LIMIT_S", WAIT_S)
    monkeypatch.setattr(oc2bridge, "PARENT_TIMEOUT_S", WAIT_S)

    def git(*args):
        subprocess.run(["git", "-C", str(env.project.root), *args], check=True, capture_output=True)
    git("init", "-q")
    (env.project.root / "a.txt").write_text("a\n")
    (env.project.root / "sub").mkdir()
    (env.project.root / "sub" / "b.txt").write_text("b\n")
    git("add", "a.txt", "sub")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    env.bridge.ctx = lambda cfg: env.ctx
    return env


def call(env, rid, command, sid=AUTO, workdir=None, resources=None):
    """A shell request whose whole command is in its message, as on 2.4.3."""
    given = {"command": command} if workdir is None else {"command": command, "workdir": workdir}
    env.tool_messages[f"msg_{rid}"] = {"id": f"msg_{rid}", "content": [{"type": "tool", "id": f"call_{rid}",
                                                                       "state": {"input": given}}]}
    p = perm(rid, sid, resources=resources or (command,))
    p["source"] = {"type": "tool", "messageID": f"msg_{rid}", "id": f"call_{rid}"}
    return asked(p, str(env.project.root))


def answered(env):
    return {p.split("/")[2].removeprefix("per_"): b for m, p, b in replies(env)}


def held(env, tab="Y"):
    from herdr_ctl import hold
    return hold.items(env.project, tab)


def test_a_push_nobody_asked_for_is_held_in_mode_off_without_an_orchestrator(safe):
    drive(safe, [call(safe, "a", "git push origin main")])
    body = answered(safe)["a"]
    assert body["decision"] == "reject" and "h0001" in body["message"] and "[hctrl 보류]" in body["message"]
    [item] = held(safe)
    assert (item["agent"], item["command"], item["cwd"], item["cwd_exact"]) == (
        "y2", "git push origin main", str(safe.project.root), True)
    assert any("h0001" in str(n) for n in safe.ctx.h.notifications)
    assert safe.hook.seen == []  # no hctrl process per request, and nothing left on the screen


def test_an_orchestrated_tabs_edit_agent_is_refused_too_but_nothing_else_is_approved(safe):
    drive(safe, [call(safe, "a", "git push", sid="ses_w1"), call(safe, "b", "git log --grep=push", sid="ses_w2")])
    got = answered(safe)
    assert got["a"]["decision"] == "reject" and held(safe, "X")
    assert set(got) == {"a"}  # the harmless one is not approved by the judgement
    assert [d["properties"]["id"] for _, d in safe.hook.seen] == ["per_b"]  # approve mode: the old way


def test_edit_agent_harmless_call_stays_on_screen_when_the_mode_is_off(safe):
    drive(safe, [call(safe, "a", "rm a.txt", sid="ses_y1"), call(safe, "b", "git push", sid="ses_y1")])
    assert set(answered(safe)) == {"b"} and safe.hook.seen == []
    assert "per_a" not in safe.bridge.handled  # read again (and judged again) on the next connection


def test_harmless_calls_of_an_auto_agent_are_approved(safe):
    drive(safe, [call(safe, "a", "rm a.txt"), call(safe, "b", "git log --grep=push"),
                 call(safe, "c", "echo confirm x"),  # caught by the `*rm *` glob only
                 call(safe, "d", "cat .env.example")])
    assert {k: v["decision"] for k, v in answered(safe).items()} == dict.fromkeys("abcd", "once")
    assert held(safe) == []


@pytest.mark.parametrize("workdir, decision", [(None, "once"), ("sub", "once"), ("@ROOT@/sub", "once"), ("/", "reject")])
def test_the_command_runs_in_its_workdir(safe, workdir, decision):
    if workdir:
        workdir = workdir.replace("@ROOT@", str(safe.project.root))
    target = "a.txt" if workdir is None else "b.txt"
    drive(safe, [call(safe, "a", f"rm {target}", workdir=workdir)])
    assert answered(safe)["a"]["decision"] == decision


def test_a_relative_delete_after_cd_is_refused_though_resources_lose_the_cd(safe):
    drive(safe, [call(safe, "a", "cd sub && rm a.txt", resources=("rm a.txt",))])
    body = answered(safe)["a"]
    assert body["decision"] == "reject" and "cd" in body["message"]
    assert held(safe) == []  # a plain refusal


def test_without_the_message_relative_deletes_are_refused_and_the_rest_is_judged(safe):
    absolute = f"rm {safe.project.root}/a.txt"
    events = [asked(perm(rid, AUTO, resources=(cmd,)), str(safe.project.root))
              for rid, cmd in (("a", "rm a.txt"), ("b", absolute), ("c", "git push"))]
    events[0]["data"]["source"] = {"type": "tool", "messageID": "msg_gone", "id": "x"}  # the read fails
    drive(safe, events)
    got = answered(safe)
    assert got["a"]["decision"] == "reject" and "절대 경로" in got["a"]["message"]
    assert got["b"] == {"decision": "once"}
    [item] = held(safe)
    assert item["command"] == "git push" and item["cwd_exact"] is False


def test_every_resource_is_judged(safe):
    drive(safe, [asked(perm("a", AUTO, resources=("echo x", "git push origin main")), str(safe.project.root))])
    assert answered(safe)["a"]["decision"] == "reject" and held(safe)


def test_reading_env_and_writing_settings_is_refused(safe):
    d = str(safe.project.root)
    drive(safe, [asked(perm("a", AUTO, action="read", resources=(".env",)), d),
                 asked(perm("b", "ses_y1", action="read", resources=(".env",)), d),
                 asked(perm("c", AUTO, action="edit", resources=(".herdr-flow/config.yaml",)), d),
                 asked(perm("d", AUTO, action="edit", resources=("src/herdr_ctl/x.py",)), d),
                 call(safe, "e", "cat .env")])
    got = answered(safe)
    assert [got[k]["decision"] for k in "abcde"] == ["reject", "reject", "reject", "once", "reject"]
    assert "`.env`" in got["a"]["message"] and held(safe) == []


def test_an_unknown_action_is_refused_for_auto_and_left_for_edit(safe):
    d = str(safe.project.root)
    drive(safe, [asked(perm("a", AUTO, action="webfetch", resources=("http://x",)), d),
                 asked(perm("b", "ses_y1", action="webfetch", resources=("http://x",)), d)])
    got = answered(safe)
    assert set(got) == {"a"} and got["a"]["decision"] == "reject" and "webfetch" in got["a"]["message"]


def test_a_push_the_user_asked_for_passes_and_closes_its_hold(safe, monkeypatch):
    from herdr_ctl import explicit
    monkeypatch.setattr(explicit, "latest", lambda *a: None)
    drive(safe, [call(safe, "a", "git push")])
    assert held(safe)[0]["state"] == "open"
    monkeypatch.setattr(explicit, "latest", lambda *a: "push해줘")
    safe.sessions.clear()
    drive(safe, [call(safe, "b", "git push")])
    assert answered(safe)["b"] == {"decision": "once"}
    assert held(safe)[0]["state"] != "open"


def test_a_judgement_that_breaks_refuses_an_auto_agent_and_leaves_an_edit_agent(safe, monkeypatch):
    from herdr_ctl import safety

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(safety, "judge", boom)
    drive(safe, [call(safe, "a", "git push"), call(safe, "b", "git push", sid="ses_y1")])
    assert answered(safe) == {"a": {"decision": "reject", "message": oc2bridge.MSG_UNJUDGED}}


def test_a_slow_judgement_does_not_hold_up_others_and_is_answered_once(safe, monkeypatch):
    gate = threading.Event()
    real = safe.bridge._tool_input

    def slow(props):
        if props["id"] == "per_a":
            gate.wait(WAIT_S * 2)  # longer than the wait for b: a must still be held then
        return real(props)
    monkeypatch.setattr(safe.bridge, "_tool_input", slow)
    a, b = call(safe, "a", "git push"), call(safe, "b", "echo hi")
    cfg = safe.bridge.load()
    for event in (a, a, b):
        safe.bridge.feed(event, cfg)
    wait_until(lambda: "b" in answered(safe))
    assert set(answered(safe)) == {"b"}
    gate.set()
    for t in safe.bridge.threads:
        t.join(WAIT_S)
    safe.bridge.feed(a, cfg)
    assert [p for _, p, _ in replies(safe)].count("ses_y2/permission/per_a/reply") == 1
    assert len(held(safe)) == 1 and held(safe)[0]["count"] == 1


def test_a_screen_answer_during_the_judgement_records_nothing(safe, monkeypatch):
    gate, real = threading.Event(), safe.bridge._tool_input

    def slow(props):
        gate.wait(WAIT_S)
        return real(props)
    monkeypatch.setattr(safe.bridge, "_tool_input", slow)
    safe.bridge.feed(call(safe, "a", "git push"), safe.bridge.load())
    safe.bridge.feed({"type": "permission.replied", "data": {"requestID": "per_a"}})
    gate.set()
    safe.bridge.threads[-1].join(WAIT_S)
    assert replies(safe) == [] and held(safe) == []


def test_requests_left_open_are_judged_on_connect_in_mode_off(safe):
    item = call(safe, "a", "git push")["data"]
    safe.pending["permission"][AUTO] = [item]
    drive(safe, [])
    assert answered(safe)["a"]["decision"] == "reject"


# ------------------------------------------------------------- the bridge's own life (R1-6)
def test_three_failed_connections_are_told_once_and_again_after_a_recovery(safe, monkeypatch):
    told = lambda: sum("연결하지 못합니다" in str(n) for n in safe.ctx.h.notifications)
    real = oc2bridge.Bridge.stream

    def refused(svc, cfg):
        raise oc2.OcError("이벤트 스트림에 연결하지 못했습니다")
    monkeypatch.setattr(safe.bridge, "stream", refused)
    safe.bridge.run(max_rounds=2)
    assert told() == 0
    safe.bridge.run(max_rounds=4)
    assert told() == 1
    monkeypatch.setattr(safe.bridge, "stream", real.__get__(safe.bridge))
    safe.script = [[]] * (safe.connections + 1)
    safe.bridge.run(max_rounds=1)  # connects: the count starts again
    assert safe.bridge.failures == 0
    monkeypatch.setattr(oc2, "read_service", lambda: None)  # no service at all counts too
    safe.bridge.run(max_rounds=3)
    assert told() == 2


def test_a_replaced_bridge_starts_the_new_one_after_releasing_its_lock(env, monkeypatch):
    spawned = []

    def spawn(project):
        with open(oc2bridge.lock_path(project), "a") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # would raise while the old one holds it
        spawned.append(project)
    monkeypatch.setattr(oc2bridge, "installed_version", lambda: "99.0.0")
    monkeypatch.setattr(oc2bridge, "_spawn_bridge", spawn)
    monkeypatch.setattr(signal, "signal", lambda *a: None)  # run_bridge installs a SIGTERM handler
    assert oc2bridge.run_bridge(env.project) == 0 and len(spawned) == 1
    # the replacement still sees "99.0.0" as newer (it runs from an older copy): it keeps running instead of looping
    monkeypatch.setattr(oc2bridge.Bridge, "stream", lambda self, svc, cfg: self.stop.set())
    assert oc2bridge.run_bridge(env.project) == 0 and len(spawned) == 1


def test_a_bridge_that_does_not_come_up_is_told_once(safe, monkeypatch):
    class Dead:
        def poll(self):
            return 1
    monkeypatch.setattr(oc2bridge, "_spawn_bridge", lambda project: Dead())
    monkeypatch.setattr(oc2bridge, "wanted", lambda project, cfg: True)
    told = lambda: sum("bridge를 시작하지 못했습니다" in str(n) for n in safe.ctx.h.notifications)
    assert oc2bridge.ensure_or_alert(safe.ctx) and oc2bridge.ensure_or_alert(safe.ctx)
    assert told() == 1
    monkeypatch.setattr(oc2bridge, "_spawn_bridge", lambda project: None)
    assert oc2bridge.ensure_or_alert(safe.ctx) is None
    monkeypatch.setattr(oc2bridge, "_spawn_bridge", lambda project: Dead())
    assert oc2bridge.ensure_or_alert(safe.ctx) and told() == 2


def test_a_newer_hctrl_is_noticed_while_the_stream_stays_open(env, monkeypatch):
    monkeypatch.setattr(oc2bridge, "VERSION_CHECK_S", 0.0)
    env.script = [[0.3, {"type": "server.heartbeat", "data": {}}, 90]]  # the connection stays open
    seen = iter([oc2bridge._own_version()])
    monkeypatch.setattr(oc2bridge, "installed_version", lambda: next(seen, "99.0.0"))
    started = time.monotonic()
    env.bridge.run(max_rounds=3)
    assert env.bridge.replaced_by == "99.0.0" and time.monotonic() - started < 60  # well before the stream's own end


def test_an_ask_agents_requests_are_the_users(safe):
    cfg = safe.bridge.load()
    cfg.member("y1").permission = "ask"
    safe.bridge.load = lambda: cfg
    drive(safe, [call(safe, "a", "git push", sid="ses_y1"), asked(perm("b", "ses_y1", action="read", resources=(".env",)))])
    assert replies(safe) == [] and held(safe) == [] and safe.hook.seen == []


def test_an_edit_agents_protected_edits_are_refused_and_the_rest_approved(safe):
    d = str(safe.project.root)
    drive(safe, [asked(perm("a", "ses_y1", action="edit", resources=(".herdr-flow/config.yaml",)), d),
                 asked(perm("b", "ses_y1", action="edit", resources=("src/herdr_ctl/x.py",)), d)])
    got = answered(safe)  # its session allows every other edit: nobody else would be asked about `b`
    assert got["a"]["decision"] == "reject" and got["b"] == {"decision": "once"}


def test_a_subagents_requests_are_judged_as_its_parents(safe):
    safe.sessions.update({"ses_child": {"parentID": "ses_grand"}, "ses_grand": {"parentID": AUTO},
                          "ses_other": {}, "ses_otherchild": {"parentID": "ses_other"}})
    drive(safe, [call(safe, "a", "git push", sid="ses_child"), call(safe, "b", "git push", sid="ses_otherchild"),
                 call(safe, "c", "git push", sid="ses_unknown")])
    assert set(answered(safe)) == {"a"} and held(safe)[0]["agent"] == "y2"
    assert safe.bridge.roots == {"ses_child": AUTO, "ses_grand": AUTO, "ses_otherchild": "ses_other",
                                 "ses_other": "ses_other"}


def test_a_subagents_open_request_is_found_on_connect(safe):
    safe.sessions["ses_child"] = {"parentID": AUTO}
    safe.folder_pending = [call(safe, "a", "git push", sid="ses_child")["data"]]
    drive(safe, [])
    assert answered(safe)["a"]["decision"] == "reject" and len(held(safe)) == 1


def test_a_reply_that_could_not_be_sent_is_sent_again_while_connected(safe, monkeypatch):
    monkeypatch.setattr(oc2bridge, "PENDING_RETRY_S", 0.0)
    item = call(safe, "a", "git push")
    real, failing = safe.bridge.svc.request, [True, True]  # the reply and its one retry

    def request(method, path, *a, **k):
        if path.endswith("/reply") and failing:
            failing.pop()
            # still open in the service (it was not there when connecting)
            safe.pending["permission"][AUTO] = [item["data"]]
            raise oc2.OcError("down")
        return real(method, path, *a, **k)
    monkeypatch.setattr(safe.bridge.svc, "request", request)
    # heartbeats keep the connection going until the reply sent again arrives
    safe.script = [[]] * safe.connections + [[item, lambda: replies(safe)]]
    safe.bridge.stream(safe.bridge.svc, safe.bridge.load())
    for t in list(safe.bridge.threads):
        t.join(WAIT_S)
    assert not failing and [p for _, p, _ in replies(safe)] == ["ses_y2/permission/per_a/reply"]
    [entry] = held(safe)
    assert entry["count"] == 2  # judged again: the same entry, no second notice
    assert sum(f"보류 {entry['id']}" in str(n) for n in safe.ctx.h.notifications) == 1


@pytest.mark.parametrize("outcome", ["left", "broken", "refused"])
def test_a_screen_answer_leaves_nothing_behind(safe, monkeypatch, outcome):
    gate = threading.Event()

    def judge(*a, **k):
        gate.wait(WAIT_S)
        if outcome == "broken":
            raise RuntimeError("x")
        return None if outcome == "left" else {"decision": "reject"}
    monkeypatch.setattr(safe.bridge, "_judge", judge)
    safe.bridge.feed(call(safe, "a", "git push", sid="ses_w1"), safe.bridge.load())
    safe.bridge.feed({"type": "permission.replied", "data": {"requestID": "per_a"}})
    gate.set()
    safe.bridge.threads[-1].join(WAIT_S)
    assert not safe.bridge.cancelled and not safe.bridge.judging and replies(safe) == [] and safe.hook.seen == []


# ------------------------------------------- the orchestrator's requests (R2, §3.4.8)
ORCH = "ses_orch"


def with_orchestrator(env, permission="readonly", mode="off"):
    """`safe` with an opencode orchestrator (session ORCH) on tab X."""
    text = CFG.replace("@MODE@", mode).replace(
        "orchestrator: { kind: claude, model: opus }",
        "orchestrator: { kind: opencode, model: zai/glm-4.7, permission: %s }" % permission)
    env.project.config_path.write_text(textwrap.dedent(text))
    env.ctx = make_ctx(env.project, env.ctx.h)
    ua.sync_baseline(env.ctx, env.ctx.cfg.tab("X"))
    update_sessions(env.project, lambda r: r.update({"x-orch": {"agent": "opencode", "id": ORCH}}))
    return env


@pytest.mark.parametrize("mode", ["off", "approve"])
def test_a_readonly_orchestrator_reads_and_is_told_how_to_do_the_rest(safe, mode):
    env = with_orchestrator(safe, mode=mode)
    handoff = env.project.handoff_dir / "x-orch.md"
    reads = ["ls 2>/dev/null", "cat .env.example", "sed -n 1,5p a.txt", "cd sub && git status", "git diff | head -50",
             "hctrl wait r1; cat a.txt", 'echo "---"; git log --oneline -3 2>&1 | head',
             'hctrl send w1 "fix a.txt; do not git push > x\nrm -rf build" --detach',
             "hctrl send w1 \"$(cat <<'EOF'\npush, rm -rf . and .env\nEOF\n)\" --detach"]
    others = ["touch f", "ls > f", "git log --output=f", "sed -i s/a/b/ a.txt", "find . -delete", "git -C /tmp log",
              "python3 -c pass", "hctrl status && touch f", "npm test", "FOO=1 hctrl status"]
    drive(env, [call(env, f"r{i}", c, sid=ORCH) for i, c in enumerate(reads)]
          + [call(env, f"o{i}", c, sid=ORCH) for i, c in enumerate(others)])
    got = answered(env)
    assert {c: got[f"r{i}"] for i, c in enumerate(reads)} == {c: {"decision": "once"} for c in reads}
    for i, c in enumerate(others):
        assert got[f"o{i}"]["decision"] == "reject" and "[hctrl" in got[f"o{i}"]["message"], c
    assert "hctrl send" in got["o0"]["message"] and "permission: ask" in got["o0"]["message"]
    assert held(env, "X") == [] and env.hook.seen == [] and not handoff.exists()


def test_a_readonly_orchestrators_dangerous_and_protected_calls_are_refused_not_held(safe):
    env = with_orchestrator(safe)
    commands = {"a": "git push", "b": "rm -rf .git", "c": "cat .env", "d": "herdr pane list",
                "e": "echo x > .herdr-flow/config.yaml", "f": 'hctrl send w1 "see $(git push)"'}
    drive(env, [call(env, k, c, sid=ORCH) for k, c in commands.items()])
    got = answered(env)
    assert all(got[k]["decision"] == "reject" for k in commands), got
    assert "작업 agent에게" in got["a"]["message"] and "`.env`" in got["c"]["message"]
    assert held(env, "X") == [] and not any("보류" in str(n) for n in env.ctx.h.notifications)


def test_the_same_refused_command_is_answered_every_time(safe):
    env = with_orchestrator(safe)
    drive(env, [call(env, f"a{i}", "touch f", sid=ORCH) for i in range(5)])
    assert [b["decision"] for b in answered(env).values()] == ["reject"] * 5


@pytest.mark.parametrize("permission", ["readonly", "auto"])
def test_auto_on_alone_waits_for_the_user_and_mixed_is_refused(safe, permission):
    env = with_orchestrator(safe, permission, mode="approve" if permission == "readonly" else "off")
    drive(env, [call(env, "a", "hctrl auto on approve --for 1h", sid=ORCH),
                call(env, "b", "hctrl auto on; touch f", sid=ORCH, resources=("hctrl auto on", "touch f")),
                call(env, "c", "hctrl status && hctrl auto on", sid=ORCH),
                call(env, "d", "hctrl auto on > f", sid=ORCH)])
    got = answered(env)
    assert set(got) == set("bcd") and env.hook.seen == []  # `a` stays on the screen, also in approve mode
    assert all(got[k] == {"decision": "reject", "message": oc2bridge.MSG_AUTO_ALONE} for k in "bcd")


def test_every_other_action_of_a_readonly_orchestrator_is_refused_but_reads_and_its_handoff(safe):
    env = with_orchestrator(safe, mode="approve")

    def req(rid, action, *resources):
        return asked(perm(rid, ORCH, action=action, resources=resources), str(env.project.root))
    handoff = str(env.project.handoff_dir / "x-orch.md")
    drive(env, [req("h1", "edit", ".herdr-flow/handoff/x-orch.md"), req("h2", "edit", handoff),
                req("r1", "read", "a.txt"), req("r2", "read", ".env.example"),
                req("e1", "edit", "a.txt"), req("e2", "edit", ".herdr-flow/handoff/w1.md"),
                req("e3", "edit", ".herdr-flow/handoff/x-orch.md", "a.txt"),
                req("x1", "read", ".env"), req("w1", "webfetch", "https://example.com"), req("w2", "websearch"),
                req("s1", "skill", "s"), req("d1", "external_directory", "/etc/*"), req("l1", "doom_loop", "shell")])
    got = {k: v["decision"] for k, v in answered(env).items()}
    assert got == {**dict.fromkeys(("h1", "h2", "r1", "r2"), "once"),
                   **dict.fromkeys(("e1", "e2", "e3", "x1", "w1", "w2", "s1", "d1", "l1"), "reject")}
    assert env.hook.seen == [] and held(env, "X") == []


def test_an_ask_orchestrators_requests_are_all_the_users(safe):
    env = with_orchestrator(safe, "ask", mode="approve")
    drive(env, [call(env, "a", "git push", sid=ORCH), call(env, "b", "ls", sid=ORCH), created(form("q", sid=ORCH))])
    assert replies(env) == [] and env.hook.seen == []
    assert ORCH not in oc2bridge.session_map(env.project, env.bridge.load())


@pytest.mark.parametrize("permission", ["edit", "auto"])
def test_other_orchestrators_are_refused_dangerous_calls(safe, permission):
    env = with_orchestrator(safe, permission, mode="approve" if permission == "edit" else "off")
    drive(env, [call(env, "a", "git push", sid=ORCH), call(env, "b", "git log --grep=push", sid=ORCH)])
    got = answered(env)
    assert got["a"]["decision"] == "reject" and "작업 agent에게" in got["a"]["message"]
    assert got.get("b") == ({"decision": "once"} if permission == "auto" else None)  # edit: left on the screen
    assert env.hook.seen == [] and held(env, "X") == []


def test_an_orchestrator_without_workers_holds_like_a_work_agent(safe):
    text = CFG.replace("@MODE@", "off") + "  Z:\n    orchestrator: { kind: opencode, model: zai/glm-4.7 }\n    agents: {}\n"
    safe.project.config_path.write_text(textwrap.dedent(text))
    safe.ctx = make_ctx(safe.project, safe.ctx.h)
    name = safe.ctx.cfg.tab("Z").orchestrator.name
    update_sessions(safe.project, lambda r: r.update({name: {"agent": "opencode", "id": "ses_z"}}))
    drive(safe, [call(safe, "a", "git push", sid="ses_z"), call(safe, "b", "git status", sid="ses_z"),
                 call(safe, "c", "touch f", sid="ses_z")])
    got = answered(safe)
    assert got["a"]["decision"] == "reject" and "h0001" in got["a"]["message"] and held(safe, "Z")
    assert got["b"] == {"decision": "once"} and got["c"]["message"] == oc2bridge.MSG_READONLY


def test_an_orchestrators_subagent_and_open_requests_are_judged_as_its_own(safe):
    env = with_orchestrator(safe)
    env.sessions["ses_child"] = {"id": "ses_child", "parentID": ORCH}
    env.pending["permission"][ORCH] = [call(env, "p", "touch f", sid=ORCH)["data"]]
    env.folder_pending = [call(env, "c", "git status", sid="ses_child")["data"]]
    drive(env, [])
    got = answered(env)
    assert got["p"]["decision"] == "reject" and got["c"] == {"decision": "once"}


def test_a_failed_judgement_never_leaves_a_readonly_orchestrator_waiting(safe, monkeypatch):
    env = with_orchestrator(safe)
    monkeypatch.setattr(env.bridge, "_judge", lambda *a: 1 / 0)
    drive(env, [call(env, "a", "ls", sid=ORCH)])
    assert answered(env)["a"] == {"decision": "reject", "message": oc2bridge.MSG_UNJUDGED}


def test_a_release_that_loads_env_is_judged_as_one_line(safe, monkeypatch):
    """2.x asks per part (`. ./.env`, `yarn release-it`): the part alone would read as a plain read of `.env`."""
    command = "set -a && . ./.env && set +a && yarn release-it --ci"
    parts = (". ./.env", "yarn release-it --ci")
    monkeypatch.setattr(explicit, "latest", lambda *a: None)
    drive(safe, [call(safe, "a", command, resources=parts), call(safe, "c", "cat .env", resources=("cat .env",))])
    assert "[hctrl 보류]" in answered(safe)["a"]["message"]
    assert "`.env`는 읽지 않습니다" in answered(safe)["c"]["message"]
    assert [i["command"] for i in held(safe)] == [command]
    monkeypatch.setattr(explicit, "latest", lambda *a: "release 진행해줘")
    safe.sessions.clear()
    drive(safe, [call(safe, "b", command, resources=parts)])
    assert answered(safe)["b"] == {"decision": "once"} and held(safe)[0]["state"] != "open"


# ------------------------------- the third rules reach opencode workers (docs/hctrl_nonstop.md §3.6, hold-rules-v3)
BYPASS = "ses_y3"  # bypass permission, the same tab Y
RELEASE = 'yarn release-it minor --ci 2>&1 | tail -60; echo "EXIT=${PIPESTATUS[0]}"'


def test_bypass_is_accepted_for_an_opencode_worker():
    from herdr_ctl.config import check_data
    data = {"session": "s", "tabs": {"T": {"orchestrator": "none",
                                           "agents": {"a": {"kind": "opencode", "permission": "bypass"}}}}}
    cfg, problems = check_data(data)
    assert not [p for p in problems if getattr(p, "level", "error") == "error"], problems
    assert cfg.member("a").permission == "bypass"


@pytest.mark.parametrize("command", [RELEASE, "git push origin main", "npm publish", "git push origin main 2>&1; echo \"push-exit=$?\"",
                                     'git branch --show-current && git log --oneline -1 && ' + RELEASE])
def test_a_bypass_worker_pushes_and_releases_without_a_hold(safe, command):
    drive(safe, [call(safe, "a", command, sid=BYPASS)])
    assert answered(safe)["a"] == {"decision": "once"} and held(safe) == []


@pytest.mark.parametrize("command", ["git push -f origin main", "git push origin --delete v2.37.0", "gh release delete v2.37.0 --yes",
                                     "git reset --hard HEAD~1", "git clean -fd", "git push origin $BRANCH"])
def test_what_cannot_be_undone_is_held_for_a_bypass_worker_too(safe, command):
    drive(safe, [call(safe, "a", command, sid=BYPASS)])
    body = answered(safe)["a"]
    assert body["decision"] == "reject" and "[hctrl 보류]" in body["message"]
    [item] = held(safe)
    assert (item["agent"], item["command"]) == ("y3", command)


def test_one_answer_lets_an_auto_workers_release_run_and_opens_two_hours_in_the_tab(safe, monkeypatch):
    from types import SimpleNamespace

    from herdr_ctl import relayhold
    started = []
    monkeypatch.setattr(relayhold, "subprocess", SimpleNamespace(Popen=lambda argv, **kw: started.append(argv[-1]), DEVNULL=None))
    drive(safe, [call(safe, "a", RELEASE), call(safe, "b", "git push origin main")])
    assert {k: v["decision"] for k, v in answered(safe).items()} == {"a": "reject", "b": "reject"}
    by_command = {i["command"]: i for i in held(safe)}  # judged at the same time: the ids come in any order
    rel, push = by_command[RELEASE], by_command["git push origin main"]
    assert rel["category"] == "deploy" and push["category"] == "push"
    got = relayhold.take(safe.ctx, "Y", f"{rel['id']} 실행")[0]  # one answer: no second confirmation
    assert "시작했습니다" in got and len(started) == 1
    safe.replies.clear()
    drive(safe, [call(safe, "c", "git push origin main"), call(safe, "d", "npm publish"),  # a deployment allows a push
                 call(safe, "e", "git push -f origin main"), call(safe, "f", "gh release delete v1 --yes")])
    got = answered(safe)
    assert got["c"] == {"decision": "once"} and got["d"] == {"decision": "once"}
    assert got["e"]["decision"] == "reject" and got["f"]["decision"] == "reject"
    safe.replies.clear()
    import time
    real = time.time
    monkeypatch.setattr(explicit.time, "time", lambda: real() + explicit.GRANT_S + 5)
    drive(safe, [call(safe, "g", "npm publish")])
    assert answered(safe)["g"]["decision"] == "reject"


def test_a_push_answer_of_an_auto_worker_does_not_open_deployments(safe, monkeypatch):
    from types import SimpleNamespace

    from herdr_ctl import relayhold
    started = []
    monkeypatch.setattr(relayhold, "subprocess", SimpleNamespace(Popen=lambda argv, **kw: started.append(argv[-1]), DEVNULL=None))
    drive(safe, [call(safe, "a", "git push origin main")])
    [item] = held(safe)
    assert "시작했습니다" in relayhold.take(safe.ctx, "Y", f"{item['id']} 실행")[0]
    safe.replies.clear()
    drive(safe, [call(safe, "b", "git push origin main"), call(safe, "c", "npm publish")])
    assert answered(safe)["b"]["decision"] == "once" and answered(safe)["c"]["decision"] == "reject"
