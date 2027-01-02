"""The hold list (docs/hctrl_nonstop.md §3.5): dangerous commands an agent was refused, kept so the user can run or
drop them later. One JSON file per item under ``<secure_dir>/hold/<tab>/`` (agents cannot write there); claude's hook
(a short process) and opencode's bridge (a long one) both record through ``record``, which never raises: the refusal
stands whether or not the item could be written.

states: open -> running -> done | failed (runnable again) ; open/failed -> dropped.
A ``running`` item whose process is gone was interrupted: nobody knows how far it got.
"""
from __future__ import annotations

import os
import re
import select
import shutil
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .project import Project
from .safety import _git, is_env_path
from .state import (
    file_lock,
    lock_holder,
    proc_start,
    read_json,
    same_process_alive,
    write_json,
)

OPEN, RUNNING, DONE, FAILED, DROPPED = "open", "running", "done", "failed", "dropped"
UNRESOLVED = (OPEN, RUNNING, FAILED)
FINISHED = (DONE, DROPPED)
STATE_LABELS = {OPEN: "대기", RUNNING: "실행 중", DONE: "완료", FAILED: "실패", DROPPED: "버림"}
INTERRUPTED = "중단됨(결과 모름)"
ID_RE = re.compile(r"h\d{4,}")
SUMMARY_MAX = 60
OUTPUT_TAIL = 2000


class HoldError(RuntimeError):
    pass


@dataclass
class Recorded:
    id: str | None
    new: bool = False
    error: str = ""


# ------------------------------------------------------------------- store
def hold_dir(project: Project) -> Path:
    return project.secure_dir / "hold"


def _lock(project: Project):
    return file_lock(hold_dir(project) / ".lock")


def _path(project: Project, item: dict) -> Path:
    return hold_dir(project) / item["tab"] / f"{item['id']}.json"


def _save(project: Project, item: dict) -> None:
    item["updated"] = time.time()
    write_json(_path(project, item), item)


def items(project: Project, tab: str | None = None, states: tuple | None = None) -> list[dict]:
    """Held items by id. An unreadable file is skipped."""
    root = hold_dir(project)
    out = []
    for f in root.glob(f"{tab or '*'}/h*.json"):
        item = read_json(f)
        if isinstance(item, dict) and ID_RE.fullmatch(str(item.get("id"))) and (not states or item["state"] in states):
            out.append(item)
    return sorted(out, key=lambda i: int(i["id"][1:]))


def load(project: Project, hid: str) -> dict:
    if not ID_RE.fullmatch(hid or ""):
        raise HoldError(f"보류 id 형식이 아닙니다: {hid!r} (예: h0001)")
    for item in items(project):
        if item["id"] == hid:
            return item
    raise HoldError(f"보류 '{hid}'이 없습니다 (hctrl hold --all)")


def _next_id(project: Project) -> str:
    """Called under the lock. Ids are never reused, also after finished items are removed."""
    seq = hold_dir(project) / "seq"
    last = read_json(seq, 0)
    last = max(int(last) if isinstance(last, int) else 0, *(int(i["id"][1:]) for i in items(project)), 0)
    write_json(seq, last + 1)
    return f"h{last + 1:04d}"


def interrupted(item: dict) -> bool:
    runner = item.get("runner") or {}
    return item["state"] == RUNNING and not same_process_alive(runner.get("pid"), runner.get("start"))


def state_label(item: dict) -> str:
    return INTERRUPTED if interrupted(item) else STATE_LABELS.get(item["state"], item["state"])


# ------------------------------------------------------------------ record
def _run_id(project: Project, agent: str) -> str | None:
    from .watch import holder_run
    return holder_run(lock_holder(project, agent))


def _head(cwd: str) -> tuple:
    """(branch, commit) of `cwd`, None where git cannot tell."""
    out = []
    for args in (("rev-parse", "--abbrev-ref", "HEAD"), ("rev-parse", "HEAD")):
        res = _git(cwd, *args)
        out.append(res[1].strip() if res and res[0] == 0 else None)
    return tuple(out)


def escape(text: str, newlines: bool = True) -> str:
    """`text` with control and invisible (format) characters written out, so the screen shows what would run."""
    out = []
    for c in text:
        if c == "\n" and newlines:
            out.append(c)
        elif unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            out.append({"\n": "\\n", "\r": "\\r", "\t": "\\t"}.get(c) or c.encode("unicode_escape").decode())
        else:
            out.append(c)
    return "".join(out)


def brief(command: str) -> str:
    """One short line of a command, for notices and lists."""
    line = escape(command.strip(), newlines=False)
    return line if len(line) <= SUMMARY_MAX else line[:SUMMARY_MAX - 1] + "…"


def record(project: Project, h, *, tab: str, agent: str, command: str, cwd: str, reason: str,
           tool_name: str = "Bash", cwd_exact: bool = True, category: str = "") -> Recorded:
    """Put a refused command on the hold list; a repeat of an unresolved one only raises its count. `h` (herdr, may be
    None) tells the user once, on the first time."""
    try:
        run_id = _run_id(project, agent)
        branch, head = _head(cwd)
        now = time.time()
        with _lock(project):
            for item in items(project, tab, UNRESOLVED):
                if (item["agent"], item["cwd"], item["command"]) == (agent, cwd, command):
                    item["count"] += 1
                    item["run_id"] = run_id or item["run_id"]
                    _save(project, item)
                    return Recorded(item["id"])
            item = {"id": _next_id(project), "tab": tab, "agent": agent, "run_id": run_id, "tool_name": tool_name,
                    "command": command, "cwd": cwd, "cwd_exact": cwd_exact, "branch": branch, "git_head": head,
                    "reason": reason, "category": category, "state": OPEN, "created": now, "updated": now, "finished": None, "count": 1,
                    "exit_code": None, "summary": None, "runner": None}
            _save(project, item)
    except Exception as e:  # noqa: BLE001 - the refusal must stand, whatever went wrong here
        return Recorded(None, error=f"{type(e).__name__}: {e}")
    if h is not None:
        from . import relay
        try:
            h.notify(f"hctrl: 보류 {item['id']} ({agent})",
                     f"{reason} — {brief(command)}\n처리: {relay.hold_how(project, tab, item['id'])}")
        except Exception as e:  # noqa: BLE001 - a lost notice does not undo the record
            print(f"[hctrl] 보류 알림 실패: {e}", file=sys.stderr)
    return Recorded(item["id"], new=True)


def refusal(message: str, rec: Recorded) -> str:
    """What the agent is told: the verdict's message plus where the command went."""
    if rec.id:
        return (f"{message} 보류 목록 {rec.id}에 등록됐습니다. 같은 명령을 다시 시도하지 말고 다른 일을 계속하세요. "
                f"결과 파일에는 `보류됨: {rec.id}`을 적으세요.")
    return (f"{message} 보류 목록에는 기록하지 못했습니다({rec.error}). 실행되지는 않았습니다. "
            "결과 파일에 이 명령과 이유를 직접 적고 다른 일을 계속하세요.")


# ----------------------------------------------------------------- display
def note(project: Project, tab: str | None = None, run_id: str | None = None) -> str:
    """'열린 보류 2건: h0001, h0002 (처리: hctrl hold run <id>)', or "" when there is none."""
    try:
        open_ = [i for i in items(project, tab, UNRESOLVED) if run_id is None or i["run_id"] == run_id]
    except OSError:
        return ""
    if not open_:
        return ""
    ids = ", ".join(i["id"] for i in open_)
    from . import relay
    return f"열린 보류 {len(open_)}건: {ids} (처리: {relay.hold_how(project, open_[0]['tab'], open_[0]['id'])})"


def list_lines(project: Project, tab: str | None = None, everything: bool = False) -> list[str]:
    found = items(project, tab, None if everything else UNRESOLVED)
    if not found:
        return ["보류한 명령이 없습니다" if everything else "열린 보류가 없습니다"]
    out = []
    for i in found:
        count = f" ×{i['count']}" if i["count"] > 1 else ""
        out.append(f"{i['id']} [{state_label(i)}] {i['tab']}/{i['agent']}{count}  {brief(i['command'])}")
    return out


def _indented(command: str) -> list[str]:
    return ["    " + line for line in escape(command).split("\n")]


def show_lines(item: dict) -> list[str]:
    when = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "-"
    lines = [f"{item['id']} [{state_label(item)}] {item['tab']}/{item['agent']}  ×{item['count']}",
             f"이유: {escape(item['reason'], newlines=False)}",
             f"폴더: {escape(item['cwd'], newlines=False)}" + ("" if item["cwd_exact"] else "  (확인되지 않음)"),
             f"브랜치: {item['branch'] or '-'}  HEAD: {(item['git_head'] or '-')[:12]}",
             f"실행: {item['run_id'] or '-'}  기록: {when(item['created'])}  처리: {when(item['finished'])}",
             "명령:", *_indented(item["command"])]
    if item["exit_code"] is not None:
        lines.append(f"종료 코드: {item['exit_code']}")
    if item.get("summary"):
        lines += ["마지막 출력:", *_indented(item["summary"])]
    return lines


# -------------------------------------------------------------- run / drop
def warnings(item: dict) -> list[str]:
    """What must be looked at before running; with any of these `--yes` is not enough."""
    out = []
    if interrupted(item):
        out.append("지난 실행이 끝까지 가지 못했습니다. 어디까지 실행됐는지 모릅니다")
    if not item["cwd_exact"]:
        out.append("명령이 실행되려던 폴더를 확인하지 못했습니다. 아래 폴더는 agent의 작업 폴더입니다")
    branch, head = _head(item["cwd"])
    if item["git_head"] and head != item["git_head"]:
        out.append(f"기록한 뒤 HEAD가 바뀌었습니다 ({item['git_head'][:12]} → {(head or '-')[:12]})")
    if item["branch"] and branch != item["branch"]:
        out.append(f"기록한 뒤 브랜치가 바뀌었습니다 ({item['branch']} → {branch or '-'})")
    return out


def _runnable(item: dict) -> None:
    if item["state"] in FINISHED:
        raise HoldError(f"{item['id']}은 이미 처리됐습니다 ({state_label(item)})")
    if item["state"] == RUNNING and not interrupted(item):
        raise HoldError(f"{item['id']}은 지금 실행 중입니다 (pid {item['runner']['pid']})")


def _claim(project: Project, shown: dict) -> dict:
    """open/failed/interrupted -> running, only if the item still says what the user was shown."""
    with _lock(project):
        item = load(project, shown["id"])
        _runnable(item)
        if (item["command"], item["cwd"], item["finished"]) != (shown["command"], shown["cwd"], shown["finished"]):
            raise HoldError(f"{item['id']}의 내용이 확인하는 동안 바뀌었습니다. 다시 실행하세요")
        pid = os.getpid()
        item.update(state=RUNNING, runner={"pid": pid, "start": proc_start(pid)}, exit_code=None, summary=None,
                    finished=None)
        _save(project, item)
    return item


def _finish(project: Project, hid: str, code: int, tail: str) -> None:
    with _lock(project):
        try:
            item = load(project, hid)
        except HoldError:
            return  # the tab was deleted meanwhile
        item.update(state=DONE if code == 0 else FAILED, exit_code=code, summary=tail or None, runner=None,
                    finished=time.time())
        _save(project, item)


# ------------------------------------------------------------- .env values
MASK_MIN = 8
_ENV_LINE = re.compile(r"\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_.]*\s*=(.*)")
HIDDEN = "(.env 값을 가릴 수 없어 출력을 보이지 않습니다)"


def secrets(command: str, cwd: str) -> list[str] | None:
    """The values of the `.env*` files a command may load: those in `cwd` and in the folders it names (`cd x`,
    `. x/.env`). Longest first; None when they cannot all be read (then nothing of the output may be shown)."""
    folders, named = {cwd}, []
    for word in re.split(r"[\s;&|()<>]+", command):
        word = word.strip("\"'")
        if ".env" in word and ("$" in word or "`" in word):
            return None  # which file is loaded cannot be told
        if not word:
            continue
        path = os.path.join(cwd, os.path.expanduser(word))
        if os.path.isdir(path):
            folders.add(path)
        elif is_env_path(word, cwd):
            named.append(path)
            folders.add(os.path.dirname(path))
    values: set[str] = set()
    try:
        files = set(named)
        for folder in folders:
            files |= {e.path for e in os.scandir(folder) if e.is_file() and is_env_path(e.name, folder)}
        for f in files:
            for line in Path(f).read_text(encoding="utf-8").splitlines():
                m = _ENV_LINE.fullmatch(line)
                if not m:
                    continue
                raw = m[1].strip()
                if raw[:1] in ("'", '"'):
                    end = raw.find(raw[0], 1)
                    if end < 0:
                        return None  # a value over several lines
                    values.add(raw[1:end])
                else:
                    values |= {raw, raw.split(" #")[0].strip()}
    except (OSError, UnicodeError):
        return None
    return sorted((v for v in values if len(v) >= MASK_MIN), key=len, reverse=True)


def mask(text: str, values: list[str]) -> str:
    for v in values:
        text = text.replace(v, "***")
    return text


PROMPT_WAIT_S = 0.5


def _may_continue(held: bytes, values: list[str]) -> bool:
    """Does `held` end in the beginning of a value (whose rest may still come)?"""
    for v in values:
        raw = v.encode()
        if any(held.endswith(raw[:n]) for n in range(1, len(raw))):
            return True
    return False


def execute(command: str, cwd: str, out=None) -> tuple[int, str]:
    """Run exactly `command` in `cwd`, passing its output on as it comes (by line when `.env` values must be masked);
    (exit code, the last of the output)."""
    out = out or sys.stdout
    values = secrets(command, cwd)
    tail, pending = "", b""

    def emit(data: bytes):
        nonlocal tail
        text = mask(data.decode(errors="replace"), values or [])
        out.write(text)
        out.flush()
        tail = (tail + text)[-OUTPUT_TAIL:]

    with subprocess.Popen(["bash", "-c", command], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as p:
        fd = p.stdout.fileno()
        while True:
            # a line held back for masking that nothing more follows (a `Password: ` prompt) is shown after a moment,
            # unless its end may be the start of a value
            if pending and not select.select([fd], [], [], PROMPT_WAIT_S)[0] and not _may_continue(pending, values):
                emit(pending)
                pending = b""
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            if values is None:
                continue
            if not values:
                emit(chunk)
                continue
            done, newline, rest = (pending + chunk).rpartition(b"\n")  # a value never spans lines
            pending = rest
            if newline:
                emit(done + newline)
    if values is None:
        out.write(HIDDEN + "\n")
        return p.returncode, HIDDEN
    if pending:
        emit(pending)
    return p.returncode, tail.strip()


def run(project: Project, hid: str, confirm, yes: bool = False, say=print) -> int:
    """Show the item, ask, and run it here. `confirm(question) -> bool` is None without a terminal; `yes` skips the
    question only when there is nothing to warn about. Returns the command's exit code."""
    item = load(project, hid)
    _runnable(item)
    if not Path(item["cwd"]).is_dir():
        raise HoldError(f"폴더가 없어 실행하지 않았습니다: {escape(item['cwd'], newlines=False)} ({hid}은 그대로 둡니다)")
    warn = warnings(item)
    for line in show_lines(item):
        say(line)
    for w in warn:
        say(f"⚠ {w}")
    if warn or not yes:
        if confirm is None:
            raise HoldError("실행하지 않았습니다. " + ("경고가 있어 대화형 터미널에서 확인해야 합니다" if warn
                                                 else "대화형 터미널에서 실행하거나 --yes를 붙이세요"))
        if not confirm(f"{hid}의 명령을 이 폴더에서 실행할까요?"):
            raise HoldError(f"실행하지 않았습니다 ({hid}은 그대로 둡니다)")
    item = _claim(project, item)
    code, tail = 130, "실행이 중단됐습니다"
    try:
        code, tail = execute(item["command"], item["cwd"])
    except OSError as e:
        code, tail = 127, str(e)
        say(f"실행하지 못했습니다: {e}")
    finally:
        _finish(project, hid, code, tail)
    say(f"{hid}: " + ("완료" if code == 0 else f"실패 (종료 코드 {code}). 고친 뒤 다시 실행할 수 있습니다"))
    return code


def drop(project: Project, hid: str) -> None:
    with _lock(project):
        item = load(project, hid)
        _runnable(item)
        item.update(state=DROPPED, runner=None, finished=time.time())
        _save(project, item)


BY_USER_REQUEST = "사용자 요청으로 agent가 실행"


def close_explicit(project: Project, tab: str, agent: str, cwd: str, command: str) -> list[str]:
    """The user asked for this in words and the agent now runs it: its open item is dealt with. Never raises."""
    closed = []
    try:
        with _lock(project):
            for item in items(project, tab, (OPEN, FAILED)):
                if (item["agent"], item["cwd"], item["command"]) == (agent, cwd, command):
                    item.update(state=DROPPED, summary=BY_USER_REQUEST, finished=time.time())
                    _save(project, item)
                    closed.append(item["id"])
    except (OSError, KeyError):
        pass
    return closed


# --------------------------------------------------------------------- tabs
def finished_files(project: Project, tab: str) -> list[Path]:
    """What clearing or resetting a tab removes: handled items only."""
    return [_path(project, i) for i in items(project, tab, FINISHED)]


def remove_tab(project: Project, tab: str) -> None:
    with _lock(project):
        shutil.rmtree(hold_dir(project) / tab, ignore_errors=True)


def rename_tab(project: Project, old: str, new: str, agents: dict) -> None:
    """`hold/<old>` follows the tab to `new`; `agents` maps renamed members (the orchestrator)."""
    src, dst = hold_dir(project) / old, hold_dir(project) / new
    if not src.is_dir():
        return
    with _lock(project):
        if old != new:
            if dst.exists() and not os.path.samefile(src, dst):  # a change of case only finds itself on some systems
                shutil.rmtree(dst)
            src.rename(dst)
        for item in items(project, new):
            item.update(tab=new, agent=agents.get(item["agent"], item["agent"]))
            write_json(_path(project, item), item)
