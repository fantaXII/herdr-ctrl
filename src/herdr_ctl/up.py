"""`hctrl up/down/zoom/status`: reconcile config with the live herdr session."""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path

from .config import CONTROL_TAB, Config, Member, TabCfg, agent_args, load_yaml
from .herdr import Herdr, HerdrError
from .layout import TabGroup, group_tab, source_slot
from .project import FLOW_DIR, Project
from .selfcmd import self_cmd
from .roles import orchestrator_rules_path, render_agent_brief, render_orchestrator_rules, role_fingerprint
from .state import State, config_lock, digest, lock_holder, same_process_alive, write_json


@dataclass
class Ctx:
    project: Project
    cfg: Config
    h: object  # Herdr or FakeHerdr
    state: State


@dataclass
class UpReport:
    created_tabs: list[str] = field(default_factory=list)
    created_panes: list[str] = field(default_factory=list)
    started: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    attention: dict[str, str] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)  # members whose agent could not be started (also in attention); a person to answer is not a failure
    notes: list[str] = field(default_factory=list)  # config.yaml → runtime copies the user should see (unattended start mode, deny list)

    def lines(self) -> list[str]:
        out = list(self.notes)
        if self.created_tabs:
            out.append("탭 생성: " + ", ".join(self.created_tabs))
        if self.created_panes:
            out.append(f"창 생성: {len(self.created_panes)}개")
        if self.started:
            out.append("agent 시작: " + ", ".join(self.started))
        if self.skipped:
            out.append("이미 실행 중: " + ", ".join(self.skipped))
        for name, why in self.attention.items():
            out.append(f"⚠ {name}: {why}")
        if self.attention:
            out.append("화면을 열어 해당 창에서 확인해 주세요 (예: claude의 '폴더 신뢰' 질문).")
        return out or ["변경 없음"]


def hc_command() -> list[str]:
    """How to invoke hctrl from inside panes (works even when not pip-installed)."""
    return self_cmd()


def fingerprint(project: Project, m: Member) -> dict:
    fp = {"kind": m.kind, "model": m.model, "args": list(m.args), "permission": m.permission,
          "role": role_fingerprint(project, m) if m.is_agent else None, "type": m.type,
          "tab": m.tab, "cwd": m.cwd, "v": 2}
    if m.kind == "opencode" and m.type in ("orch", "agent"):
        from .ocadapter import ADAPTER_VERSION, adapter_for
        ad = adapter_for(project)
        if ad is not None and ad.uses_plugin:  # 2.x has no plugin: the bridge needs no restart of the agent
            fp["oc"] = ADAPTER_VERSION  # hctrl's plugin (opencode with an adapter); absent otherwise
        elif ad is not None and m.type == "agent":
            # 2.x session rules (1: ask for dangerous calls; a restart PATCHes them in). The user's deploy commands are
            # part of the rules.
            fp["ocperm"] = [3, *m.deploy]  # 3: `hctrl _…`, HERDR_PANE_ID, OPENCODE_SESSION_ID; 2: release-it, semantic-release
        elif ad is not None and m.permission != "ask":  # the orchestrator's (1: read allow list, asks, handoff file)
            fp["ocperm"] = [3, *m.deploy]  # 3: `hctrl _…`, HERDR_PANE_ID, OPENCODE_SESSION_ID; 2: release-it, semantic-release
    if m.type == "agent" and m.kind == "claude" and m.hooked:
        from .unattended import HOOK_VERSION
        fp["hook"] = HOOK_VERSION  # the always-on PermissionRequest hook; the mode itself is runtime state, not part of the fingerprint
    if m.is_agent and m.kind == "claude":
        from .unattended import PRE_VERSION, pre_wanted
        if pre_wanted(m):
            fp["pre"] = PRE_VERSION  # the PreToolUse hook (absent in older state: one restart)
            if m.type == "orch" and not m.guarded_orch:
                fp["autoon"] = 1  # its hook also judges how `hctrl auto on` is spelled
    if m.type == "orch" and m.kind == "claude":
        fp["auto"] = 5  # 5: readonly starts in auto mode behind hctrl's hooks. The `hctrl auto on` ask rules (4: one prefix, no --project form; 3 had --project * rules, 2 was wider and stopped instructions that mention `auto on`) + /hctrl:auto plugin (absent in older state: one restart)
    if m.type == "orch" and m.kind == "claude":
        from .relay import VERSION as RELAY_VERSION
        fp["relay"] = RELAY_VERSION  # the prompt hook that takes the user's answers (absent in older state: one restart)
    if m.type == "orch" and m.kind == "agy":
        from .agywin import VERSION as AGYWIN_VERSION
        fp["relay"] = AGYWIN_VERSION  # the hooks that take the user's answers (absent in older state: one restart)
    if m.guarded_orch:
        fp["guard"] = 1  # this start has the hooks that make `auto` safe (unattended.orch_permission_refusal reads it)
    if m.type == "orch" and m.kind == "opencode":
        from .octui import VERSION as OCTUI_VERSION
        fp["relay"] = OCTUI_VERSION  # the TUI plugin that takes the user's answers (absent in older state: one restart)
        fp["ocask"] = 5  # 5: the 1.x guard plugin refuses other spellings. the `hctrl auto on` ask patterns, 1.x config and 2.x session rules (4: one prefix, no --project form; absent in older state: one restart)
    if m.kind == "agy" and m.type == "agent":
        from .agywork import VERSION as AGYWORK_VERSION
        fp["agyw"] = AGYWORK_VERSION  # the hooks that tell hctrl what a dialog asks (orchestrator's window)
    if m.kind == "agy":
        fp["agy"] = 2  # the flags hctrl builds for agy (agy.permission_args): bump when they change (2: + the statusLine wrapper)
    if m.kind in ("claude", "agy") and m.type in ("agent", "orch"):
        from .statusline import VERSION as SL_VERSION
        fp["sl"] = SL_VERSION  # the statusLine wrapper (absent in older state: one restart, applied by `hctrl changes`)
    if m.primary_agent:
        fp["primary_agent"] = m.primary_agent  # absent when unset (same compatibility rule)
    if m.effort:
        fp["effort"] = m.effort  # absent when unset (same compatibility rule)
    if m.fallback_model and m.kind == "claude":
        fp["fallback_model"] = m.fallback_model  # in the --settings file; opencode 2.x reads it when a turn fails (no restart)
    if m.tab_cwd is not None:
        fp["tab_cwd"] = m.tab_cwd  # absent when unset (same compatibility rule)
    if m.worktree:
        fp["worktree"] = dict(m.worktree)
    return fp


def member_cwd(ctx: Ctx, tab: TabCfg, m: Member) -> str:
    wt = ctx.state["worktrees"].get(tab.name) or {}
    # a recorded worktree only counts while the config still asks for that branch
    use_wt = tab.worktree and wt.get("branch") == tab.worktree.get("branch")
    base = Path((wt.get("cwd") if use_wt else None) or ctx.project.root)
    if tab.cwd:
        base = base / tab.cwd
    if m.cwd:
        base = base / m.cwd
    return str(base.resolve())


# ------------------------------------------------------------ workspaces
def ensure_workspace(ctx: Ctx) -> str:
    h, st = ctx.h, ctx.state
    live = {w["workspace_id"]: w for w in h.workspace_list()}
    wid = st.get("workspace_id")
    if wid in live:
        return wid
    wt_ids = {v.get("workspace_id") for v in st["worktrees"].values()}
    root = ctx.project.root.resolve()
    for w in live.values():
        if w.get("cwd") and Path(w["cwd"]).resolve() != root:
            continue  # same label, but another project's workspace
        if w.get("label") == ctx.project.name and w["workspace_id"] not in wt_ids:
            st["workspace_id"] = w["workspace_id"]
            return w["workspace_id"]
    res = h.workspace_create(str(ctx.project.root), ctx.project.name)
    wid = res["workspace"]["workspace_id"]
    st["workspace_id"] = wid
    # The new workspace's first tab becomes the hctrl control tab.
    h.tab_rename(res["tab"]["tab_id"], CONTROL_TAB)
    h.pane_rename(res["root_pane"]["pane_id"], "hctrl:control")
    st["control"] = {"tab_id": res["tab"]["tab_id"], "pane_id": res["root_pane"]["pane_id"]}
    return wid


def ensure_control(ctx: Ctx, wid: str, start_watch: bool) -> None:
    h, st = ctx.h, ctx.state
    panes = {p["pane_id"] for p in h.pane_list(wid)}
    ctl = st.get("control") or {}
    if ctl.get("pane_id") not in panes:
        res = h.tab_create(wid, CONTROL_TAB, str(ctx.project.root))
        pid = res["root_pane"]["pane_id"]
        h.pane_rename(pid, "hctrl:control")
        ctl = {"tab_id": res["tab"]["tab_id"], "pane_id": pid}
        st["control"] = ctl
    if start_watch and h.pane_shell_idle(ctl["pane_id"]):
        cmd = hc_command() + ["--project", str(ctx.project.root), "watch"]
        h.pane_run(ctl["pane_id"], " ".join(shlex.quote(c) for c in cmd))


def git_branch(root: Path) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
                             capture_output=True, text=True, check=True).stdout.strip()
        return out or None
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def work_dir(root: Path, tab: TabCfg) -> Path:
    """The tab's work files (task.md, ...). Templates name it relative to the agents' folder, so a
    worktree tab has its own copy inside the worktree."""
    return Path(root) / FLOW_DIR / "work" / tab.name


def seed_work_dir(ctx: Ctx, tab: TabCfg, wt_root: Path) -> None:
    """A new worktree takes the tab's work files from the project folder along (moved, so a later move
    back finds one copy only). A fresh worktree has none of its own to clash with."""
    if work_dir(ctx.project.root, tab).is_dir() and not work_dir(wt_root, tab).exists():
        from .relocate import move_work_files
        move_work_files(ctx.project.root, wt_root, tab)


def ensure_tab_workspace(ctx: Ctx, tab: TabCfg, main_wid: str, report: UpReport) -> str:
    """Workspace that hosts `tab`: the project workspace, or a worktree workspace."""
    if not tab.worktree:
        return main_wid
    h, st = ctx.h, ctx.state
    live = {w["workspace_id"] for w in h.workspace_list()}
    wt = st["worktrees"].get(tab.name)
    if wt and wt.get("workspace_id") in live:
        return wt["workspace_id"]
    if wt and wt.get("branch") == tab.worktree["branch"] and wt.get("cwd") and Path(wt["cwd"]).is_dir():
        # `hctrl down` without --remove-worktree closed the workspace but kept the worktree: reopen it.
        try:
            res = h.worktree_open(str(ctx.project.root), wt["cwd"], tab.name)
        except HerdrError as e:  # a herdr without `worktree open`, a folder git no longer lists, ...: the tab still opens
            res = h.workspace_create(wt["cwd"], tab.name)
            report.notes.append(f"⚠ {tab.name}: herdr worktree open 실패({e.code}). 일반 workspace로 열었습니다 — "
                                f"사이드바 worktree 표시가 없고 hctrl의 worktree 정리가 실패할 수 있습니다")
        how = "다시 열기"
    else:
        base = tab.worktree.get("base") or git_branch(ctx.project.root)
        res = h.worktree_create(main_wid, str(ctx.project.root), tab.worktree["branch"], base, tab.name)
        how = "생성"
    ws = res.get("workspace") or {}
    root_pane = res.get("root_pane") or {}
    wid = ws.get("workspace_id") or root_pane.get("workspace_id")
    if not wid:
        raise HerdrError("worktree_failed", f"unexpected worktree response: {res}")
    # reopened: the folder we asked for (an already open workspace answers with its active pane, which may be elsewhere)
    cwd = wt["cwd"] if how == "다시 열기" else root_pane.get("cwd") or ws.get("cwd")
    rec = {"workspace_id": wid, "cwd": cwd, "branch": tab.worktree["branch"]}
    base = (wt or {}).get("base") if how == "다시 열기" else base
    if base:
        rec["base"] = base  # what "merged?" is checked against when the tab is cleaned up
    st["worktrees"][tab.name] = rec
    if res.get("tab") and not res.get("already_open"):  # already open: that tab is someone's, leave it alone
        h.tab_rename(res["tab"]["tab_id"], tab.display + mode_tag(ctx, tab))
        st["tabs"][tab.name] = {"tab_id": res["tab"]["tab_id"], "workspace_id": wid}
    report.created_tabs.append(f"{tab.name} (worktree {tab.worktree['branch']} {how})")
    if how == "생성" and cwd:
        seed_work_dir(ctx, tab, Path(cwd))
    if how == "생성":
        try:  # this workspace has no _hc tab of its own
            h.notify(f"hctrl: 탭 {tab.name} (worktree)",
                     f"{tab.worktree['branch']} 브랜치의 별도 workspace입니다. 재시작·종료는 메인 workspace의 "
                     f"_hc 탭(대상 탭을 {tab.name}로)이나 hctrl ui에서 합니다")
        except HerdrError:
            pass
    return wid


# ----------------------------------------------------------------- panes
def _move_out_of_place_shells(ctx: Ctx, group: TabGroup, tab_id: str | None, panes: dict,
                              report: UpReport) -> None:
    """Shell panes from the older layout (split into the agent tab) move to the build tab:
    an idle one is closed here and recreated there; a busy one is left alone until it finishes."""
    for m in group.members:
        pid = (ctx.state.member(m.name) or {}).get("pane_id")
        if m.type != "shell" or pid not in panes or (tab_id and panes[pid].get("tab_id") == tab_id):
            continue
        if not ctx.h.pane_shell_idle(pid):
            raise RuntimeError(f"'{m.name}' 창에서 명령이 실행 중이라 '{group.title}' 탭으로 옮기지 못했습니다. "
                               f"끝난 뒤 hctrl up {group.cfg.name}을 다시 실행하세요")
        ctx.h.pane_close(pid)
        panes.pop(pid)
        report.created_tabs.append(f"{m.name} → {group.title}")


def ensure_group(ctx: Ctx, group: TabGroup, wid: str, report: UpReport) -> None:
    h, st = ctx.h, ctx.state
    n = len(group.members)
    live_tabs = {t["tab_id"]: t for t in h.tab_list(wid)}
    tab_id = (st["tabs"].get(group.label) or {}).get("tab_id")
    if tab_id not in live_tabs:
        claimed = {r.get("tab_id") for r in st["tabs"].values()} | {(st.get("control") or {}).get("tab_id")}
        tab_id = next((t["tab_id"] for t in live_tabs.values()
                       if t["tab_id"] not in claimed and strip_tag(t.get("label") or "") in (group.title, group.label)), None)
    if tab_id in live_tabs and live_tabs[tab_id].get("label") != group_label(ctx, group):
        h.tab_rename(tab_id, group_label(ctx, group))  # title edited: rename in place, panes and agents untouched
    if group.label == group.cfg.name:
        record_titles(ctx.project, {group.cfg.name: group.title})
    panes = {p["pane_id"]: p for p in h.pane_list(wid)}
    _move_out_of_place_shells(ctx, group, tab_id, panes, report)
    configured = {m.name for t in ctx.cfg.tabs for m in t.members}
    # Panes of members no longer in the config (e.g. renamed agents) are reusable.
    stale = {r.get("pane_id"): name for name, r in st["members"].items() if name not in configured}
    owned = {r.get("pane_id") for name, r in st["members"].items() if name in configured}
    slots: list[str | None] = []
    for m in group.members:
        rec = st.member(m.name) or {}
        pid = rec.get("pane_id")
        slots.append(pid if pid in panes and panes[pid].get("tab_id") == tab_id else None)
    if tab_id is None:
        first = group.members[0]
        res = h.tab_create(wid, group_label(ctx, group), member_cwd(ctx, group.cfg, first))
        tab_id = res["tab"]["tab_id"]
        report.created_tabs.append(group.label)
        slots[0] = res["root_pane"]["pane_id"]
        report.created_panes.append(slots[0])
    else:
        # Re-use leftover panes in the tab (e.g. an agent exited and left its shell).
        free = [pid for pid, p in panes.items() if p.get("tab_id") == tab_id and pid not in owned
                and pid not in slots and h.pane_shell_idle(pid)]
        for i, pid in enumerate(slots):
            if pid is None and free:
                slots[i] = free.pop(0)
                if slots[i] in stale:
                    st["members"].pop(stale[slots[i]], None)
        if all(pid is None for pid in slots):
            raise RuntimeError(f"탭 '{group.label}'에 쓸 수 있는 창이 없습니다 (다른 프로그램이나 이전 agent가 "
                               f"실행 중). 'hctrl down {group.cfg.name}' 후 'hctrl up {group.cfg.name}'로 다시 배치하세요")
    st["tabs"][group.label] = {"tab_id": tab_id, "workspace_id": wid}
    for slot in range(n):
        if slots[slot] is not None:
            continue
        src = source_slot(n, slot)
        if src is not None and slots[src[0]] is not None:
            src_slot, direction, ratio = src
        else:  # layout source missing: split from any existing pane
            src_slot = next(i for i, p in enumerate(slots) if p is not None)
            direction, ratio = "right", None
        m = group.members[slot]
        new = h.pane_split(slots[src_slot], direction, member_cwd(ctx, group.cfg, m), ratio)
        slots[slot] = new["pane_id"]
        report.created_panes.append(new["pane_id"])
    for m, pid in zip(group.members, slots):
        h.pane_rename(pid, f"hctrl:{m.name}")
        st["members"][m.name] = {"pane_id": pid, "tab_id": tab_id, "workspace_id": wid,
                                 "tab_label": group.label, "tab": m.tab, "type": m.type,
                                 "cwd": member_cwd(ctx, group.cfg, m)}


def brief_for(ctx: Ctx, m: Member, handoff: Path | None = None) -> Path:
    tab = ctx.cfg.tab(m.tab)
    if m.type == "orch":
        return render_orchestrator_rules(ctx.project, ctx.cfg, tab, handoff)
    return render_agent_brief(ctx.project, ctx.cfg, m, handoff)


# ------------------------------------------------------------ conversations
RESUME_ARGS = {"claude": "--resume", "opencode": "--session", "agy": "--conversation"}
RESUME_JOINED = ("agy",)  # the id goes in the same argument: `--conversation=<id>` (the form measured on agy 1.5.25)


def resume_args(kind: str, rid: str) -> list[str]:
    return [f"{RESUME_ARGS[kind]}={rid}"] if kind in RESUME_JOINED else [RESUME_ARGS[kind], rid]
SESSION_ID_RE = re.compile(r"[0-9A-Za-z_-]{4,128}")


# Conversation ids live in the private state home, not in .herdr-flow/state.json: an auto-edit agent
# could otherwise point an orchestrator at a conversation of its choice (`--resume <id>`).
def _sessions_path(project: Project) -> Path:
    return project.secure_dir / "sessions.json"


def load_sessions(project: Project) -> dict:
    from .state import read_json
    raw = read_json(_sessions_path(project)) or {}
    return {k: v for k, v in raw.items() if isinstance(v, dict) and SESSION_ID_RE.fullmatch(str(v.get("id") or ""))}


def update_sessions(project: Project, change) -> dict:
    """change(dict) edits the {member: {agent, id, at}} record under its lock; returns the result."""
    from .state import file_lock, write_json
    path = _sessions_path(project)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with file_lock(path.with_suffix(".lock")):
        rec = load_sessions(project)
        change(rec)
        write_json(path, rec)
    return rec


def live_session(ctx: Ctx, name: str) -> dict | None:
    """The conversation a running agent is in ({agent, id}), as herdr reports it."""
    try:
        a = ctx.h.agent_get(name)
    except (HerdrError, KeyError):
        return None
    sess = a.get("agent_session") if isinstance(a, dict) else None
    if not isinstance(sess, dict) or not SESSION_ID_RE.fullmatch(str(sess.get("value") or "")):
        return None
    return {"agent": sess.get("agent"), "id": str(sess["value"]), "at": time.time()}


def remember_sessions(ctx: Ctx, tab: TabCfg) -> None:
    """Before a tab's agents stop: note each one's conversation, so reopening can continue it."""
    found = {m.name: s for m in tab.members if m.is_agent and (s := live_session(ctx, m.name)) is not None}
    if found:
        update_sessions(ctx.project, lambda rec: rec.update(found))


def resume_id(ctx: Ctx, m: Member, sess: dict | None) -> str | None:
    """The conversation id to continue for `m`, when its CLI can and the record is its own kind."""
    if not sess or m.kind not in RESUME_ARGS or sess.get("agent") not in (None, m.kind) \
            or not SESSION_ID_RE.fullmatch(str(sess.get("id") or "")):
        return None
    if m.kind == "claude":
        from .orchestrator import claude_transcript
        if claude_transcript(sess["id"]) is None:
            return None  # the transcript is gone: a fresh start is all that is left
    if m.kind == "agy":
        from . import agy
        if not agy.conversation_exists(sess["id"]):
            return None  # agy only warns about a conversation it does not know and starts a new one: say so here instead
    if m.kind == "opencode":
        from .ocadapter import is_v2
        if is_v2(ctx.project):  # 2.x: the conversation lives in the shared service; ask it
            from . import oc2
            try:
                if not oc2.session_exists(oc2.ensure_service(), sess["id"]):
                    return None
            except oc2.OcError:
                return None
    return sess["id"]


# ------------------------------------------------------------ role in the pane shell
POSIX_SHELLS = {"bash", "zsh", "sh", "dash", "ksh", "mksh"}
ARM_WAIT_MS = 5000  # how long the armed line may take to run before hctrl falls back


def sealed_brief_path(project: Project, m: Member, start: bool = False) -> Path:
    """A copy of `m`'s brief in the private state home. The rendered brief lives in the project
    tree, where any agent may edit it; the copies are what a system prompt is read from."""
    return project.secure_dir / "briefs" / f"{m.name}{'.start' if start else ''}.md"


def opencode_config_path(project: Project, m: Member) -> Path:
    """opencode config adding `m`'s sealed brief to its system prompt. In the private state home:
    an auto-edit agent could otherwise give itself MCP servers or permissions through it."""
    return project.secure_dir / "opencode" / f"{m.name}.json"


def _private_write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    return path


def seal_brief(ctx: Ctx, m: Member) -> Path:
    """Render `m`'s brief without a handoff and copy it to the private state home: the role a fresh
    conversation (opencode /new, an agent started by hand) gets. An old handoff does not belong there."""
    return _private_write(sealed_brief_path(ctx.project, m), brief_for(ctx, m).read_text())


def refresh_orchestrator_rules(ctx: Ctx) -> list[str]:
    """The flows changed: write the rules of the running session's orchestrators again (their flow list), keeping a
    handoff section. Only the files: no prompt is sent. Returns the orchestrators whose rules changed."""
    changed = []
    for tab in ctx.cfg.open_tabs:
        m = tab.orchestrator
        if m is None or ctx.state.member(m.name) is None:
            continue
        path = orchestrator_rules_path(ctx.project, tab)
        before = path.read_text() if path.exists() else ""
        handoff = re.search(r"^이전 상태: (.+) 를 먼저 읽으세요\.$", before, re.MULTILINE)
        seal_brief(ctx, m)  # writes both the sealed copy and the file, without the handoff
        brief_for(ctx, m, Path(handoff.group(1)) if handoff else None)
        if path.read_text() != before:
            changed.append(m.name)
    return changed


def rules_note(names: list[str]) -> str:
    return (f"orchestrator 규칙 파일의 flow 목록을 새로 썼습니다: {', '.join(names)} "
            f"(지금 알리려면 hctrl role {names[0]} --apply)") if names else ""


def arm_line(m: Member, shell: str, target: Path, nonce: str) -> str | None:
    """The shell line keeping `m`'s role in its pane (None for kinds without one); `target` is the
    opencode config or the sealed claude brief. It ends by printing __HC_ARM_<nonce> (split in the
    command text, so the echo of the command does not match)."""
    if m.kind == "opencode":
        line = f"export OPENCODE_CONFIG={shlex.quote(str(target))}"
    elif m.kind == "claude":
        # `function` keeps a user alias named claude from breaking the definition (the alias still
        # applies on use and then reaches this function). The flag is checked argument by argument.
        head = "claude() {" if shell in ("sh", "dash") else "function claude {"
        line = (f"{head} for __hc_a in \"$@\"; do case $__hc_a in --append-system-prompt-file|"
                "--append-system-prompt-file=*) command claude \"$@\"; return;; esac; done; "
                f"command claude --append-system-prompt-file {shlex.quote(str(target))} \"$@\"; }}")
    else:
        return None
    return f"{line}; printf '%s%s\\n' __HC_ARM_ {nonce}"


def opencode_plugin_entries(ctx: Ctx, m: Member) -> dict:
    """Config keys loading hctrl's plugin into an opencode 1.x agent: the unattended-mode plugin in a tab with an
    orchestrator, else the record-only one (only for an opencode version that has an adapter; otherwise nothing)."""
    from .ocadapter import adapter_for
    tab = ctx.cfg.tab(m.tab)
    if m.kind != "opencode" or tab is None:
        return {}
    ad = adapter_for(ctx.project)
    if ad is None or not ad.uses_plugin:  # 2.x: no plugin, the session carries the rules (oc2.py)
        return {}
    if m.type == "orch":  # the orchestrator: ask rules for `hctrl auto on`, /hctrl:auto, and a plugin guarding it
        return ad.orch_entries(ctx, m, tab)
    if m.type != "agent":
        return {}
    if tab.orchestrator is None:
        return ad.config_entries(ad.write_record_plugin(ctx, m))
    return ad.config_entries(ad.write_plugin(ctx, m, tab))


def arm_pane_shell(ctx: Ctx, m: Member, pane_id: str, sealed: Path) -> bool:
    """Keep `m`'s role in its pane's shell, so it holds for a fresh conversation and for the agent
    started there by hand after an exit (verified on opencode 1.19 / Claude Code 2.1):
    - opencode: OPENCODE_CONFIG → a config whose `instructions` is the sealed brief (system prompt;
      merged with the user's own config, and kept across /new).
    - claude: a `claude` shell function adding --append-system-prompt-file when it is missing
      (herdr types the agent command into this shell, so hctrl's own start passes through as is).
    This lasts only as long as the shell. herdr's restore after a server restart resumes the agent in
    a new, unarmed shell: reapply_launch_args finds it and starts it again with hctrl's settings.
    False when the shell was not armed (not a POSIX shell, herdr could not tell, or the line did not
    run in time): the caller then falls back to a first prompt."""
    if m.kind not in ("opencode", "claude"):
        return False
    try:
        shell = os.path.basename(ctx.h.pane_shell_name(pane_id) or "").lstrip("-")  # "-bash": login shell
        if shell not in POSIX_SHELLS:
            return False
        target = sealed
        if m.kind == "opencode":
            target = opencode_config_path(ctx.project, m)
            cfg = {"instructions": [str(sealed)]}
            cfg.update(opencode_plugin_entries(ctx, m))
            write_json(target, cfg)
        nonce = f"{time.time_ns()}"
        # leading space: kept out of history (HISTCONTROL=ignorespace)
        ctx.h.pane_run(pane_id, " " + arm_line(m, shell, target, nonce))
        ctx.h.pane_wait_output(pane_id, f"__HC_ARM_{nonce}", timeout_ms=ARM_WAIT_MS)
    except HerdrError:
        return False
    return True


def _oc2_error():
    from .oc2 import OcError
    return OcError


def _prepare_session_v2(ctx: Ctx, m: Member, brief: Path, resume: str | None) -> str:
    """opencode 2.x: the session id `opencode -s` attaches to. `resume`: that conversation, brought up to date with
    the current permissions/brief/agent/model; otherwise a new one (agent, model, permissions, brief). The brief of
    this start already holds the handoff. An entry over the service's size limit is replaced by a pointer to a file."""
    from . import oc2
    svc = oc2.ensure_service()
    text = brief.read_text()

    def warn(msg: str) -> None:
        print(f"[hctrl] {m.name}: {msg}", file=sys.stderr)
    if len(text.encode()) > oc2.BRIEF_MAX_BYTES:
        path = _private_write(sealed_brief_path(ctx.project, m, start=True), text)
        warn(f"brief가 {oc2.BRIEF_MAX_BYTES}바이트를 넘어 파일로 두고 읽으라고 지시합니다: {path}")
        text = f"[hctrl] 역할과 규칙이 길어 파일에 있습니다. 먼저 이 파일을 읽고 그대로 따르세요: {path}"
    directory = (ctx.state.member(m.name) or {}).get("cwd") or member_cwd(ctx, ctx.cfg.tab(m.tab), m)
    if resume:
        oc2.sync_session(svc, resume, m, text, warn, ctx=ctx, directory=directory)
        sid = resume
    else:
        sid = oc2.create_session(svc, m, directory, f"hctrl {m.name}", text, warn, ctx=ctx)
    update_sessions(ctx.project, lambda r: r.update({m.name: {"agent": "opencode", "id": sid, "at": time.time()}}))
    # the bridge answers this agent's requests, with or without hctrl watch (idempotent); the agent starts either way
    from .oc2bridge import ensure_or_alert
    why = ensure_or_alert(ctx)
    if why is not None:
        warn(f"승인 bridge를 시작하지 못했습니다: {why}")
    return sid


BLOCKED_START = "시작 중 확인 대기(blocked) — 화면에서 응답 필요"


def _blocked_start_reason(h, m: Member, pane_id: str) -> str:
    """Why a just-started agent waits for a person: agy's folder-trust screen has its own text."""
    if m.kind == "agy" and _agy_trust_prompt(h, pane_id):
        return ("agy가 이 폴더를 신뢰할지 묻고 있습니다. 창에서 'Yes, I trust this folder'를 선택하세요 "
                f"(그 뒤 hctrl restart {m.name}으로 역할을 전달합니다)")
    return BLOCKED_START


SHELL_READY_S = 10.0  # how long to wait for a new pane's shell before `agent start` (herdr: "agent_pane_busy … is not an available shell")
START_FAILED = "시작 실패"
RETRY_START_CODES = frozenset({"agent_pane_busy"})  # measured (herdr 0.9.5, r0012): a pane whose shell is still starting up
START_BLOCK_WATCH_S = 3.0  # agy: how long after a successful start to look for a screen that blocks it (trust is drawn a moment later)


def start_block_watch_s() -> float:
    return float(os.environ.get("HC_START_BLOCK_S", START_BLOCK_WATCH_S))


def shell_ready_s() -> float:
    return float(os.environ.get("HC_SHELL_READY_S", SHELL_READY_S))


def wait_shell_idle(h, pane_id: str, deadline: float) -> bool:
    """Poll until the pane's shell is in the foreground (a new pane's shell is still running its startup files for a moment),
    at least once, until `deadline` (epoch)."""
    while True:
        if h.pane_shell_idle(pane_id):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.25)


def is_start_failure(why: str | None) -> bool:
    return bool(why) and why.startswith(START_FAILED)


def _blocked_after_start(ctx: Ctx, m: Member, pane_id: str) -> str | None:
    """`herdr agent start` can return success just before the CLI draws a screen that waits for a person (agy: the
    folder-trust question), and a first prompt typed into it is lost. Returns the attention reason when the agent is
    `blocked` now (agy: watched for a few seconds, ending early once it has sat idle for a while), else None."""
    from .herdr import READY_STATES, agent_status
    deadline = time.time() + (start_block_watch_s() if m.kind == "agy" else 0.0)
    ready_since = None
    while True:
        try:
            st = agent_status(ctx.h, m.name)
        except HerdrError:
            return None
        if st == "blocked":
            return _blocked_start_reason(ctx.h, m, pane_id)
        now = time.time()
        if st in READY_STATES:
            ready_since = ready_since or now
            if now - ready_since >= 1.5:
                return None
        else:
            ready_since = None
        if now >= deadline:
            return None
        time.sleep(0.25)


def _agy_trust_prompt(h, pane_id: str) -> bool:
    """The agent CLI sits at agy's "do you trust this folder" screen."""
    from . import agy
    try:
        return agy.trust_prompt(h.pane_read(pane_id, lines=40, source="visible"))
    except HerdrError:
        return False


def submit_check_s() -> float:
    return float(os.environ.get("HC_SUBMIT_CHECK_S", 1.0))


def _agy_screen(h, pane_id: str, ansi: bool = False) -> str:
    try:
        return h.pane_read(pane_id, lines=40, source="visible", **({"ansi": True} if ansi else {}))
    except HerdrError:
        return ""


def agy_input_wait_s() -> float:
    return float(os.environ.get("HC_AGY_INPUT_WAIT_S", "20"))


AGY_PROBE = "~~"


def wait_agy_input(ctx: Ctx, m: Member, pane_id: str) -> bool:
    """`agent start` returns before agy reads what is typed, also after its input box is drawn: a prompt sent then loses
    its beginning and stays in the box. Type a mark until it shows, then take it back (bounded; then send as before).
    A box in which a person has typed something gets no mark, and only a box holding nothing but the mark is erased.
    True when such a person's text was seen."""
    if m.kind != "agy":
        return False
    from . import agy
    end = time.time() + agy_input_wait_s()
    while True:
        screen = _agy_screen(ctx.h, pane_id)
        if agy.input_ready(screen):
            break
        if time.time() >= end or not screen.strip():
            return False
        time.sleep(0.3)

    def only_marks() -> int:  # how many characters of the mark sit alone in the box
        box = agy.box_text(_agy_screen(ctx.h, pane_id)) or ""
        return len(box) if box and set(box) <= set(AGY_PROBE) else 0

    typed = False
    while time.time() < end and not only_marks():
        if agy.input_has_text(_agy_screen(ctx.h, pane_id, ansi=True)):  # not the placeholder: a person's words
            return True
        try:
            ctx.h.pane_send_text(pane_id, AGY_PROBE)
        except HerdrError:
            return False
        typed = True
        time.sleep(0.5)
    if not typed:
        return False
    for _ in range(3):  # marks sent while agy was not reading may still arrive
        n = only_marks()
        if not n:
            break
        try:
            ctx.h.pane_send_keys(pane_id, *["backspace"] * n)
        except HerdrError:
            break
        time.sleep(0.5)
    return False


def oc_input_wait_s() -> float:
    return float(os.environ.get("HC_OC_INPUT_WAIT_S", "60"))  # measured under load: 1.x draws its TUI tens of seconds late


def _oc_screen(h, pane_id: str) -> str:
    try:
        return h.pane_read(pane_id, lines=80, source="visible", ansi=True)
    except HerdrError:
        return ""


OC_CLEAN_READS = 4  # the box must stay empty this many looks (~2 s): a mark sent late may still arrive
OC_CLEAN_LOOKS = 30  # bound of the clean-up (~15 s)


def oc_only_marks(h, pane_id: str) -> bool:
    """opencode's input box holds nothing but hctrl's input mark."""
    from . import orchresume
    held = "".join(orchresume.opencode_box(_oc_screen(h, pane_id)).split())
    return bool(held) and set(held) <= {AGY_PROBE[0]}


def wait_oc_input(ctx: Ctx, m: Member, pane_id: str, seen: list | None = None) -> bool:
    """opencode reads no key for a while after it looks ready (a prompt sent then is lost, or only its Enter is). Type a
    mark until it shows in the input box, then take it back (bounded; then send as before). A mark is typed only into a
    drawn, empty box of an idle agent, so no approval, question or login screen gets a key, and nothing of a person's text
    is erased. True when the box is not clean (a person's text, or a mark that could not be taken back): nothing may
    be typed then. `seen` gets an entry when the mark showed: only then is it known that keys are read."""
    from . import orchresume
    from .herdr import READY_STATES, agent_status
    mark = AGY_PROBE[0]
    end = time.time() + oc_input_wait_s()
    typed = False

    def erase(n: int) -> None:
        try:
            ctx.h.pane_send_keys(pane_id, *["backspace"] * n)
        except HerdrError:
            pass
        time.sleep(0.5)

    while time.time() < end:
        screen = _oc_screen(ctx.h, pane_id)
        held = "".join(orchresume.opencode_box(screen).split())
        if held and set(held) <= {mark}:
            if typed and seen is not None:
                seen.append(True)
            break  # the mark shows: keys are read
        if held:  # a person's text. Marks of ours behind it are taken back; one they typed past stays (never guessed at)
            trailing = len(held) - len(held.rstrip(mark))
            if typed and trailing:
                erase(trailing)
            return True
        status = agent_status(ctx.h, m.name)
        if status in ("working", "blocked"):  # it has started, or a dialog is up: nothing to wait for and no key
            break
        if orchresume.opencode_box_shown(screen) and status in READY_STATES:
            try:
                ctx.h.pane_send_text(pane_id, AGY_PROBE)
            except HerdrError:
                break
            typed = True
        time.sleep(0.5)
    if not typed:
        return False
    clean = 0
    for _ in range(OC_CLEAN_LOOKS):  # a backspace may be dropped and the screen may be late
        held = "".join(orchresume.opencode_box(_oc_screen(ctx.h, pane_id)).split())
        if not held:
            clean += 1
            if clean >= OC_CLEAN_READS:
                return False
            time.sleep(0.5)
        elif set(held) <= {mark}:
            clean = 0
            erase(len(held))
        else:  # a person started typing
            trailing = len(held) - len(held.rstrip(mark))
            if trailing:
                erase(trailing)
            return True
    return oc_only_marks(ctx.h, pane_id)


_OC_PASTED_RE = re.compile(r"\[Pasted~(\d+)lines?\]")


def oc_box_holds_only(screen: str, text: str) -> bool:
    """opencode's input box holds what hctrl just typed and nothing else: the whole text (or a long end of it), or the
    fold of a paste with exactly as many lines."""
    from . import orchresume
    held = "".join(orchresume.opencode_box(screen).split())
    fold = _OC_PASTED_RE.fullmatch(held)
    if fold:
        return int(fold.group(1)) == len(text.strip().split("\n"))
    sent = "".join(text.split())
    return bool(held) and (held == sent or (len(held) >= 24 and sent.endswith(held)))


def press_if_unsent_oc(ctx: Ctx, m: Member, pane_id: str, text: str) -> bool:
    """opencode: the text just typed still sits in the input box (only its Enter was eaten): press Enter, never type it
    again. Only for an idle agent whose box holds exactly that text. True when pressed."""
    from .herdr import READY_STATES, agent_status
    if m.kind != "opencode" or not oc_box_holds_only(_oc_screen(ctx.h, pane_id), text) \
            or agent_status(ctx.h, m.name) not in READY_STATES:
        return False
    try:
        ctx.h.pane_send_keys(pane_id, "Enter")
    except HerdrError:
        return False
    return True


def dismiss_agy_notice(ctx: Ctx, m: Member, pane_id: str) -> None:
    """agy draws a dismissable notice over its first screen ("Auto is now the default agent mode … esc to dismiss"): send
    Escape (up to 3 times) until it is gone, so the first prompt is not taken by it."""
    if m.kind != "agy":
        return
    from . import agy
    for _ in range(3):
        if not agy.dismissable_notice(_agy_screen(ctx.h, pane_id)):
            return
        try:
            ctx.h.pane_send_keys(pane_id, "Escape")
        except HerdrError:
            return
        time.sleep(min(0.4, submit_check_s()))


def resend_enter_if_unsent(ctx: Ctx, m: Member, pane_id: str, text: str = "", draft: bool = False) -> None:
    """agy: when the prompt just sent still sits in the input box (an Enter eaten by a screen that was just closing), press
    Enter once more. `draft`: a person's text was in the box before the send, so nothing is pressed.

    An orchestrator's Enter sends what is there as the user's own words unless it starts with "[hctrl]": a prompt whose
    beginning was lost is erased and sent once more instead."""
    if m.kind == "opencode":
        time.sleep(submit_check_s())
        if not draft:
            press_if_unsent_oc(ctx, m, pane_id, text)
        return
    if m.kind != "agy":
        return
    from . import agy
    time.sleep(submit_check_s())
    screen = _agy_screen(ctx.h, pane_id, ansi=True)
    if not agy.input_has_text(screen):
        return
    try:
        if not draft and (m.type != "orch" or agy.input_holds(screen, text)):
            ctx.h.pane_send_keys(pane_id, "Enter")
            return
        if not draft and _erase_own_piece(ctx, pane_id, screen, text):
            ctx.h.agent_prompt(m.name, text, wait=False)
            time.sleep(submit_check_s())
            screen = _agy_screen(ctx.h, pane_id, ansi=True)
            if not agy.input_has_text(screen):
                return
            if agy.input_holds(screen, text):
                ctx.h.pane_send_keys(pane_id, "Enter")
                return
        ctx.h.notify(f"hctrl: {m.name} 시작 안내가 전송되지 않았습니다",
                     "입력창에 남은 글이 있어 누르지 않았습니다. 그 창에서 글을 확인해 보내거나 지우세요. "
                     f"안내가 필요하면 hctrl restart {m.name}")
    except HerdrError:
        pass


def _erase_own_piece(ctx: Ctx, pane_id: str, screen: str, sent: str) -> bool:
    """Erase the box when what it holds is a piece of `sent` (long enough not to be a person's word). True when empty."""
    from . import agy
    box = agy.box_text(screen)
    if not box or len(box) < 12 or box not in "".join(sent.split()):
        return False
    ctx.h.pane_send_keys(pane_id, *["backspace"] * len(sent))  # the box holds nothing else; more do nothing
    time.sleep(submit_check_s())
    return not agy.input_has_text(_agy_screen(ctx.h, pane_id, ansi=True))


def brief_prompt(brief: Path | str) -> str:
    return f"[hctrl] {brief} 파일을 읽고 그 역할과 규칙을 따르세요. 확인했으면 '준비됨'이라고만 답하세요."


def pending_brief_path(ctx: Ctx, name: str) -> str | None:
    rec = ctx.state.member(name)
    return rec.get("pending_brief") if rec else None


def clear_pending_brief(ctx: Ctx, name: str, save: bool = True) -> None:
    rec = ctx.state.member(name)
    if rec and rec.pop("pending_brief", None) is not None and save:
        ctx.state.save()


def deliver_pending_brief(ctx: Ctx, m: Member) -> bool:
    pb = pending_brief_path(ctx, m.name)
    rec = ctx.state.member(m.name)
    pane_id = rec.get("pane_id") if rec else None
    if not pb or not pane_id:
        return False
    from .herdr import READY_STATES, agent_status
    if agent_status(ctx.h, m.name) not in READY_STATES:
        return False
    try:
        screen = ctx.h.pane_read(pane_id, lines=40, source="visible")
    except HerdrError:
        screen = ""
    from . import orchresume
    if orchresume.draft_in_pane(ctx.h, pane_id, m.kind):
        return False
    if m.kind == "agy":
        from . import agy
        if agy.trust_prompt(screen) or agy.parse_dialog(screen):
            return False
    dismiss_agy_notice(ctx, m, pane_id)
    try:
        ctx.h.agent_prompt(m.name, brief_prompt(pb), wait=False)
    except HerdrError:
        return False
    resend_enter_if_unsent(ctx, m, pane_id, brief_prompt(pb))
    rec.pop("pending_brief", None)
    ctx.state["attention"].pop(m.name, None)
    rec.setdefault("started_at", time.time())
    ctx.state.save()
    return True


def start_agent(ctx: Ctx, m: Member, pane_id: str, handoff: Path | None = None,
                resume: str | None = None, model: str | None = None) -> str | None:
    """Start agent `m` in `pane_id` (continuing conversation `resume` when given).
    Returns None on success or an attention reason. `model`: start on this model instead of the configured one (the
    fallback, fallback.py); what is recorded as applied is still `m`, so it does not look like a config change."""
    h = ctx.h
    launch = replace(m, model=model) if model else m
    ready_deadline = time.time() + shell_ready_s()
    try:
        shell_ready = wait_shell_idle(h, pane_id, ready_deadline)  # herdr refuses `agent start` in a shell that is still starting up
    except HerdrError:
        shell_ready = True  # cannot tell: `agent start` says what is wrong
    if not shell_ready:
        return f"{START_FAILED}: 창의 셸이 {shell_ready_s():g}초 안에 준비되지 않았습니다 (HC_SHELL_READY_S)"
    if m.kind == "opencode" and not resume:  # a new conversation: the LLM record (kept by agent name) is the old one's
        from .ocadapter import OpenCodeV2
        OpenCodeV2().llm_path(ctx.project, m.name).unlink(missing_ok=True)
    sealed = seal_brief(ctx, m)
    brief = brief_for(ctx, m, handoff)  # this start's brief (with the handoff, when there is one)
    from .ocadapter import is_v2
    v2 = m.kind == "opencode" and is_v2(ctx.project)
    session_id = None
    if v2:  # opencode 2.x: the conversation is made (or brought up to date) in the service first, nothing is armed in the shell
        try:
            session_id = _prepare_session_v2(ctx, m, brief, resume)
        except _oc2_error() as e:
            return f"시작 실패: {e}"
        armed = False
    else:
        armed = arm_pane_shell(ctx, m, pane_id, sealed)
    if m.type == "orch" and m.kind == "opencode":
        from . import octui
        octui.arm(ctx, m, pane_id)
    from .unattended import build_claude_settings, plugin_dir
    tab = ctx.cfg.tab(m.tab)
    settings = build_claude_settings(ctx, tab, m) if tab else None
    sl_line = None
    if m.kind in ("claude", "agy") and m.type in ("agent", "orch"):  # the statusLine wrapper: how a 5-hour / weekly limit is learned
        from . import statusline
        try:
            if m.kind == "claude":
                settings = statusline.claude_settings(ctx, launch, settings, member_cwd(ctx, tab, m) if tab else None)
            else:
                sl_line = statusline.statusline_for(ctx.project, "agy", m.name)
        except OSError:
            pass  # no wrapper: the agent starts as before, limits are judged from its screen only
    plugin = plugin_dir(ctx) if tab and m.type == "orch" and m.kind == "claude" else None
    # claude reads this start's brief (with its handoff) from a private copy as well
    start_brief = _private_write(sealed_brief_path(ctx.project, m, start=True), brief.read_text()) \
        if m.kind == "claude" else None
    args = agent_args(launch, start_brief, settings, handoff_file=ctx.project.handoff_dir / f"{m.name}.md", plugin_dir=plugin,
                      opencode_v2=v2, statusline=sl_line)
    if m.type == "orch" and m.kind == "agy":
        from . import agywin
        args += agywin.launch_args(ctx, m)
    if m.type == "agent" and m.kind == "agy":
        from . import agywork
        args += agywork.launch_args(ctx, m)
    if v2:
        from . import oc2
        args = oc2.launch_args(session_id, args)
    elif resume and m.kind in RESUME_ARGS:
        args = resume_args(m.kind, resume) + args
    prompt_brief_target = (
        str(brief)
        if not (resume or v2) and not (m.kind == "opencode" and armed) and m.kind != "claude"
        else None
    )
    try:
        while True:
            try:
                h.agent_start(m.name, m.kind, pane_id, args)
                break
            except HerdrError as e:
                if e.code not in RETRY_START_CODES or time.time() >= ready_deadline:
                    raise
                time.sleep(0.3)  # the shell was not ready yet: same deadline, try again
                try:
                    wait_shell_idle(h, pane_id, ready_deadline)
                except HerdrError:
                    pass
    except HerdrError as e:
        if e.code == "agent_not_ready":
            reason = _blocked_start_reason(h, m, pane_id)
        else:
            return f"{START_FAILED}: {e}"
        if prompt_brief_target and ctx.state.member(m.name) is not None:
            ctx.state["members"][m.name]["pending_brief"] = prompt_brief_target
        ctx.state["attention"][m.name] = reason
        ctx.state["applied"][m.name] = fingerprint(ctx.project, m)
        return reason
    untold = None
    # claude has its brief in the system prompt (args), an armed opencode through OPENCODE_CONFIG
    # (without the handoff: that one is told once); the rest get it as a first prompt.
    # A continued conversation already has both. "[hctrl]": not counted as the user's instruction.
    prompt = None
    if resume or v2:  # 2.x: the brief (handoff included) is the session's instruction already
        pass
    elif m.kind == "opencode" and armed:
        if handoff:
            prompt = f"[hctrl] 이전 작업 상태가 {handoff} 에 있습니다. 먼저 읽고 이어서 작업하세요."
    elif m.kind != "claude":
        prompt = brief_prompt(brief)
    if prompt:
        if m.kind == "opencode":  # a first prompt typed before opencode loaded its plugins is dropped
            from .runner import ready_grace_s, wait_plugin_ready
            if "HC_READY_GRACE_S" in os.environ or not wait_plugin_ready(ctx, m, time.time()):
                time.sleep(ready_grace_s("opencode"))  # no plugin to say it is ready (a tab without an orchestrator)
        reason = _blocked_after_start(ctx, m, pane_id)
        if reason:  # a person has to answer first: the prompt would be lost on that screen
            if prompt_brief_target and ctx.state.member(m.name) is not None:
                ctx.state["members"][m.name]["pending_brief"] = prompt_brief_target
            ctx.state["attention"][m.name] = reason
            ctx.state["applied"][m.name] = fingerprint(ctx.project, m)
            return reason
        draft = wait_agy_input(ctx, m, pane_id)
        if m.kind == "opencode" and "HC_READY_GRACE_S" not in os.environ:
            draft = wait_oc_input(ctx, m, pane_id)
        dismiss_agy_notice(ctx, m, pane_id)
        try:
            if draft and m.kind == "opencode":  # never added to what is in the box
                if not prompt_brief_target:
                    untold = (f"입력창에 보내지 않은 글이 있어 인수인계 안내를 보내지 않았습니다. 창에서 그 글을 지우고 "
                              f"'{handoff} 를 먼저 읽고 이어서 작업하세요'라고 입력하세요")
                raise HerdrError("draft", "the input box holds unsent text")  # a pending brief is delivered later
            h.agent_prompt(m.name, prompt, wait=False)
            resend_enter_if_unsent(ctx, m, pane_id, prompt, draft)
        except HerdrError:
            if prompt_brief_target and ctx.state.member(m.name) is not None:
                ctx.state["members"][m.name]["pending_brief"] = prompt_brief_target
        else:
            if ctx.state.member(m.name) is not None:
                ctx.state["members"][m.name].pop("pending_brief", None)
    else:
        if ctx.state.member(m.name) is not None:
            ctx.state["members"][m.name].pop("pending_brief", None)
    ctx.state["attention"].pop(m.name, None)
    ctx.state["applied"][m.name] = fingerprint(ctx.project, m)
    if ctx.state.member(m.name) is not None:
        ctx.state["members"][m.name]["started_at"] = time.time()
    if not model:  # started with the configured model: no fallback is in force any more
        from . import fallback
        fallback.clear(ctx.project, m.name)
    if untold:  # nothing delivers this one later (the brief is armed, only the handoff note was to be typed): say so
        ctx.state["attention"][m.name] = untold
    return untold


FOREIGN_TUI = ("창에서 손으로 띄운 opencode가 hctrl의 대화가 아니라 역할·권한이 없어 이 agent로 쓰지 않습니다 "
               "(hctrl의 대화로 바꾸기: hctrl restart {name})")


def _own_conversation(ctx: Ctx, name: str, pane_id: str, hit: dict) -> bool:
    """opencode 2.x keeps a member's role and permissions in its conversation, not in the pane shell: a TUI started by hand
    is the member only when it is in the conversation hctrl recorded for it (a plain `opencode` opens a new one that may do
    anything)."""
    from .ocadapter import is_v2
    if not is_v2(ctx.project):
        return True
    sid = (load_sessions(ctx.project).get(name) or {}).get("id")
    if not sid:
        return False
    sess = hit.get("agent_session")
    if isinstance(sess, dict) and sess.get("value"):
        return sess["value"] == sid
    return sid in (ctx.h.pane_agent_argv(pane_id, "opencode") or [])  # `-s <id>`: not reported yet


def adopt_agent(ctx: Ctx, name: str, agents: list[dict] | None = None) -> dict | None:
    """herdr lists no agent named `name`, but the member's own pane runs an unnamed agent of its kind:
    give it the name back and return its entry (None when there is nothing to adopt).
    herdr's name belongs to the process `agent start` launched. An agent quit and started again by
    hand in its pane (after a crash or an LLM error, or `opencode -c`) is detected without a name, so
    `hctrl send` / `agent prompt <name>` could not reach it ("실행 중이 아닙니다"). The pane shell is
    armed with the member's role (arm_pane_shell), so that agent is the member. opencode 2.x has nothing
    in the shell: see _own_conversation."""
    m = ctx.cfg.member(name)
    rec = ctx.state.member(name)
    if m is None or not m.is_agent or not rec:
        return None
    try:
        agents = ctx.h.agent_list() if agents is None else agents
        if any(a.get("name") == name for a in agents):
            return None
        hit = next((a for a in agents if not a.get("name") and a.get("pane_id") == rec["pane_id"]
                    and a.get("agent") == m.kind), None)
        if hit is None:
            return None
        if m.kind == "opencode" and not _own_conversation(ctx, name, rec["pane_id"], hit):
            ctx.state["attention"][name] = FOREIGN_TUI.format(name=name)
            return None
        ctx.h.agent_rename(rec["pane_id"], name)
    except HerdrError:
        return None
    ctx.state["attention"].pop(name, None)
    return dict(hit, name=name)


def live_agent_status(ctx: Ctx, name: str) -> str | None:
    """agent_status(), adopting a hand-started agent in the member's pane first (see adopt_agent)."""
    agents = ctx.h.agent_list()
    for a in agents:
        if a.get("name") == name:
            return a.get("agent_status")
    hit = adopt_agent(ctx, name, agents)
    return hit.get("agent_status") if hit else None


def ensure_agents(ctx: Ctx, group: TabGroup, report: UpReport, resume: bool = False,
                  handoffs: dict[str, Path] | None = None) -> None:
    h, st = ctx.h, ctx.state
    agents = h.agent_list()
    live = {a["name"]: a for a in agents if a.get("name")}
    for m in group.members:
        if m.is_agent and m.name not in live and (hit := adopt_agent(ctx, m.name, agents)):
            live[m.name] = hit
    sessions = load_sessions(ctx.project) if resume else {}
    for m in group.members:
        rec = st.member(m.name)
        if not m.is_agent:
            st["applied"][m.name] = fingerprint(ctx.project, m)
            continue
        if m.name in live:
            if live[m.name].get("pane_id") != rec["pane_id"]:
                report.attention[m.name] = f"같은 이름의 agent가 다른 창({live[m.name].get('pane_id')})에 있습니다"
            else:
                report.skipped.append(m.name)
                st["applied"].setdefault(m.name, fingerprint(ctx.project, m))
                if pending_brief_path(ctx, m.name):
                    deliver_pending_brief(ctx, m)
            continue
        if not wait_shell_idle(h, rec["pane_id"], time.time() + shell_ready_s()):
            foreign = FOREIGN_TUI.format(name=m.name)
            if st["attention"].get(m.name) == foreign:
                report.attention[m.name] = foreign
            else:
                _record_start_failure(ctx, report, m.name, "창에서 다른 프로그램이 실행 중이라 agent를 시작할 수 없습니다")
            continue
        rid = resume_id(ctx, m, sessions.get(m.name)) if resume else None
        hand = (handoffs or {}).get(m.name) if not rid else None
        why = start_agent(ctx, m, rec["pane_id"], hand, resume=rid)
        if why is None:
            report.started.append(m.name + (" (이전 대화 이어서)" if rid else " (인수인계)" if hand else ""))
        elif is_start_failure(why):
            _record_start_failure(ctx, report, m.name, why)
        else:
            report.attention[m.name] = why


def _record_start_failure(ctx: Ctx, report: UpReport, name: str, why: str) -> None:
    """A start that failed (not one that waits for a person): shown, kept in state["attention"] and written to hc.log, and
    `hctrl up` / `tab reopen` exit with 1."""
    report.attention[name] = why
    if name not in report.failed:
        report.failed.append(name)
    ctx.state["attention"][name] = why
    from .watch import log_line
    log_line(ctx.project, f"agent {name}: {why}")


def _note_sync(report: UpReport, tab: TabCfg, ch: dict | None) -> None:
    """Make a config.yaml change that raises the unattended start mode (or shortens the deny list) impossible to miss:
    config.yaml is editable by work agents, so the user should recognise edits they did not make."""
    from .unattended import MODE_ORDER
    if not ch:
        return
    if ch["mode"]:
        old, new = ch["mode"]
        raised = MODE_ORDER.get(new, 0) > MODE_ORDER.get(old, 0)
        report.notes.append(("⚠⚠ " if raised else "") + f"탭 {tab.name} 무인 모드 시작값 {old} → {new} (config.yaml)"
                            + (" — 직접 바꾼 게 아니라면 config.yaml을 확인하세요" if raised else ""))
    if ch["deny_removed"]:
        report.notes.append(f"⚠⚠ 탭 {tab.name} deny 목록에서 빠진 항목: {', '.join(ch['deny_removed'])} (config.yaml)"
                            " — 직접 바꾼 게 아니라면 config.yaml을 확인하세요")


def up(ctx: Ctx, tab: str | None = None, start_watch: bool = True, resume: bool = False,
       handoffs: dict[str, Path] | None = None) -> UpReport:
    """Lay out and start the tab(s). `resume`: continue each agent's recorded conversation.
    `handoffs`: member → handoff file each new agent is started with."""
    report = UpReport()
    pull_titles(ctx)  # a tab renamed in herdr keeps that name (instead of being renamed back)
    tabs = [ctx.cfg.tab(tab)] if tab else ctx.cfg.open_tabs
    if tab and tabs[0] is None:
        raise KeyError(f"탭 '{tab}'이 설정에 없습니다")
    if tab and tabs[0].closed:
        raise RuntimeError(f"탭 '{tabs[0].name}'은 종료된 탭입니다. 다시 시작하려면: hctrl tab reopen {tabs[0].name}")
    ctx.project.ensure_dirs()
    if isinstance(ctx.h, Herdr):
        try:
            from . import manifests
            kinds = [m.kind for t in ctx.cfg.open_tabs for m in t.members if m.is_agent and m.kind]
            manifests.sync_manifests(kinds=kinds, reload_fn=ctx.h.reload_agent_manifests)
        except Exception:
            pass
    wid = ensure_workspace(ctx)
    ensure_control(ctx, wid, start_watch)
    from . import explicit
    explicit.since(ctx.project)  # from here on every hctrl prompt carries its mark
    explicit.write_deploy_commands(ctx.project, ctx.cfg.deploy_commands)
    from .unattended import sync_baseline
    for t in tabs:
        _note_sync(report, t, sync_baseline(ctx, t))  # config's start mode/policy -> runtime file (`hctrl up` is user-only)
        twid = ensure_tab_workspace(ctx, t, wid, report)
        for group in group_tab(t):
            ensure_group(ctx, group, twid, report)
            ctx.state.save()
            ensure_agents(ctx, group, report, resume, handoffs)
            ctx.state.save()
    ctx.state["applied_flows"] = flows_fingerprint(ctx.cfg)
    ctx.state["session"] = ctx.cfg.session
    ctx.state.save()
    sync_mode_titles(ctx)  # "[무인 …]" on the orchestrator tab when the mode is on
    from .orchestrator import register_panes
    register_panes(ctx)  # pane → member identity lives outside the project
    reapply_launch_args(ctx, list(report.skipped), report)
    return report


# ------------------------------------------------------------ agents herdr brought back by itself
# herdr resumes agents on its own after a server restart (config [session] resume_agents_on_restore,
# on by default) with only the CLI's native resume: `claude --resume <id>` (herdr 0.9.5). The role,
# permission mode, model and hooks hctrl started it with are gone, and since the agent runs under its
# name, `up` used to leave it as it was ("이미 실행 중"): bypass came back as the account default (auto).
# opencode 1.x gets none of this from args but from the pane shell's OPENCODE_CONFIG, which the restore's
# new shell does not have (`opencode --session <id>`): judged by the running process's environment.
HCTRL_LAUNCH_FLAGS = {"claude": ("--append-system-prompt-file", "--permission-mode", "--settings"),
                      "agy": ("--mode", "--dangerously-skip-permissions", "--settings")}  # agy: every hctrl start has one of them
RESTORE_SETTLE_S = 30.0  # how long a listed agent may take to get its CLI running in its pane
RESTORE_BUSY_GRACE_S = 2.0  # grace when something besides the agent CLI runs on first look (e.g. .bashrc at shell startup)
RESTORE_IDLE_S = 3.0     # how long it must stay idle before it is stopped (it is still loading)
RESTORE_READY_S = 60.0


def launched_without_hctrl(ctx: Ctx, m: Member, pane_id: str) -> bool | None:
    """True: `m`'s agent CLI runs in its pane with none of what hctrl starts it with (herdr's own
    restore, or a start by hand in a shell hctrl had not armed): launch args, or for opencode 1.x the
    OPENCODE_CONFIG of arm_pane_shell. False: it has them. None: cannot tell (kind without either,
    not running, argv/environment unreadable, a shell hctrl cannot arm)."""
    if m.kind == "opencode":
        return _opencode_without_config(ctx, m, pane_id)
    flags = HCTRL_LAUNCH_FLAGS.get(m.kind or "")
    if not flags:
        return None
    try:
        argv = ctx.h.pane_agent_argv(pane_id, m.kind)
    except HerdrError:
        return None
    if argv is None:
        return None
    return not any(a == f or a.startswith(f + "=") for a in argv for f in flags)


def _opencode_uses_shell_config(ctx: Ctx) -> bool:
    """opencode with a plugin adapter (1.x). 2.x keeps its settings in the service's session."""
    from .ocadapter import adapter_for
    ad = adapter_for(ctx.project)
    return ad is not None and ad.uses_plugin


def _opencode_without_config(ctx: Ctx, m: Member, pane_id: str) -> bool | None:
    if not _opencode_uses_shell_config(ctx):
        return None
    try:
        env = ctx.h.pane_agent_env(pane_id, m.kind)
        if env is None:
            return None
        if env.get("OPENCODE_CONFIG") == str(opencode_config_path(ctx.project, m)):
            return False
        # a shell arm_pane_shell cannot arm (fish, ...) never has it: restarting would not add it
        shell = os.path.basename(ctx.h.pane_shell_name(pane_id) or "").lstrip("-")
    except HerdrError:
        return None
    return True if shell in POSIX_SHELLS else None


def _cli_pending(ctx: Ctx, pane_id: str) -> bool:
    """herdr lists a restored agent while its pane is still at the shell prompt (its CLI not started
    yet), and its API may answer pane_not_found for a moment after the server comes up."""
    try:
        return ctx.h.pane_shell_idle(pane_id)
    except HerdrError:
        return True


def _agent_unreadable(ctx: Ctx, m: Member, pane_id: str) -> bool:
    """True when `m`'s agent CLI itself is already in the pane's foreground, so a None verdict means
    its argv/environment cannot be read (waiting longer will not make it readable)."""
    try:
        return m.kind in (ctx.h.pane_foreground_names(pane_id) or ())
    except HerdrError:
        return False


def _agent_gone(ctx: Ctx, name: str) -> bool:
    """True when herdr no longer lists `name` at all (e.g. a restored CLI already quit with an error)."""
    from .herdr import agent_status
    try:
        return agent_status(ctx.h, name) is None
    except HerdrError:
        return False


def _wait_settled(ctx: Ctx, name: str) -> str | None:
    """Wait until `name` has stayed idle/done for RESTORE_IDLE_S (bounded by RESTORE_READY_S).
    Returns "ready", "gone" (the CLI quit: claude does when herdr resumes a conversation that has no
    transcript yet) or the state it was left in ("working", "blocked", "unknown")."""
    from .herdr import READY_STATES, agent_status
    deadline = time.time() + RESTORE_READY_S
    since, st = None, None
    while time.time() < deadline:
        try:
            st = agent_status(ctx.h, name)
        except HerdrError:
            st = "unknown"
        if st in READY_STATES:
            since = since or time.time()
            if time.time() - since >= RESTORE_IDLE_S:
                return "ready"
        else:
            since = None
            if st is None:
                return "gone"
            if st in ("blocked", "working"):  # waiting for the user, or busy: leave it
                return st
        time.sleep(0.5)
    return st or "gone"


def reapply_launch_args(ctx: Ctx, names: list[str], report: UpReport | None = None) -> list[str]:
    """Members in `names` whose agent runs without hctrl's launch settings (launched_without_hctrl):
    start each again in the same conversation with them. Returns report lines."""
    lines: list[str] = []
    todo = []
    for name in names:
        m, rec = ctx.cfg.member(name), ctx.state.member(name)
        if m is not None and m.is_agent and rec and (
                m.kind in HCTRL_LAUNCH_FLAGS or (m.kind == "opencode" and _opencode_uses_shell_config(ctx))):
            todo.append((m, rec["pane_id"]))
    found = []
    seen_pending: set[str] = set()
    busy_since: dict[str, float] = {}
    deadline = time.time() + RESTORE_SETTLE_S
    while todo:
        waiting = []
        now = time.time()
        for m, pane in todo:
            verdict = launched_without_hctrl(ctx, m, pane)
            if verdict is not None:
                if verdict:
                    found.append(m)
                continue
            pending = _cli_pending(ctx, pane)
            if not pending:
                # Re-check once: the CLI may have started between the argv/env lookup and the shell-idle check.
                verdict = launched_without_hctrl(ctx, m, pane)
                if verdict is not None:
                    if verdict:
                        found.append(m)
                    continue
                pending = _cli_pending(ctx, pane)
            if pending:
                if _agent_gone(ctx, m.name):
                    found.append(m)  # herdr's restored CLI already quit (e.g. empty conversation): start anew
                else:
                    seen_pending.add(m.name)
                    busy_since.pop(m.name, None)
                    waiting.append((m, pane))  # listed, but herdr has not got its CLI running yet
            elif _agent_unreadable(ctx, m, pane):
                pass  # the agent CLI itself runs, but its argv/env cannot be read: waiting will not help
            elif m.name in seen_pending:
                # Shell startup (.bashrc subcommands) or brief transition before the CLI appears: keep waiting.
                waiting.append((m, pane))
            else:
                # Something else is running on the first look (e.g. .bashrc at shell startup): wait briefly before
                # treating it as an agent running under another process name.
                first = busy_since.setdefault(m.name, now)
                if now - first < RESTORE_BUSY_GRACE_S:
                    waiting.append((m, pane))
        todo = waiting
        if not todo or time.time() >= deadline:
            break
        time.sleep(0.5)
    for m, _pane in todo:  # still not running after RESTORE_SETTLE_S: nothing is known about its settings
        why = (f"CLI가 {RESTORE_SETTLE_S:g}초 안에 뜨지 않아 hctrl 설정(권한·역할)이 적용됐는지 확인 못 함. "
               f"창을 확인하고 필요하면 hctrl restart {m.name}")
        lines.append(f"⚠ {m.name}: {why}")
        if report is not None:
            report.attention[m.name] = why
    from .state import LockBusy
    from .watch import restart
    for m in found:
        why, how = None, "대화 유지"
        settled = _wait_settled(ctx, m.name)
        if settled not in ("ready", "gone"):
            why = ("hctrl 설정(권한·역할) 없이 실행 중입니다 (herdr가 직접 다시 띄움). 쉬는 상태가 되면 _hc 탭의 감시가 "
                   f"같은 대화로 다시 시작합니다 (직접: hctrl restart {m.name})")
        else:
            try:  # gone: nothing to continue, restart() starts it anew in the pane
                msg = restart(ctx, m.name, handoff=False, wait_working=False, resume=True, tell=False)
                if "확인 필요" in msg:
                    why = msg
                elif "(대화 유지)" not in msg:
                    how = "이어 갈 대화가 없어 새로 시작"
            except (RuntimeError, KeyError, HerdrError, LockBusy) as e:
                why = f"hctrl 설정 다시 적용 실패: {e}"
        if why:
            lines.append(f"⚠ {m.name}: {why}")
            if report is not None:
                report.attention[m.name] = why
            continue
        lines.append(f"{m.name}: hctrl 설정 다시 적용 ({how})")
        if report is not None:
            if m.name in report.skipped:
                report.skipped.remove(m.name)
            report.started.append(f"{m.name} (hctrl 설정 다시 적용, {how})")
    return lines


REAPPLY_S = 30.0  # how often the hc tab's watcher looks for agents running without hctrl's settings


def reapply_interval_s() -> float:
    return float(os.environ.get("HC_REAPPLY_S", REAPPLY_S))


class Reapplier:
    """The watcher's side of reapply_launch_args: an agent that was busy (or not up yet) when `up` looked stays without
    its role, permissions and, on opencode 1.x, the plugin that records LLM errors. Each tick looks at the running
    members; one found without them, resting at two ticks in a row with no turn between, is restarted in the same
    conversation. Never one that works, waits for an answer, is locked by a job, holds unsent input or has a config
    change nobody approved yet; and one restart only, until it is seen to have its settings again."""

    def __init__(self):
        self.resting: dict[str, tuple] = {}  # name -> (pane, state_change_seq) at the last tick
        self.tried: set[str] = set()
        self.told: set[str] = set()

    def tick(self, ctx: Ctx) -> list[str]:
        try:
            live = {a["name"]: a for a in ctx.h.agent_list() if a.get("name")}
        except HerdrError:
            return []
        lines: list[str] = []
        for tab in ctx.cfg.open_tabs:
            for m in tab.members:
                a, rec = live.get(m.name), ctx.state.member(m.name)
                if not m.is_agent or a is None or not rec or a.get("pane_id") != rec.get("pane_id"):
                    self.resting.pop(m.name, None)
                    continue
                try:
                    line = self._one(ctx, m, a, rec["pane_id"])
                except (HerdrError, OSError) as e:
                    line = f"⚠ {m.name}: hctrl 설정 확인 실패: {e}"
                if line:
                    lines.append(line)
        return lines

    def _one(self, ctx: Ctx, m: Member, a: dict, pane: str) -> str | None:
        from .herdr import READY_STATES
        verdict = launched_without_hctrl(ctx, m, pane)
        if verdict is False:
            self.tried.discard(m.name)
            self.told.discard(m.name)
        if not verdict or m.name in self.tried or a.get("agent_status") not in READY_STATES:
            self.resting.pop(m.name, None)
            return None
        seen = (pane, a.get("state_change_seq"))
        if self.resting.get(m.name) != seen:
            self.resting[m.name] = seen
            return None
        if lock_holder(ctx.project, m.name) or self._in_use(ctx, m, pane):
            return None
        from .watch import detect, restart
        pending = next((c for c in detect(ctx) if c.name == m.name), None)
        if pending is not None:  # restarting would apply it: that is the user's to do (config.yaml is agent-writable)
            if m.name in self.told:
                return None
            self.told.add(m.name)
            why = (f"{m.name}: hctrl 설정 없이 실행 중이지만 적용 대기 중인 변경({pending.detail})이 있어 다시 시작하지 "
                   "않습니다. hctrl changes로 반영하세요")
            ctx.h.notify("hctrl: 설정 없이 실행 중", why)
            return why
        if resume_id(ctx, m, live_session(ctx, m.name)) is None:  # a restart would open a new conversation
            if m.name in self.told:
                return None
            self.told.add(m.name)
            why = (f"{m.name}: hctrl 설정 없이 실행 중이지만 이어 갈 대화를 찾지 못해 자동으로 다시 시작하지 않습니다. "
                   f"새 대화로 시작해도 되면 hctrl restart {m.name}")
            ctx.h.notify("hctrl: 설정 없이 실행 중", why)
            return why
        from .state import LockBusy
        try:
            msg = restart(ctx, m.name, handoff=False, wait_working=False, resume=True, tell=False)
        except LockBusy:
            return None
        except (RuntimeError, KeyError) as e:
            from .herdr import agent_status
            if agent_status(ctx.h, m.name) != "working":  # it got busy under our hands: that was no attempt
                self.tried.add(m.name)
            why = f"{m.name}: hctrl 설정 다시 적용 실패: {e}"
            ctx.h.notify("hctrl: 설정 다시 적용 실패", why)
            return why
        self.tried.add(m.name)
        return f"{m.name}: hctrl 설정 다시 적용 — {msg.split(': ', 1)[-1]}"

    @staticmethod
    def _in_use(ctx: Ctx, m: Member, pane: str) -> bool:
        """Something a restart would destroy although herdr says idle/done: unsent input, claude's background work,
        an agy dialog."""
        from .orchresume import draft_in_pane
        if draft_in_pane(ctx.h, pane, m.kind):
            return True
        screen = ctx.h.pane_read(pane, lines=80, source="visible")
        if m.kind == "claude":
            from .runner import claude_background
            return claude_background(screen) is not None
        if m.kind == "agy":
            from . import agy
            return agy.parse_dialog(screen) is not None
        return False


def live_own_agents(ctx: Ctx) -> list[str]:
    """Configured agents herdr lists under their name in their own pane."""
    try:
        live = {a.get("name"): a for a in ctx.h.agent_list() if a.get("name")}
    except HerdrError:
        return []
    out = []
    for t in ctx.cfg.open_tabs:
        for m in t.members:
            rec = ctx.state.member(m.name)
            if m.is_agent and rec and m.name in live and live[m.name].get("pane_id") == rec.get("pane_id"):
                out.append(m.name)
    return out


def sync_titles(ctx: Ctx) -> list[str]:
    """Rename live herdr tabs to their configured titles (no relayout, no agent restart)."""
    done = []
    wids = {rec.get("workspace_id") for rec in ctx.state["tabs"].values()} - {None}
    live = {t["tab_id"]: t for wid in wids for t in ctx.h.tab_list(wid)}
    for t in ctx.cfg.open_tabs:
        for group in group_tab(t):
            tab_id = (ctx.state["tabs"].get(group.label) or {}).get("tab_id")
            if tab_id in live and live[tab_id].get("label") != group_label(ctx, group):
                ctx.h.tab_rename(tab_id, group_label(ctx, group))
                done.append(f"{live[tab_id].get('label')} → {group_label(ctx, group)}")
            if tab_id in live and group.label == t.name:
                record_titles(ctx.project, {t.name: group.title})
    return done


# ------------------------------------------------------------ tab names edited in herdr
# A tab's herdr label comes from config `title`. A rename done in herdr itself (its tab menu) used
# to live in herdr only: the next `up`, a title sync or reopening the tab put the config title back.
# The label hctrl last applied is recorded per tab; a live label that differs from it while the
# config title still equals it was renamed in herdr, and becomes the config title. When the config
# title changed instead (settings UI, a hand edit), the config wins and the tab is renamed to it.
def _titles_path(project: Project) -> Path:
    return project.var_dir / "tab_titles.json"


def applied_titles(project: Project) -> dict:
    from .state import read_json
    raw = read_json(_titles_path(project)) or {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(raw, dict) else {}


def record_titles(project: Project, titles: dict[str, str]) -> None:
    from .state import file_lock
    path = _titles_path(project)
    try:
        with file_lock(path.with_suffix(".lock")):
            rec = applied_titles(project)
            if all(rec.get(k) == v for k, v in titles.items()):
                return
            rec.update(titles)
            write_json(path, rec)
    except OSError:
        pass


# ---- unattended-mode tag on the orchestrator tab's title: "dev-team3 [무인 approve]" / "[무인 answer]".
# The tag is display only: the config title and tab_titles.json never contain it (strip_tag before every
# comparison/pull), and it sits on the ONE herdr tab that holds the orchestrator (not on `-build`, `-2` ...).
MODE_TAGS = {"approve": " [무인 approve]", "questions": " [무인 answer]"}
TAG_RE = re.compile(r"(?:\s*\[무인 (?:approve|answer)\])+\s*$")  # also several stacked ones


def strip_tag(label: str) -> str:
    return TAG_RE.sub("", label).strip()


def mode_tag(ctx: Ctx, tab: TabCfg) -> str:
    from .unattended import effective_mode  # reads the runtime mode file; may close a finished interval
    try:
        return MODE_TAGS.get(effective_mode(ctx, tab), "")
    except OSError:
        return ""


def group_label(ctx: Ctx, group: TabGroup) -> str:
    """The herdr label a group should carry: its title, plus the unattended tag on the orchestrator's tab."""
    t = group.cfg
    if t.orchestrator is not None and group.label == t.name and t.orchestrator in group.members:
        return group.title + mode_tag(ctx, t)
    return group.title


def sync_mode_titles(ctx: Ctx) -> list[str]:
    """Make the orchestrator tabs' live labels carry the unattended tag iff the mode is on. Only the tag is touched:
    a title the user typed in herdr stays (pull_titles takes it into the config separately). Quiet when herdr
    is unusable or the tab is closed."""
    done = []
    try:
        for t in ctx.cfg.open_tabs:
            if t.orchestrator is None:
                continue
            rec = ctx.state["tabs"].get(t.name) or {}
            tab_id, wid = rec.get("tab_id"), rec.get("workspace_id")
            if not tab_id or not wid:
                continue
            label = next((x.get("label") for x in ctx.h.tab_list(wid) if x.get("tab_id") == tab_id), None)
            if not isinstance(label, str) or not label.strip():
                continue
            want = strip_tag(label) + mode_tag(ctx, t)
            if label.strip() != want:
                ctx.h.tab_rename(tab_id, want)
                done.append(f"{label} → {want}")
    except (HerdrError, OSError, KeyError):
        pass
    return done


def _title_unchanged(project: Project, name: str, title: str) -> bool:
    """Whether config.yaml still shows tab `name` as `title` (False when the tab or file is unreadable)."""
    data, _ = load_yaml(project.config_path)
    try:
        for key, tab in data["tabs"].items():
            if str(key).lower() == name.lower():
                return str((tab or {}).get("title") or key).strip() == title
    except (AttributeError, KeyError, TypeError):
        pass
    return False


def pull_titles(ctx: Ctx, rename_rest: bool = False) -> list[str]:
    """Tabs renamed in herdr: write the new label to config.yaml `title` (dropped when it is the tab
    id). rename_rest: also rename the tab's other herdr tabs (`<title>-build`, `-2`) to follow.
    Returns report lines; a label the config cannot take (too long, taken) is reported, not applied."""
    from .config import CONTROL_TAB as _ctl
    from .tabops import TabOpError, _edit_config_locked, _tab_key
    out: list[str] = []
    applied = applied_titles(ctx.project)
    lives: dict[str, dict] = {}
    for t in ctx.cfg.open_tabs:
        rec = ctx.state["tabs"].get(t.name) or {}
        wid, tab_id = rec.get("workspace_id"), rec.get("tab_id")
        if not wid or not tab_id:
            continue
        if wid not in lives:
            try:
                lives[wid] = {x["tab_id"]: x for x in ctx.h.tab_list(wid)}
            except HerdrError:
                lives[wid] = {}
        live = (lives[wid].get(tab_id) or {}).get("label")
        if not isinstance(live, str) or not live.strip():
            continue
        live, title = strip_tag(live.strip()), t.display  # the unattended tag is not part of a title
        last = applied.get(t.name, title)
        if live == title:
            if last != title:
                with config_lock(ctx.project):
                    if _title_unchanged(ctx.project, t.name, title):
                        record_titles(ctx.project, {t.name: title})
            continue
        if title != last or live == last or live == _ctl:
            continue  # the config title changed since it was applied: the config wins

        def change(data, name=t.name, new=live):
            td = data["tabs"][_tab_key(data, name)]
            if new == name:
                td.pop("title", None)
            else:
                td["title"] = new
        # the watch loop and the settings UI pull at the same time: act only if nobody (a UI save, another
        # pull) changed the title or its record since it was judged above
        with config_lock(ctx.project):
            if not _title_unchanged(ctx.project, t.name, title) \
                    or applied_titles(ctx.project).get(t.name, title) != last:
                continue
            try:
                _edit_config_locked(ctx, change)
            except (TabOpError, KeyError) as e:
                record_titles(ctx.project, {t.name: live})  # tell once, not on every poll
                out.append(f"⚠ 탭 '{t.name}': herdr에서 바꾼 이름 '{live}'을 설정에 반영하지 못했습니다 ({e})")
                continue
            record_titles(ctx.project, {t.name: live})
        out.append(f"탭 '{t.name}' 표시 이름: {title} → {live} (herdr에서 바꾼 이름 저장)")
    if out and rename_rest:
        try:
            sync_titles(ctx)
        except HerdrError:
            pass
    return out


def flows_fingerprint(cfg: Config) -> str:
    return digest(json.dumps(cfg.raw.get("flows") or {}, sort_keys=True, ensure_ascii=False))


# ------------------------------------------------------------- down/zoom
def down(ctx: Ctx, tab: str | None = None, remove_worktree: bool = False) -> list[str]:
    h, st = ctx.h, ctx.state
    done = []
    tabs = [ctx.cfg.tab(tab)] if tab else ctx.cfg.tabs
    if tab and tabs[0] is None:
        raise KeyError(f"탭 '{tab}'이 설정에 없습니다")
    try:
        pull_titles(ctx)  # a name given in herdr survives closing the tab
    except HerdrError:
        pass
    for t in tabs:
        remember_sessions(ctx, t)
        wt = st["worktrees"].get(t.name)
        labels = [g.label for g in group_tab(t)]
        # overflow tabs (X-2, ...) from a larger earlier config
        labels += sorted(lbl for lbl in st["tabs"] if lbl not in labels
                         and re.fullmatch(rf"{re.escape(t.name)}(-build)?(-\d+)?", lbl) and lbl != t.name)
        if wt and remove_worktree:
            # Remove first: closing the worktree's last tab also closes its workspace.
            try:
                h.worktree_remove(wt["workspace_id"])
            except HerdrError as e:
                done.append(f"(worktree 정리 실패: {e})")
            st["worktrees"].pop(t.name, None)
        for label in labels:
            rec = st["tabs"].pop(label, None)
            if rec:
                try:
                    h.tab_close(rec["tab_id"])
                except HerdrError:
                    pass
                done.append(label)
        names = {m.name for m in t.members}
        names |= {n for n, r in st["members"].items() if r.get("tab") == t.name}
        for name in names:
            st["members"].pop(name, None)
            st["applied"].pop(name, None)
            st["attention"].pop(name, None)
    if tab is None:
        ctl = st.get("control")
        if ctl:
            try:
                h.tab_close(ctl["tab_id"])
            except HerdrError:
                pass
            st["control"] = None
    st.save()
    from .orchestrator import register_panes
    register_panes(ctx)  # pane → member identity lives outside the project
    return done


def zoom(ctx: Ctx, name: str) -> None:
    rec = ctx.state.member(name)
    if not rec:
        raise KeyError(f"'{name}'의 창이 없습니다 (hctrl up 먼저)")
    ctx.h.pane_zoom(rec["pane_id"])


def status(ctx: Ctx, tab: str | None = None) -> list[str]:
    from .runner import list_runs, loop_progress
    h, st = ctx.h, ctx.state
    agents = h.agent_list()
    live = {a["name"]: a for a in agents if a.get("name")}
    for t in ctx.cfg.open_tabs:
        for m in t.agents + ([t.orchestrator] if t.orchestrator else []):
            if m.name not in live and (hit := adopt_agent(ctx, m.name, agents)):
                live[m.name] = hit
    from . import progress
    try:
        table = progress.sample(ctx.project, ctx.cfg, h, st)
    except OSError:
        table = {}
    from . import llmwait
    from . import fallback
    waits = llmwait.load(ctx.project)
    lines = [f"세션 {ctx.cfg.session}  (프로젝트 {ctx.project.root})"]
    tabs = [ctx.cfg.tab(tab)] if tab else ctx.cfg.tabs
    if tab and tabs[0] is None:
        raise KeyError(f"탭 '{tab}'이 설정에 없습니다")
    from . import hold
    held = hold.note(ctx.project, tabs[0].name if tab else None)
    if held:
        lines.append(held)
    for t in tabs:
        if t.closed:
            lines.append(f"[{t.name}] 종료됨 (다시 시작: hctrl tab reopen {t.name})")
            continue
        for group in group_tab(t):
            from .unattended import mode_summary
            mode_note = mode_summary(ctx, t) if group_label(ctx, group) != group.title else ""
            lines.append(f"[{group.label}]" + (f" {mode_note}" if mode_note else ""))
            for m in group.members:
                rec = st.member(m.name)
                if m.type == "shell":
                    state = "shell" if rec else "창 없음"
                else:
                    state = live.get(m.name, {}).get("agent_status") or ("정지" if rec else "창 없음")
                extra = []
                holder = lock_holder(ctx.project, m.name)
                if holder:
                    extra.append(f"잠금: {holder.get('owner')} 사용 중")
                why = st["attention"].get(m.name)
                # someone has answered the start-up question since: the agent runs and nothing is left to deliver
                answered = why == BLOCKED_START and state in ("idle", "working", "done") and not pending_brief_path(ctx, m.name)
                if why and not answered:
                    extra.append("확인 필요: " + why)
                if state == "blocked" and m.kind == "opencode":
                    from .ocadapter import llm_blocked_now, stale_blocked_now
                    if llm_blocked_now(ctx, m.name, 0.0) is not None:  # herdr says blocked; nothing is asked of anyone
                        state = "blocked (LLM 오류)"
                    elif stale_blocked_now(ctx, m.name):  # ... or nothing is open at all (not a wait for approval either)
                        state = "blocked (멈춤: 열린 요청 없음)"
                prog = progress.line(table, m.name, state)
                if prog:
                    extra.append(prog)
                if m.name in waits:
                    extra.append(("" if "recovered" in waits[m.name] else "⏳ ") + llmwait.describe(waits[m.name]))
                fb = fallback.note(ctx.project, m.name) if m.is_agent else None
                if fb:
                    extra.append(fb)
                if m.kind in ("claude", "agy") and m.type in ("agent", "orch") and m.name in live:
                    from . import statusline
                    note = statusline.display(ctx.project, m.name, m.kind)  # 90% or more of a 5h / weekly window (statusLine wrapper)
                    if note:
                        extra.append(note)
                tag = "orchestrator" if m.type == "orch" else (m.kind or "shell")
                lines.append(f"  {m.name:<14} {tag:<12} {state:<8} " + "; ".join(extra))
    from .ocadapter import support_notes
    lines += support_notes(ctx.cfg, ctx.project)
    from .watch import load_pending
    pending = load_pending(ctx.project)
    if pending:
        lines.append(f"변경 대기: {len(pending)}건 (hctrl changes)")
    from .unattended import pending as pending_questions
    qs = pending_questions(ctx.project)
    if qs:
        lines.append(f"질문 대기: {len(qs)}건 (hctrl pending) — " + ", ".join(f"{q['id']}({q['agent']})" for q in qs[:5]))
    active = [r for r in list_runs(ctx.project) if r.get("status") in ("pending", "running", "question")]
    for r in active:
        if r.get("pid") and not same_process_alive(r["pid"], r.get("pid_start")):
            lines.append(f"중단됨(실행 프로세스 없음): {r['id']} ({r.get('flow')}) 단계 {r.get('current', 0) + 1}/"
                         f"{len(r.get('steps', []))} — 이어 받기: hctrl resume {r['id']}")
            continue
        line = f"실행 중: {r['id']} ({r.get('flow')}) " + (
            loop_progress(r) if "round" in r else f"단계 {r.get('current', 0) + 1}/{len(r.get('steps', []))}")
        waiting = [st["bg_wait"] for st in r.get("steps", []) if st.get("bg_wait")]
        if waiting:  # claude's turn is over but a background shell/monitor is still running (runner._late_watch)
            line += f"  (백그라운드 작업 대기 중: {', '.join(waiting)})"
        lines.append(line)
    return lines
