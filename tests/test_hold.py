"""The hold list (docs/hctrl_nonstop.md §3.5): recording refused commands, `hctrl hold`, and what tabs, status,
wait, run-end notices and the settings UI show of them."""
import subprocess
import threading

import pytest
from conftest import always_found

from herdr_ctl import cli, hold
from herdr_ctl import tabops as T
from herdr_ctl.runner import save_run, summary
from herdr_ctl.state import acquire, read_json
from herdr_ctl.up import status, up


def put(project, h=None, command="echo ran >> ran.txt", cwd=None, agent="x1", tab="X", **kw):
    return hold.record(project, h, tab=tab, agent=agent, command=command, cwd=str(cwd or project.root),
                       reason="push는 사용자가 정합니다", **kw)


def yes(_question):
    return True


def ran(project) -> str:
    f = project.root / "ran.txt"
    return f.read_text() if f.exists() else ""


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.email=a@b.c", "-c", "user.name=t", *args],
                   check=True, capture_output=True)


def test_record_keeps_the_item_and_tells_the_user_once(ctx):
    p = ctx.project
    acquire(p, "x1", "j0007")
    first = put(p, ctx.h, command="git push origin main\n" + "x" * 200)
    again = put(p, ctx.h, command="git push origin main\n" + "x" * 200)
    assert (first.id, first.new, again.id, again.new) == ("h0001", True, "h0001", False)
    item = hold.load(p, "h0001")
    assert item["count"] == 2 and item["state"] == "open" and item["run_id"] == "j0007" and item["cwd_exact"]
    assert (p.secure_dir / "hold" / "X" / "h0001.json").is_file()
    assert len(ctx.h.notifications) == 1
    title, body = ctx.h.notifications[0]
    assert title == "hctrl: 보류 h0001 (x1)" and "hctrl hold run h0001" in body
    assert "x" * 100 not in body and "\\n" in body  # a short, one-line summary
    assert put(p, command="other").id == "h0002"


def test_a_direct_input_has_no_run_and_ids_are_never_reused(ctx):
    p = ctx.project
    assert put(p).id == "h0001" and hold.load(p, "h0001")["run_id"] is None
    hold.remove_tab(p, "X")
    assert put(p).id == "h0002"


def test_refusal_says_where_it_went_or_that_it_did_not(ctx, monkeypatch):
    text = hold.refusal("[hctrl 보류] 이유.", put(ctx.project))
    assert "보류 목록 h0001" in text and "`보류됨: h0001`" in text
    monkeypatch.setattr(hold, "write_json", lambda *a: (_ for _ in ()).throw(PermissionError("읽기 전용")))
    lost = put(ctx.project, ctx.h, command="another")
    assert lost.id is None and "읽기 전용" in lost.error
    text = hold.refusal("[hctrl 보류] 이유.", lost)
    assert "[hctrl 보류] 이유." in text and "기록하지 못했습니다" in text and "실행되지는 않았습니다" in text
    assert ctx.h.notifications == []


def test_a_failing_notice_does_not_undo_the_record(ctx, monkeypatch):
    monkeypatch.setattr(ctx.h, "notify", lambda *a: (_ for _ in ()).throw(RuntimeError("no herdr")))
    assert put(ctx.project, ctx.h).id == "h0001"


def test_parallel_records_get_their_own_ids(ctx):
    got = []
    threads = [threading.Thread(target=lambda n=n: got.append(put(ctx.project, command=f"c{n}").id)) for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(got) == [f"h{n:04d}" for n in range(1, 13)]


def test_show_escapes_what_a_screen_would_hide(ctx):
    put(ctx.project, command="echo a\r\x1b[2Kecho b\u202ec\nsecond")
    text = "\n".join(hold.show_lines(hold.load(ctx.project, "h0001")))
    assert "\x1b" not in text and "\r" not in text and "\u202e" not in text
    assert "\\r\\x1b[2Kecho b\\u202ec" in text and "    second" in text


def test_run_runs_the_shown_command_in_the_recorded_folder(ctx, capfd):
    p = ctx.project
    sub = p.root / "sub"
    sub.mkdir()
    put(p, cwd=sub, command="echo ran >> ran.txt && echo out")
    said = []
    assert hold.run(p, "h0001", yes, say=said.append) == 0
    assert (sub / "ran.txt").read_text() == "ran\n" and "    echo ran >> ran.txt && echo out" in said
    item = hold.load(p, "h0001")
    assert item["state"] == "done" and item["exit_code"] == 0 and item["summary"] == "out" and item["finished"]
    with pytest.raises(hold.HoldError, match="이미 처리"):
        hold.run(p, "h0001", yes)
    assert (sub / "ran.txt").read_text() == "ran\n"


def test_a_failed_run_stays_and_can_run_again(ctx):
    p = ctx.project
    put(p, command="echo ran >> ran.txt; exit 3")
    assert hold.run(p, "h0001", None, yes=True, say=lambda s: None) == 3
    assert hold.load(p, "h0001")["state"] == "failed" and "h0001" in hold.note(p)
    assert put(p, command="echo ran >> ran.txt; exit 3").id == "h0001"  # still the same open matter
    assert hold.run(p, "h0001", yes, say=lambda s: None) == 3
    assert ran(p) == "ran\nran\n"


def test_without_yes_and_a_terminal_nothing_runs(ctx):
    put(ctx.project)
    with pytest.raises(hold.HoldError, match="--yes"):
        hold.run(ctx.project, "h0001", None, say=lambda s: None)
    with pytest.raises(hold.HoldError, match="실행하지 않았습니다"):
        hold.run(ctx.project, "h0001", lambda q: False, say=lambda s: None)
    assert ran(ctx.project) == "" and hold.load(ctx.project, "h0001")["state"] == "open"


def test_a_missing_folder_keeps_the_item(ctx):
    put(ctx.project, cwd=ctx.project.root / "gone")
    with pytest.raises(hold.HoldError, match="폴더가 없어"):
        hold.run(ctx.project, "h0001", yes)
    assert hold.load(ctx.project, "h0001")["state"] == "open"


def test_an_unsure_folder_needs_a_person(ctx):
    p = ctx.project
    put(p, cwd_exact=False)
    said = []
    with pytest.raises(hold.HoldError, match="대화형"):
        hold.run(p, "h0001", None, yes=True, say=said.append)
    assert any("폴더를 확인하지 못했습니다" in s for s in said) and ran(p) == ""
    asked = []
    assert hold.run(p, "h0001", lambda q: asked.append(q) or True, yes=True, say=lambda s: None) == 0 and asked


def test_a_moved_head_or_branch_needs_a_person(ctx):
    p = ctx.project
    git(p.root, "init", "-q", "-b", "main")
    git(p.root, "commit", "-q", "--allow-empty", "-m", "one")
    put(p)
    assert hold.load(p, "h0001")["branch"] == "main" and hold.warnings(hold.load(p, "h0001")) == []
    git(p.root, "commit", "-q", "--allow-empty", "-m", "two")
    git(p.root, "checkout", "-q", "-b", "other")
    warn = " ".join(hold.warnings(hold.load(p, "h0001")))
    assert "HEAD가 바뀌었습니다" in warn and "main → other" in warn
    with pytest.raises(hold.HoldError, match="대화형"):
        hold.run(p, "h0001", None, yes=True, say=lambda s: None)
    assert ran(p) == ""


def test_two_runs_at_once_execute_once_and_records_are_not_blocked(ctx):
    p = ctx.project
    put(p, command="echo ran >> ran.txt; while [ ! -e go ]; do sleep 0.05; done")
    first = threading.Thread(target=lambda: hold.run(p, "h0001", yes, say=lambda s: None))
    first.start()
    try:
        for _ in range(600):  # up to 30s: ample on a loaded machine
            if ran(p):
                break
            threading.Event().wait(0.05)
        assert hold.load(p, "h0001")["state"] == "running"
        with pytest.raises(hold.HoldError, match="실행 중"):
            hold.run(p, "h0001", yes)
        with pytest.raises(hold.HoldError, match="실행 중"):
            hold.drop(p, "h0001")
        assert put(p, command="meanwhile").id == "h0002"  # no lock is held while it runs
    finally:
        (p.root / "go").touch()
        first.join(timeout=30)
    assert ran(p) == "ran\n" and hold.load(p, "h0001")["state"] == "done"


def test_a_claim_is_refused_when_the_item_changed_under_the_question(ctx):
    p = ctx.project
    put(p)

    def meddle(_q):
        f = p.secure_dir / "hold" / "X" / "h0001.json"
        item = read_json(f)
        hold.write_json(f, {**item, "command": "echo other >> ran.txt"})
        return True
    with pytest.raises(hold.HoldError, match="바뀌었습니다"):
        hold.run(p, "h0001", meddle, say=lambda s: None)
    assert ran(p) == ""


def test_a_run_whose_hctrl_died_can_run_again_with_a_warning(ctx):
    p = ctx.project
    put(p)
    f = p.secure_dir / "hold" / "X" / "h0001.json"
    hold.write_json(f, {**read_json(f), "state": "running", "runner": {"pid": 999999999, "start": "1"}})
    assert "중단됨" in hold.list_lines(p)[0]
    with pytest.raises(hold.HoldError, match="대화형"):
        hold.run(p, "h0001", None, yes=True, say=lambda s: None)
    assert hold.run(p, "h0001", yes, say=lambda s: None) == 0 and ran(p) == "ran\n"


def test_an_interrupted_command_is_left_failed(ctx, monkeypatch):
    put(ctx.project)

    def stop(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(hold, "execute", stop)
    with pytest.raises(KeyboardInterrupt):
        hold.run(ctx.project, "h0001", yes, say=lambda s: None)
    item = hold.load(ctx.project, "h0001")
    assert item["state"] == "failed" and item["exit_code"] == 130


def test_cli_list_show_run_drop(ctx, capsys, monkeypatch):
    p = ctx.project
    monkeypatch.chdir(p.root)
    monkeypatch.setattr(cli, "load_ctx", lambda args: ctx)
    assert cli.main(["hold"]) == 0 and "열린 보류가 없습니다" in capsys.readouterr().out
    put(p)
    put(p, command="second")
    assert cli.main(["hold", "drop", "h0002"]) == 0
    capsys.readouterr()
    assert cli.main(["hold"]) == 0
    out = capsys.readouterr().out
    assert "h0001 [대기] X/x1" in out and "h0002" not in out
    assert cli.main(["hold", "--all"]) == 0 and "h0002 [버림]" in capsys.readouterr().out
    assert cli.main(["hold", "show", "h0001"]) == 0 and "echo ran >> ran.txt" in capsys.readouterr().out
    assert cli.main(["hold", "run", "h0001"]) == 1 and "--yes" in capsys.readouterr().err  # no terminal here
    assert cli.main(["hold", "run", "h0001", "--yes"]) == 0 and ran(p) == "ran\n"
    for bad in (["hold", "show"], ["hold", "nope"], ["hold", "show", "../x"], ["hold", "run", "h0099"]):
        assert cli.main(bad) == 1, bad


@pytest.mark.parametrize("who", ["agent", "orch", "foreign"])
def test_only_the_user_runs_or_drops(ctx, capsys, monkeypatch, who):
    from herdr_ctl.orchestrator import Actor
    monkeypatch.setattr(cli, "load_ctx", lambda args: ctx)
    monkeypatch.setattr(cli, "current_actor", lambda c: Actor(who, "x1", "X"))
    put(ctx.project)
    assert cli.main(["hold"]) == 0 and cli.main(["hold", "show", "h0001"]) == 0
    for action in (["run", "h0001", "--yes"], ["drop", "h0001"]):
        assert cli.main(["hold", *action]) == 1
        assert "사용자만" in capsys.readouterr().err
    assert ran(ctx.project) == "" and hold.load(ctx.project, "h0001")["state"] == "open"


def test_status_wait_and_run_end_name_the_open_holds(ctx, capsys, monkeypatch):
    p = ctx.project
    up(ctx, start_watch=False)
    assert "열린 보류" not in "\n".join(status(ctx))
    acquire(p, "x1", "j0001")
    put(p, ctx.h)
    assert "열린 보류 1건: h0001 (처리: orchestrator 창에 `h0001 실행` 또는 `h0001 버리기`)" in status(ctx)
    assert "열린 보류" not in "\n".join(status(ctx, "Y"))
    rec = {"id": "j0001", "flow": "send", "status": "done", "steps": [], "current": 0}
    save_run(p, rec)
    monkeypatch.setattr(cli, "resolve_project", lambda name: p)
    assert cli.main(["wait", "j0001"]) == 0
    out = capsys.readouterr().out
    assert summary(rec)[0] in out and "열린 보류 1건: h0001" in out
    save_run(p, {**rec, "id": "j0002"})
    assert cli.main(["wait", "j0002"]) == 0 and "열린 보류" not in capsys.readouterr().out


def test_end_of_run_notice_and_summary_file(ctx):
    from herdr_ctl.runner import Runner, run_dir, write_summary
    p = ctx.project
    acquire(p, "x1", "r0001")
    put(p)
    rec = {"id": "r0001", "flow": "f", "status": "done", "steps": [], "round": 1, "rounds": 1, "verdicts": []}
    runner = Runner.__new__(Runner)
    runner.rec, runner.h, runner.project = rec, ctx.h, p
    runner._notify("완료", "f")
    assert ctx.h.notifications[-1] == ("hctrl r0001: 완료", "f\n열린 보류 1건: h0001 (처리: hctrl hold run h0001)")
    run_dir(p, "r0001").mkdir(parents=True)
    write_summary(p, rec)
    assert "- 열린 보류 1건: h0001" in (run_dir(p, "r0001") / "summary.md").read_text()


def test_tab_end_and_reset_keep_open_holds(ctx):
    p = ctx.project
    put(p)
    put(p, command="done")
    put(p, command="dropped")
    hold.drop(p, "h0002")
    hold.drop(p, "h0003")
    plan = [r["path"] for r in T.clean_plan(ctx, ctx.cfg.tab("X")) if r["item"] == "hold"]
    assert sorted(x.rsplit("/", 1)[1] for x in plan) == ["h0002.json", "h0003.json"]
    lines = T.clean(ctx, ctx.cfg.tab("X"))
    assert any("열린 보류 1건: h0001" in ln for ln in lines)
    assert [i["id"] for i in hold.items(p)] == ["h0001"]


def test_deleting_a_tab_shows_and_removes_its_holds(ctx):
    p = ctx.project
    up(ctx, start_watch=False)
    put(p)
    put(p, tab="Y", agent="y1", command="other")
    assert "열린 보류 1건 (h0001)" in T.delete_plan(ctx, ctx.cfg.tab("X"))
    T.finish(ctx, "X", "delete")
    assert [i["id"] for i in hold.items(p)] == ["h0002"]


def test_rename_takes_the_holds_along(ctx):
    p = ctx.project
    put(p)
    put(p, agent="x-orch", command="orch's")
    hold.rename_tab(p, "X", "Z", {"x-orch": "z-orch"})
    assert [(i["tab"], i["agent"]) for i in hold.items(p)] == [("Z", "x1"), ("Z", "z-orch")]
    assert not (p.secure_dir / "hold" / "X").exists()
    hold.rename_tab(p, "Z", "z", {})  # a change of case only
    assert [i["tab"] for i in hold.items(p)] == ["z", "z"]


def test_settings_ui_counts_open_holds(ctx):
    from herdr_ctl import ui
    put(ctx.project)
    app = ui.UIServer.__new__(ui.UIServer)
    app.which, app.herdr = always_found, lambda session: ctx.h
    app.running_sessions = lambda: set()
    tabs = app.tab_status(ctx.project)["tabs"]
    assert tabs["X"]["holds"] == 1 and tabs["Y"]["holds"] == 0
    assert "보류 " in (ui.resources.files("herdr_ctl") / "ui_page.html").read_text()
