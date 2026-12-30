"""opencode 1.x unattended mode (PLAN B): version adapters, the generated plugin, the request translation."""
import json
import os
import stat
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from herdr_ctl import relay
from herdr_ctl import cli
from herdr_ctl import oc2
from herdr_ctl import ocadapter as oa
from herdr_ctl import unattended as ua
from herdr_ctl.orchestrator import Actor
from herdr_ctl.runner import create_run, execute
from herdr_ctl.up import fingerprint, up
from herdr_ctl.watch import detect
from conftest import OUT_RE, make_ctx, make_project
from test_unattended import in_thread, until

CFG = """
session: projOC
tabs:
  X:
    orchestrator: { kind: claude, model: opus }
    unattended: @MODE@
    unattended_policy: { answer_timeout: 30s, deny: ["git push"] }
    agents:
      o1: { kind: opencode, model: zai/glm-4.7, role: "구현" }
      c1: { kind: claude, model: haiku, role: "테스트" }
flows:
  one:
    steps:
      - agent: o1
        prompt: "작업. 결과는 {out}"
"""


@pytest.fixture
def fake_opencode(tmp_path, monkeypatch):
    """An `opencode` on PATH whose --version we control."""
    bindir = tmp_path / "ocbin"
    bindir.mkdir()
    exe = bindir / "opencode"

    def install(version: str):
        exe.write_text(f"#!/bin/sh\necho {version}\n")
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        os.utime(exe, (time.time() + install.n, time.time() + install.n))  # a new mtime: the cache must notice
        install.n += 1
    install.n = 1
    install("1.19.4")
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setattr(oa, "find_binary", lambda: str(exe))
    return install


def live(tmp_path, mode="approve", window=False):
    project = make_project(tmp_path, CFG.replace("@MODE@", mode), name="projOC")
    ctx = make_ctx(project)
    up(ctx, start_watch=False)
    for a in ctx.h.agents.values():
        a.status = "idle"
        a.prompts.clear()
    if not window:  # an orchestrator started before the window: what is the user's stays at the agent's screen
        ctx.state.data["applied"]["x-orch"].pop("relay", None)
        ctx.state.save()
    return ctx


# ------------------------------------------------------------------- version → adapter
def test_adapter_by_major_version_and_unsupported_versions(tmp_path, fake_opencode):
    project = make_project(tmp_path, CFG.replace("@MODE@", "off"), name="projOC")
    assert isinstance(oa.adapter_for(project), oa.OpenCodeV1)
    assert oa.support_line(project) == (True, "opencode 1.19.4: 무인 모드 지원 (1.x)")
    fake_opencode("2.4.3")  # replaced executable: a new mtime re-checks; 2.x has its own adapter (the bridge)
    assert isinstance(oa.adapter_for(project), oa.OpenCodeV2)
    assert oa.support_line(project) == (True, "opencode 2.4.3: 무인 모드 지원 (2.x)")
    fake_opencode("3.0.3")
    assert oa.adapter_for(project) is None
    ok, text = oa.support_line(project)
    assert not ok and "3.0.3" in text and "미지원" in text and "사용자에게 넘어갑니다" in text
    fake_opencode("garbage")  # unreadable: also unsupported
    assert oa.adapter_for(project) is None and "확인하지 못했습니다" in oa.support_line(project)[1]


def test_version_is_cached_by_path_mtime_and_size(tmp_path, fake_opencode):
    project = make_project(tmp_path, CFG.replace("@MODE@", "off"), name="projOC")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="1.19.4\n", stderr="")
    a = oa.detect(project, run=run)
    b = oa.detect(project, run=run)
    assert a["version"] == "1.19.4" and a["major"] == 1 and b == a and len(calls) == 1
    fake_opencode("1.19.4")  # same text, newer mtime
    oa.detect(project, run=run)
    assert len(calls) == 2


def test_no_opencode_at_all(tmp_path, monkeypatch):
    project = make_project(tmp_path, CFG.replace("@MODE@", "off"), name="projOC")
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(oa, "find_binary", lambda: None)
    assert oa.adapter_for(project) is None and not oa.support_line(project)[0]


def test_check_and_status_show_version_and_support(tmp_path, fake_opencode, capsys, monkeypatch):
    ctx = live(tmp_path, "off")
    assert oa.support_notes(ctx.cfg, ctx.project) == ["opencode 1.19.4: 무인 모드 지원 (1.x)"]
    fake_opencode("2.1.0")
    notes = oa.support_notes(ctx.cfg, ctx.project)
    assert notes == ["opencode 2.1.0: 무인 모드 지원 (2.x)"]  # basic mode and the bridge (oc2.py, oc2bridge.py)
    from herdr_ctl.up import status
    assert any("opencode 2.1.0" in l for l in status(ctx))
    fake_opencode("3.0.0")  # a major nobody has looked at: still unsupported, with the warning
    notes = oa.support_notes(ctx.cfg, ctx.project)
    assert notes and notes[0].startswith("⚠ opencode 3.0.0: 무인 모드 미지원")
    # no opencode work agent in an orchestrated tab: nothing to say
    c2 = make_ctx(make_project(tmp_path / "n", CFG.replace("@MODE@", "off").replace("kind: opencode", "kind: claude"), name="n"))
    assert oa.support_notes(c2.cfg, c2.project) == []


# --------------------------------------------------------------- what gets installed
def agent_config(ctx, name="o1"):
    from herdr_ctl.up import opencode_config_path
    return json.loads(opencode_config_path(ctx.project, ctx.cfg.member(name)).read_text())


def test_plugin_goes_to_the_private_dir_and_into_the_agents_opencode_config(tmp_path, fake_opencode):
    ctx = live(tmp_path)
    plugin = ctx.project.secure_dir / "opencode" / "o1-plugin.js"
    cfg = agent_config(ctx)
    assert cfg["plugin"] == [f"file://{plugin}"] and cfg["instructions"]  # the brief is still there
    assert plugin.exists() and ctx.project.root not in plugin.parents and Path.home() / ".config" not in plugin.parents
    assert not list(ctx.project.root.rglob("*-plugin.js"))  # nothing in the project
    src = plugin.read_text()
    for needle in ("permission.asked", "question.asked", "permission.replied", "question.replied", "question.rejected",
                   "session.error", "session.status", "postSessionIdPermissionsPermissionId", "/question/{requestID}/reply",
                   "/question/{requestID}/reject", "_oc-hook", "o1", str(ctx.project.root)):
        assert needle in src, needle
    assert '"always"' not in src.replace('"always" is never sent', "") and "response: r.reply" in src  # only once|reject go out
    assert 'r.reply === "once" || r.reply === "reject"' in src
    assert "unattended-X.json" in src and 'm.mode === "questions" || m.mode === "approve"' in src  # off: events ignored
    assert "catch" in src and "never stop opencode" in src  # failures leave the dialog to the user


def test_no_plugin_for_an_unsupported_opencode(tmp_path, fake_opencode):
    fake_opencode("3.0.0")  # an unsupported major (2.x has its own basic-mode path, oc2.py)
    ctx = live(tmp_path)
    assert "plugin" not in agent_config(ctx)
    assert not (ctx.project.secure_dir / "opencode" / "o1-plugin.js").exists()
    assert "oc" not in fingerprint(ctx.project, ctx.cfg.member("o1"))


def test_fingerprint_marker_restarts_an_older_opencode_agent_once(tmp_path, fake_opencode):
    ctx = live(tmp_path, window=True)
    assert fingerprint(ctx.project, ctx.cfg.member("o1"))["oc"] == oa.ADAPTER_VERSION
    assert "oc" not in fingerprint(ctx.project, ctx.cfg.member("c1"))
    ctx.state["applied"]["o1"].pop("oc")
    assert {c.name: c.type for c in detect(ctx)} == {"o1": "restart"}


def test_plugin_is_rewritten_and_the_ready_marker_cleared_at_each_start(tmp_path, fake_opencode):
    ctx = live(tmp_path)
    ad = oa.adapter_for(ctx.project)
    marker = ad.ready_path(ctx.project, "o1")
    marker.write_text("1")
    ad.write_plugin(ctx, ctx.cfg.member("o1"), ctx.cfg.tab("X"))
    assert not marker.exists()


def test_ready_wait_uses_the_plugin_marker(tmp_path, fake_opencode, monkeypatch):
    from herdr_ctl import runner
    monkeypatch.setattr(runner, "PLUGIN_READY_EXTRA_S", 0.0)
    ctx = live(tmp_path)
    ad = oa.adapter_for(ctx.project)
    m = ctx.cfg.member("o1")
    marker = ad.ready_path(ctx.project, "o1")
    marker.unlink(missing_ok=True)
    t0 = time.time()
    in_thread(lambda: (time.sleep(0.6), marker.write_text("1")))
    assert runner.wait_plugin_ready(ctx, m, time.time())
    assert 0.5 < time.time() - t0 < 5
    assert not runner.wait_plugin_ready(ctx, ctx.cfg.member("c1"), time.time())  # claude: no plugin, the usual grace
    monkeypatch.setattr(runner, "PLUGIN_READY_MAX_S", 0.2)
    marker.unlink()
    t0 = time.time()
    assert runner.wait_plugin_ready(ctx, m, time.time()) and time.time() - t0 < 2  # no marker: gives up, never hangs


# ------------------------------------------------------------ opencode request → common request
AD = oa.OpenCodeV1()


def perm(permission, patterns, metadata=None):
    return {"id": "per_1", "sessionID": "ses_1", "permission": permission, "patterns": patterns,
            "metadata": metadata or {}, "always": ["x *"], "tool": {"callID": "c"}}


def test_translation_of_permissions():
    assert AD.to_common("permission", perm("bash", ["touch a"], {"command": "touch a"}), "/w") == {
        "hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": "touch a"}, "cwd": "/w"}
    assert AD.to_common("permission", perm("bash", ["ls -l"]), "/w")["tool_input"] == {"command": "ls -l"}  # from patterns
    e = AD.to_common("permission", perm("edit", ["src/a.py"], {"filepath": "/w/src/a.py"}), "/w")
    assert e["tool_name"] == "Edit" and e["tool_input"] == {"file_path": "/w/src/a.py"}
    assert AD.to_common("permission", perm("write", ["a.txt"]), "/w")["tool_name"] == "Write"
    assert AD.to_common("permission", perm("edit", []), "/w")["tool_input"] == {}  # no path: policy sends it to the user
    for kind in ("external_directory", "webfetch", "task", "doom_loop", None):
        assert AD.to_common("permission", perm(kind, ["x"]), "/w") is None  # kinds an orchestrator does not decide
    assert AD.to_common("permission", perm("bash", []), "/w") is None


def test_translation_of_questions_and_answers_back():
    q = {"id": "que_1", "sessionID": "s", "questions": [
        {"question": "Which?", "header": "H", "options": [{"label": "Red", "description": "r"}, {"label": "Blue"}]}]}
    c = AD.to_common("question", q, "/w")
    assert c["tool_name"] == "AskUserQuestion" and c["tool_input"]["questions"][0]["options"][1]["label"] == "Blue"
    assert ua._valid_choice_input(c["tool_input"])
    allow = json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
        "behavior": "allow", "updatedInput": {"questions": c["tool_input"]["questions"], "answers": {"Which?": "Blue"}}}}})
    assert AD.from_decision("question", allow) == {"answers": [["Blue"]]}
    deny = json.dumps({"hookSpecificOutput": {"decision": {"behavior": "deny", "message": "x"}}})
    assert AD.from_decision("question", deny) == {"reject": True}
    assert AD.from_decision("permission", deny) == {"reply": "reject"}
    ok = json.dumps({"hookSpecificOutput": {"decision": {"behavior": "allow"}}})
    assert AD.from_decision("permission", ok) == {"reply": "once"}  # never "always"
    assert AD.from_decision("permission", "") == {} and AD.from_decision("permission", "not json") == {}


# ---------------------------------------------------------------- the hook entry, policy applied
def payload(kind, props):
    return json.dumps({"kind": kind, "properties": props, "directory": "/w"})


def run_oc(ctx, text):
    return json.loads(oa.handle_hook(ctx, "o1", text))


def test_hook_off_mode_does_nothing(tmp_path, fake_opencode):
    ctx = live(tmp_path, "off")
    ctx.h.agents["o1"].status = "blocked"
    assert run_oc(ctx, payload("permission", perm("bash", ["ls"], {"command": "ls"}))) == {}
    assert ua.all_questions(ctx.project) == []


def hook_thread(ctx, text):
    box = {}
    t = in_thread(lambda: box.setdefault("out", oa.handle_hook(ctx, "o1", text)))
    return t, box


def test_permission_is_answered_by_the_orchestrator_through_the_common_store(tmp_path, fake_opencode):
    ctx = live(tmp_path)
    ctx.h.agents["o1"].status = "blocked"
    t, box = hook_thread(ctx, payload("permission", perm("bash", ["npm test"], {"command": "npm test"})))
    q = until(lambda: ua.pending(ctx.project))[0]
    assert q["agent"] == "o1" and q["kind"] == "permission" and "npm test" in q["question"]
    ua.answer(ctx, Actor("orch", "x-orch", "X"), q["id"], "allow")
    t.join(5)
    assert json.loads(box["out"]) == {"reply": "once"}
    ctx.h.agents["o1"].status = "blocked"
    t, box = hook_thread(ctx, payload("permission", perm("bash", ["make deploy"], {"command": "make deploy"})))
    q = until(lambda: ua.pending(ctx.project))[0]
    ua.answer(ctx, Actor("orch", "x-orch", "X"), q["id"], "deny 배포는 사용자 결정")
    t.join(5)
    assert json.loads(box["out"]) == {"reply": "reject"}


def test_policy_and_actor_rules_apply_unchanged(tmp_path, fake_opencode):
    ctx = live(tmp_path)
    ctx.h.agents["o1"].status = "blocked"
    for props in (perm("bash", ["git push origin main"], {"command": "git push origin main"}),       # deny list
                  perm("bash", ["cat .herdr-flow/config.yaml"], {"command": "cat .herdr-flow/config.yaml"}),  # sensitive
                  perm("edit", ["/etc/passwd"], {"filepath": "/etc/passwd"}),                         # outside the work folder
                  perm("webfetch", ["https://x"]), perm("external_directory", ["/tmp/*"])):           # not decided by an orchestrator
        assert run_oc(ctx, payload("permission", props)) == {}
    assert ua.all_questions(ctx.project) == []  # nothing was put to the orchestrator
    rows = [json.loads(l) for l in ua.audit_path(ctx.project).read_text().splitlines()]
    reasons = [r["reason"] for r in rows if r["event"] == "escalated"]
    assert any("git push" in r for r in reasons) and any("작업 폴더 밖" in r for r in reasons)
    assert any("webfetch" in r for r in reasons)
    # a work agent cannot answer, and only the right kind of mode lets an orchestrator answer permissions
    q = ua.create(ctx.project, "permission", "o1", "X", tool_name="Bash", tool_input={"command": "ls"})
    with pytest.raises(Exception, match="작업 agent"):
        ua.answer(ctx, Actor("agent", "o1", "X"), q["id"], "allow")


def test_answer_mode_leaves_permissions_to_the_user_but_takes_questions(tmp_path, fake_opencode):
    ctx = live(tmp_path, "questions")
    ctx.h.agents["o1"].status = "blocked"
    assert run_oc(ctx, payload("permission", perm("bash", ["ls"], {"command": "ls"}))) == {}
    t, box = hook_thread(ctx, payload("question", {"id": "que_1", "sessionID": "s", "questions": [
        {"question": "Which?", "options": [{"label": "Red"}, {"label": "Blue"}]}]}))
    q = until(lambda: ua.pending(ctx.project))[0]
    assert q["kind"] == "choice"
    ua.answer(ctx, Actor("orch", "x-orch", "X"), q["id"], "2")
    t.join(5)
    assert json.loads(box["out"]) == {"answers": [["Blue"]]}


def test_a_person_handling_the_dialog_first_ends_the_wait(tmp_path, fake_opencode, monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    ctx = live(tmp_path)
    ctx.h.agents["o1"].status = "blocked"
    t, box = hook_thread(ctx, payload("permission", perm("bash", ["ls"], {"command": "ls"})))
    q = until(lambda: ua.pending(ctx.project))[0]
    time.sleep(0.3)  # the wait has seen the dialog (blocked) ...
    ctx.h.agents["o1"].status = "working"  # ... and then it was answered on screen
    t.join(5)
    assert json.loads(box["out"]) == {}
    assert "화면" in ua.load(ctx.project, q["id"])["closed_reason"]


def test_with_the_window_a_1x_request_waits_for_the_user_in_off_mode(tmp_path, fake_opencode, monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    ctx = live(tmp_path, "off", window=True)
    ctx.h.agents["o1"].status = "blocked"
    t, box = hook_thread(ctx, payload("permission", perm("bash", ["ls"], {"command": "ls"})))
    q = until(lambda: ua.pending(ctx.project))[0]
    assert q["to"] == "user" and q["oc_request"] == "per_1"
    relay.show(ctx.project, "X")
    got = relay.take(ctx.project, "X", f"{q['id']} 1번", ctx=ctx, asked=False)
    t.join(5)
    assert "전달했습니다" in got[0] and json.loads(box["out"]) == {"reply": "once"}  # never "always"


def test_a_1x_dialog_answered_on_screen_closes_its_request(tmp_path, fake_opencode, monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    ctx = live(tmp_path, "off", window=True)
    ctx.h.agents["o1"].status = "blocked"
    t, box = hook_thread(ctx, payload("permission", perm("bash", ["ls"], {"command": "ls"})))
    q = until(lambda: ua.pending(ctx.project))[0]
    assert run_oc(ctx, payload("handled", {"id": "other"})) == {} and ua.pending(ctx.project)
    assert run_oc(ctx, payload("handled", {"id": "per_1"})) == {}
    t.join(5)
    assert json.loads(box["out"]) == {} and "이미 처리" in ua.load(ctx.project, q["id"])["closed_reason"]


def test_an_old_1x_plugin_is_not_asked_to_use_the_window(tmp_path, fake_opencode):
    ctx = live(tmp_path, "off", window=True)
    tab, m = ctx.cfg.tab("X"), ctx.cfg.member("o1")
    assert relay.active(ctx, tab, m)
    ctx.state.data["applied"]["o1"]["oc"] = 4
    assert not relay.active(ctx, tab, m)


def test_hook_never_raises_on_garbage_or_unsupported_version(tmp_path, fake_opencode):
    ctx = live(tmp_path)
    for text in ("", "not json", "{}", json.dumps({"kind": "other"}), json.dumps({"kind": "permission", "properties": "x"})):
        assert json.loads(oa.handle_hook(ctx, "o1", text)) == {}
    fake_opencode("3.0.0")
    assert json.loads(oa.handle_hook(ctx, "o1", payload("permission", perm("bash", ["ls"], {"command": "ls"})))) == {}


def test_cli_oc_hook_entry(tmp_path, fake_opencode, monkeypatch, capsys):
    ctx = live(tmp_path, "off")
    monkeypatch.setattr(cli, "make_herdr", lambda s: ctx.h)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(payload("permission", perm("bash", ["ls"], {"command": "ls"}))))
    assert cli.main(["--project", str(ctx.project.root), "_oc-hook", "o1"]) == 0
    assert capsys.readouterr().out.strip() == "{}"


# ------------------------------------------------------- runner: waits for the questions of an opencode agent
def test_runner_treats_a_blocked_opencode_agent_as_a_question_wait(tmp_path, fake_opencode, monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    ctx = live(tmp_path)
    a = ctx.h.agents["o1"]

    def cb(agent, text):
        out = Path(OUT_RE.search(text).group(1))

        def later():
            q = ua.create(ctx.project, "permission", "o1", "X", tool_name="Bash", tool_input={"command": "ls"}, hook_pid=os.getpid())
            until(lambda: ctx.h.agents["o1"].status == "blocked")
            ua.answer(ctx, Actor("orch", "x-orch", "X"), q["id"], "allow")
            q = ua.load(ctx.project, q["id"])
            q["status"] = "resolved"
            ua.save(ctx.project, q)
            out.write_text("결과\n")
            a.status = "working"
        a.status = "blocked"
        in_thread(later)
        return "blocked"
    ctx.h.on_prompt["o1"] = cb
    rec = execute(ctx, create_run(ctx.project, ctx.cfg.flows["one"]))
    assert rec["status"] == "done", rec


def test_runner_without_a_plugin_waits_for_the_user_at_the_dialog(tmp_path, fake_opencode, monkeypatch):
    monkeypatch.setenv("HC_QUESTION_POLL_S", "0.02")
    fake_opencode("3.0.0")
    ctx = live(tmp_path)
    ctx.h.on_prompt["o1"] = lambda a, t: "blocked"
    ctx.cfg.flows["one"].steps[0].timeout_s = 0.5
    rec = execute(ctx, create_run(ctx.project, ctx.cfg.flows["one"]))
    assert rec["status"] == "timeout" and "승인 대기" in rec["steps"][0]["error"]


# ------------------------------------------------- LLM errors: the plugin's record first, then the screen
def write_record(ctx, events):
    p = oa.OpenCodeV1().llm_path(ctx.project, "o1")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"events": events}))


def test_llm_record_classification(tmp_path, fake_opencode):
    ctx = live(tmp_path)
    ad = oa.OpenCodeV1()
    now = time.time()
    write_record(ctx, [{"type": "error", "ts": now, "name": "APIError", "message": "Overloaded", "statusCode": 529, "isRetryable": True}])
    kind, reason = ad.llm_status(ctx.project, "o1", now - 5)
    assert kind == "retry" and "529" in reason and "Overloaded" in reason
    assert ad.llm_status(ctx.project, "o1", now + 5) is None  # older than the prompt: not about it
    write_record(ctx, [{"type": "error", "ts": now, "statusCode": 401, "message": "bad key"}])
    assert ad.llm_status(ctx.project, "o1", now - 5)[0] == "auth"
    write_record(ctx, [{"type": "error", "ts": now, "statusCode": 400, "isRetryable": False, "message": "bad request"}])
    assert ad.llm_status(ctx.project, "o1", now - 5) is None
    write_record(ctx, [{"type": "retry", "ts": now, "attempt": 2, "message": "Provider is overloaded"}])
    assert ad.llm_status(ctx.project, "o1", now - 5) is None  # still retrying inside opencode: not an error yet


def test_runner_resumes_an_opencode_agent_on_the_plugin_record_not_the_screen(tmp_path, fake_opencode, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    ctx = live(tmp_path, "off")
    n = {"k": 0}

    def cb(agent, text):
        n["k"] += 1
        if n["k"] >= 2:
            Path(OUT_RE.search(text).group(1) if OUT_RE.search(text) else __import__("re").search(r"결과를 (\S+?)에 쓰세요", text).group(1)).write_text("결과\n")
            return "done"
        # the screen only says "Overloaded" (no error word the screen rules know) - the record carries the details
        ctx.h._pane(ctx.h.agents["o1"].pane_id).output += "┃  something odd\n"
        write_record(ctx, [{"type": "error", "ts": time.time(), "name": "APIError", "message": "x", "statusCode": 529, "isRetryable": True}])
        return "done"
    ctx.h.on_prompt["o1"] = cb
    rec = execute(ctx, create_run(ctx.project, ctx.cfg.flows["one"]))
    assert rec["status"] == "done" and len(rec["steps"][0]["llm_resumes"]) == 1, rec
    # a 401 in the record ends it at once
    ctx2 = live(tmp_path / "b", "off")
    ctx2.h.on_prompt["o1"] = lambda a, t: (write_record(ctx2, [{"type": "error", "ts": time.time(), "statusCode": 401, "message": "no key"}]), "done")[1]
    rec = execute(ctx2, create_run(ctx2.project, ctx2.cfg.flows["one"]))
    assert rec["status"] == "failed" and "LLM 인증 오류" in rec["steps"][0]["error"]


# -------------------------------------------------------------------------- progress digest
def test_opencode_screen_digest_ignores_the_animated_bottom_row_and_retry_countdown():
    from herdr_ctl.progress import screen_digest
    a = "  ┃  say hi\n   ⬝⬝⬝⬝⬝⬝⬝■ Provider is overloaded [retrying in 9s attempt #3]  esc interrupt  tab agents\n"
    b = "  ┃  say hi\n   ■■⬝⬝⬝⬝⬝⬝ Provider is overloaded [retrying in 6s attempt #3]  esc interrupt  tab agents\n"
    assert screen_digest(a, "opencode") == screen_digest(b, "opencode")
    assert screen_digest(a, "opencode") != screen_digest(a.replace("say hi", "say hello"), "opencode")


# ====================================================================== opencode 1.x ORCHESTRATOR (O-3)
OCO_CFG = """
session: projOO
tabs:
  X:
    orchestrator: { kind: opencode, model: zai/glm-4.7@PERM@ }
    agents:
      c1: { kind: claude, model: haiku, role: "구현" }
"""


def oo_ctx(tmp_path, perm=None):
    from herdr_ctl.up import up as up_
    text = OCO_CFG.replace("@PERM@", f", permission: {perm}" if perm else "")
    ctx = make_ctx(make_project(tmp_path, text, name="projOO"))
    up_(ctx, start_watch=False)
    return ctx


def orch_config(ctx):
    from herdr_ctl.up import opencode_config_path
    return json.loads(opencode_config_path(ctx.project, ctx.cfg.member("x-orch")).read_text())


def test_orchestrator_config_has_ask_rules_command_and_guard_plugin(tmp_path, fake_opencode):
    ctx = oo_ctx(tmp_path)
    cfg = orch_config(ctx)
    plugin = ctx.project.secure_dir / "opencode" / "x-orch-plugin.js"
    assert cfg["plugin"] == [f"file://{plugin}"] and cfg["instructions"]
    assert cfg["permission"] == {"bash": {pat: "ask" for pat in oa.OpenCodeV1.ASK_PATTERNS}}  # nothing else: the user's own rules stay
    assert set(cfg["permission"]["bash"]) == {"hctrl auto on *", "herdr_ctl auto on *"}
    cmd = cfg["command"]["hctrl:auto"]
    t = cmd["template"]
    assert "$ARGUMENTS" in t and "hctrl auto on" in t and "question` 도구" in t and "질문 문장으로" in t
    assert "approve 6h" in t and "--answers" in t and "확인창" in t and "hctrl auto`를 실행" in t and "UI의 탭 화면" in t
    assert ctx.project.root not in plugin.parents and Path.home() / ".config" not in plugin.parents
    assert not list(ctx.project.root.rglob("*-plugin.js"))
    # claude work agents of that tab are untouched
    assert "plugin" not in json.dumps(fingerprint(ctx.project, ctx.cfg.member("c1")))


def test_orchestrator_without_an_adapter_gets_nothing(tmp_path, fake_opencode):
    fake_opencode("3.0.0")  # an unsupported major (2.x has its own basic-mode path, oc2.py)
    ctx = oo_ctx(tmp_path)
    cfg = orch_config(ctx)
    assert set(cfg) == {"instructions"}
    assert "oc" not in fingerprint(ctx.project, ctx.cfg.member("x-orch"))


def test_orchestrator_fingerprint_marker_restarts_it_once(tmp_path, fake_opencode):
    ctx = oo_ctx(tmp_path)
    assert fingerprint(ctx.project, ctx.cfg.member("x-orch"))["oc"] == oa.ADAPTER_VERSION
    ctx.state["applied"]["x-orch"].pop("oc")
    assert {c.name: c.type for c in detect(ctx)} == {"x-orch": "restart"}


ASK_FORMS = [  # command fragments starting exactly with `hctrl ` / `herdr_ctl `: the ask patterns catch these (dialog)
    "hctrl auto on approve --for 1h", "cd /tmp && hctrl auto on approve",
    "herdr_ctl auto on approve", "herdr_ctl auto on answer", "echo hi; hctrl auto on x", "(hctrl auto on x)",
    "echo $(hctrl auto on x)", "true || hctrl auto on x", "hctrl auto on approve &",
]
REFUSED_FORMS = [  # the ask patterns would not match these: with a permissive bash default they would run without a dialog
    "hctrl --project /x auto on approve", "hctrl --project=/x auto on approve", "herdr_ctl --project /x auto on answer",  # CLI refuses these too
    "/usr/bin/hctrl auto on approve", "python3 -m herdr_ctl.cli auto on approve", "env X=1 hctrl auto on approve",
    "FOO=1 hctrl auto on x", "time hctrl auto on x", "nohup hctrl auto on x &", "cd /tmp && /usr/bin/hctrl auto on",
    "bash -c \"hctrl auto on approve\"", "sh -c 'hctrl auto on x'", "echo \"hctrl auto on x\" | sh", "echo \"$(hctrl auto on x)\"",
    "echo `/usr/bin/hctrl auto on x`", "xargs hctrl auto on", "env -S \"hctrl auto on x\"", "git commit -m \"docs: hctrl auto on\"",
    "  /opt/bin/herdr_ctl auto on approve", "echo ok; python3 -m herdr_ctl.cli auto on",
    'hctrl "auto" on approve', "hctrl 'auto' 'on' approve", "hctrl auto  on approve", "hctrl  auto on approve",
    "hctrl a\\uto on approve", "hctrl auto \\\non approve", "hctrl $'auto' on approve", "hctrl {auto,on} approve",
    "hctrl au?o on approve", "hctrl $UNSET auto on approve", "hctrl $(echo auto) on approve", "H=hctrl; $H auto on",
    "h\\ctrl auto on", "'hctrl' auto on", 'env hctrl "auto" on', "bash -c 'hctrl \"auto\" on'",
]
ALLOWED_FORMS = [  # not turning it on
    "hctrl send coder4 \"… 'hctrl auto on' 확인 규칙을 … 'hctrl auto *on*' …\"", "hctrl send coder4 \"auto mode … on …\"",
    "hctrl --project /p send coder4 \"… hctrl auto on …\"", "herdr_ctl ask x \"auto on\"", "hctrl run dev3 --detach",
    "hctrl auto --tab X on approve --for 6h",  # not an ask-rule shape: the plugin leaves it, cmd_auto refuses it for an orchestrator
    "hctrl auto", "hctrl auto off", "hctrl auto --tab X off", "hctrl status", "hctrl auto --tab X", "hctrl auto off && hctrl auto", "ls", "echo hctrl:auto",
    "echo \"hctrl auto on is a command only the user runs\"", "grep -r 'hctrl auto on' docs", "cat README.md | grep \"auto on\"",
    "printf '%s' \"run hctrl auto on\"", "hctrl auto onboarding", "touch /tmp/x_auto_on.txt",
]


def test_guard_plugin_blocks_what_it_should_in_node(tmp_path, fake_opencode):
    import shutil
    if shutil.which("node") is None:
        pytest.skip("node가 없습니다")
    ctx = oo_ctx(tmp_path, perm="auto")  # block_auto_on: true
    ctx2 = oo_ctx(tmp_path / "plain")  # block_auto_on: false
    script = """
    const forms = JSON.parse(process.argv[2]);
    const res = {};
    for (const [name, p] of Object.entries(JSON.parse(process.argv[1]))) {
      const hooks = await (await import(p)).default.server({});
      const run = async (tool, args) => { try { await hooks["tool.execute.before"]({tool}, {args}); return "ok"; } catch (e) { return String(e.message); } };
      res[name] = { skill: await run("skill", {name: "hctrl:auto", user_message: "approve 1h"}),
                    other_tool: await run("task", {prompt: "run /hctrl:auto"}), skill_other: await run("skill", {name: "other"}),
                    read_mention: await run("read", {filePath: "docs/auto on.md"}) };
      for (const k of ["ask", "refused", "allowed"]) res[name][k] = await Promise.all(forms[k].map((c) => run("bash", {command: c})));
    }
    console.log(JSON.stringify(res));
    """
    p1 = ctx.project.secure_dir / "opencode" / "x-orch-plugin.js"
    p2 = ctx2.project.secure_dir / "opencode" / "x-orch-plugin.js"
    forms = {"ask": ASK_FORMS, "refused": REFUSED_FORMS, "allowed": ALLOWED_FORMS}
    r = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps({"auto": str(p1), "plain": str(p2)}), json.dumps(forms)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    res = json.loads(r.stdout)
    for name in ("auto", "plain"):  # the model cannot run the command by itself, with any permission
        assert "only the user can run" in res[name]["skill"] and "only the user can run" in res[name]["other_tool"]
        assert res[name]["skill_other"] == "ok" and res[name]["read_mention"] == "ok"
        for cmd, out in zip(ALLOWED_FORMS, res[name]["allowed"]):
            assert out == "ok", (name, cmd, out)
        for cmd, out in zip(REFUSED_FORMS, res[name]["refused"]):  # every permission: only the dialog form may turn it on
            assert out == "hctrl: 무인 모드는 hctrl auto on …(확인창) 형태로만 켤 수 있습니다", (name, cmd, out)
    for cmd, out in zip(ASK_FORMS, res["plain"]["ask"]):  # a normal permission: the ask rule shows the dialog instead
        assert out == "ok", (cmd, out)
    for cmd, out in zip(ASK_FORMS, res["auto"]["ask"]):  # --auto: no dialog exists, so the plugin refuses every form
        assert "runs with --auto" in out, (cmd, out)


def test_hctrl_side_orchestrator_may_turn_it_on_only_where_a_dialog_is_guaranteed(tmp_path, fake_opencode):
    from herdr_ctl.orchestrator import ScopeError
    ctx = oo_ctx(tmp_path)
    t = ctx.cfg.tab("X")
    assert ua.orch_permission_refusal(ctx, t, "orch") is None  # 1.x adapter, plugin installed, permission not auto
    ua.auto_on(ctx, t, "x-orch", "approve", for_text="1h", actor_kind="orch")
    assert ua.effective_mode(ctx, t) == "approve"
    ua.end_interval(ctx, t, "x", by="user")
    # an orchestrator process started with --auto (config.yaml says nothing): refused like claude's auto mode
    ctx.h.agents["x-orch"].args = ["-m", "zai/glm-4.7", "--auto"]
    why = ua.orch_permission_refusal(ctx, t, "orch")
    assert why and "auto mode" in why
    assert ua.orch_permission_refusal(ctx, t, "user") is None  # the user is fine
    ctx.h.agents["x-orch"].args = ["-m", "zai/glm-4.7"]
    # 2.x / unreadable version, or no plugin (started before this existed): refused
    (ctx.project.secure_dir / "opencode" / "x-orch-plugin.js").unlink()
    with pytest.raises(ScopeError, match="확인창을 띄울 수 없어"):
        ua.auto_on(ctx, t, "x-orch", "approve", actor_kind="orch")
    ctx2 = oo_ctx(tmp_path / "v2")
    fake_opencode("3.0.0")
    assert "확인창을 띄울 수 없습니다" in ua.orch_permission_refusal(ctx2, ctx2.cfg.tab("X"), "orch")
    fake_opencode("1.19.4")
    ctx3 = oo_ctx(tmp_path / "perm", perm="auto")  # permission: auto in config
    assert "permission: auto" in ua.orch_permission_refusal(ctx3, ctx3.cfg.tab("X"), "orch")
    assert ua.orch_permission_refusal(ctx3, ctx3.cfg.tab("X"), "user") is None


def test_rules_follow_kind_version_and_permission(tmp_path, fake_opencode):
    from herdr_ctl.roles import render_orchestrator_rules

    def rules(ctx):
        return render_orchestrator_rules(ctx.project, ctx.cfg, ctx.cfg.tab("X")).read_text()
    ok = rules(oo_ctx(tmp_path / "a"))  # opencode 1.x, not auto: /hctrl:auto
    assert "`/hctrl:auto`를 안내하세요" in ok and "거부됩니다" not in ok.split("## 무인 모드")[1].split("꺼줘")[0]
    auto = rules(oo_ctx(tmp_path / "b", perm="auto"))  # auto: terminal / UI
    assert "권한이 auto라" in auto and "`/hctrl:auto`가 아니라" in auto
    fake_opencode("3.0.0")
    v2 = rules(oo_ctx(tmp_path / "c"))
    assert "opencode 버전이 지원되지 않아" in v2 and "UI의 탭 화면 [무인 모드 켜기]나 터미널" in v2
    fake_opencode("1.19.4")
    cl = rules(live(tmp_path / "d", "off"))  # claude orchestrator: unchanged
    assert "`/hctrl:auto`를 안내하세요" in cl


def test_orchestrator_plugin_records_llm_errors_and_nothing_else(tmp_path, fake_opencode):
    """1.x: the orchestrator's plugin writes <name>-llm.json like a work agent's (the watcher's auto-resume reads it);
    permission/question events still do nothing there (it answers no requests)."""
    import shutil
    if shutil.which("node") is None:
        pytest.skip("node가 없습니다")
    ctx = oo_ctx(tmp_path)
    ad = oa.adapter_for(ctx.project)
    llm = ad.llm_path(ctx.project, "x-orch")
    assert json.loads((ctx.project.secure_dir / "opencode" / "x-orch-plugin.js").read_text().split("const CFG = ")[1].split(";\n")[0])["llm_file"] == str(llm)
    script = """
    const hooks = await (await import(process.argv[1])).default.server({});
    const ev = (type, properties) => hooks.event({ event: { type, properties } });
    await ev("permission.asked", { id: "per_1", sessionID: "ses_o", action: "shell", resources: ["ls"] });
    await ev("question.asked", { id: "q_1", sessionID: "ses_o" });
    await ev("session.status", { sessionID: "ses_o", status: { type: "retry", attempt: 2, message: "too many requests" } });
    await ev("session.error", { sessionID: "ses_o", error: { name: "APIError", data: { message: "too many requests", statusCode: 429, isRetryable: true } } });
    console.log(typeof hooks["tool.execute.before"]);
    """
    r = subprocess.run(["node", "--input-type=module", "-e", script, str(ctx.project.secure_dir / "opencode" / "x-orch-plugin.js")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "function"  # the guard hook is still there
    ev = json.loads(llm.read_text())["events"]
    assert [e["type"] for e in ev] == ["retry", "error"]  # the permission/question events left no trace
    assert ev[1]["statusCode"] == 429 and ev[1]["isRetryable"] is True
    assert ad.llm_status(ctx.project, "x-orch", 0) == ("retry", "APIError 429 too many requests")


def test_orchestrator_watcher_resumes_on_the_1x_orchestrator_record(tmp_path, fake_opencode, monkeypatch):
    """orchresume's opencode path reads exactly that record (real adapter, no stub)."""
    from herdr_ctl import orchresume
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    ctx = oo_ctx(tmp_path)
    for a in ctx.h.agents.values():
        a.status = "idle"
    ad = oa.adapter_for(ctx.project)
    r = orchresume.OrchResumer(ctx.project, ctx.h)
    ctx.h._pane(ctx.h.agents["x-orch"].pane_id).output = "┃  too many requests\n"
    r.tick(ctx, now=100)
    r.tick(ctx, now=111)
    assert not ctx.h.agents["x-orch"].prompts  # no record yet: the words on screen mean nothing
    oa.write_json(ad.llm_path(ctx.project, "x-orch"), {"events": [{"ts": time.time() + 5, "type": "error", "name": "APIError",
                                                                   "message": "too many requests", "statusCode": 429, "isRetryable": True}]})
    r.st["x-orch"]["since"] = 0
    r.tick(ctx, now=200)
    r.tick(ctx, now=211)
    assert ctx.h.agents["x-orch"].prompts == [orchresume.ORCH_RESUME_TEXT]


def _wildcard(pattern: str):
    """opencode's Wildcard.match: `*` any characters, `?` one, anchored at both ends, a trailing ` *` optional."""
    import re

    def conv(p):
        return re.escape(p).replace(r"\*", ".*").replace(r"\?", ".")
    if pattern.endswith(" *"):
        return re.compile("^" + conv(pattern[:-2]) + "( .*)?$", re.S)
    return re.compile("^" + conv(pattern) + "$", re.S)


def asks(cmd: str, patterns) -> bool:
    return any(_wildcard(p).match(cmd) for p in patterns)


@pytest.mark.parametrize("patterns", [oa.OpenCodeV1.ASK_PATTERNS, oc2.ASK_PATTERNS], ids=["1.x", "2.x"])
def test_ask_patterns_cover_only_the_shapes_the_cli_accepts(patterns):
    for cmd in ("hctrl auto on approve --for 6h", "hctrl auto on approve --tab X --for 6h", "hctrl auto on",
                "herdr_ctl auto on approve --for 6h", "herdr_ctl auto on answer", "herdr_ctl auto on"):
        assert asks(cmd, patterns), cmd
    for cmd in ("hctrl send coder4 \"… 'hctrl auto on' 확인 규칙 …\"", "hctrl send coder4 \"auto mode … on …\"",
                "hctrl send coder4 \"hctrl auto *on* 패턴\"", "herdr_ctl send x \"... auto on ...\"", "hctrl run dev3 --detach",
                "hctrl auto", "hctrl auto off", "hctrl auto --tab X off", "hctrl status", "hctrl send a b", "herdr_ctl auto",
                "herdr_ctl auto --tab X off", "hctrl --project /x auto off", "hctrl auto only", "hctrl auto onboarding",
                "hctrl --project /p send x \"… auto on …\"", "hctrl send x \"… auto on …\"",
                "hctrl --project /p auto on approve", "hctrl --project=/p auto on approve",  # no rule: the CLI refuses them for an orchestrator
                "hctrl auto --tab X on approve"):  # the last one: not a rule's job, the CLI refuses an orchestrator's mixed order
        assert not asks(cmd, patterns), cmd


def test_1x_and_2x_ask_patterns_are_the_same_set():
    assert set(oa.OpenCodeV1.ASK_PATTERNS) == set(oc2.ASK_PATTERNS)
    assert len(set(oc2.ASK_PATTERNS)) == len(oc2.ASK_PATTERNS)


def test_orchestrator_ask_marker_restarts_a_running_orchestrator_once(tmp_path, fake_opencode):
    ctx = oo_ctx(tmp_path)
    fp = fingerprint(ctx.project, ctx.cfg.member("x-orch"))
    assert fp["ocask"] == 5
    for old in (None, 2, 3, 4):  # state from before the marker / from the wider pattern sets: one restart each
        ctx.state["applied"]["x-orch"].pop("ocask", None)
        if old:
            ctx.state["applied"]["x-orch"]["ocask"] = old
        assert {c.name: c.type for c in detect(ctx)} == {"x-orch": "restart"}
