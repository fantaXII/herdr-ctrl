"""Loop v0.2 stage 2c, whole runs on the fake herdr: the worker in a thread, the orchestrator and the user through the
CLI (cmd_loop, cmd_wait, cmd_diff, cmd_verdict, cmd_resume, cmd_stop)."""
import json
import re
import threading
import time
from pathlib import Path

import pytest
import yaml
from conftest import OUT_RE
from reviewhelp import CONFIG, ORCH, USER, git, review_ctx, runner_of

from herdr_ctl import cli, review
from herdr_ctl import runner as R
from herdr_ctl.config import check_file
from herdr_ctl.init_cmd import write_config
from herdr_ctl.orchestrator import _ledger_path, _orch_minutes
from herdr_ctl.state import read_json
from herdr_ctl.tabrename import rename_in_data, rename_tabs

REAL_FINISH = cli._finish


def repo(root):
    git(root, "init", "-q", "-b", "main")
    (root / "app.py").write_text("one\n")
    (root / ".gitignore").write_text(".herdr-flow/var/\n.herdr-flow/runs/\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")


class Env:
    def __init__(self, tmp_path, monkeypatch, capsys):
        self.ctx = review_ctx(tmp_path, monkeypatch, repo=repo)
        monkeypatch.setattr(cli, "_finish", REAL_FINISH)
        monkeypatch.setenv("HC_ORCH_IDLE_S", "30")  # the orchestrator's own `wait` tells it; tests shorten this
        self.hctrl = runner_of(monkeypatch, capsys)
        self.threads: list[threading.Thread] = []
        self.judge = "판정: PASS"
        self.said: dict[str, list[str]] = {"coder": [], "tester": []}
        self.ctx.h.on_prompt.update({"coder": self._agent, "tester": self._agent})

        def spawn(project, rec, resume=False, resend=False):
            t = threading.Thread(target=self._work, args=(rec["id"], resume, resend), daemon=True)
            self.threads.append(t)
            t.start()
            return 0
        monkeypatch.setattr(R, "spawn_worker", spawn)

    def _agent(self, agent, text):
        self.said[agent.name].append(text)
        out = Path(OUT_RE.search(text).group(1))
        if agent.name == "coder":
            (self.ctx.project.root / "app.py").write_text(f"version {len(self.said['coder'])}\n")
        out.write_text(f"{agent.name}\n{self.judge}\n" if agent.name == "tester" else "done\n")
        return "done"

    def _work(self, rid, resume, resend):
        R.execute(self.ctx, R.load_run(self.ctx.project, rid), resume=resume, resend=resend)

    @property
    def root(self):
        return self.ctx.project.root

    def rec(self, rid="r0001"):
        return R.load_run(self.ctx.project, rid)

    def round(self, rid="r0001"):
        return review.current(review.load(self.ctx.project, rid))

    def until(self, cond, what=""):
        end = time.time() + 20
        while not cond():
            assert time.time() < end, f"timed out: {what} {self.rec()}"
            time.sleep(0.02)

    def waiting(self, n, rid="r0001"):
        """The worker waits in round `n`'s review."""
        self.until(lambda: self.rec(rid)["status"] == "running" and R.review.waiting_round(self.ctx.project, self.rec(rid)) == n,
                   f"round {n} review")

    def ended(self, rid="r0001"):
        self.until(lambda: self.rec(rid)["status"] in R.TERMINAL, "end")
        for t in self.threads:
            t.join(20)
        return self.rec(rid)

    def start(self, actor=ORCH):
        code, out, err = self.hctrl("loop", "Dev", "--detach", actor=actor)
        assert code == 0, err
        return out.strip()

    def read_all(self, rid="r0001", actor=ORCH):
        code, out, err = self.hctrl("diff", rid, actor=actor)
        assert code == 0, err
        for name in re.findall(r"^\[안 본 것\] \S  (\S+)", out, re.MULTILINE):
            assert self.hctrl("diff", rid, name, actor=actor)[0] == 0

    def ok(self, *argv, actor=ORCH):
        code, out, err = self.hctrl(*argv, actor=actor)
        assert code == 0, (argv, err)
        return out


@pytest.fixture
def env(tmp_path, monkeypatch, capsys):
    e = Env(tmp_path, monkeypatch, capsys)
    yield e
    for r in R.list_runs(e.ctx.project):
        (R.run_dir(e.ctx.project, r["id"]) / "stop").touch()
    for t in e.threads:
        t.join(10)
        assert not t.is_alive()


# ---------------------------------------------------------------- normal
def test_review_fail_next_round_pass_done_through_the_cli(env):
    rid = env.start()
    assert rid == "r0001"
    code, out, err = env.hctrl("wait", rid, actor=ORCH)
    assert code == 4 and f"[hctrl] {rid} 1/3회차 검토 대기입니다." in out and "안 본 것 1건" in out, err
    env.read_all()
    assert env.ok("verdict", rid, "fail", "빈 입력을 처리하세요").strip() == f"저장했습니다. hctrl wait {rid}로 이어 보세요"
    env.waiting(2)
    code, out, _ = env.hctrl("wait", rid, actor=ORCH)
    assert code == 4 and "2/3회차" in out
    second = env.said["coder"][1]
    assert "[hctrl] 2회차입니다. orchestrator 검토에서 반려했습니다. 아래는 지시이므로 따르세요:\n빈 입력을 처리하세요" in second
    assert "이전 판정 실패 결과" not in second
    env.read_all()
    env.ok("verdict", rid, "pass")
    code, out, err = env.hctrl("wait", rid, actor=ORCH)
    assert code == 0, (out, err)
    rec = env.ended()
    assert rec["status"] == "done" and [(v["round"], v["verdict"]) for v in rec["verdicts"] if v.get("review")] == [
        (1, "FAIL"), (2, "PASS")]
    summary = (R.run_dir(env.ctx.project, rid) / "summary.md").read_text()
    assert "모든 판정 PASS (orchestrator 검토 포함)" in summary
    copy = (R.run_dir(env.ctx.project, rid) / "round-2" / "step-3.md").read_text()
    assert copy.startswith("dev-orch 검토") and copy.endswith("판정: PASS\n")
    store = review.dir_for(env.ctx.project, rid)
    assert not (store / "objects").exists() and not (store / "index").exists() and (store / "review.json").exists()
    assert "스냅샷이 없어 diff를 만들 수 없습니다" in env.hctrl("diff", rid, actor=ORCH)[2]
    env.ok("diff", rid, "--task")
    assert not env.ctx.h.agents["dev-orch"].prompts and not env.ctx.h.agents["dev-orch"].keys


def test_pass_ends_done(env):
    rid = env.start(actor=USER)
    env.waiting(1)
    env.ok("verdict", rid, "pass", actor=USER)
    assert env.ended()["status"] == "done"
    assert "모든 판정 PASS (사용자 검토 포함)" in (R.run_dir(env.ctx.project, rid) / "summary.md").read_text()


def test_end_reason_names_who_judged_the_last_review(env):
    rid = env.start()
    env.waiting(1)
    env.ok("verdict", rid, "fail", "다시", actor=USER)
    env.waiting(2)
    env.read_all()
    env.ok("verdict", rid, "pass")
    assert env.ended()["status"] == "done"
    assert "(orchestrator 검토 포함)" in (R.run_dir(env.ctx.project, rid) / "summary.md").read_text()


def test_wait_exit_4_for_orch(env):
    rid = env.start()
    env.waiting(1)
    assert env.hctrl("wait", rid, actor=ORCH)[0] == 4 and env.round()[1]["told_at"]
    code, out, _ = env.hctrl("wait", rid, "--timeout", "1.5", actor=USER)
    assert code == 1 and out.count("orchestrator 검토 대기 중입니다 (직접 판정: hctrl verdict r0001") == 1
    assert env.round()[1]["strikes"] == 0


def test_fail_restarts_fail_to_with_instruction(env):
    rid = env.start(actor=USER)
    env.waiting(1)
    env.ok("verdict", rid, "fail", "이름을 바꾸세요", actor=USER)
    env.waiting(2)
    assert "사용자 검토에서 반려했습니다. 아래는 지시이므로 따르세요:\n이름을 바꾸세요" in env.said["coder"][1]
    assert len(env.said["tester"]) == 2


def test_fail_to_earlier_agent(env):
    rid = env.start()
    env.waiting(1)
    env.ok("verdict", rid, "fail", "테스트 추가", "--to", "tester")
    env.waiting(2)
    assert len(env.said["coder"]) == 1 and len(env.said["tester"]) == 2
    assert "orchestrator 검토에서 반려했습니다" in env.said["tester"][1] and "테스트 추가" in env.said["tester"][1]
    assert "→ tester" in env.rec()["verdicts"][1]["note"]
    text = env.hctrl("wait", rid, actor=ORCH)[1]
    assert "round-1/step-1.md" in text and "round-2/step-2.md" in text


# ---------------------------------------------------------------- the prompt and the strikes
def test_worker_prompts_a_resting_orch_and_gives_up(env, monkeypatch):
    monkeypatch.setenv("HC_ORCH_IDLE_S", "0.05")
    rid = env.start()
    rec = env.ended()
    prompts = env.ctx.h.agents["dev-orch"].prompts
    assert rec["status"] == "blocked" and rec["end_reason"] == "no_review" and len(prompts) == 4
    assert all(p.startswith(f"[hctrl] {rid} 1/3회차 검토 대기입니다.") for p in prompts)
    assert env.round()[1]["gave_up"] and f"hctrl resume {rid} --detach" in rec["steps"][2]["error"]
    assert any(f"hctrl resume {rid}" in body for _, body in env.ctx.h.notifications)
    assert "검토 답 없음" in (R.run_dir(env.ctx.project, rid) / "summary.md").read_text()


def test_stop_sends_no_key_to_orch(env):
    rid = env.start()
    env.waiting(1)
    env.ok("stop", rid)
    assert env.ended()["status"] == "stopped" and env.ctx.h.agents["dev-orch"].keys == []
    assert env.round()[1]["verdict"] is None


def test_orch_resume_keeps_strikes(env):
    rid = env.start()
    env.waiting(1)
    env.hctrl("wait", rid, actor=ORCH)
    env.hctrl("wait", rid, actor=ORCH)
    env.ok("stop", rid)
    env.ended()
    env.ok("resume", rid, "--detach")
    env.waiting(1)
    assert env.round()[1]["strikes"] == 1 and env.round()[1]["told_at"]
    assert len(env.said["coder"]) == 1  # the work is not done again


def test_user_resume_resets_strikes(env):
    rid = env.start()
    env.waiting(1)
    env.hctrl("wait", rid, actor=ORCH)
    env.hctrl("wait", rid, actor=ORCH)
    env.ok("stop", rid)
    env.ended()
    env.ok("resume", rid, "--detach", actor=USER)
    env.waiting(1)
    assert (env.round()[1]["strikes"], env.round()[1]["told_at"]) == (0, None)


def test_open_round_keeps_existing(env):
    rid = env.start()
    env.waiting(1)
    env.read_all()
    env.ok("stop", rid)
    env.ended()
    before = env.round()[1]
    env.ok("resume", rid, "--detach")
    env.waiting(1)
    assert env.round()[1] == before and before["reads"] == 1


def give_up(env, monkeypatch) -> str:
    monkeypatch.setenv("HC_ORCH_IDLE_S", "0.05")
    rid = env.start()
    env.ended()
    monkeypatch.setenv("HC_ORCH_IDLE_S", "30")
    return rid


def test_user_verdict_after_blocked_then_resume(env, monkeypatch):
    rid = give_up(env, monkeypatch)
    out = env.ok("verdict", rid, "pass", actor=USER)
    assert f"hctrl resume {rid}" in out and f"hctrl resume {rid} --detach" in out
    env.ok("resume", rid, "--detach", actor=USER)
    assert env.ended()["status"] == "done"


def test_user_resume_after_gave_up(env, monkeypatch):
    rid = give_up(env, monkeypatch)
    env.ok("resume", rid, "--detach", actor=USER)
    env.waiting(1)
    assert (env.round()[1]["gave_up"], env.round()[1]["strikes"]) == (None, 0)
    assert env.rec()["end_reason"] is None
    env.ok("verdict", rid, "pass", actor=USER)
    assert env.ended()["status"] == "done"


def test_orch_resume_allowed_after_user_verdict(env, monkeypatch):
    rid = give_up(env, monkeypatch)
    code, out, _ = env.hctrl("resume", rid, "--detach", actor=ORCH)  # the user is asked in the window instead
    assert code == 0 and "승인 요청" in out
    env.ok("verdict", rid, "pass", actor=USER)
    env.ok("resume", rid, "--detach")
    assert env.ended()["status"] == "done"


def test_resume_uses_stored_verdict(env):
    rid = env.start()
    env.waiting(1)
    env.ok("stop", rid)
    env.ended()
    env.read_all()
    assert f"hctrl resume {rid}" in env.ok("verdict", rid, "pass")
    env.ok("resume", rid, "--detach")
    assert env.ended()["status"] == "done" and not env.ctx.h.agents["dev-orch"].prompts


def test_stop_right_after_the_verdict_keeps_it(env):
    rid = env.start()
    env.waiting(1)
    env.read_all()
    (R.run_dir(env.ctx.project, rid) / "stop").touch()  # before the worker's next look
    env.ok("verdict", rid, "pass")
    rec = env.ended()
    if rec["status"] == "stopped":
        env.ok("resume", rid, "--detach")
        rec = env.ended()
    assert rec["status"] == "done" and len([v for v in rec["verdicts"] if v.get("review")]) == 1


def test_verdict_wins_over_a_late_give_up(env):
    rid = env.start()
    env.waiting(1)
    env.ok("verdict", rid, "pass", actor=USER)
    io = R._ReviewIO(type("W", (), {"review": {"orch": "dev-orch"}, "rec": {"id": rid}, "project": env.ctx.project,
                                    "ctx": env.ctx, "_check_stop": lambda self: None})(), 1)
    assert not io.next_tell() and env.round()[1]["gave_up"] is None
    assert env.ended()["status"] == "done"


def rounds_used_up(env):
    env.ctx.cfg.flows["dev-loop"].rounds = 1
    rid = env.start()
    env.waiting(1)
    env.ok("verdict", rid, "fail", "테스트가 모자랍니다", "--to", "tester")
    assert env.ended()["end_reason"] == "rounds_exceeded"
    return rid


def test_continue_after_to_target(env):
    rid = rounds_used_up(env)
    (env.root / ".herdr-flow/work/Dev/task.md").write_text("## 완료 기준\n- 새 기준\n")
    env.ok("loop", "Dev", "--continue", "다시", "--detach")
    env.waiting(2)
    assert len(env.said["coder"]) == 1 and len(env.said["tester"]) == 2
    assert "테스트가 모자랍니다" in env.said["tester"][1] and "다시" in env.said["tester"][1]
    assert "새 기준" in review.load(env.ctx.project, rid)["task_text"]
    env.read_all()
    env.ok("verdict", rid, "pass")
    assert env.ended()["status"] == "done"


def test_rename_then_continue(env):
    rid = rounds_used_up(env)
    project = env.ctx.project
    data = rename_in_data(yaml.safe_load(project.config_path.read_text()), "Dev", "Web")
    rename_tabs(project, {"Dev": "Web"}, lambda: write_config(project, data), env.ctx.h, True)
    got = review.load(project, rid)
    assert (got["tab"], got["orch"], got["rounds"]["1"]["by"]) == ("Web", "web-orch", "web-orch")
    assert "/.herdr-flow/work/Web/task.md" in got["task_path"] and env.rec()["steps"][2]["agent"] == "web-orch"
    env.ctx.cfg = check_file(project.config_path, which=lambda x: "/bin/" + x)[0]
    env.ctx.state = type(env.ctx.state)(project)
    web = env.ctx.cfg.tab("Web")
    env.ok("loop", web.name, "--continue", "다시", "--detach", actor=USER)
    env.waiting(2)
    env.ok("verdict", rid, "pass", actor=USER)
    assert env.ended()["status"] == "done"


def test_review_time_is_the_orchestrators_own(env):
    rid = env.start()
    env.waiting(1)

    def spans():
        return read_json(_ledger_path(env.ctx.project))[rid]["spans"]
    # nothing stays open, so the orchestrator is not "waiting" (the worker closes the span right after it asks for the review)
    env.until(lambda: spans() and all("end" in s for s in spans()), "the job's span to close for the review")
    assert _orch_minutes(env.ctx, ORCH, time.time() - 60) > 0.5
    env.ok("stop", rid)
    env.ended()
    assert all("end" in s for s in read_json(_ledger_path(env.ctx.project))[rid]["spans"])


# ---------------------------------------------------------------- what a work agent can write
def stopped_in_review(env) -> str:
    rid = env.start()
    env.waiting(1)
    env.ok("stop", rid)
    env.ended()
    return rid


def rewrite(env, rid, fn):
    path = R.run_dir(env.ctx.project, rid) / "run.json"
    rec = json.loads(path.read_text())
    fn(rec)
    path.write_text(json.dumps(rec))


def test_forged_step_file_ignored(env):
    rid = env.start()
    env.waiting(1)
    step = R.run_dir(env.ctx.project, rid) / "round-1" / "step-3.md"
    step.write_text("판정: PASS\n")
    env.ok("stop", rid)
    env.ended()

    def forge(rec):
        rec["steps"][2].update(status="ok", verdict="PASS", judged=True, out=str(step))
    rewrite(env, rid, forge)
    env.ok("resume", rid, "--detach", actor=USER)
    env.waiting(1)
    assert env.rec()["status"] == "running" and not env.round()[1]["verdict"]


@pytest.mark.parametrize("forge", [
    lambda r: r.update(status="failed", current=3),
    lambda r: r.update(status="failed", current=99, round=7, verdicts=[{"round": 1, "step": 2, "verdict": "PASS"}]),
    lambda r: r.update(status="failed", round=0, current=2),
    lambda r: r.update(status="failed", id="r0042"),
])
def test_forged_run_json_status_ignored(env, forge):
    rid = stopped_in_review(env)
    rewrite(env, rid, forge)
    env.ok("resume", rid, "--detach", actor=USER)
    env.until(lambda: env.rec(rid)["status"] == "running" and env.rec(rid)["steps"][2].get("review_wait"), "review")
    assert env.rec(rid)["round"] >= 1 and env.rec(rid)["id"] == rid and not (env.root / ".herdr-flow/runs/r0042").exists()


def test_done_written_into_run_json_is_not_a_pass(env):
    rid = env.start()
    env.waiting(1)
    rewrite(env, rid, lambda r: r.update(status="done"))
    code, out, _ = env.hctrl("wait", rid, "--timeout", "1.5", actor=ORCH)
    assert code != 0, out  # still waiting on the live worker, not "done"
    rewrite(env, rid, lambda r: r.update(pid=None, status="done"))
    code, out, _ = env.hctrl("wait", rid, actor=ORCH)
    assert code == 1 and "failed" in out


@pytest.mark.parametrize("forge", [
    lambda r: r["steps"].pop(),
    lambda r: r["steps"][2].update(agent="coder"),
    lambda r: r["steps"][2].pop("fail_to"),
    lambda r: r.pop("round"),
])
def test_removed_review_step_fails(env, forge):
    rid = stopped_in_review(env)
    rewrite(env, rid, forge)
    R.execute(env.ctx, R.load_run(env.ctx.project, rid), resume=True)
    rec = env.rec(rid)
    assert rec["status"] == "failed" and rec["error"] == "run.json의 검토 단계가 review.json과 다릅니다"
    assert len(env.said["coder"]) == 1


def test_review_step_without_record_fails(env):
    rid = stopped_in_review(env)
    (review.dir_for(env.ctx.project, rid) / "review.json").unlink()
    R.execute(env.ctx, env.rec(rid), resume=True)
    assert env.rec(rid)["status"] == "failed" and "review.json" in env.rec(rid)["error"]


def test_non_git_review_passes_without_reading(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("test_review_loop.repo", lambda root: None)
    env = Env(tmp_path, monkeypatch, capsys)
    rid = env.start()
    env.waiting(1)
    code, out, _ = env.hctrl("wait", rid, actor=ORCH)
    assert code == 4 and "git 저장소가 아니라 열람 검사를 하지 않습니다" in out
    env.ok("verdict", rid, "pass")
    assert env.ended()["status"] == "done"
    assert "열람 검사 없음(git 아님)" in (R.run_dir(env.ctx.project, rid) / "summary.md").read_text()


def test_no_orch_agent_blocks(env, monkeypatch):
    rid = env.start(actor=USER)
    env.waiting(1)
    monkeypatch.setenv("HC_ORCH_IDLE_S", "0.05")
    env.ok("stop", rid, actor=USER)
    env.ended()
    env.ctx.h.pane_close(env.ctx.h.agents["dev-orch"].pane_id)
    env.ok("resume", rid, "--detach", actor=USER)
    rec = env.ended()
    assert rec["status"] == "blocked" and "실행 중이 아닙니다" in rec["steps"][2]["error"]
    assert rec["end_reason"] is None


def test_review_prompt_carries_the_step_prompt(env):
    assert yaml.safe_load(CONFIG)["flows"]["dev-loop"]["steps"][2]["prompt"] == "검토"
    rid = env.start()
    env.waiting(1)
    assert "검토 관점: 검토" in env.hctrl("wait", rid, actor=ORCH)[1]
