"""opencode 2.x basic mode (oc2.py): a fake local service stands in for `opencode service`."""
import json
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from herdr_ctl import config as config_mod
from herdr_ctl import oc2
from herdr_ctl import ocadapter
from herdr_ctl import up as up_mod
from herdr_ctl.config import agent_args, check_data
from herdr_ctl.watch import restart
from conftest import SAMPLE, make_ctx, make_project

PASSWORD = "s3cret"


class FakeService:
    """The parts of the 2.x HTTP API hctrl uses; records every request."""

    def __init__(self):
        self.requests: list[tuple[str, str, object]] = []
        self.sessions: dict[str, dict] = {}
        self.entries: dict[str, dict] = {}
        self.fail_agents = set()  # agent names the session API refuses (400)
        self.agents = [{"id": "build", "mode": "primary", "hidden": False}, {"id": "title", "mode": "primary", "hidden": True},
                       {"id": "plan", "mode": "primary", "hidden": False}, {"id": "general", "mode": "subagent", "hidden": False}]
        svc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj=None):
                body = b"" if obj is None else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self):
                import base64
                auth = self.headers.get("Authorization", "")
                if auth != "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode():
                    return self._send(401, {"_tag": "UnauthorizedError", "message": "no"})
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                path = self.path.split("?")[0]
                svc.requests.append((self.command, self.path, body))
                m = re.fullmatch(r"/api/session/([^/]+)", path)
                if (self.command, path) == ("GET", "/api/info"):
                    return self._send(200, {})
                if (self.command, path) == ("POST", "/api/session"):
                    if body.get("agent") in svc.fail_agents:
                        return self._send(400, {"_tag": "InvalidRequestError", "message": "unknown agent"})
                    sid = f"ses_fake{len(svc.sessions) + 1:04d}"
                    svc.sessions[sid] = body
                    return self._send(200, {"data": {"id": sid, **body}})
                if m and self.command == "GET":
                    return self._send(200, {"data": {"id": m[1]}}) if m[1] in svc.sessions else \
                        self._send(404, {"_tag": "SessionNotFoundError", "message": "no such session"})
                if m and self.command == "PATCH":
                    svc.sessions[m[1]]["permissions"] = body["permissions"]
                    return self._send(204)
                m = re.fullmatch(r"/api/experimental/session/([^/]+)/instructions/entries/([^/]+)", path)
                if m and self.command == "PUT":
                    svc.entries.setdefault(m[1], {})[m[2]] = body["value"]
                    return self._send(204)
                if re.fullmatch(r"/api/session/[^/]+/(agent|model)", path) and self.command == "POST":
                    return self._send(204)
                if (self.command, path) == ("GET", "/api/agent"):
                    return self._send(200, {"location": {}, "data": svc.agents})
                return self._send(404, {"_tag": "NotFound", "message": path})

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def write_service_json(self, state_home: Path):
        d = state_home / "opencode"
        d.mkdir(parents=True, exist_ok=True)
        (d / "service.json").write_text(json.dumps({"url": self.url, "password": PASSWORD, "pid": 1, "version": "2.4.3"}))

    def calls(self, method, prefix=""):
        return [(p, b) for m, p, b in self.requests if m == method and p.startswith(prefix)]


@pytest.fixture
def svc(tmp_path, monkeypatch):
    s = FakeService()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    s.write_service_json(tmp_path / "xdg-state")
    yield s
    s.httpd.shutdown()


def _member(**kw):
    cfg, _ = check_data({"session": "s", "tabs": {"T": {"orchestrator": {"kind": "claude"}, "agents": {
        "a": {"kind": "opencode", **kw}}}}}, which=lambda k: "/bin/x")
    return cfg.member("a")


# ------------------------------------------------------------------ service
def test_current_service_uses_basic_auth_and_service_json(svc):
    s = oc2.current_service()
    assert s is not None and s.url == svc.url
    assert oc2.Service(svc.url, "wrong").alive() is False


def test_ensure_service_reuses_a_running_service(svc):
    ran = []
    got = oc2.ensure_service(binary="/bin/opencode", run=lambda *a, **k: ran.append(a))
    assert got.url == svc.url and ran == []


def test_ensure_service_starts_one_and_never_stops_it(svc, tmp_path):
    (tmp_path / "xdg-state" / "opencode" / "service.json").unlink()  # nothing running
    cmds = []

    class R:
        returncode, stdout, stderr = 0, svc.url, ""

    def run(cmd, **kw):
        cmds.append(cmd)
        svc.write_service_json(tmp_path / "xdg-state")  # `service start` leaves service.json behind
        return R()
    assert oc2.ensure_service(binary="/bin/opencode", run=run).url == svc.url
    assert cmds == [["/bin/opencode", "service", "start"]]


def test_ensure_service_recovers_a_stale_service_json(svc, tmp_path):
    (tmp_path / "xdg-state" / "opencode" / "service.json").write_text(
        json.dumps({"url": "http://127.0.0.1:9", "password": "x"}))  # nothing listens there
    cmds = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    def run(cmd, **kw):
        cmds.append(cmd)
        svc.write_service_json(tmp_path / "xdg-state")
        return R()
    assert oc2.ensure_service(binary="/bin/opencode", run=run).url == svc.url and len(cmds) == 1


def test_ensure_service_reports_failure_clearly(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "none"))

    class R:
        returncode, stdout, stderr = 1, "", "port 49374 in use\n"
    with pytest.raises(oc2.OcError, match="시작하지 못했습니다.*port 49374 in use"):
        oc2.ensure_service(binary="/bin/opencode", run=lambda *a, **k: R())
    monkeypatch.setattr(oc2.shutil, "which", lambda n: None)
    with pytest.raises(oc2.OcError, match="PATH"):
        oc2.ensure_service()


def test_ensure_service_that_never_answers(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "none"))
    monkeypatch.setattr(oc2, "SERVICE_READY_WAIT_S", 0.0)

    class R:
        returncode, stdout, stderr = 0, "", ""
    with pytest.raises(oc2.OcError, match="응답하지 않습니다"):
        oc2.ensure_service(binary="/bin/opencode", run=lambda *a, **k: R(), sleep=lambda s: None)


# ------------------------------------------------------------------ mapping
PROTECTED = [{"action": a, "resource": r, "effect": e} for a, r, e in oc2.PROTECTED_DEFAULTS]


def _rules(**kw):
    return oc2.permissions_for(_member(**kw))


def test_permission_mapping_per_value():
    ask = [{"action": "shell", "resource": "*", "effect": "ask"}, {"action": "edit", "resource": "*", "effect": "ask"}]
    assert _rules(permission="ask") == ask
    # edit: settings and state are asked about too (and refused by the bridge)
    protected = [{"action": "edit", "resource": p, "effect": "ask"}
                 for p in ("*.herdr-flow/config.yaml", "*.claude/settings*", "*herdr_ctl/*")]
    assert _rules(permission="edit") == [{"action": "edit", "resource": "*", "effect": "allow"},
                                         {"action": "shell", "resource": "*", "effect": "ask"}, *protected]
    assert _rules(permission="readonly") == [{"action": "edit", "resource": "*", "effect": "ask"},
                                             {"action": "shell", "resource": "*", "effect": "ask"},
                                             {"action": "shell", "resource": "hctrl *", "effect": "allow"}]
    for p in ("auto", "bypass"):  # `*` allow (never --auto), with the 2.x defaults it would override put back
        rules = _rules(permission=p)
        assert rules[:1 + len(PROTECTED)] == [{"action": "*", "resource": "*", "effect": "allow"}] + PROTECTED
        asks = rules[1 + len(PROTECTED):]  # then the dangerous calls of a work agent ask (the bridge answers)
        assert asks and all(r["effect"] == "ask" for r in asks)
        assert {"*push*", "*rm *", "*.env*", "*npm*publish*"} <= {r["resource"] for r in asks if r["action"] == "shell"}
        assert "*.herdr-flow/config.yaml" in {r["resource"] for r in asks if r["action"] == "edit"}
    assert {"action": "read", "resource": "*.env", "effect": "ask"} in PROTECTED


def effect(rules, action, resource):
    """What 2.x does with `resource`: the last rule that matches (`*` is anything, newlines too; a trailing ` *` may
    also be nothing: measured 2.4.3)."""
    found = None
    for r in rules:
        rx = re.escape(r["resource"]).replace(r"\*", ".*")
        if r["resource"].endswith(" *"):
            rx = rx[:-len(r"\ .*")] + "( .*)?"
        if r["action"] in (action, "*") and re.fullmatch(rx, resource, re.DOTALL):
            found = r["effect"]
    return found


def _orch(permission="readonly", **kw):
    from dataclasses import replace
    return replace(_member(permission=permission, **kw), type="orch", name="x-orch")


def _ctx(tmp_path):
    from types import SimpleNamespace
    return SimpleNamespace(project=SimpleNamespace(secure_dir=tmp_path / "secure",
                                                   handoff_dir=tmp_path / "proj" / ".herdr-flow" / "handoff"))


def test_a_readonly_orchestrators_rules_in_order(tmp_path):
    rules = oc2.permissions_for(_orch(), _ctx(tmp_path), str(tmp_path / "proj"))
    order = [(r["action"], r["resource"], r["effect"]) for r in rules]

    def at(action, resource, eff):
        return order.index((action, resource, eff))

    assert order[:2] == [("edit", "*", "ask"), ("shell", "*", "ask")]
    assert (at("shell", "git status", "allow") < at("shell", "*>*", "ask") < at("shell", "hctrl *", "allow")
            < at("shell", "hctrl auto on *", "ask"))
    assert order[-len(oc2.ASK_PATTERNS):] == [("shell", p, "ask") for p in oc2.ASK_PATTERNS]
    handoff = tmp_path / "proj" / ".herdr-flow" / "handoff" / "x-orch.md"
    assert [r for a, r, e in order if a == "edit" and e == "allow"] == [".herdr-flow/handoff/x-orch.md", str(handoff)]
    assert effect(rules, "edit", ".herdr-flow/handoff/x-orch.md") == effect(rules, "edit", str(handoff)) == "allow"
    assert effect(rules, "edit", ".herdr-flow/handoff/other.md") == effect(rules, "edit", "a.txt") == "ask"
    # a worktree elsewhere: the service names the file by its absolute path
    away = oc2.permissions_for(_orch(), _ctx(tmp_path), str(tmp_path / "worktree"))
    assert [r["resource"] for r in away if r["action"] == "edit" and r["effect"] == "allow"] == [str(handoff)]


@pytest.mark.parametrize("command", [
    "ls", "ls -la src", "cat a.txt", "head -50", "git status", "git log --oneline -5", "git diff", "git branch -a",
    "git remote -v", "grep -rn x src", "find . -name '*.py'", "pwd", "tail -n1 a.txt", "hctrl", "hctrl status",
    'hctrl send w1 "push; rm -rf x > y\n.env --output" --detach', "hctrl task X --goal 'sed -i' --done 'git push'"])
def test_what_a_readonly_orchestrator_runs_without_asking(command):
    assert effect(oc2.permissions_for(_orch()), "shell", command) == "allow"


@pytest.mark.parametrize("command", [
    "ls > f", "ls >> f", "git log --output=f", "git diff --ext-diff", "find . -exec rm {} ;", "find . -delete",
    "find . -fprint f", "sort -o f s", "sed -n 'w f' a", "sed -i s/a/b/ a", "cat .env", "git -C . log",
    "git -c k=v log", "tail -f log", "rg --pre x y", "git push", "git branch -D x", "git remote add o u",
    "touch f", "FOO=1 hctrl status", "hctrl auto on", "hctrl auto on approve --for 1h", "herdr_ctl auto on"])
def test_what_a_readonly_orchestrator_is_asked_about(command):
    assert effect(oc2.permissions_for(_orch()), "shell", command) == "ask"


@pytest.mark.parametrize("permission", ["auto", "bypass", "edit"])
def test_other_orchestrators_ask_for_dangerous_and_protected_calls(permission):
    rules = oc2.permissions_for(_orch(permission))
    assert effect(rules, "shell", "git push") == effect(rules, "shell", "rm -rf x") == "ask"
    assert effect(rules, "edit", ".herdr-flow/config.yaml") == "ask" and effect(rules, "edit", "a.txt") == "allow"
    assert effect(rules, "shell", "hctrl auto on") == "ask"
    # an instruction that names a push is not one (auto/bypass need no bridge for it)
    if permission != "edit":
        assert effect(rules, "shell", 'hctrl send w1 "git push"') == effect(rules, "shell", "ls") == "allow"


def test_an_ask_orchestrators_rules_are_unchanged():
    assert oc2.permissions_for(_orch("ask")) == [*_rules(permission="ask"),
                                                 *({"action": "shell", "resource": p, "effect": "ask"}
                                                   for p in oc2.ASK_PATTERNS)]


def test_the_users_deploy_commands_and_state_folder_are_in_the_rules(tmp_path):
    from dataclasses import replace
    from types import SimpleNamespace
    ctx = SimpleNamespace(project=SimpleNamespace(secure_dir=tmp_path / "secure"))
    got = {(r["action"], r["resource"]) for r in oc2.permissions_for(replace(_member(permission="auto"), deploy=("make ship",)), ctx)}
    assert ("shell", "*make*ship*") in got and ("edit", f"{tmp_path}/secure/*") in got


def test_permission_default_follows_config_defaults():
    assert _rules() == _rules(permission="edit")  # work agent default (config.py)
    cfg, _ = check_data({"session": "s", "tabs": {"T": {"orchestrator": {"kind": "opencode"}, "agents": {}}}},
                        which=lambda k: "/bin/x")
    orch = cfg.member("T-orch") or next(m for m in cfg.tab("T").members if m.type == "orch")
    assert orch.permission == "readonly"
    rules = oc2.permissions_for(orch)
    assert rules[:2] == _rules(permission="readonly")[:2] and effect(rules, "shell", "hctrl status") == "allow"


def test_orchestrator_gets_the_auto_on_ask_rules_last():
    cfg, _ = check_data({"session": "s", "tabs": {"T": {"orchestrator": {"kind": "opencode", "permission": "bypass"},
                                                        "agents": {}}}}, which=lambda k: "/bin/x")
    orch = next(m for m in cfg.tab("T").members if m.type == "orch")
    rules = oc2.permissions_for(orch)
    tail = rules[-len(oc2.ASK_PATTERNS):]
    assert [r["resource"] for r in tail] == list(oc2.ASK_PATTERNS)
    assert all(r == {"action": "shell", "resource": r["resource"], "effect": "ask"} for r in tail)
    assert "hctrl auto on *" in oc2.ASK_PATTERNS  # after the `*` allow: the later, more specific rule wins


def test_model_object():
    assert oc2.model_object("zai/glm-4.7") == {"id": "glm-4.7", "providerID": "zai"}
    assert oc2.model_object("openrouter/anthropic/claude#high") == {"id": "anthropic/claude", "providerID": "openrouter",
                                                                    "variant": "high"}
    assert oc2.model_object("nomodel") is None and oc2.model_object(None) is None


def test_launch_args_never_pass_model_agent_or_auto():
    m = _member(model="zai/glm-4.7", primary_agent="plan", permission="auto", args=["--print-logs"])
    assert agent_args(m, opencode_v2=True) == ["--print-logs"]
    assert oc2.launch_args("ses_1", agent_args(m, opencode_v2=True)) == ["-s", "ses_1", "--print-logs"]
    assert agent_args(m)[:2] == ["-m", "zai/glm-4.7"] and "--auto" in agent_args(m)  # 1.x is unchanged


# ----------------------------------------------------------------- sessions
def test_create_session_body_and_brief(svc):
    m = _member(model="zai/glm-4.7", primary_agent="plan", permission="ask")
    sid = oc2.create_session(oc2.current_service(), m, "/work/dir", "hctrl a", "BRIEF TEXT")
    (path, body), = svc.calls("POST", "/api/session")
    assert body == {"title": "hctrl a", "location": {"directory": "/work/dir"}, "permissions": oc2.permissions_for(m),
                    "model": {"id": "glm-4.7", "providerID": "zai"}, "agent": "plan"}
    assert svc.entries[sid] == {"hctrl-brief": "BRIEF TEXT"}


def test_create_session_without_model_or_agent_sends_neither(svc):
    oc2.create_session(oc2.current_service(), _member(), "/d", "t", "b")
    body = svc.calls("POST", "/api/session")[0][1]
    assert "model" not in body and "agent" not in body


def test_unknown_primary_agent_falls_back_with_a_warning(svc):
    svc.fail_agents.add("ghost")
    warned = []
    sid = oc2.create_session(oc2.current_service(), _member(primary_agent="ghost"), "/d", "t", "b", warned.append)
    assert sid and "agent" not in svc.calls("POST", "/api/session")[-1][1] and "ghost" in warned[0]


def test_session_exists_and_sync(svc):
    s = oc2.current_service()
    m = _member(model="zai/glm-4.7", primary_agent="plan", permission="auto")
    sid = oc2.create_session(s, m, "/d", "t", "old")
    assert oc2.session_exists(s, sid) and not oc2.session_exists(s, "ses_gone")
    oc2.sync_session(s, sid, _member(permission="ask", model="zai/glm-4.5", primary_agent="build"), "new brief")
    assert svc.sessions[sid]["permissions"] == oc2.permissions_for(_member(permission="ask"))
    assert svc.entries[sid]["hctrl-brief"] == "new brief"
    assert [p for p, _ in svc.calls("POST", "/api/session/")] == [f"/api/session/{sid}/agent", f"/api/session/{sid}/model"]
    assert len(svc.calls("POST", "/api/session")) == 3  # create + agent + model: no second session


def test_sync_session_failure_is_a_warning_not_an_error(svc):
    warned = []
    oc2.sync_session(oc2.current_service(), "ses_gone", _member(), "b", warned.append)  # PATCH 404 (fake: KeyError -> 500)
    assert warned


def test_parse_agents_keeps_primary_visible_ones():
    items = [{"id": "build", "mode": "primary", "hidden": False}, {"id": "title", "mode": "primary", "hidden": True},
             {"id": "general", "mode": "subagent", "hidden": False}, {"id": "plan", "mode": "primary"}]
    assert oc2.parse_agents(items) == ["build", "plan"] and oc2.parse_agents({"data": items}) == ["build", "plan"]
    assert oc2.parse_agents({"nope": 1}) == [] and oc2.parse_agents(None) == []


def test_list_agents_uses_the_service_then_debug_agents(svc, tmp_path, monkeypatch):
    assert oc2.list_agents(str(tmp_path)) == ["build", "plan"]
    assert svc.calls("GET", "/api/agent")[0][0].startswith("/api/agent?location%5Bdirectory%5D=")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "no-service"))
    seen = []

    class R:
        stdout = json.dumps([{"id": "build", "mode": "primary", "hidden": False}, {"id": "summary", "mode": "primary", "hidden": True}])

    def run(cmd, **kw):
        seen.append((cmd, kw.get("timeout")))
        return R()
    assert oc2.list_agents(str(tmp_path), run=run) == ["build"]
    assert seen == [(["opencode", "debug", "agents"], 20.0)]
    assert oc2.list_agents(str(tmp_path), run=lambda *a, **k: (_ for _ in ()).throw(OSError())) == []


# ------------------------------------------------- start / restart through up
@pytest.fixture
def v2(tmp_path, monkeypatch, svc):
    monkeypatch.setattr(ocadapter, "is_v2", lambda project=None, run=None: True)
    monkeypatch.setattr(ocadapter, "opencode_major", lambda *a, **k: 2)
    p = make_project(tmp_path)
    ctx = make_ctx(p)
    return ctx


def _starts(ctx, name):
    return [c for c in ctx.h.calls if c[0] == "agent_start" and c[1] == name]


def test_up_starts_a_2x_agent_with_a_pre_made_session(v2, svc):
    from herdr_ctl.up import load_sessions, up
    up(v2, start_watch=False)
    (_, name, kind, pane, args), = _starts(v2, "x2")
    assert args == ("-s", "ses_fake0001")  # no -m / --agent / --auto
    body = svc.sessions["ses_fake0001"]
    assert body["title"] == "hctrl x2" and body["model"] == {"id": "claude-sonnet-5-5", "providerID": "anthropic"}
    assert body["location"] == {"directory": str(v2.state.member("x2")["cwd"])}
    assert body["permissions"] == oc2.permissions_for(v2.cfg.member("x2"), v2)  # the default `edit`
    brief = svc.entries["ses_fake0001"]["hctrl-brief"]
    assert "x2" in brief and "역할" in brief
    assert load_sessions(v2.project)["x2"]["id"] == "ses_fake0001"
    # nothing of the 1.x arming: no OPENCODE_CONFIG line in the pane, no first prompt, no plugin files
    assert not any("OPENCODE_CONFIG" in str(c) for c in v2.h.calls)
    assert v2.h.agents["x2"].prompts == []
    d = v2.project.secure_dir / "opencode"
    assert not list(d.glob("*.json")) and not list(d.glob("*-plugin.js"))  # only the bridge's own lock file lives here


def test_a_big_brief_becomes_a_pointer_to_a_file(v2, svc, monkeypatch, capsys):
    monkeypatch.setattr(oc2, "BRIEF_MAX_BYTES", 20)
    from herdr_ctl.up import up
    up(v2, start_watch=False)
    text = svc.entries["ses_fake0001"]["hctrl-brief"]
    path = Path(re.search(r"(/\S+\.md)", text).group(1))
    assert "먼저 이 파일을 읽고" in text and path.exists() and "x2" in path.read_text()
    assert "넘어 파일로" in capsys.readouterr().err


def test_restart_continues_the_same_session_and_brings_it_up_to_date(v2, svc, monkeypatch):
    from herdr_ctl.up import load_sessions, up
    from conftest import SAMPLE
    up(v2, start_watch=False)
    monkeypatch.setattr(up_mod, "live_session", lambda ctx, name: {"agent": "opencode", "id": "ses_fake0001", "at": 0}
                        if name == "x2" else None)
    v2.project.config_path.write_text(SAMPLE.replace('x2: { kind: opencode, model: anthropic/claude-sonnet-5-5,',
                                                      'x2: { kind: opencode, permission: ask, model: anthropic/claude-sonnet-5-5,'))
    c2 = make_ctx(v2.project, v2.h)
    c2.h.on_prompt["x2"] = lambda a, t: (c2.h.kill_agent(a.name) if t == "/exit" else None) or "idle"
    c2.h.on_prompt["x-orch"] = lambda a, t: "idle"
    c2.h.agents["x2"].status = "idle"
    msg = restart(c2, "x2", handoff=True, resume=True)
    assert "(대화 유지)" in msg
    assert len(svc.sessions) == 1  # no new session
    assert svc.sessions["ses_fake0001"]["permissions"] == oc2.permissions_for(c2.cfg.member("x2"), c2)
    assert _starts(c2, "x2")[-1][4] == ("-s", "ses_fake0001")
    assert load_sessions(c2.project)["x2"]["id"] == "ses_fake0001"


def test_resume_of_a_session_the_service_lost_starts_a_new_one(v2, svc):
    from herdr_ctl.up import load_sessions, resume_id, up
    up(v2, start_watch=False)
    m = v2.cfg.member("x2")
    assert resume_id(v2, m, {"agent": "opencode", "id": "ses_fake0001"}) == "ses_fake0001"
    assert resume_id(v2, m, {"agent": "opencode", "id": "ses_gone0000"}) is None


def test_fresh_restart_makes_a_new_session_with_the_handoff_in_its_brief(v2, svc, monkeypatch):
    from herdr_ctl.up import up
    up(v2, start_watch=False)
    c2 = make_ctx(v2.project, v2.h)

    def on_prompt(agent, text):
        if text == "/exit":
            c2.h.kill_agent(agent.name)
        elif "요약해 쓰세요" in text:
            Path(text.rsplit(": ", 1)[1].strip()).write_text("진행: 로그인")
        return "idle"
    c2.h.on_prompt["x2"] = on_prompt
    c2.h.on_prompt["x-orch"] = lambda a, t: "idle"
    c2.h.agents["x2"].status = "idle"
    msg = restart(c2, "x2", handoff=True, resume=False)
    assert "인수인계" in msg and len(svc.sessions) == 2
    assert _starts(c2, "x2")[-1][4] == ("-s", "ses_fake0002")
    assert "handoff/x2.md" in svc.entries["ses_fake0002"]["hctrl-brief"]


def test_service_failure_is_a_start_failure_not_a_crash(v2, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "nothing"))

    class R:
        returncode, stdout, stderr = 1, "", "boom"
    real = oc2.ensure_service
    monkeypatch.setattr(oc2, "ensure_service", lambda: real(binary="/bin/opencode", run=lambda *a, **k: R()))
    from herdr_ctl.up import up
    report = up(v2, start_watch=False)
    assert "시작 실패" in report.attention["x2"] and "boom" in report.attention["x2"]
    assert not _starts(v2, "x2")


def test_1x_start_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(ocadapter, "is_v2", lambda project=None, run=None: False)
    ctx = make_ctx(make_project(tmp_path))
    from herdr_ctl.up import up
    up(ctx, start_watch=False)
    (_, _, _, _, args), = _starts(ctx, "x2")
    assert args == ("-m", "anthropic/claude-sonnet-5-5")
    assert any("OPENCODE_CONFIG" in str(c) for c in ctx.h.calls)


# --------------------------------------------------------- config / status
def test_permission_warning_depends_on_the_installed_version():
    data = {"session": "s", "tabs": {"T": {"orchestrator": "none", "agents": {"a": {"kind": "opencode", "permission": "bypass"}}}}}

    def warns(major):
        _, issues = check_data(data, which=lambda k: "/bin/x", opencode_major=lambda: major)
        return [i.message for i in issues if "auto(--auto)" in i.message]
    assert warns(1) and warns(None)  # 1.x and unknown: as before
    assert warns(2) == []


def test_support_line_for_2x(tmp_path, monkeypatch):
    from herdr_ctl.project import Project
    monkeypatch.setattr(ocadapter, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "2.4.3", "major": 2})
    ok, text = ocadapter.support_line(Project("p", tmp_path))
    assert ok is True and text == "opencode 2.4.3: 무인 모드 지원 (2.x)"
    assert isinstance(ocadapter.adapter_for(Project("p", tmp_path)), ocadapter.OpenCodeV2)  # P2: the bridge handles it
    cfg, _ = check_data({"session": "s", "tabs": {"T": {"orchestrator": "none", "agents": {"a": {"kind": "opencode"}}}}},
                        which=lambda k: "/bin/x")
    assert ocadapter.support_notes(cfg, Project("p", tmp_path)) == [text]  # shown without an orchestrator tab too
    monkeypatch.setattr(ocadapter, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "1.19.4", "major": 1})
    assert ocadapter.support_notes(cfg, Project("p", tmp_path)) == []  # 1.x: only orchestrator tabs, as before


def test_ui_tells_the_page_the_opencode_major_only_when_a_member_uses_it(monkeypatch):
    from herdr_ctl.ui import UIServer
    monkeypatch.setattr(ocadapter, "opencode_major", lambda *a, **k: 2)
    with_oc = {"tabs": {"T": {"agents": {"a": {"kind": "opencode"}}, "orchestrator": {"kind": "claude"}}}}
    only_claude = {"tabs": {"T": {"agents": {"a": {"kind": "claude"}}}}}
    assert UIServer._opencode_major(with_oc) == 2
    assert UIServer._opencode_major({"tabs": {"T": {"orchestrator": {"kind": "opencode"}}}}) == 2
    assert UIServer._opencode_major(only_claude) is None and UIServer._opencode_major("garbage") is None
    page = (Path(config_mod.__file__).parent / "ui_page.html").read_text(encoding="utf-8")
    assert 'S.ocMajor === 2' in page and "opencode_major" in page


PORT_BUSY = """Error: Managed service port 49374 on 127.0.0.1 is already in use by PID 54297 (opencode serve --service).
Stop that process or configure another port.
    at <anonymous> (/$bunfs/root/src/index.js:1204:19)
    at processTicksAndRejections (native:7:39)
"""


def _start_error(monkeypatch, stderr):
    monkeypatch.setattr(oc2.shutil, "which", lambda n: "/usr/bin/opencode")
    failed = lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr=stderr)
    with pytest.raises(oc2.OcError) as e:
        oc2.ensure_service(run=failed)
    return str(e.value)


def test_a_busy_service_port_tells_the_port_the_pid_and_what_to_do(monkeypatch):
    for stderr in (PORT_BUSY, "\x1b[31m" + PORT_BUSY.replace("port 49374", "port \x1b[1m49374\x1b[0m")):
        msg = _start_error(monkeypatch, stderr)
        assert "포트 49374" in msg and "PID 54297" in msg
        assert "ps -p 54297 -o pid,lstart,args" in msg and "hctrl restart <agent>" in msg
        assert "at <anonymous>" not in msg and "processTicks" not in msg


def test_another_start_failure_shows_the_error_line_not_the_stack(monkeypatch):
    msg = _start_error(monkeypatch, "12 | boom()\n     ^\nTypeError: bad config\n    at run (/x.js:1:2)\n    at /y.js:3:4\n")
    assert msg.endswith("TypeError: bad config")
    assert _start_error(monkeypatch, "something odd\n    at /y.js:3:4\n").endswith("something odd")
    assert _start_error(monkeypatch, "").endswith("종료 코드 1")


# ------------------------------------------- the orchestrator's rules reach its session (R2)
def test_a_resumed_orchestrator_session_is_patched_with_the_new_rules(v2, svc, tmp_path, monkeypatch):
    from dataclasses import replace
    from herdr_ctl import oc2bridge
    monkeypatch.setattr(oc2bridge, "ensure_or_alert", lambda ctx: None)
    orch = replace(v2.cfg.member("x2"), type="orch", name="x-orch", permission="readonly")
    brief = tmp_path / "brief.md"
    brief.write_text("b")
    old = oc2.create_session(oc2.current_service(), _member(permission="ask"), str(v2.project.root), "t", "old")
    assert up_mod._prepare_session_v2(v2, orch, brief, old) == old
    rules = svc.sessions[old]["permissions"]
    assert {"action": "shell", "resource": "git status", "effect": "allow"} in rules
    assert {"action": "edit", "resource": ".herdr-flow/handoff/x-orch.md", "effect": "allow"} in rules


def test_the_orchestrators_rule_version_is_in_its_fingerprint(v2, monkeypatch):
    from dataclasses import replace
    monkeypatch.setattr(ocadapter, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "2.4.3", "major": 2})
    orch = replace(v2.cfg.member("x2"), type="orch", name="x-orch", permission="readonly")
    assert up_mod.fingerprint(v2.project, orch)["ocperm"] == [1]
    assert "ocperm" not in up_mod.fingerprint(v2.project, replace(orch, permission="ask"))
    for kind in ("claude", "agy"):
        assert "ocperm" not in up_mod.fingerprint(v2.project, replace(orch, kind=kind))


@pytest.mark.parametrize("permission, told", [(None, True), ("ask", False), ("bypass", False)])
def test_a_readonly_orchestrators_brief_says_what_its_shell_can_do(v2, permission, told):
    from dataclasses import replace
    from herdr_ctl.roles import render_orchestrator_rules
    tab = next(t for t in v2.cfg.tabs if t.orchestrator is not None)
    tab.orchestrator = replace(tab.orchestrator, kind="opencode", permission=permission)
    text = render_orchestrator_rules(v2.project, v2.cfg, tab).read_text()
    assert ("셸에서는 읽기 명령과 `hctrl`만 실행됩니다" in text) is told
