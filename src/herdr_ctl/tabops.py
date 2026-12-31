"""Ending a tab and restarting one. Shared by the CLI, the _hc menu and the settings UI.

- close:  windows and agents stop; everything stays (reopening continues the conversations).
- end:    the tab's hctrl session is over: windows close, its session files go (work folder, handoffs,
          runs, briefs, conversation record) and the tab is marked `closed: true` (not laid out or
          watched again). The tab settings and the prompts (role files) stay; reopening starts fresh.
- delete: the tab leaves config.yaml (with its flows); files stay where they are.
LLM conversation transcripts (claude/opencode's own storage) are never touched.

A tab's worktree is only removed when everything in it reached the branch it came from: no uncommitted
or untracked files, and every commit of its branch is in the base (merged, squashed or rebased).
Branches and commits are never removed on a guess.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from . import explicit, hold
from .config import TabCfg, check_data, drop_fail_to, load_yaml
from .herdr import HerdrError
from .state import config_lock
from .up import Ctx, down, git_branch, load_sessions, up, update_sessions

SESSION_ITEMS = ("work", "handoff", "runs", "briefs", "sessions", "questions", "hold")  # what "end" / "reset" removes
CLEAN_LABELS = {"work": "작업 폴더", "handoff": "인수인계", "runs": "실행 기록", "briefs": "agent 안내문(brief)",
                "sessions": "대화 기록", "questions": "대기 질문", "hold": "끝난 보류 기록", "worktree": "worktree 폴더"}
MODES = ("close", "end", "delete")


class TabOpError(RuntimeError):
    pass


class WorktreeNotMerged(TabOpError):
    """The tab's worktree still holds work that is not in its base branch: nothing was removed."""

    def __init__(self, info: dict):
        self.info = info
        super().__init__(worktree_summary(info))


def _tab(ctx: Ctx, name: str) -> TabCfg:
    t = ctx.cfg.tab(name)
    if t is None:
        raise KeyError(f"탭 '{name}'이 설정에 없습니다 (탭: {', '.join(x.name for x in ctx.cfg.tabs)})")
    return t


# ------------------------------------------------------------------ worktree
def _git(cwd, *args) -> tuple[int, str]:
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    except FileNotFoundError:
        return 127, ""
    return r.returncode, r.stdout


def worktree_info(ctx: Ctx, tab: TabCfg) -> dict | None:
    """What removing the tab's worktree would lose. None when the tab never had one."""
    rec = ctx.state["worktrees"].get(tab.name)
    if not rec:
        return None
    root = ctx.project.root
    path, branch = rec.get("cwd"), rec.get("branch")
    base = (tab.worktree or {}).get("base") or rec.get("base") or git_branch(root)
    exists = bool(path) and Path(path).is_dir()
    dirty: list[str] = []
    if exists:
        code, out = _git(path, "status", "--porcelain")
        dirty = [ln[3:] for ln in out.splitlines() if ln.strip()] if code == 0 else ["(git status 실패)"]
    has_branch = bool(branch) and _git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0
    unmerged: list[str] = []
    known = False  # could the merge state be decided at all?
    if has_branch and base and branch != base:
        if _git(root, "merge-base", "--is-ancestor", branch, base)[0] == 0:
            known = True
        else:
            code, out = _git(root, "cherry", "-v", base, branch)  # "+ <sha> <subject>": not in base yet
            if code == 0:
                known = True
                unmerged = [ln[2:].strip() for ln in out.splitlines() if ln.startswith("+")]
    elif not has_branch:
        known = True  # the branch is already gone: nothing of it can be lost
    merged = known and not unmerged
    return {"tab": tab.name, "path": path, "exists": exists, "branch": branch, "base": base,
            "has_branch": has_branch, "dirty": dirty, "unmerged": unmerged, "merged": merged,
            "safe": merged and not dirty}


def worktree_summary(info: dict) -> str:
    if info["safe"]:
        return f"{info['branch']}: {info['base']}에 모두 들어가 있어 정리해도 됩니다"
    parts = []
    if info["unmerged"]:
        parts.append(f"{info['base']}에 없는 커밋 {len(info['unmerged'])}개: " + ", ".join(info["unmerged"][:5])
                     + (" …" if len(info["unmerged"]) > 5 else ""))
    elif not info["merged"]:
        parts.append(f"{info['base'] or '기준 브랜치'}에 들어갔는지 확인할 수 없음")
    if info["dirty"]:
        parts.append(f"커밋 안 된 파일 {len(info['dirty'])}개: " + ", ".join(info["dirty"][:5])
                     + (" …" if len(info["dirty"]) > 5 else ""))
    return f"⚠ {info['branch']}은 아직 {info['base'] or '기준 브랜치'}에 다 들어가지 않았습니다 — " + "; ".join(parts)


def remove_worktree(ctx: Ctx, tab: TabCfg, force: bool = False, delete_branch: bool = True) -> list[str]:
    """Remove the tab's worktree folder (and its branch when merged). Refuses unmerged work unless force;
    a forced removal keeps the branch."""
    info = worktree_info(ctx, tab)
    if info is None:
        return []
    if not info["safe"] and not force:
        raise WorktreeNotMerged(info)
    root, done = ctx.project.root, []
    rec = ctx.state["worktrees"].get(tab.name) or {}
    try:
        live = {w["workspace_id"] for w in ctx.h.workspace_list()}
    except HerdrError:  # the session is not running: git does it directly
        live = set()
    if rec.get("workspace_id") in live:
        ctx.h.worktree_remove(rec["workspace_id"], force=force)
    elif info["exists"]:
        code, _ = _git(root, "worktree", "remove", *(["--force"] if force else []), info["path"])
        if code != 0:
            raise TabOpError(f"worktree 폴더를 지우지 못했습니다: {info['path']}")
    _git(root, "worktree", "prune")
    done.append(f"worktree 폴더 정리: {info['path']}")
    if delete_branch and info["merged"] and info["has_branch"]:
        # merged (also squash/rebase, which `branch -d` cannot see): -D is safe here
        if _git(root, "branch", "-D", "--", info["branch"])[0] == 0:
            done.append(f"브랜치 삭제: {info['branch']} ({info['base']}에 병합됨)")
    elif info["has_branch"]:
        done.append(f"브랜치 유지: {info['branch']}")
    ctx.state["worktrees"].pop(tab.name, None)
    ctx.state.save()
    return done


# ------------------------------------------------------------------- files
def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else 0


def _tab_runs(ctx: Ctx, tab: TabCfg) -> list[Path]:
    """Runs whose every step targeted a member of this tab."""
    from .runner import list_runs
    names = {m.name for m in tab.members}
    out = []
    for rec in list_runs(ctx.project):
        targets = {(s.get("agent") or s.get("shell")) for s in rec.get("steps") or [] if isinstance(s, dict)}
        if targets and targets <= names:
            out.append(ctx.project.runs_dir / rec["id"])
    return out


def clean_plan(ctx: Ctx, tab: TabCfg, items=SESSION_ITEMS) -> list[dict]:
    """[{item, path, bytes}] of the tab's session files that clean() would remove (existing ones only).
    Prompts (role files and their history) are never part of it."""
    p = ctx.project
    agents = [m for m in tab.members if m.is_agent]
    paths: list[tuple[str, Path]] = []
    if "work" in items:
        main_work = p.flow_dir / "work" / tab.name
        paths.append(("work", main_work))
        wt_cwd = (ctx.state["worktrees"].get(tab.name) or {}).get("cwd")
        if wt_cwd:
            wt_work = Path(wt_cwd) / ".herdr-flow" / "work" / tab.name
            if wt_work.resolve() != main_work.resolve():
                paths.append(("work", wt_work))
    if "handoff" in items:
        paths += [("handoff", p.handoff_dir / f"{m.name}.md") for m in agents]
    if "runs" in items:
        paths += [("runs", d) for d in _tab_runs(ctx, tab)]
    if "briefs" in items:  # generated again whenever an agent starts
        paths += [("briefs", p.var_dir / "briefs" / f"{m.name}.md") for m in agents]
        if tab.orchestrator:
            from .roles import orchestrator_rules_path
            paths.append(("briefs", orchestrator_rules_path(p, tab)))
    if "hold" in items:  # open ones stay for the user
        paths += [("hold", f) for f in hold.finished_files(p, tab.name)]
    out = [{"item": it, "path": str(path), "bytes": _size(path)} for it, path in paths if path.exists()]
    if "sessions" in items:
        known = load_sessions(ctx.project)
        for m in agents:
            if m.name in known:
                out.append({"item": "sessions", "path": f"{m.name} → {known[m.name]['id']}", "bytes": 0})
    if "questions" in items:
        from . import unattended as ua
        for q in ua.pending(ctx.project, tab.name):
            out.append({"item": "questions", "path": f"{q['id']} ({q.get('agent') or tab.name})", "bytes": 0})
    return out


def _fmt_bytes(n: int) -> str:
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else (f"{n // 1024} KB" if n >= 1024 else f"{n} B")


def plan_groups(plan: list[dict]) -> list[tuple[str, list[dict]]]:
    """The plan rows grouped by kind, in plan order: [(item, rows)]."""
    groups: dict[str, list[dict]] = {}
    for row in plan:
        groups.setdefault(row["item"], []).append(row)
    return list(groups.items())


def group_summary(item: str, rows: list[dict]) -> str:
    """'실행 기록 12개 (j0001–j0012, 30 KB)': one line for a kind with several rows."""
    names = sorted(Path(r["path"]).name for r in rows) if item == "runs" else []
    size = sum(r["bytes"] for r in rows)
    bits = ([f"{names[0]}–{names[-1]}"] if names else []) + ([_fmt_bytes(size)] if size else [])
    return f"{CLEAN_LABELS[item]} {len(rows)}개" + (f" ({', '.join(bits)})" if bits else "")


def plan_lines(plan: list[dict], verbose: bool = False) -> list[str]:
    """Preview lines of what clean() removes; a kind with several rows is one line unless verbose."""
    out = []
    for item, rows in plan_groups(plan):
        if len(rows) == 1 or verbose:
            out += [f"{CLEAN_LABELS[item]:<14} {r['path']}" + (f"  {_fmt_bytes(r['bytes'])}" if r["bytes"] else "")
                    for r in rows]
        else:
            out.append(group_summary(item, rows))
    return out


def clean(ctx: Ctx, tab: TabCfg, items=SESSION_ITEMS, verbose: bool = True) -> list[str]:
    """Remove the session files. verbose=False reports one line per kind ('삭제: 실행 기록 12개')."""
    plan = [r for r in clean_plan(ctx, tab, items) if r["item"] not in ("sessions", "questions")]
    done = []
    kept = hold.note(ctx.project, tab.name) if "hold" in items else ""
    if kept:
        done.append(f"남김: {kept}")
    for row in plan:
        path = Path(row["path"])
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    for item, rows in plan_groups(plan):
        if len(rows) == 1 or verbose:
            done += [f"삭제: {r['path']}" for r in rows]
        else:
            done.append(f"삭제: {CLEAN_LABELS[item]} {len(rows)}개")
    if "sessions" in items:
        explicit.remove_tab(ctx.project, tab.name)  # what the user asked for ends with the conversation
        from . import llmwait, orchestrator as orch_mod
        from .state import file_lock, read_json, write_json
        names = {m.name for m in tab.members}
        gone = sorted(names & set(load_sessions(ctx.project)))
        update_sessions(ctx.project, lambda rec: [rec.pop(n, None) for n in names])
        if len(gone) > 1 and not verbose:
            done.append(f"대화 기록 삭제: {len(gone)}개 (LLM 대화 원본은 남음)")
        else:
            done += [f"대화 기록 삭제: {n} (LLM 대화 원본은 남음)" for n in gone]
        with orch_mod._budget_lock(ctx, tab):
            orch_mod._budget_path(ctx, tab).unlink(missing_ok=True)
        if tab.orchestrator:
            lpath = orch_mod._ledger_path(ctx.project)
            with file_lock(lpath.with_suffix(".lock")):
                if lpath.exists():
                    jobs = read_json(lpath) or {}
                    kept = {k: v for k, v in jobs.items() if not (isinstance(v, dict) and v.get("orch") == tab.orchestrator.name)}
                    if len(kept) != len(jobs):
                        write_json(lpath, kept)
        for m in tab.members:
            if m.is_agent:
                llmwait.clear(ctx.project, m.name)
    if "questions" in items:
        from . import unattended as ua
        closed = []
        for q in ua.all_questions(ctx.project):
            if q.get("tab") != tab.name or q.get("status") not in ua.OPEN:
                continue
            done_q = {}

            def fn(c, _done=done_q):
                if c.get("status") not in ua.OPEN:
                    return False
                c.update(status="expired", closed_reason="세션 정리")
                _done["x"] = True

            ua.update(ctx.project, q["id"], fn)
            if done_q:
                closed.append(q["id"])
        if len(closed) > 1 and not verbose:
            done.append(f"대기 질문 정리: {len(closed)}개")
        else:
            done += [f"대기 질문 정리: {qid}" for qid in closed]
    return done


# ------------------------------------------------------------------ config
def _edit_config(ctx: Ctx, change) -> None:
    with config_lock(ctx.project):
        _edit_config_locked(ctx, change)


def _edit_config_locked(ctx: Ctx, change) -> None:
    """_edit_config for a caller that already holds config_lock."""
    from .init_cmd import write_config
    data, issues = load_yaml(ctx.project.config_path)
    if not isinstance(data, dict):
        raise TabOpError("config.yaml을 읽을 수 없습니다: " + "; ".join(i.message for i in issues))
    change(data)
    # agent binaries are not what changes here (and were checked when the config was saved)
    cfg, issues = check_data(data, root=ctx.project.root, which=lambda _kind: "found")
    errors = [i for i in issues if i.level == "error"]
    if cfg is None or errors:
        raise TabOpError("바꾼 설정에 오류가 있어 저장하지 않았습니다: " + "; ".join(f"{i.path}: {i.message}" for i in errors))
    write_config(ctx.project, data)
    ctx.cfg = cfg


def _tab_key(data: dict, name: str) -> str:
    for k in data.get("tabs") or {}:
        if str(k).lower() == name.lower():
            return k
    raise KeyError(f"탭 '{name}'이 설정에 없습니다")


def set_closed(ctx: Ctx, name: str, closed: bool) -> None:
    def change(data):
        t = data["tabs"][_tab_key(data, name)]
        if closed:
            t["closed"] = True
        else:
            t.pop("closed", None)
    _edit_config(ctx, change)


def remove_from_config(ctx: Ctx, tab: TabCfg) -> list[str]:
    """Drop the tab, its own flows, and steps of other flows that use its members."""
    from .templates import tab_flows
    names = {m.name for m in tab.members}
    dropped: list[str] = []

    def change(data):
        key = _tab_key(data, tab.name)
        own = set(tab_flows(data, key))
        data["tabs"].pop(key)
        flows = data.get("flows") or {}
        for fname in list(flows):
            f = flows[fname]
            if fname in own:
                flows.pop(fname)
                dropped.append(f"flow 삭제: {fname}")
                continue
            steps = f.get("steps") if isinstance(f, dict) else None
            if isinstance(steps, list):
                keep = [s for s in steps if not (isinstance(s, dict) and (s.get("agent") or s.get("shell")) in names)]
                if len(keep) != len(steps):
                    if keep:
                        lost = drop_fail_to(f, keep)
                        f["steps"] = keep
                        dropped.append(f"flow '{fname}'에서 이 탭 단계 {len(steps) - len(keep)}개 제거")
                        if lost:
                            dropped.append(f"flow '{fname}': 되돌아갈 단계가 없어져 {', '.join(map(str, lost))}단계의 "
                                           "판정(fail_to)을 지웠습니다")
                    else:
                        flows.pop(fname)
                        dropped.append(f"flow 삭제: {fname}")
        if "flows" in data and not data["flows"]:
            data.pop("flows")
    _edit_config(ctx, change)
    return dropped


# -------------------------------------------------------------- operations
def delete_plan(ctx: Ctx, tab: TabCfg) -> list[str]:
    """Flows that deleting the tab removes or shortens (shown before asking)."""
    from .templates import tab_flows
    data, _ = load_yaml(ctx.project.config_path)
    if not isinstance(data, dict):
        return []
    own = set(tab_flows(data, tab.name))
    names = {m.name for m in tab.members}
    out = []
    held = hold.items(ctx.project, tab.name, hold.UNRESOLVED)
    if held:
        out.append(f"열린 보류 {len(held)}건 ({', '.join(i['id'] for i in held)})")
    for fname, f in (data.get("flows") or {}).items():
        steps = f.get("steps") if isinstance(f, dict) else None
        hit = [s for s in steps or [] if isinstance(s, dict) and (s.get("agent") or s.get("shell")) in names]
        if fname in own or (steps and len(hit) == len(steps)):
            out.append(f"flow {fname}")
        elif hit:
            note = f"flow {fname}의 이 탭 단계 {len(hit)}개"
            trial = {**f, "steps": [dict(s) if isinstance(s, dict) else s for s in steps]}  # a copy to try it on
            if drop_fail_to(trial, [t for t, s in zip(trial["steps"], steps) if s not in hit]):
                note += " (남는 단계의 판정 fail_to도 해제)"
            out.append(note)
    return out


def finish(ctx: Ctx, name: str, mode: str, worktree: str = "keep", delete_branch: bool = True,
           verbose: bool = True) -> list[str]:
    """mode: close | end | delete (see the module docstring).
    worktree: keep | remove (only when merged and clean, else WorktreeNotMerged before anything is
    touched) | force (the branch then stays)."""
    if mode not in MODES:
        raise ValueError(mode)
    tab = _tab(ctx, name)
    if worktree == "remove":
        info = worktree_info(ctx, tab)
        if info is not None and not info["safe"]:
            raise WorktreeNotMerged(info)
    closed = down(ctx, tab.name)
    out = [f"창 닫음: {', '.join(closed)}" if closed else "열린 창 없음"]
    if worktree in ("remove", "force"):
        out += remove_worktree(ctx, tab, force=worktree == "force", delete_branch=delete_branch)
    if mode == "end":
        out += clean(ctx, tab, verbose=verbose)
        if not tab.closed:
            set_closed(ctx, tab.name, True)
        out.append(f"탭 '{tab.name}' 종료 — 설정과 prompt는 남음 (다시 시작: hctrl tab reopen {tab.name})")
        from .watch import detect, save_pending
        save_pending(ctx.project, detect(ctx))  # the ended tab's members no longer show as "new"
    elif mode == "delete":
        out += remove_from_config(ctx, tab)
        hold.remove_tab(ctx.project, tab.name)
        explicit.remove_tab(ctx.project, tab.name)
        out.append(f"설정에서 탭 '{tab.name}' 삭제 — prompt·작업 파일은 남음")
    if mode == "delete" and worktree == "keep" and ctx.state["worktrees"].get(tab.name):
        rec = ctx.state["worktrees"][tab.name]
        out.append(f"worktree 남김: {rec.get('cwd')} ({rec.get('branch')}) — 병합한 뒤 "
                   f"'git worktree remove {rec.get('cwd')}'로 지우세요")
    return out


def reopen_report(ctx: Ctx, name: str, resume: bool = True):
    """Open a closed or ended tab again; resume: continue each agent's recorded conversation (an
    ended tab has none left, so it starts fresh). Returns the UpReport (`failed`: agents that could not be started)."""
    tab = _tab(ctx, name)
    if tab.closed:
        set_closed(ctx, tab.name, False)
    return up(ctx, tab=tab.name, start_watch=False, resume=resume)


def reopen(ctx: Ctx, name: str, resume: bool = True) -> list[str]:
    return reopen_report(ctx, name, resume).lines()


def restart_tab(ctx: Ctx, name: str, resume: bool = True, handoff: bool = True, tell: bool = True,
                keep_draft: bool = True) -> list[str]:
    """Restart every agent of a tab: work agents first, the orchestrator last."""
    from .state import LockBusy
    from .watch import _tell_orchestrator, busy_message, restart
    tab = _tab(ctx, name)
    order = [m for m in tab.agents] + ([tab.orchestrator] if tab.orchestrator else [])
    # The orchestrator restarts too (it has a window): it is not told one by one -- a notice left unsent in its input box
    # would make its own handoff request refuse. Only if its restart fails are the notices sent, bundled.
    orch_turn = bool(tab.orchestrator and ctx.state.member(tab.orchestrator.name) is not None)
    notices: list[str] | None = [] if tell and orch_turn else None
    orch_failed = False
    out = []
    wipe = {} if keep_draft else {"keep_draft": False}
    for m in order:
        if ctx.state.member(m.name) is None:
            out.append(f"{m.name}: 창 없음 (건너뜀)")
            continue
        try:
            if m is tab.orchestrator:
                out.append(restart(ctx, m.name, handoff=handoff, resume=resume, tell=tell, **wipe))
            else:
                out.append(restart(ctx, m.name, handoff=handoff, resume=resume, tell=tell and notices is None,
                                   notices=notices, **wipe))
        except LockBusy as e:
            orch_failed = orch_failed or m is tab.orchestrator
            out.append(f"{m.name}: ✘ {busy_message(e)}")
        except (RuntimeError, KeyError, HerdrError) as e:
            orch_failed = orch_failed or m is tab.orchestrator
            out.append(f"{m.name}: ✘ {e}")
    if notices and orch_failed:
        first = notices[0] if len(notices) == 1 else "[hctrl] 탭 재시작: " + " / ".join(n.removeprefix("[hctrl] ") for n in notices)
        _tell_orchestrator(ctx, tab.agents[0], first)
    return out


def reset_tab(ctx: Ctx, name: str, verbose: bool = True) -> list[str]:
    """Start a tab on a new topic: clear its session history and restart every agent fresh.
    Keeps windows, worktree, config, role prompts and LLM transcripts."""
    from .herdr import agent_status
    from .state import lock_holder
    from .watch import _nothing_open, holder_run
    tab = _tab(ctx, name)
    if tab.closed:
        raise TabOpError(f"'{tab.name}'은 종료된 탭입니다. 다시 시작: hctrl tab reopen {tab.name}")
    order = [m for m in tab.agents] + ([tab.orchestrator] if tab.orchestrator else [])
    for m in order:
        if ctx.state.member(m.name) is None:
            continue
        holder = lock_holder(ctx.project, m.name)
        if holder:
            rid = holder_run(holder)
            if rid:
                raise TabOpError(f"'{m.name}'에 실행 중인 작업({rid})이 있어 초기화하지 않았습니다. "
                                 f"먼저 'hctrl stop {rid}'로 중단한 뒤 다시 시도하세요")
            raise TabOpError(f"'{m.name}'가 작업 중({holder.get('owner')})이라 초기화하지 않았습니다")
        st = agent_status(ctx.h, m.name)
        if st == "blocked" and not _nothing_open(ctx, m):
            raise TabOpError(f"'{m.name}'가 승인 대기 중이라 초기화하지 않습니다. 화면에서 먼저 처리하세요")
    out = clean(ctx, tab, verbose=verbose)
    out += restart_tab(ctx, tab.name, resume=False, handoff=False, tell=False,
                       keep_draft=False)  # a new topic: unsent text of the old one is not typed back
    return out
