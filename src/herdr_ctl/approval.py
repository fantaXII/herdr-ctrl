"""The user's approval of a task.md before an unattended orchestrator may start on it (spec loop v0.2 §7).

The record lives in secure_dir: agents' auto-edits do not reach it. `approve` and `consume` are called under
loopcmd.start_lock, so a new approval cannot be overwritten by the start that used the previous one."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from .config import TabCfg
from .state import read_json, write_json
from .up import Ctx

STATE_LABELS = {"approved": "승인됨", "none": "없음", "used": "이미 씀", "changed": "바뀜"}


def task_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(path: Path) -> str | None:
    """The text as a loop copies it into its run (loopcmd.read_task): the approval is for that string."""
    try:
        return path.read_text(errors="replace")
    except OSError:
        return None


def path_for(project, tab: str) -> Path:
    return project.secure_dir / "approvals" / f"{tab}.json"


def load(project, tab: str) -> dict | None:
    rec = read_json(path_for(project, tab))
    return rec if isinstance(rec, dict) else None


def approve(project, tab: str, path: str, text: str) -> None:
    write_json(path_for(project, tab), {"sha256": task_sha(text), "text": text, "path": path, "at": time.time(),
                                        "state": "approved", "run": None})


def consume(project, tab: str, run: str) -> None:
    rec = load(project, tab)
    if rec:
        write_json(path_for(project, tab), {**rec, "state": "used", "run": run})


def state(project, tab: str, path: str, text: str | None) -> str:
    """approved | none | used | changed (STATE_LABELS)."""
    rec = load(project, tab)
    if not rec:
        return "none"
    if rec.get("state") == "used":
        return "used"
    return "approved" if text is not None and rec.get("path") == path and rec.get("sha256") == task_sha(text) else "changed"


def needs_approval(mode: str, mode_record: dict | None, user_at: float) -> bool:
    """무인인가. mode = effective_mode(), mode_record = read_mode(), user_at = 사용자가 orchestrator에게
    마지막으로 말한 시각(직접 입력 또는 hctrl ask, 없으면 0)."""
    if mode != "off":
        return True
    st = mode_record or {}
    return bool(st.get("ended")) and user_at <= float(st.get("since") or 0)


def refusal(approval: dict | None, path: str, text: str, tab: str, windowed: bool = False) -> str | None:
    how = f"사용자가 `hctrl task {tab} --approve` 또는 설정 화면의 [작업 승인]을 해야 합니다"
    if windowed:  # the orchestrator's own command puts the question into its window (relayapprove)
        how = f"`hctrl task {tab} --approve`를 실행하면 사용자에게 승인 요청이 올라갑니다"
    if not approval:
        return f"무인 중에는 승인된 작업만 시작합니다. 승인 기록이 없습니다: {path}. {how}"
    if approval.get("state") == "used":
        return f"이 승인은 {approval.get('run')}에서 이미 썼습니다. 다시 시작하려면 {how}"
    if approval.get("path") != path or approval.get("sha256") != task_sha(text):
        return f"task.md가 승인 뒤에 바뀌었습니다: {path}. {how}"
    return None


def unattended_now(ctx: Ctx, tab: TabCfg) -> bool:
    """Whether what the tab's orchestrator starts now needs the user's approval. A finished interval is closed here."""
    if tab.orchestrator is None:
        return False
    from . import unattended as ua
    from .orchestrator import _budget_path, last_user_prompt
    user_at = max(last_user_prompt(ctx, tab.orchestrator.name) or 0,
                  float((read_json(_budget_path(ctx, tab)) or {}).get("asked") or 0))
    mode = ua.effective_mode(ctx, tab)
    return needs_approval(mode, ua.read_mode(ctx.project, tab.name), user_at)
