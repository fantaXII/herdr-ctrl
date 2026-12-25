"""Starting loop flows (`hctrl loop`, `hctrl run <loop flow>`): which flow, the task.md check, what may run at the same
time, and `--continue`. The rounds themselves are run by runner.py."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import approval
from .config import Config, Flow, TabCfg, fail_target
from .orchestrator import Actor, check_scope, enforce, record_orch_job
from .runner import (
    QUESTION,
    _fresh_step,
    create_run,
    list_runs,
    load_run,
    run_dir,
    save_run,
)
from .state import file_lock, proc_start, same_process_alive
from .up import Ctx, member_cwd

ACTIVE = ("pending", "running", QUESTION)
UNCLAIMED_GRACE_S = 120.0  # a run that no process has taken yet counts as running this long, not for ever


class Refused(RuntimeError):
    pass


def start_lock(project):
    """One lock for every command that starts or continues work (loop, run, send, resume): what they check and the run
    they create cannot interleave."""
    return file_lock(project.var_dir / "start.lock")


def claim(project, rec: dict) -> None:
    """This process holds the run until its worker takes over: it counts as running from here on."""
    rec["status"] = "pending"
    rec["pid"] = os.getpid()
    rec["pid_start"] = proc_start(rec["pid"])
    save_run(project, rec)


# ------------------------------------------------------------ what runs where
def active(rec: dict) -> bool:
    if rec.get("status") not in ACTIVE:
        return False
    if rec.get("pid"):
        return same_process_alive(rec["pid"], rec.get("pid_start"))  # a dead worker's leftover does not count
    return time.time() - float(rec.get("created") or 0) < UNCLAIMED_GRACE_S


def targets_of(rec: dict) -> list[str]:
    return sorted({s.get("agent") or s.get("shell") for s in rec.get("steps") or []} - {None})


def tabs_of_targets(cfg: Config, targets: list[str]) -> set[str]:
    """Tabs whose agents / shells are among `targets` (an orchestrator is not: a loop never runs it)."""
    return {m.tab for t in targets if (m := cfg.member(t)) is not None and m.type != "orch"}


def run_tabs(cfg: Config, rec: dict) -> set[str]:
    """The tabs a run works in, by its members (they keep their names when a tab is renamed); a loop whose members are
    all gone keeps the tab it was started for."""
    tabs = tabs_of_targets(cfg, targets_of(rec))
    return tabs or ({rec["tab"]} if "round" in rec and rec.get("tab") else set())


def _busy_text(rec: dict, tab: str) -> str:
    what = "loop" if "round" in rec else "실행"
    return (f"탭 '{tab}'에서 {what} {rec['id']}({rec.get('flow')})가 도는 중입니다. 끝나기를 기다리거나(hctrl wait {rec['id']}) "
            f"중단하세요(hctrl stop {rec['id']})")


def refuse_during_loop(ctx: Ctx, targets: list[str], own: str | None = None) -> None:
    """send / run / resume: nothing else goes to the agents and shells of a tab whose loop is running."""
    mine = tabs_of_targets(ctx.cfg, targets)
    if not mine:
        return
    for r in list_runs(ctx.project):
        if r["id"] != own and "round" in r and active(r) and (hit := mine & run_tabs(ctx.cfg, r)):
            raise Refused(_busy_text(r, min(hit)))


def refuse_busy_tab(ctx: Ctx, tab: str, own: str | None = None) -> None:
    """A loop needs its tab to itself: no other run of any kind."""
    for r in list_runs(ctx.project):
        if r["id"] != own and active(r) and tab in run_tabs(ctx.cfg, r):
            raise Refused(_busy_text(r, tab))


def refuse_loop_in_tab(ctx: Ctx, tab: str) -> None:
    """task.md must not change under a running loop of the tab."""
    for r in list_runs(ctx.project):
        if "round" in r and active(r) and tab in run_tabs(ctx.cfg, r):
            raise Refused(_busy_text(r, tab))


def _folders(ctx: Ctx, tab: TabCfg) -> set[Path]:
    return {Path(os.path.realpath(member_cwd(ctx, tab, m))) for m in tab.agents + tab.shells}


def _worktree_top(folder: Path) -> str | None:
    """The git working tree `folder` is in, None outside git."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    try:
        res = subprocess.run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                             env=env, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return os.path.realpath(res.stdout.strip()) if res.returncode == 0 and res.stdout.strip() else None


def _same_files(a: Path, b: Path) -> bool:
    """Two work folders meet: the same one, or one inside the other, unless those are different git working trees (a
    worktree made inside the project folder)."""
    if a == b:
        return True
    if a not in b.parents and b not in a.parents:
        return False
    tops = _worktree_top(a), _worktree_top(b)
    return None in tops or tops[0] == tops[1]


def overlaps(ctx: Ctx, tab: TabCfg) -> dict[str, str]:
    """Running loops of other tabs whose work folders meet this tab's (_same_files): {run id: description}."""
    mine, out = _folders(ctx, tab), {}
    for r in list_runs(ctx.project):
        if "round" not in r or not active(r):
            continue
        for name in run_tabs(ctx.cfg, r) - {tab.name}:
            other = ctx.cfg.tab(name)
            if other is None:
                continue
            for a in _folders(ctx, other):
                hit = next((b for b in mine if _same_files(a, b)), None)
                if hit is not None:
                    out[r["id"]] = f"{r['id']}(탭 {name}) — {hit}"
    return out


def _confirm_folder(ctx: Ctx, tab: TabCfg, same_folder: bool, confirm: Callable[[str], bool] | None) -> set[str]:
    """Asked before the start lock (no lock is held while a person thinks). Returns the loops the user accepted."""
    found = {} if same_folder else overlaps(ctx, tab)
    if not found:
        return set()
    what = "다른 탭의 loop와 작업 폴더가 겹칩니다: " + ", ".join(found.values()) + " (worktree를 쓰는 탭을 권합니다)"
    if confirm is None:
        raise Refused(f"{what}. 사용자에게 확인한 뒤 --same-folder를 붙여 다시 실행하세요")
    if not confirm(f"{what}\n계속할까요? [y/N] > "):
        raise Refused("시작하지 않았습니다")
    return set(found)


def _recheck_folder(ctx: Ctx, tab: TabCfg, same_folder: bool, accepted: set[str]) -> None:
    new = {} if same_folder else {k: v for k, v in overlaps(ctx, tab).items() if k not in accepted}
    if new:
        raise Refused("방금 다른 탭의 loop가 같은 작업 폴더에서 시작됐습니다: " + ", ".join(new.values()))


# ------------------------------------------------------------ the tab's loop flows
def is_loop(flow: Flow) -> bool:
    return any(s.fail_to for s in flow.steps)


def _flow_tabs(cfg: Config, name: str) -> list[TabCfg]:
    from .templates import tab_flows
    pinned = cfg.flows[name].tab
    if pinned:
        return [cfg.tab(pinned)]
    return [t for t in cfg.tabs if name in tab_flows(cfg.raw, t.name)]


def loop_flows(cfg: Config, tab: TabCfg) -> list[str]:
    return [n for n, f in cfg.flows.items() if is_loop(f) and [t.name for t in _flow_tabs(cfg, n)] == [tab.name]]


def flow_tab(cfg: Config, name: str) -> TabCfg:
    tabs = _flow_tabs(cfg, name)
    if len(tabs) != 1:
        raise Refused(f"loop flow '{name}'이 어느 탭의 것인지 정할 수 없습니다 (단계가 여러 탭에 걸쳐 있습니다). "
                      "flow에 `tab:`을 적고 그 탭의 agent·shell만 쓰세요")
    return tabs[0]


def closed_refusal(tab: TabCfg, what: str) -> None:
    if tab.closed:
        raise Refused(f"{what}은 종료된 탭 '{tab.name}'의 flow라 실행할 수 없습니다. 먼저 탭을 다시 여세요: hctrl tab reopen {tab.name}")


# ------------------------------------------------------------ task.md
DONE_HEADING_RE = re.compile(r"^\s{0,3}(#+)\s*완료\s*기준(?![가-힣\w])")
EXAMPLE = """## 목표
(무엇을 만들거나 고치는지)

## 완료 기준
- (통과해야 하는 테스트나 확인 방법)"""


def has_done_criteria(text: str) -> bool:
    """A `완료 기준` heading with something under it (not only blank lines, comments or sub-headings)."""
    text = re.sub(r"<!--.*?(-->|\Z)", "", text, flags=re.DOTALL)
    level, fenced = 0, False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        heading = None if fenced else re.match(r"^\s{0,3}(#+)(\s|$)", line)
        found = None if fenced else DONE_HEADING_RE.match(line)
        if found:
            level = len(found.group(1))
        elif heading and level and len(heading.group(1)) <= level:
            level = 0
        elif level and line.strip() and not heading:
            return True
    return False


def task_path(ctx: Ctx, tab: TabCfg, targets: list[str]) -> Path:
    """.herdr-flow/work/<tab>/task.md under the folder the loop's first agent works in (its worktree in a worktree tab)."""
    wt = ctx.state["worktrees"].get(tab.name) or {}
    if tab.worktree and (wt.get("branch") != tab.worktree.get("branch") or not wt.get("cwd")):
        raise Refused(f"탭 '{tab.name}'의 worktree가 아직 없습니다. 먼저 hctrl up을 실행하세요")
    agent = next((m for n in targets if (m := ctx.cfg.member(n)) is not None and m.is_agent), None)
    base = member_cwd(ctx, tab, agent) if agent else str(wt.get("cwd") if tab.worktree else ctx.project.root)
    return Path(base) / ".herdr-flow" / "work" / tab.name / "task.md"


def read_task(ctx: Ctx, tab: TabCfg, targets: list[str]) -> tuple[Path, str]:
    path = task_path(ctx, tab, targets)
    try:
        text = path.read_text(errors="replace")
    except OSError:
        text = None
    if text is None or not has_done_criteria(text):
        why = "task.md가 없습니다" if text is None else "task.md에 `완료 기준` 제목과 그 내용이 없습니다"
        raise Refused(f"{why}: {path}\n이런 형식으로 쓴 뒤 다시 실행하세요:\n\n{EXAMPLE}")
    return path, text


# ------------------------------------------------------------ start
def start(ctx: Ctx, actor: Actor, flow: Flow, same_folder: bool = False,
          confirm: Callable[[str], bool] | None = None) -> dict:
    """The one way a loop flow is started. Every check comes before `enforce`, so a refused start uses no budget."""
    targets = sorted({s.target for s in flow.steps})
    check_scope(ctx, actor, targets)
    tab = flow_tab(ctx.cfg, flow.name)
    closed_refusal(tab, f"flow '{flow.name}'")
    path, task = read_task(ctx, tab, [s.target for s in flow.steps])
    refuse_busy_tab(ctx, tab.name)
    accepted = _confirm_folder(ctx, tab, same_folder, confirm)
    with start_lock(ctx.project):
        refuse_busy_tab(ctx, tab.name)
        _recheck_folder(ctx, tab, same_folder, accepted)
        approved = actor.kind == "orch" and approval.unattended_now(ctx, tab)
        if approved and (why := approval.refusal(approval.load(ctx.project, tab.name), str(path), task, tab.name)):
            raise Refused(why)  # before enforce: a refusal uses no budget
        enforce(ctx, actor, targets, None)
        rec = create_run(ctx.project, flow, actor=str(actor), tab=tab.name, baseline=True)
        (run_dir(ctx.project, rec["id"]) / "task.md").write_text(task)
        rec["task"] = {"path": str(path), "copy": "task.md"}
        claim(ctx.project, rec)
        record_orch_job(ctx, actor, rec)
        if approved:
            approval.consume(ctx.project, tab.name, rec["id"])  # last: a start that failed keeps the approval
    return rec


# ------------------------------------------------------------ --continue
def loop_runs(ctx: Ctx, tab: str) -> list[dict]:
    runs = [r for r in list_runs(ctx.project) if "round" in r and tab in run_tabs(ctx.cfg, r)]
    return sorted(runs, key=lambda r: (float(r.get("created") or 0), r["id"]))


def continue_tab(ctx: Ctx) -> str:
    """`--continue` without a tab (a user's): the one tab whose latest loop used up its rounds."""
    found = [(t.name, runs[-1]["id"]) for t in ctx.cfg.open_tabs
             if (runs := loop_runs(ctx, t.name)) and runs[-1].get("end_reason") == "rounds_exceeded"]
    if len(found) == 1:
        return found[0][0]
    if not found:
        raise Refused("이어 할 loop가 없습니다 (마지막 loop가 회차 초과로 끝난 탭이 없습니다)")
    raise Refused("이어 할 loop가 여러 탭에 있습니다. 탭을 지정하세요: "
                  + ", ".join(f"hctrl loop {t} --continue \"의견\" ({rid})" for t, rid in found))


def _target(ctx: Ctx, tab: TabCfg) -> dict:
    runs = loop_runs(ctx, tab.name)
    if not runs:
        raise Refused(f"탭 '{tab.name}'에서 실행한 loop가 없습니다 (새로 시작: hctrl loop {tab.name})")
    rec = runs[-1]
    rid, status = rec["id"], rec.get("status")
    if rec.get("end_reason") == "rounds_exceeded":
        return rec
    if active(rec):
        what = ("질문에 답하세요: hctrl pending, hctrl answer <qid> ..." if status == QUESTION
                else f"끝나기를 기다리세요: hctrl wait {rid}")
    elif status == "done":
        what = f"새로 시작하세요: hctrl loop {tab.name}"
    elif rec.get("end_reason") == "baseline_unusable":
        what = f"원인을 고친 뒤 새로 시작하세요: hctrl loop {tab.name}"
    else:
        what = (f"이어 가세요: hctrl resume {rid}"
                + (" (답을 기다리는 질문이 있으면 먼저 hctrl answer <qid> ...)" if status == "blocked" else ""))
    raise Refused(f"--continue는 회차 초과로 끝난 loop에만 씁니다. 탭 '{tab.name}'의 마지막 loop {rid}는 {status}입니다. {what}")


def _check_members(ctx: Ctx, tab: TabCfg, rec: dict) -> None:
    gone = [t for t in targets_of(rec) if (m := ctx.cfg.member(t)) is None or m.tab != tab.name]
    if gone:
        raise Refused(f"{rec['id']}의 멤버가 탭 '{tab.name}'의 설정에 없습니다: {', '.join(gone)}. 새로 시작하세요: hctrl loop {tab.name}")


def continue_loop(ctx: Ctx, actor: Actor, tab: TabCfg, opinion: str, same_folder: bool = False,
                  confirm: Callable[[str], bool] | None = None) -> dict:
    """More rounds (as many as it started with) for the tab's latest loop, which used its rounds up."""
    opinion = opinion.strip()
    if not opinion:
        raise Refused("--continue에는 의견이 필요합니다 (무엇을 다르게 해야 하는지)")
    check_scope(ctx, actor, [m.name for m in tab.agents + tab.shells])
    closed_refusal(tab, "이 loop")
    rec = _target(ctx, tab)
    _check_members(ctx, tab, rec)
    order = [s.get("agent") or s.get("shell") for s in rec["steps"]]
    path, task = read_task(ctx, tab, order)
    refuse_busy_tab(ctx, tab.name)
    accepted = _confirm_folder(ctx, tab, same_folder, confirm)
    with start_lock(ctx.project):
        rec = _target(ctx, tab)  # read again: another --continue may have been first
        _check_members(ctx, tab, rec)
        refuse_busy_tab(ctx, tab.name)
        _recheck_folder(ctx, tab, same_folder, accepted)
        if actor.kind == "orch" and approval.unattended_now(ctx, tab):
            raise Refused("무인 중에는 --continue를 할 수 없습니다. 사용자를 기다리세요")
        enforce(ctx, actor, targets_of(rec), None)
        _add_rounds(ctx, actor, rec, opinion, path, task)
        record_orch_job(ctx, actor, rec)
    return load_run(ctx.project, rec["id"])


def _add_rounds(ctx: Ctx, actor: Actor, rec: dict, opinion: str, task_file: Path, task: str) -> None:
    """One save of run.json: killed before it the run is unchanged, after it `hctrl resume` goes on."""
    d = run_dir(ctx.project, rec["id"])
    judge = next(v["step"] for v in reversed(rec["verdicts"]) if v["verdict"] == "FAIL")
    target = fail_target([s.get("agent") for s in rec["steps"]], judge, rec["steps"][judge]["fail_to"])
    if target is None:
        raise Refused(f"{rec['id']}에서 되돌아갈 단계를 찾을 수 없습니다")
    rnd = rec["round"] + 1
    (d / f"opinion-round-{rnd}.md").write_text(opinion + "\n")
    last = d / (rec.get("task") or {}).get("copy", "task.md")
    if not last.exists() or last.read_text(errors="replace") != task:
        copy = f"task-round-{rnd}.md"
        (d / copy).write_text(task)
        rec["task"] = {"path": str(task_file), "copy": copy}
        print(f"알림: task.md가 지난 실행 뒤에 바뀌었습니다 ({task_file}). 바뀐 내용으로 이어 갑니다 (사본: {d / copy})",
              file=sys.stderr)  # stdout stays the run id with --detach
    rec["rounds"] += rec.get("base_rounds") or rec["rounds"]
    rec["round"] = rnd
    rec["restart_at"] = rec["current"] = target
    rec["steps"][target:] = [_fresh_step(s) for s in rec["steps"][target:]]
    rec.setdefault("opinions", []).append({"round": rnd, "by": str(actor), "text": opinion,
                                           "file": str(d / f"opinion-round-{rnd}.md")})
    rec["end_reason"] = None
    rec.pop("error", None)
    rec.pop("ended", None)
    (d / "stop").unlink(missing_ok=True)
    claim(ctx.project, rec)
