"""agy (Google Antigravity CLI) support, step 1: start flags, validation, resume, restore detection, trust screen,
quota messages, the orchestrator's last typed prompt and input box, the settings page."""
import json
import textwrap

import pytest

from conftest import always_found, make_ctx, make_project
from herdr_ctl import agy
from herdr_ctl import orchestrator as orch_mod
from herdr_ctl import orchresume, runner
from herdr_ctl import unattended as ua
from herdr_ctl.config import agent_args, check_data
from herdr_ctl.up import fingerprint, launched_without_hctrl, resume_args, resume_id, up
from test_llm_progress import erring, run_one, audit_rows  # noqa: F401
from test_unattended import actx, cli_env  # noqa: F401  (the claude/opencode project of the shared runner fixtures)

CFG = """
session: agyS
tabs:
  T:
    orchestrator: { kind: agy, model: gemini-4-neon-high, effort: high }
    agents:
      a1: { kind: agy, permission: auto, model: claude-sonnet-5-5-low, effort: low }
      a2: { kind: agy }
      a3: { kind: agy, permission: bypass }
      a4: { kind: agy, permission: edit, args: ["--add-dir", "/tmp/x"] }
"""
SETTINGS = '{"permissions":{"allow":["command(hctrl)"],"deny":["write_file(*)"]}}'


@pytest.fixture
def agyctx(tmp_path):
    ctx = make_ctx(make_project(tmp_path, CFG, name="agyP"))
    return ctx


def cfg_check(tab_yaml: str):
    import yaml
    return check_data(yaml.safe_load(textwrap.dedent(tab_yaml)), which=always_found)


def errors(issues):
    return [i for i in issues if i.level == "error"]


# ------------------------------------------------------------------ start flags
def test_start_flags_per_permission_model_and_effort(agyctx):
    m = agyctx.cfg.member
    assert agent_args(m("a1")) == ["--model", "claude-sonnet-5-5-low", "--effort", "low", "--mode", "auto"]
    assert agent_args(m("a2")) == ["--mode", "accept-edits"]  # the work agent default is edit
    assert agent_args(m("a3")) == ["--dangerously-skip-permissions"]
    assert agent_args(m("a4")) == ["--add-dir", "/tmp/x", "--mode", "accept-edits"]  # the user's args stay, flags last


def test_orchestrator_readonly_is_accept_edits_with_the_allow_hctrl_deny_write_settings(agyctx):
    o = agyctx.cfg.member("T-orch") or next(x for x in agyctx.cfg.tab("T").members if x.type == "orch")
    assert o.permission == "readonly"
    args = agent_args(o)
    assert args == ["--model", "gemini-4-neon-high", "--effort", "high", "--mode", "accept-edits", "--settings", SETTINGS]
    assert json.loads(args[-1]) == {"permissions": {"allow": ["command(hctrl)"], "deny": ["write_file(*)"]}}


@pytest.mark.parametrize("perm,want", [("edit", ["--mode", "accept-edits"]), ("auto", ["--mode", "auto"]),
                                       ("bypass", ["--dangerously-skip-permissions"])])
def test_orchestrator_other_permissions_map_like_a_work_agent(perm, want):
    cfg, issues = cfg_check(f"""
        session: s
        tabs:
          T:
            orchestrator: {{ kind: agy, permission: {perm} }}
            agents: {{ a: {{ kind: agy }} }}
        """)
    assert not errors(issues)
    assert agent_args(cfg.tab("T").orchestrator) == want


# ------------------------------------------------------------------ validation
@pytest.mark.parametrize("perm", ["ask", "readonly"])
def test_work_agent_ask_and_readonly_are_config_errors(perm):
    _, issues = cfg_check(f"""
        session: s
        tabs:
          T:
            orchestrator: none
            agents: {{ a: {{ kind: agy, permission: {perm} }} }}
        """)
    errs = errors(issues)
    assert len(errs) == 1 and errs[0].path == "tabs.T.agents.a.permission" and "agy" in errs[0].message and "edit/auto/bypass" in errs[0].message


def test_orchestrator_ask_is_an_error_but_readonly_is_the_default():
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: { kind: agy, permission: ask }
            agents: { a: { kind: agy } }
        """)
    assert [i.path for i in errors(issues)] == ["tabs.T.orchestrator.permission"]
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: { kind: agy }
            agents: { a: { kind: agy } }
        """)
    assert not errors(issues)


def test_effort_and_model_are_accepted_and_bad_effort_is_an_error():
    cfg, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: none
            agents:
              a: { kind: agy, model: gemini-4-neon, effort: xhigh }
              b: { kind: agy, model: gemini-4-neon-high, effort: high }
        """)
    assert not issues
    assert cfg.member("a").effort == "xhigh" and cfg.member("a").model == "gemini-4-neon"
    assert cfg.member("b").effort == "high" and cfg.member("b").model == "gemini-4-neon-high"
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: none
            agents: { a: { kind: agy, model: gemini-4-neon-high, effort: low } }
        """)
    errs = errors(issues)
    assert [i.path for i in errs] == ["tabs.T.agents.a.effort"] and "충돌" in errs[0].message
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: none
            agents: { a: { kind: agy, effort: huge } }
        """)
    assert [i.path for i in errors(issues)] == ["tabs.T.agents.a.effort"]


def test_primary_agent_stays_opencode_only():
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: none
            agents: { a: { kind: agy, primary_agent: build } }
        """)
    assert any(i.path.endswith("primary_agent") and "opencode 전용" in i.message for i in issues)


def test_args_that_collide_with_flags_hctrl_sets_are_warned():
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: none
            agents:
              a: { kind: agy, model: m1, args: ["--mode=auto", "--settings", "--model", "--conversation=x"] }
              b: { kind: agy, args: ["--model", "--effort"] }
        """)
    warns = [i for i in issues if i.level == "warning" and i.path.endswith(".args")]
    assert len([i for i in warns if ".agents.a." in i.path]) == 4  # --mode, --settings, --model (a model is set), --conversation
    assert not [i for i in warns if ".agents.b." in i.path]  # --model / --effort only collide with a model / effort value


def test_dangerous_args_are_still_refused():
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: none
            agents: { a: { kind: agy, args: ["--dangerously-skip-permissions"] } }
        """)
    assert errors(issues)


def test_bypass_warns_and_no_model_mapping_warning_for_agy():
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: none
            agents: { a: { kind: agy, permission: bypass, model: gemini-4-neon-high } }
        """)
    msgs = " ".join(i.message for i in issues)
    assert "dangerously-skip-permissions" in msgs and "매핑을 모릅니다" not in msgs


def test_unattended_tab_no_longer_warns_about_agy_and_still_warns_about_other_kinds():
    _, issues = cfg_check("""
        session: s
        tabs:
          T:
            orchestrator: { kind: claude }
            unattended: questions
            agents: { a: { kind: agy }, g: { kind: gemini } }
        """)
    w = {i.path for i in issues if i.level == "warning" and "무인 응답" in i.message}
    assert "tabs.T.agents.g" in w and "tabs.T.agents.a" not in w  # agy answers through its screen (agyresp)


# ------------------------------------------------------------------ resume
def test_resume_argument_is_one_joined_argument():
    assert resume_args("agy", "ecdb7f94-161c-464f-9edf-17b610bc4fb0") == ["--conversation=ecdb7f94-161c-464f-9edf-17b610bc4fb0"]
    assert resume_args("claude", "abc12345") == ["--resume", "abc12345"]
    assert resume_args("opencode", "ses_abc12345") == ["--session", "ses_abc12345"]


def test_start_continues_the_conversation_and_puts_it_before_the_flags(agyctx):
    m = agyctx.cfg.member("a2")
    up(agyctx, start_watch=False)
    rec = agyctx.state.member("a2")
    agyctx.h.agents.pop("a2")
    from herdr_ctl.up import start_agent
    assert start_agent(agyctx, m, rec["pane_id"], resume="ecdb7f94-161c-464f-9edf-17b610bc4fb0") is None
    call = [c for c in agyctx.h.calls if c[0] == "agent_start" and c[1] == "a2"][-1]
    assert call[4][:3] == ("--conversation=ecdb7f94-161c-464f-9edf-17b610bc4fb0", "--mode", "accept-edits")
    assert call[4][3] == "--settings" and '"statusLine"' in call[4][4]  # the statusLine wrapper (hctrl statusline)
    assert call[4][5:7] == ("--no-server", "--add-dir") and len(call[4]) == 8  # the tool hooks (agywork)


def test_resume_id_needs_a_conversation_agy_knows(agyctx, tmp_path, monkeypatch):
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path / "agyhome"))
    m = agyctx.cfg.member("a2")
    cid = "ecdb7f94-161c-464f-9edf-17b610bc4fb0"
    sess = {"agent": "agy", "id": cid}
    assert resume_id(agyctx, m, sess) is None  # unknown to agy: a new conversation, not a warning in the pane
    (tmp_path / "agyhome" / "conversations").mkdir(parents=True)
    (tmp_path / "agyhome" / "conversations" / f"{cid}.db").write_text("")
    assert resume_id(agyctx, m, sess) == cid
    assert resume_id(agyctx, m, {"agent": "claude", "id": cid}) is None  # another kind's record


def test_a_missing_session_id_before_the_first_prompt_is_tolerated(agyctx):
    from herdr_ctl.up import live_session, remember_sessions
    up(agyctx, start_watch=False)
    agyctx.h.no_session = {"a2"}
    assert live_session(agyctx, "a2") is None
    remember_sessions(agyctx, agyctx.cfg.tab("T"))  # nothing found for a2: no crash, other members are still recorded


# ------------------------------------------------------------------ restore by herdr
def test_agy_started_by_herdr_without_hctrl_flags_is_detected(agyctx):
    up(agyctx, start_watch=False)
    for name in ("a1", "a2", "a3", "T-orch"):
        m = agyctx.cfg.member(name) or next(x for x in agyctx.cfg.tab("T").members if x.type == "orch")
        assert launched_without_hctrl(agyctx, m, agyctx.state.member(m.name)["pane_id"]) is False, name  # every hctrl start carries one
    a2 = agyctx.h.agents["a2"]
    a2.args = ["--conversation=ecdb7f94-161c-464f-9edf-17b610bc4fb0"]  # what herdr's restore types
    assert launched_without_hctrl(agyctx, agyctx.cfg.member("a2"), agyctx.state.member("a2")["pane_id"]) is True


def test_fingerprint_marks_agy_members_only(agyctx):
    assert fingerprint(agyctx.project, agyctx.cfg.member("a2"))["agy"] == 2
    claude = make_ctx(make_project(agyctx.project.root.parent, "session: c\ntabs:\n  T:\n    orchestrator: none\n    agents:\n      c1: { kind: claude }\n", name="clP"))
    assert "agy" not in fingerprint(claude.project, claude.cfg.member("c1"))


# ------------------------------------------------------------------ trust screen
TRUST = """Accessing workspace:

/tmp/x/agy1

Do you trust the contents of this project?

Antigravity CLI requires permission to read, edit, and execute files here.

> Yes, I trust this folder
  No, exit

  ↑/↓ Navigate · enter Confirm
"""


def test_trust_screen_is_recognised():
    assert agy.trust_prompt(TRUST)
    assert not agy.trust_prompt("> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)")


def test_blocked_start_on_the_trust_screen_tells_what_to_do(agyctx, monkeypatch):
    agyctx.h.start_status["a2"] = "blocked"
    monkeypatch.setattr(agyctx.h, "pane_read", lambda pane, lines=80, source="recent-unwrapped", ansi=False: TRUST)
    rep = up(agyctx, start_watch=False)
    why = rep.attention["a2"]
    assert why.startswith("agy가 이 폴더를 신뢰할지 묻고 있습니다. 창에서 'Yes, I trust this folder'를 선택하세요")
    assert "hctrl restart a2" in why


def test_blocked_start_for_another_reason_keeps_the_generic_text(agyctx, monkeypatch):
    agyctx.h.start_status["a2"] = "blocked"
    monkeypatch.setattr(agyctx.h, "pane_read", lambda pane, lines=80, source="recent-unwrapped", ansi=False: "something else")
    assert up(agyctx, start_watch=False).attention["a2"] == "시작 중 확인 대기(blocked) — 화면에서 응답 필요"


# ------------------------------------------------------------------ quota / usage limit
@pytest.mark.parametrize("line", ["You have exhausted your quota on this model.",
                                  "Your organization's prepaid balance is insufficient. Contact your administrator to add funds.",
                                  "5-hour usage limit reached"])
def test_limit_messages_are_their_own_kind(line):
    assert runner.classify_llm_error("● working\n" + line + "\n> ")[0] == "limit"
    assert agy.screen_limit("x\n" + line + "\ny") == line


def test_a_limit_does_not_hide_other_errors_and_other_errors_stay():
    assert runner.classify_llm_error("● API Error: 529 Overloaded")[0] == "retry"
    assert runner.classify_llm_error("● API Error: 401 invalid api key")[0] == "auth"
    assert runner.classify_llm_error("nothing wrong here") is None
    assert agy.screen_limit("all fine") is None


def test_limit_ends_a_step_at_once_without_resume_and_notifies(actx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HC_LLM_RETRY_S", "0.05")
    monkeypatch.setenv("HC_SETTLE_S", "0")
    n = erring(actx, line="You have exhausted your quota on this model.", then_ok_on=99)
    rec = run_one(actx)
    err = rec["steps"][0]["error"]
    assert rec["status"] == "failed" and err.startswith("LLM 사용 한도 도달 — 사용자 확인 필요") and "exhausted your quota" in err
    assert n["k"] == 1 and not rec["steps"][0].get("llm_resumes")  # no resume
    assert any(r["event"] == "llm_limit" for r in audit_rows(actx))
    assert [t for t, _ in actx.h.notifications if "LLM 사용 한도" in t]


ORCH_BOX = "─" * 40


def agy_orch_screen(line):
    return f"  ○ Thought\n  {line}\n{ORCH_BOX}\n>\n{ORCH_BOX}\n{FOOT_EMPTY}\n"


def test_agy_orchestrator_limit_is_announced_once_and_never_resumed(agyctx, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    up(agyctx, start_watch=False)
    oname = next(x.name for x in agyctx.cfg.tab("T").members if x.type == "orch")
    agyctx.h._pane(agyctx.h.agents[oname].pane_id).output = agy_orch_screen("5-hour usage limit reached")
    agyctx.h.agents[oname].status = "idle"
    r = orchresume.OrchResumer(agyctx.project, agyctx.h)
    said = []
    for t in (100, 110, 120, 200):
        said += r.tick(agyctx, now=t)
    assert len(said) == 1 and "LLM 사용 한도" in said[0]
    assert not [p for p in agyctx.h.agents[oname].prompts if p == orchresume.ORCH_RESUME_TEXT]
    assert [a["event"] for a in audit_rows(agyctx)] == ["llm_limit"]
    assert len([t for t, _ in agyctx.h.notifications if t == "LLM 사용 한도"]) == 1


def test_agy_orchestrator_screen_without_a_limit_is_left_alone(agyctx, monkeypatch):
    monkeypatch.setenv("HC_LLM_RETRY_S", "10")
    up(agyctx, start_watch=False)
    oname = next(x.name for x in agyctx.cfg.tab("T").members if x.type == "orch")
    agyctx.h._pane(agyctx.h.agents[oname].pane_id).output = agy_orch_screen("● API Error: 529 Overloaded")  # claude's form: agy retries by itself
    agyctx.h.agents[oname].status = "idle"
    r = orchresume.OrchResumer(agyctx.project, agyctx.h)
    assert [r.tick(agyctx, now=t) for t in (100, 110, 120, 200)] == [[], [], [], []]
    assert not [p for p in agyctx.h.agents[oname].prompts if p == orchresume.ORCH_RESUME_TEXT]  # only the role's first prompt went in


# ------------------------------------------------------------------ the orchestrator's last typed prompt
def row(step, text, source="USER_EXPLICIT", typ="USER_INPUT", at="2026-12-06T07:07:01Z"):
    return json.dumps({"step_index": step, "source": source, "type": typ, "status": "DONE", "created_at": at,
                       "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: x\n</ADDITIONAL_METADATA>"})


def write_transcript(home, cid, rows):
    p = home / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
    p.parent.mkdir(parents=True)
    p.write_text("\n".join(rows) + "\n")
    return p


def test_last_user_prompt_skips_hctrl_lines_and_reads_created_at(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path))
    cid = "17a0d082-d34c-41f2-a24e-07e9911003c1"
    write_transcript(tmp_path, cid, [
        row(0, "hello from the user", at="2026-12-06T07:06:09Z"),
        json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-06T07:06:10Z", "content": "hi"}),
        row(2, "typed by hand", at="2026-12-06T07:07:06Z"),
        row(3, "[hctrl] program-sent: reply PROG", at="2026-12-06T07:07:30Z"),
        row(4, "[hctrl] queued", at="2026-12-06T07:07:40Z"),
        row(5, "not a user step", source="MODEL"),
    ])
    from datetime import datetime
    assert agy.last_user_prompt(cid) == datetime.fromisoformat("2026-12-06T07:07:06+00:00").timestamp()


def test_last_user_prompt_none_cases(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path))
    cid = "17a0d082-d34c-41f2-a24e-07e9911003c1"
    assert agy.last_user_prompt(cid) is None  # no file
    write_transcript(tmp_path, cid, [row(0, "[hctrl] only ours")])
    assert agy.last_user_prompt(cid) is None
    assert agy.last_user_prompt("../etc/passwd") is None and agy.last_user_prompt("") is None


def test_last_user_prompt_reads_only_the_end_of_a_big_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path))
    monkeypatch.setattr(agy, "TAIL_BYTES", 600)
    cid = "17a0d082-d34c-41f2-a24e-07e9911003c1"
    rows = [row(0, "old typed", at="2026-12-06T07:00:00Z")] + [row(i, "[hctrl] x" * 5) for i in range(1, 12)]
    write_transcript(tmp_path, cid, rows)
    assert agy.last_user_prompt(cid) is None  # the old typed line is outside the tail that is read


def test_orchestrator_last_user_prompt_follows_herdrs_session(agyctx, tmp_path, monkeypatch):
    monkeypatch.setenv("HC_AGY_HOME", str(tmp_path))
    up(agyctx, start_watch=False)
    oname = next(x.name for x in agyctx.cfg.tab("T").members if x.type == "orch")
    cid = f"fake-{oname}-session"
    write_transcript(tmp_path, cid, [row(0, "do it", at="2026-12-06T07:06:09Z")])
    from datetime import datetime
    assert orch_mod.last_user_prompt(agyctx, oname) == datetime.fromisoformat("2026-12-06T07:06:09+00:00").timestamp()


# ------------------------------------------------------------------ the input box
BOX = "{body}\n" + "─" * 60 + "\n{box}\n" + "─" * 60 + "\n{footer}\n"
ANSI_BOX = "{body}\n\x1b[38;5;8m" + "─" * 60 + "\x1b[0m\n{box}\n\x1b[38;5;8m" + "─" * 60 + "\x1b[0m\n{footer}\n"
FOOT_EMPTY = "? for shortcuts" + " " * 40 + "accept-edits · Gemini 4 Neon · high"
FOOT_DRAFT = " " * 60 + "accept-edits · Gemini 4 Neon · high"
FOOT_STATUSLINE = "Gemini 4 Neon │ ✍️ 3% │ ⚡ herdr-ctrl (main*) │ ◑ medium"


@pytest.mark.parametrize("box,footer,want", [
    (">", FOOT_EMPTY, False),
    ("> ", FOOT_EMPTY, False),
    ("> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)", FOOT_EMPTY, False),
    ("> Plan mode: research & plan only (shift+tab to cycle)", FOOT_EMPTY, False),
    ("> Accept-edits mode: file edits auto-approved (shift+tab to cycle)", FOOT_EMPTY, False),
    ("> draft text not sent", FOOT_DRAFT, True),
    ("> abc", FOOT_DRAFT, True),
    ("> line1\n  line2", FOOT_DRAFT, True),
    ("> /he", FOOT_DRAFT, True),
    ("> typed but footer still shows the hint", FOOT_EMPTY, False),  # `? for shortcuts` means an empty box
    # plain-text fallback with statusLine (no `? for shortcuts` footer) and narrow-pane truncated mode hints
    ("> Auto mode: edits & safe commands auto-approved (shi...", FOOT_STATUSLINE, False),
    ("> Auto mode: edits & safe commands auto-approved (shi…", FOOT_STATUSLINE, False),
    ("> Plan mode: research & plan only (shi...", FOOT_STATUSLINE, False),
    ("> Accept-edits mode: file edits auto-approved…", FOOT_STATUSLINE, False),
    ("> Auto mode: please fix this", FOOT_STATUSLINE, True),
    ("> Auto mode: edits...\n  second line", FOOT_STATUSLINE, True),
])
def test_input_has_text_for_agy(box, footer, want):
    screen = BOX.format(body="  ○ Thought for 5s\n  Hello", box=box, footer=footer)
    assert agy.input_has_text(screen) is want
    assert orchresume.input_has_text("agy", screen) is want


@pytest.mark.parametrize("box,want", [
    ("\x1b[0m\x1b[38;5;12m> \x1b[0m\x1b[38;5;8mAuto mode: edits & safe commands auto-approved (shi...\x1b[0m", False),
    ("\x1b[38;5;12m> \x1b[0m\x1b[38;5;8mAu...\x1b[0m", False),
    ("\x1b[38;5;12m> \x1b[0m\x1b[38;5;8mAny new future placeholder\x1b[0m", False),
    ("\x1b[38;5;12m> \x1b[0m\x1b[90mgray hint\x1b[0m", False),
    ("\x1b[38;5;12m> \x1b[0m\x1b[7mA\x1b[0m\x1b[38;5;8muto...\x1b[0m", False),
    ("\x1b[0m\x1b[38;5;12m>\x1b[0m e/fanta/study/...\n  continuation", True),
])
def test_input_has_text_for_agy_ansi(box, want):
    screen = ANSI_BOX.format(body="  ○ Thought for 5s\n  Hello", box=box, footer=FOOT_STATUSLINE)
    assert agy.input_has_text(screen) is want
    assert orchresume.input_has_text("agy", screen) is want


def test_draft_in_pane_passes_ansi_for_agy_and_ignores_truncated_placeholder():
    calls = []
    screen = ANSI_BOX.format(
        body="  ○ Thought for 5s\n  Hello",
        box="\x1b[0m\x1b[38;5;12m> \x1b[0m\x1b[38;5;8mAuto mode: edits & safe commands auto-approved (shi...\x1b[0m",
        footer=FOOT_STATUSLINE,
    )

    class H:
        def pane_read(self, pane_id, lines=80, source="visible", ansi=False):
            calls.append((pane_id, lines, source, ansi))
            return screen if ansi else agy._ANSI_RE.sub("", screen)

    assert orchresume.draft_in_pane(H(), "w1:p1", "agy") is False
    assert calls == [("w1:p1", 80, "visible", True)]


def test_input_has_text_without_a_box_assumes_nothing():
    assert agy.input_has_text("no borders here") is False
    assert agy.input_has_text("") is False


# ------------------------------------------------------------------ the orchestrator cannot turn unattended mode on
def test_agy_orchestrator_is_refused_for_auto_on_but_the_user_is_not(agyctx):
    tab = agyctx.cfg.tab("T")
    assert tab.orchestrator.kind == "agy"
    why = ua.orch_permission_refusal(agyctx, tab, "orch")
    assert why is not None and "agy" in why and "확인창을 띄울 수 없습니다" in why
    assert ua.orch_permission_refusal(agyctx, tab, "user") is None


def test_agy_orchestrator_rules_point_to_the_ui_and_terminal(agyctx):
    from herdr_ctl.roles import _auto_on_lines
    text = "\n".join(_auto_on_lines(agyctx.project, agyctx.cfg.tab("T").orchestrator))
    assert "`hctrl auto on`이 거부됩니다" in text and "UI의 탭 화면" in text and "터미널" in text
    assert "/hctrl:auto가 아니라" in text.replace("`", "") or "`/hctrl:auto`가 아니라" in text
    assert "Persist to settings.json" in text


# ------------------------------------------------------------------ the settings page / UI server
def test_model_list_parsing():
    out = "Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\nclaude-sonnet-5-5-low\tClaude Sonnet 5.5 (Low)\n"

    class R:
        stdout = out
    assert agy.list_models(run=lambda *a, **k: R()) == [("gemini-4-neon-high", "Gemini 4 Neon (High)"),
                                                          ("claude-sonnet-5-5-low", "Claude Sonnet 5.5 (Low)")]

    def boom(*a, **k):
        raise OSError("no agy")
    assert agy.list_models(run=boom) == []


def test_ui_server_serves_the_agy_model_list():
    from herdr_ctl.ui import UIServer
    srv = UIServer(models=lambda: {}, agents=lambda: [], agy_models=lambda: [("gemini-4-neon-high", "Gemini 4 Neon (High)")])
    m = srv.models(wait=2.0)
    assert "agy" in m["kinds"] and m["agy"] == [["gemini-4-neon-high", "Gemini 4 Neon (High)"]] and m["agy_status"] == "ready"
    failing = UIServer(models=lambda: {}, agents=lambda: [], agy_models=lambda: [])
    f = failing.models(wait=2.0)
    assert f["agy"] == [] and f["agy_status"] == "failed"
    assert failing.models(wait=0)["agy_status"] == "failed"  # a failure is retried only on request (refresh)


def test_injected_opencode_loader_means_no_real_agy():
    from herdr_ctl.ui import UIServer
    srv = UIServer(models=lambda: {}, agents=lambda: [])
    assert srv.models(wait=2.0)["agy"] == []


# ------------------------------------------------------------------ the settings page (ui_page.html, run in node)
from test_duration_fields import FAKE  # noqa: E402
from test_tpl_edit_ui import needs_node, node, piece  # noqa: E402

PAGE_JS = "".join(piece(n) for n in (
    "PERMS", "permModes", "permKind", "PERM_HELP", "AGY_PERM_HELP", "permHelp", "permSelect",
    "EFFORTS", "EFFORT_HELP", "effortHelp", "AGY_EFFORT_RE", "AGY_LABEL_EFFORT_RE",
    "agyModelGroups", "agyModelState", "hasEffort", "modelProblem", "modelNotice", "modelControl", "effortControl", "newAutoOn", "setNewAuto", "autoPerm", "autoFor", "newAutoDefault", "refillAuto", "tabUnattended", "kindSelect", "tabCx",
)) + FAKE + \
    "const typing = new Set(); const TAB_CX = { changed() {} }; " \
    "const markFor = () => null; const roleButton = () => null; " \
    "S.models = { kinds: ['claude', 'opencode', 'agy'], claude: ['opus', 'sonnet', 'haiku'] }; S.ocMajor = 2; " \
    "globalThis.localStorage = { getItem: (k) => (k === 'hctrl.newAuto' ? 'off' : null), setItem() {} };  /* the new-agent auto default is on unless switched off; these tests are about other rules */"


@needs_node
def test_permission_choices_for_agy_and_the_others():
    r = node(PAGE_JS + """console.log(JSON.stringify({
      agent: permModes({kind: 'agy'}), orch: permModes({kind: 'agy'}, true), claude: permModes({kind: 'claude'}),
      none: permModes({kind: 'gemini'}), effort: [hasEffort({kind: 'agy'}), hasEffort({}), hasEffort({kind: 'opencode'})]}));""")
    assert r["agent"] == ["edit", "auto", "bypass"] and "ask" not in r["orch"] and r["orch"] == ["readonly", "edit", "auto", "bypass"]
    assert r["claude"] == ["ask", "edit", "auto", "readonly", "bypass"] and r["none"] == []
    assert r["effort"] == [True, True, False]


def switch(spec, kind, orch):
    return node(PAGE_JS + f"const spec = {json.dumps(spec)}; const sel = kindSelect(spec, TAB_CX, {str(orch).lower()});"
                f"sel.props.onchange({{target: {{value: {json.dumps(kind)}}}}}); console.log(JSON.stringify(spec));")


@needs_node
def test_switching_a_work_agent_to_agy_drops_what_does_not_fit():
    got = switch({"kind": "claude", "model": "opus", "permission": "ask", "effort": "low", "primary_agent": "x"}, "agy", False)
    assert got == {"kind": "agy", "effort": "low"}  # model of another kind, ask (no agy mode) and primary_agent go; effort stays
    got = switch({"kind": "claude", "permission": "readonly"}, "agy", False)
    assert got == {"kind": "agy"}  # a work agent has no readonly on agy
    assert switch({"kind": "claude", "permission": "bypass"}, "agy", False) == {"kind": "agy", "permission": "bypass"}


@needs_node
def test_switching_an_orchestrator_to_agy_keeps_readonly_and_drops_ask():
    assert switch({"kind": "claude", "permission": "readonly"}, "agy", True) == {"kind": "agy", "permission": "readonly"}
    assert switch({"kind": "claude", "permission": "ask"}, "agy", True) == {"kind": "agy"}


@needs_node
def test_switching_away_from_agy_drops_effort_for_kinds_without_it():
    assert switch({"kind": "agy", "effort": "high", "permission": "edit"}, "opencode", False) == {"kind": "opencode", "permission": "edit"}
    assert switch({"kind": "agy", "effort": "high"}, "claude", False) == {"kind": "claude", "effort": "high"}


def test_page_has_the_agy_pieces():
    from test_tpl_edit_ui import SRC
    assert 'kind === "agy"' in SRC and "agy_status" in SRC and "hasEffort(" in SRC and "AGY_PERM_HELP" in SRC


AGY_MODEL_FIXTURE = [
    ["gemini-4-neon-high", "Gemini 4 Neon (High)"],
    ["gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"],
    ["gemini-4-neon-medium", "Gemini 4 Neon (Medium)"],
    ["gemini-4-neon-low", "Gemini 4 Neon (Low)"],
    ["gemini-4-carbon-medium", "Gemini 4 Carbon (Medium)"],
    ["gemini-4-carbon-high", "Gemini 4 Carbon (High)"],
    ["gemini-4-carbon-low", "Gemini 4 Carbon (Low)"],
    ["gemini-pro-orchestrator", "Orchestrator (Carbon)"],
    ["claude-opus-5-5-low", "Claude Opus 5.5 (Low)"],
    ["claude-opus-5-5-high", "Claude Opus 5.5 (High)"],
]


@needs_node
def test_agy_model_groups_and_effort_separation():
    js = PAGE_JS + f"S.models.agy = {json.dumps(AGY_MODEL_FIXTURE)};" + r"""
    const groups = agyModelGroups(S.models.agy);
    const out = { groups: groups.map((g) => ({ base: g.base, label: g.label, levels: g.levels })) };

    // 1. select base model, then effort -> variant ID stored in model, no spec.effort
    const s1 = { kind: 'agy' };
    const m1 = modelControl(s1, (v) => { if (v === undefined) delete s1.model; else s1.model = v; });
    m1.props.onchange({ target: { value: 'gemini-4-neon' } });
    const e1 = effortControl(s1);
    e1.props.onchange({ target: { value: 'high' } });
    out.pick = { ...s1 };

    // 2. pick "(기본: agy 설정)" -> base model ID, no spec.effort
    const e1b = effortControl(s1);
    e1b.props.onchange({ target: { value: '' } });
    out.clearEffort = { ...s1 };

    // 3. switch from neon-low to carbon -> preserves supported 'low'
    const s2 = { kind: 'agy', model: 'gemini-4-neon-low' };
    modelControl(s2, (v) => { if (v === undefined) delete s2.model; else s2.model = v; })
      .props.onchange({ target: { value: 'gemini-4-carbon' } });
    out.switchKeep = { ...s2 };

    // 4. switch from neon-xhigh to carbon -> drops unsupported 'xhigh'
    const s3 = { kind: 'agy', model: 'gemini-4-neon-xhigh' };
    modelControl(s3, (v) => { if (v === undefined) delete s3.model; else s3.model = v; })
      .props.onchange({ target: { value: 'gemini-4-carbon' } });
    out.switchDrop = { ...s3 };

    // 5. orchestrator model has no effort; shows disabled control, hand-edited effort stays clearable
    const s4 = { kind: 'agy', model: 'gemini-4-neon-high' };
    modelControl(s4, (v) => { if (v === undefined) delete s4.model; else s4.model = v; })
      .props.onchange({ target: { value: 'gemini-pro-orchestrator' } });
    const e4 = effortControl(s4);
    out.orchAfterSwitch = {
      ...s4,
      hasEffort: hasEffort(s4),
      disabled: !!e4.props.disabled,
      opts: e4.kids.flat().filter(Boolean).map((k) => [k.props.value, k.textContent]),
      help: effortHelp(s4),
      neonHelpIsDefault: effortHelp({ kind: 'agy', model: 'gemini-4-neon-high' }) === EFFORT_HELP,
    };
    const s4bad = { kind: 'agy', model: 'gemini-pro-orchestrator', effort: 'low' };
    const e4bad = effortControl(s4bad);
    out.orchBad = {
      hasEffort: hasEffort(s4bad),
      disabled: !!e4bad.props.disabled,
      opts: e4bad.kids.flat().filter(Boolean).map((k) => [k.props.value, k.textContent, !!k.props.selected]),
    };

    // 6. conflicting model + effort shows __conflict and resolves when effort is picked
    const s5 = { kind: 'agy', model: 'gemini-4-neon-high', effort: 'low' };
    const e5 = effortControl(s5);
    out.conflictOpts = e5.kids.flat().filter(Boolean).map((k) => [k.props.value, k.textContent, !!k.props.selected]);
    e5.props.onchange({ target: { value: 'low' } });
    out.conflictResolved = { ...s5 };

    // 7. claude model/effort controls keep separate fields
    const sc = { kind: 'claude', model: 'opus', effort: 'high' };
    effortControl(sc).props.onchange({ target: { value: 'max' } });
    out.claude = { ...sc, hasEffort: hasEffort(sc) };

    console.log(JSON.stringify(out));
    """
    r = node(js)
    assert r["groups"] == [
        {"base": "gemini-4-neon", "label": "Gemini 4 Neon", "levels": ["low", "medium", "high", "xhigh"]},
        {"base": "gemini-4-carbon", "label": "Gemini 4 Carbon", "levels": ["low", "medium", "high"]},
        {"base": "gemini-pro-orchestrator", "label": "Orchestrator (Carbon)", "levels": []},
        {"base": "claude-opus-5-5", "label": "Claude Opus 5.5", "levels": ["low", "high"]},
    ]
    assert r["pick"] == {"kind": "agy", "model": "gemini-4-neon-high"}
    assert r["clearEffort"] == {"kind": "agy", "model": "gemini-4-neon"}
    assert r["switchKeep"] == {"kind": "agy", "model": "gemini-4-carbon-low"}
    assert r["switchDrop"] == {"kind": "agy", "model": "gemini-4-carbon"}
    assert r["orchAfterSwitch"] == {
        "kind": "agy",
        "model": "gemini-pro-orchestrator",
        "hasEffort": True,
        "disabled": True,
        "opts": [["", "(이 모델은 effort 미지원)"]],
        "help": "이 모델은 effort를 지원하지 않습니다.",
        "neonHelpIsDefault": True,
    }
    assert r["orchBad"]["hasEffort"] is True
    assert r["orchBad"]["disabled"] is False
    assert ["low", "low (지원 안 함)", True] in r["orchBad"]["opts"]
    assert ["__conflict", "low (모델과 충돌)", True] in r["conflictOpts"]
    assert r["conflictResolved"] == {"kind": "agy", "model": "gemini-4-neon-low"}
    assert r["claude"] == {"kind": "claude", "model": "opus", "effort": "max", "hasEffort": True}


# ------------------------------------------------------------------ B1: the herdr integration of agy is called antigravity-cli
def test_integration_names_only_agy_differs():
    from herdr_ctl.herdr import AGENT_KINDS, integration_name
    assert integration_name("agy") == "antigravity-cli"
    assert all(integration_name(k) == k for k in AGENT_KINDS if k != "agy")


def check_with(integrations):
    import yaml
    data = yaml.safe_load("session: s\ntabs:\n  T:\n    orchestrator: none\n    agents: { a: { kind: agy } }\n")
    _, issues = check_data(data, which=always_found, integrations=integrations)
    return [i for i in issues if "연동" in i.message]


def test_installed_antigravity_integration_gives_no_warning():
    assert check_with({"claude": "current", "antigravity-cli": "current"}) == []


def test_missing_integration_names_the_right_install_command():
    w = check_with({"claude": "current", "antigravity-cli": "not"})
    assert len(w) == 1 and "herdr integration install antigravity-cli" in w[0].message and "'antigravity-cli'" in w[0].message
    assert len(check_with({"claude": "current"})) == 1  # not listed at all
    assert "install agy" not in w[0].message


def test_other_kinds_keep_their_own_name():
    import yaml
    data = yaml.safe_load("session: s\ntabs:\n  T:\n    orchestrator: none\n    agents: { a: { kind: claude } }\n")
    _, issues = check_data(data, which=always_found, integrations={"claude": "not"})
    assert [i for i in issues if "herdr integration install claude" in i.message]


# ------------------------------------------------------------------ B2: a trust screen drawn right after a successful start
@pytest.fixture
def late_block(agyctx, monkeypatch):
    """`herdr agent start` succeeds, the CLI then sits blocked on a screen (what real herdr did in j0052)."""
    monkeypatch.setenv("HC_START_BLOCK_S", "0.4")
    real = agyctx.h.agent_start

    def start(name, kind, pane_id, args=None, timeout_ms=60000):
        res = real(name, kind, pane_id, args, timeout_ms)
        agyctx.h.agents[name].status = "blocked"
        return res
    monkeypatch.setattr(agyctx.h, "agent_start", start)
    return agyctx


def test_success_then_trust_screen_leaves_the_trust_attention_and_sends_no_prompt(late_block, monkeypatch):
    monkeypatch.setattr(late_block.h, "pane_read", lambda pane, lines=80, source="recent-unwrapped", ansi=False: TRUST)
    rep = up(late_block, start_watch=False)
    for name in ("a1", "a2", "T-orch" if "T-orch" in late_block.h.agents else next(x.name for x in late_block.cfg.tab("T").members if x.type == "orch")):
        assert rep.attention[name].startswith("agy가 이 폴더를 신뢰할지 묻고 있습니다. 창에서 'Yes, I trust this folder'를 선택하세요"), name
        assert late_block.h.agents[name].prompts == [], name  # the role prompt was not typed into the blocked screen
    assert late_block.state["attention"]["a2"] == rep.attention["a2"]


def test_success_then_another_block_keeps_the_generic_text_and_no_prompt(late_block, monkeypatch):
    monkeypatch.setattr(late_block.h, "pane_read", lambda pane, lines=80, source="recent-unwrapped", ansi=False: "Some other question?")
    rep = up(late_block, start_watch=False)
    assert rep.attention["a2"] == "시작 중 확인 대기(blocked) — 화면에서 응답 필요"
    assert late_block.h.agents["a2"].prompts == []


def test_an_unblocked_start_still_gets_its_first_prompt(agyctx, monkeypatch):
    monkeypatch.setenv("HC_START_BLOCK_S", "0.3")
    rep = up(agyctx, start_watch=False)
    assert not rep.attention
    assert len(agyctx.h.agents["a2"].prompts) == 1 and agyctx.h.agents["a2"].prompts[0].startswith("[hctrl]")


# ------------------------------------------------------------------ B3: an agy readonly orchestrator cannot write a handoff file
def test_which_agy_members_cannot_write_a_handoff(agyctx):
    orch = next(x for x in agyctx.cfg.tab("T").members if x.type == "orch")
    assert agy.handoff_blocked(orch) and not agy.handoff_blocked(agyctx.cfg.member("a1"))  # a work agent writes freely
    orch.permission = "edit"
    assert not agy.handoff_blocked(orch)


@pytest.fixture
def live_agy(agyctx, monkeypatch):
    from herdr_ctl import watch as watch_mod
    monkeypatch.setattr(watch_mod, "START_CHECK_S", 0.0)
    monkeypatch.setenv("HC_START_BLOCK_S", "0")
    up(agyctx, start_watch=False)
    for a in agyctx.h.agents.values():
        a.status = "idle"

    def on_prompt(agent, text):
        if text == "/exit":
            agyctx.h.kill_agent(agent.name)
            return "idle"
        return "done"
    agyctx.h.default_on_prompt = on_prompt
    calls = []
    monkeypatch.setattr(watch_mod, "collect_handoff", lambda ctx, name, t: calls.append(name) or (_ for _ in ()).throw(AssertionError("asked for a handoff")))
    agyctx.handoff_calls = calls
    return agyctx


def test_restart_with_handoff_of_an_agy_readonly_orchestrator_starts_without_one_and_says_why(live_agy):
    from herdr_ctl.watch import restart
    oname = next(x.name for x in live_agy.cfg.tab("T").members if x.type == "orch")
    msg = restart(live_agy, oname, handoff=True)  # [f]: a new conversation with a handoff
    assert msg.startswith(f"{oname}: 재시작 완료") and agy.NO_HANDOFF_NOTICE in msg
    assert "인수인계 없이 시작합니다" in msg and "같은 대화 이어가기" in msg
    assert live_agy.handoff_calls == []  # the agent was never asked to write a file
    assert oname in live_agy.h.agents  # and it runs again


def test_no_handoff_restart_and_same_conversation_restart_need_no_notice(live_agy):
    from herdr_ctl.watch import restart
    oname = next(x.name for x in live_agy.cfg.tab("T").members if x.type == "orch")
    assert agy.NO_HANDOFF_NOTICE not in restart(live_agy, oname, handoff=False)


def test_a_work_agent_and_a_writable_orchestrator_still_hand_off(live_agy, monkeypatch):
    from herdr_ctl import watch as watch_mod
    from herdr_ctl.watch import restart
    got = []

    def fake_collect(ctx, name, timeout_s, keep=None):
        got.append(name)
        p = ctx.project.handoff_dir / f"{name}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("state\n")
        return p
    monkeypatch.setattr(watch_mod, "collect_handoff", fake_collect)
    msg = restart(live_agy, "a2", handoff=True)
    assert got == ["a2"] and agy.NO_HANDOFF_NOTICE not in msg
    orch = next(x for x in live_agy.cfg.tab("T").members if x.type == "orch")
    orch.permission = "edit"  # accept-edits without the deny rule: it can write the file
    restart(live_agy, orch.name, handoff=True)
    assert got == ["a2", orch.name]


def test_readonly_settings_still_deny_all_writes():
    """The measured reason for the restart rule: no allow rule can open one path under `deny write_file(*)`."""
    assert agy.ORCH_READONLY_SETTINGS["permissions"]["deny"] == ["write_file(*)"]
    assert all(not r.startswith("write_file") for r in agy.ORCH_READONLY_SETTINGS["permissions"]["allow"])


@needs_node
def test_unattended_bypass_option_and_tab_cx():
    js = PAGE_JS + r"""
    const findBypass = (sel) => sel.kids.flat().filter(Boolean).find((k) => k.props && k.props.value === "bypass");
    const optInfo = (o) => o ? { value: o.props.value, text: o.textContent, disabled: !!o.props.disabled, selected: !!o.props.selected } : null;

    const out = { off: {}, on: {}, existing: {}, cx: {} };

    for (const kind of ["agy", "claude"]) {
      for (const [role, dflt] of [["agent", "edit"], ["orch", "readonly"]]) {
        const key = `${kind}_${role}`;
        out.off[key] = optInfo(findBypass(permSelect({ kind }, dflt, PERMS, { changed() {}, unattended: false })));
        out.on[key + "_unset"] = optInfo(findBypass(permSelect({ kind }, dflt, PERMS, { changed() {}, unattended: true })));
        out.on[key + "_edit"] = optInfo(findBypass(permSelect({ kind, permission: "edit" }, dflt, PERMS, { changed() {}, unattended: true })));

        const spec = { kind, permission: "bypass" };
        const sel = permSelect(spec, dflt, PERMS, { changed() {}, unattended: true });
        const before = optInfo(findBypass(sel));
        const nextVal = role === "orch" ? "readonly" : "edit";
        sel.props.onchange({ target: { value: nextVal } });
        out.existing[key] = { before, afterPerm: spec.permission };
      }
    }

    out.cx = {
      undef: tabCx("t1", {}).unattended,
      off: tabCx("t1", { unattended: "off" }).unattended,
      questions: tabCx("t1", { unattended: "questions" }).unattended,
      approve: tabCx("t1", { unattended: "approve" }).unattended,
    };

    console.log(JSON.stringify(out));
    """
    r = node(js)
    for key in ("agy_agent", "agy_orch", "claude_agent", "claude_orch"):
        assert r["off"][key] == {"value": "bypass", "text": "bypass", "disabled": False, "selected": False}
        assert r["on"][key + "_unset"] == {"value": "bypass", "text": "bypass (무인 모드 불가)", "disabled": True, "selected": False}
        assert r["on"][key + "_edit"] == {"value": "bypass", "text": "bypass (무인 모드 불가)", "disabled": True, "selected": False}
        expected_next = "readonly" if key.endswith("_orch") else "edit"
        assert r["existing"][key] == {
            "before": {"value": "bypass", "text": "bypass (무인 모드 불가)", "disabled": False, "selected": True},
            "afterPerm": expected_next,
        }
    assert r["cx"] == {"undef": False, "off": False, "questions": True, "approve": True}


def test_start_agent_records_pending_brief_on_all_three_failure_paths(late_block, monkeypatch):
    import herdr_ctl.up as up_mod
    from herdr_ctl.herdr import HerdrError

    m1 = late_block.cfg.member("a1")
    h1 = late_block.h
    late_block.state["members"].setdefault(m1.name, {})

    # 1. agent_not_ready
    def fail_ready(*a, **k):
        raise HerdrError("agent_not_ready", "timed out")

    monkeypatch.setattr(h1, "agent_start", fail_ready)
    up_mod.start_agent(late_block, m1, "w1:p1")
    assert late_block.state["members"][m1.name].get("pending_brief")

    # 2. _blocked_after_start (trust screen)
    late_block.state["members"][m1.name].pop("pending_brief", None)
    monkeypatch.setattr(h1, "agent_start", lambda *a, **k: None)
    monkeypatch.setattr(up_mod, "_blocked_after_start", lambda *a, **k: "trust")
    up_mod.start_agent(late_block, m1, "w1:p1")
    assert late_block.state["members"][m1.name].get("pending_brief")

    # 3. agent_prompt HerdrError
    late_block.state["members"][m1.name].pop("pending_brief", None)
    monkeypatch.setattr(up_mod, "_blocked_after_start", lambda *a, **k: None)
    monkeypatch.setattr(h1, "pane_read", lambda *a, **k: "● ok\n" + "─" * 30 + "\n>\n" + "─" * 30 + "\n")

    def fail_prompt(*a, **k):
        raise HerdrError("prompt_failed", "prompt failed")

    monkeypatch.setattr(h1, "agent_prompt", fail_prompt)
    up_mod.start_agent(late_block, m1, "w1:p1")
    assert late_block.state["members"][m1.name].get("pending_brief")


def test_deliver_pending_briefs_gates_and_delivers(late_block, monkeypatch):
    import herdr_ctl.watch as watch_mod

    up(late_block, start_watch=False)
    ctx, m, h = late_block, late_block.cfg.member("a1"), late_block.h
    h.agents[m.name].prompts.clear()

    # 1. No pending_brief -> returns [] without calling agent_prompt
    assert watch_mod.deliver_pending_briefs(ctx.project, h) == []
    assert h.agents[m.name].prompts == []

    # Set pending_brief
    ctx.state["members"].setdefault(m.name, {})["pending_brief"] = "/tmp/brief.md"
    ctx.state["members"][m.name]["attention"] = "trust"
    ctx.state.save()

    # 2. Blocked status -> not delivered
    h.agents[m.name].status = "blocked"
    assert watch_mod.deliver_pending_briefs(ctx.project, h) == []
    assert h.agents[m.name].prompts == []
    assert ctx.state["members"][m.name].get("pending_brief") == "/tmp/brief.md"

    # 3. Trust screen -> not delivered
    h.agents[m.name].status = "idle"
    monkeypatch.setattr(h, "pane_read", lambda *a, **k: TRUST)
    assert watch_mod.deliver_pending_briefs(ctx.project, h) == []
    assert h.agents[m.name].prompts == []

    # 4. Input has text -> not delivered
    monkeypatch.setattr(h, "pane_read", lambda *a, **k: "● ok\n" + "─" * 30 + "\n> draft text\n" + "─" * 30 + "\n")
    assert watch_mod.deliver_pending_briefs(ctx.project, h) == []
    assert h.agents[m.name].prompts == []

    # 5. Idle + empty input -> delivers once, clears pending_brief & attention, sets started_at
    monkeypatch.setattr(h, "pane_read", lambda *a, **k: "● ok\n" + "─" * 30 + "\n>\n" + "─" * 30 + "\n")
    lines = watch_mod.deliver_pending_briefs(ctx.project, h)
    assert len(lines) == 1
    assert len(h.agents[m.name].prompts) == 1
    from herdr_ctl.state import State
    full_st = State(ctx.project)
    st = full_st["members"][m.name]
    assert "pending_brief" not in st
    assert m.name not in full_st.get("attention", {})
    assert st.get("started_at")

    # 6. Re-calling does not duplicate
    assert watch_mod.deliver_pending_briefs(ctx.project, h) == []
    assert len(h.agents[m.name].prompts) == 1


def test_runner_prepends_pending_brief_once(late_block, monkeypatch):
    import herdr_ctl.runner as rn

    up(late_block, start_watch=False)
    ctx, m, h = late_block, late_block.cfg.member("a1"), late_block.h
    ctx.state["members"].setdefault(m.name, {})["pending_brief"] = "/tmp/role.md"
    ctx.state.save()
    h.agents[m.name].status = "idle"
    monkeypatch.setattr(h, "pane_read", lambda *a, **k: "● ok\n" + "─" * 30 + "\n>\n" + "─" * 30 + "\n")

    sent = []
    monkeypatch.setattr(h, "agent_prompt", lambda name, text, **kw: (sent.append(text), {"agent": {"agent_status": "idle"}})[1])
    monkeypatch.setattr(rn.Runner, "_finish_turn", lambda self, step, name, out, blocked, deadline: ("done", None))

    rec1 = rn.create_job(ctx.project, m.name, "do task 1", 10)
    rn.execute(ctx, rec1)
    assert sent[0].startswith("[hctrl] 먼저 /tmp/role.md 파일을 읽고 그 역할과 규칙을 따르세요.")
    assert "do task 1" in sent[0]
    assert "pending_brief" not in ctx.state["members"][m.name]

    rec2 = rn.create_job(ctx.project, m.name, "do task 2", 10)
    rn.execute(ctx, rec2)
    assert not sent[1].startswith("[hctrl] 먼저 /tmp/role.md")
    assert "do task 2" in sent[1]


def test_orchestrator_ask_prepends_pending_brief_once(late_block, monkeypatch):
    import herdr_ctl.orchestrator as orch_mod

    up(late_block, start_watch=False)
    ctx, h = late_block, late_block.h
    orch = next(x for x in ctx.cfg.tab("T").members if x.type == "orch")
    orch.kind = "agy"
    ctx.state["members"][orch.name] = {"pending_brief": "/tmp/orch_role.md"}
    ctx.state.save()
    h.agents[orch.name].status = "idle"
    monkeypatch.setattr(h, "pane_read", lambda *a, **k: "● ok\n" + "─" * 30 + "\n>\n" + "─" * 30 + "\n")

    sent = []
    monkeypatch.setattr(h, "agent_prompt", lambda name, text, **kw: (sent.append(text), {"agent": {"agent_status": "idle"}})[1])

    orch_mod.ask(ctx, "T", "first question")
    assert sent[0].startswith("[hctrl] 먼저 /tmp/orch_role.md 파일을 읽고 그 역할과 규칙을 따르세요.")
    assert "first question" in sent[0]
    assert "pending_brief" not in ctx.state["members"][orch.name]

    orch_mod.ask(ctx, "T", "second question")
    assert sent[1] == "second question"


def test_orchestrator_permission_outside_advanced_settings():
    from test_tpl_edit_ui import SRC

    start = SRC.index("function renderOrch(")
    end = SRC.index("\nfunction ", start + 1)
    body = SRC[start:end]

    effort_pos = body.index("effortControl(")
    perm_pos = body.index("permSelect(o,")
    goal_pos = body.index("프로젝트 목표")
    adv_pos = body.index('class: "adv"')
    assert effort_pos < perm_pos < goal_pos < adv_pos

    assert "고급 설정 (역할 정책 · 무인 모드)" in body
    cb_start = body.index("changedBits")
    cb_line = body[cb_start : body.index("\n", cb_start)]
    assert '"권한 "' not in cb_line


@needs_node
def test_new_auto_default_is_on_and_follows_kind_unattended_and_orchestrator_rules():
    # `pick`: a work agent the page just made (claude, default filled in), then switched to another kind
    r = node(PAGE_JS + """
    const store = {}; globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
    const pick = (kind, orch, cx, spec) => { spec = spec || (orch ? {kind: 'claude'} : newAutoDefault({kind: 'claude'}, false)); kindSelect(spec, cx || TAB_CX, orch).props.onchange({target: {value: kind}}); return spec.permission || null; };
    const unatt = { changed() {}, unattended: true };
    const on = {
      oc: pick('opencode', false), claude: pick('claude', false), agy: pick('agy', false),
      orch: pick('opencode', true), kept: pick('opencode', false, null, {kind: 'claude', permission: 'edit'}),
      ocUnatt: pick('opencode', false, unatt), claudeUnatt: pick('claude', false, unatt), agyUnatt: pick('agy', false, unatt),
      ocTpl: pick('opencode', false, { changed() {}, tabUnattended: () => true }) };
    store['hctrl.newAuto'] = 'off';
    const off = pick('opencode', false);
    console.log(JSON.stringify({ on, off }));""")
    assert r["on"] == {"oc": "auto", "claude": "auto", "agy": "edit", "orch": None, "kept": "edit",
                       "ocUnatt": "edit", "claudeUnatt": "auto", "agyUnatt": "edit", "ocTpl": "edit"}
    assert r["off"] is None


@needs_node
def test_new_auto_default_edge_cases_storage_blocked_ocmajor_and_other_kinds():
    r = node(PAGE_JS + """
    globalThis.localStorage = { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('blocked'); } };
    const blocked = newAutoDefault({kind: 'opencode'}, false), blockedOn = newAutoOn();
    setNewAuto(false);  // must not throw when storage is blocked
    globalThis.localStorage = { getItem: () => null, setItem: () => {} };
    const fresh = newAutoOn();
    S.ocMajor = 1;
    const oc1 = newAutoDefault({kind: 'opencode'}, false);
    console.log(JSON.stringify({ blocked, blockedOn, fresh, oc1,
      emptyPerm: newAutoDefault({kind: 'claude', permission: ''}, false),
      gemini: newAutoDefault({kind: 'gemini'}, false), nullSpec: newAutoDefault(null, false),
      tabNull: tabUnattended(null), tabOff: tabUnattended({unattended: 'off'}), tabOn: tabUnattended({unattended: 'on'}) }));""")
    assert r == {"blocked": {"kind": "opencode", "permission": "auto"}, "blockedOn": True, "fresh": True,
                 "oc1": {"kind": "opencode", "permission": "edit"},
                 "emptyPerm": {"kind": "claude", "permission": "auto"}, "gemini": {"kind": "gemini", "permission": "edit"},
                 "nullSpec": None, "tabNull": False, "tabOff": False, "tabOn": True}


@needs_node
def test_add_agents_gives_new_work_agents_auto_unless_the_option_is_off():
    pre = "".join(piece(n) for n in ("DEFAULT_ROLES", "ROLE_NAMES", "addAgents", "newAutoOn", "autoPerm", "autoFor", "newAutoDefault", "tabUnattended", "permModes", "PERMS"))
    js = pre + FAKE + """
    const store = {}; globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
    S.ocMajor = 2; const birth = (n, s) => s; const uniqueName = (b) => b;
    const mk = (t) => { t.agents = {}; addAgents('w', t, 2); return Object.values(t.agents).map((a) => a.kind + ':' + (a.permission || '-')); };
    const on = mk({}), unatt = mk({unattended: 'approve'});
    store['hctrl.newAuto'] = 'off'; const off = mk({});
    console.log(JSON.stringify({ on, unatt, off }));"""
    r = node(js)
    assert r == {"on": ["claude:auto", "opencode:auto"], "unatt": ["claude:auto", "opencode:edit"], "off": ["claude:-", "opencode:-"]}


@needs_node
def test_switching_to_opencode_in_an_unattended_tab_drops_an_auto_carried_over_from_another_kind():
    r = node(PAGE_JS + """
    const sw = (spec, kind, orch, cx) => { kindSelect(spec, cx, orch).props.onchange({target: {value: kind}}); return spec.permission || null; };
    const unatt = { changed() {}, unattended: true }, tpl = { changed() {}, tabUnattended: () => true }, attended = { changed() {} };
    console.log(JSON.stringify({
      tab: sw({kind: 'claude', permission: 'auto'}, 'opencode', false, unatt),
      tpl: sw({kind: 'claude', permission: 'auto'}, 'opencode', false, tpl),
      attended: sw({kind: 'claude', permission: 'auto'}, 'opencode', false, attended),
      toClaude: sw({kind: 'agy', permission: 'auto'}, 'claude', false, unatt),
      other: sw({kind: 'claude', permission: 'edit'}, 'opencode', false, unatt) }));""")
    assert r == {"tab": None, "tpl": None, "attended": "auto", "toClaude": "auto", "other": "edit"}


AUTO_JS = PAGE_JS + "".join(piece(n) for n in ("refillTab", "autoKeys", "restoreAuto")) + \
    "const store = {}; globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };"


@needs_node
def test_the_filled_in_permission_follows_the_unattended_mode_and_a_picked_one_stays():
    r = node(AUTO_JS + """
    const t = { agents: { c: newAutoDefault({kind: 'claude'}, false), o: newAutoDefault({kind: 'opencode'}, false),
                          mine: newAutoDefault({kind: 'opencode'}, false), old: {kind: 'opencode'}, set: {kind: 'claude', permission: 'ask'} } };
    permSelect(t.agents.mine, 'edit', PERMS, { changed() {} }).props.onchange({ target: { value: 'auto' } });
    const look = () => Object.fromEntries(Object.entries(t.agents).map(([n, a]) => [n, a.permission || null]));
    const out = { start: look() };
    t.unattended = 'approve'; refillTab(t); out.on = look();
    delete t.unattended; refillTab(t); out.off = look();
    store['hctrl.newAuto'] = 'off'; t.unattended = 'questions'; refillTab(t); out.optionOff = look();
    console.log(JSON.stringify(out));""")
    start = {"c": "auto", "o": "auto", "mine": "auto", "old": None, "set": "ask"}
    assert r["start"] == start and r["off"] == start
    assert r["on"] == {**start, "o": "edit"}  # `mine` was picked by hand: config check reports it, the page does not change it
    assert r["optionOff"] == {**start, "c": None, "o": None}


@needs_node
def test_an_agent_the_page_did_not_fill_is_not_filled_on_a_kind_change():
    r = node(AUTO_JS + """
    const spec = {kind: 'agy'};  // an existing agent that leaves permission out: it means edit and stays that way
    kindSelect(spec, { changed() {} }).props.onchange({ target: { value: 'claude' } });
    console.log(JSON.stringify(spec));""")
    assert r == {"kind": "claude"}


@needs_node
def test_the_marks_survive_a_draft():
    r = node(AUTO_JS + """
    const data = { tabs: { w: { agents: { a: newAutoDefault({kind: 'claude'}, false), b: {kind: 'claude', permission: 'auto'} } } } };
    const keys = autoKeys(data), back = JSON.parse(JSON.stringify(data));
    autoPerm = new WeakSet(); restoreAuto(back, [...keys, 'w/gone', 'x/a']);
    for (const a of Object.values(back.tabs.w.agents)) refillAuto(Object.assign(a, {kind: 'agy'}), false);
    console.log(JSON.stringify({ keys, a: back.tabs.w.agents.a.permission, b: back.tabs.w.agents.b.permission }));""")
    assert r == {"keys": ["w/a"], "a": "edit", "b": "auto"}


def test_the_page_keeps_the_marks_and_templates_store_only_what_was_picked():
    from test_tpl_edit_ui import SRC
    assert "delete spec.permission; newAutoDefault(spec, tabUnattended(t));" in SRC  # starter config, option respected
    assert "autoPerm = new WeakSet();  // saved" in SRC and "auto_perm: autoKeys(S.data)" in SRC
    assert SRC.count("restoreAuto(S.data") == 2 and SRC.count("refillTab(t)") >= 2
    assert 'o.tab.agents[editTplFreeName(o, "agent")] = { kind: "claude", model: "sonnet", role: "" };' in SRC

