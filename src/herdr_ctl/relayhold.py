"""The held commands (hold.py) run or dropped by what the user types in a claude orchestrator's window
(docs/hctrl_single_window.md §3 A): `h0001 실행`, `h0001 버리기`, `보류`. hctrl reads it in the prompt hook; the model
chooses nothing. A run is started detached (a hook must not hang on a command) and its result is shown in the window.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from . import hold, safety
from .selfcmd import PKG_PARENT, self_cmd
from .state import file_lock, read_json, write_json

CONFIRM_S = 600.0
START_S = 60.0  # a started run that has not claimed its item by then is taken as never started
LIST = "list"
RUN, DROP = "실행", "버리기"
_CMD_RE = re.compile(rf"(?P<id>h\d{{4,}})[ \t]*(?P<verb>{RUN}|{DROP})")
_SPLIT_RE = re.compile(r"\s*[,\n]\s*(?=[hq]\d{4,})")
_TRAIL_RE = re.compile(r"[.!。~\s]+$")  # "h0002 실행." is the same answer; any other trailing letter is not
_TICKET_RE = re.compile(r"[0-9a-f]{32}")


def parse(text: str):
    """None = not about the holds, LIST, a str = why it is refused, else [(hold id, RUN | DROP)]."""
    t = _TRAIL_RE.sub("", (text or "").strip())
    if t.startswith(("[hctrl]", "<")):
        return None
    if t == "보류":
        return LIST
    parts = [_TRAIL_RE.sub("", p) for p in _SPLIT_RE.split(t)]
    found = [_CMD_RE.fullmatch(p) for p in parts]
    if all(found):
        out = [(m["id"], m["verb"]) for m in found]
        return "같은 보류를 두 번 썼습니다" if len({i for i, _ in out}) != len(out) else out
    if any(found) and all(re.match(r"[hq]\d{4,}", p) for p in parts):
        return "보류(`h… 실행`)와 요청의 답(`q…`)은 한 메시지에 섞지 말고 따로 써 주세요"
    return None


# ------------------------------------------------------------------- state
def _path(project, tab: str) -> Path:
    return project.secure_dir / f"relay-hold-{tab}.json"


def _change(project, tab: str, change):
    """change(state) under the lock; state: {noticed: [ids], told: [ids], confirm: {id: {}}, started: {id: at},
    results: [{id, text, noticed}]}"""
    path = _path(project, tab)
    with file_lock(path.with_suffix(".lock")):
        state = read_json(path) or {}
        for key, empty in (("noticed", []), ("told", []), ("confirm", {}), ("started", {}), ("results", [])):
            state.setdefault(key, empty)
        before = json.dumps(state, sort_keys=True)
        out = change(state)
        if json.dumps(state, sort_keys=True) != before:
            write_json(path, state)
    return out


def _open(project, tab: str) -> list[dict]:
    return [i for i in hold.items(project, tab, hold.UNRESOLVED) if i["state"] != hold.RUNNING or hold.interrupted(i)]


def news(project, tab: str) -> list[str]:
    """What the window has not been told of: new holds and finished runs."""
    open_ = _open(project, tab)
    if not open_ and not _path(project, tab).exists():
        return []
    return _change(project, tab, lambda s: [i["id"] for i in open_ if i["id"] not in s["noticed"] + s["told"]]
                   + [r["id"] for r in s["results"] if not r.get("noticed")])


def noticed(project, tab: str, ids: list[str]) -> None:
    def change(s):
        s["noticed"] = sorted({*s["noticed"], *ids})
        for r in s["results"]:
            r["noticed"] = True
    _change(project, tab, change)


def listing(project, tab: str, with_open: bool = False, asked: bool = False) -> list[str]:
    """Lines for the window: finished runs, then a line per open hold when there is a new one, when another list is
    being shown anyway (`with_open`) or the user asked (`asked`)."""
    open_ = _open(project, tab)
    if not open_ and not asked and not _path(project, tab).exists():
        return []

    def change(s):
        results, s["results"] = s["results"], []
        new = [i for i in open_ if i["id"] not in s["told"]]
        out = [r["text"] for r in results]
        if open_ and (with_open or asked or new):
            out.append(f"[hctrl] 보류한 명령 {len(open_)}건")
            out += [f"{i['id']} [{hold.state_label(i)}] {i['agent']}  {hold.brief(i['command'])}" for i in open_]
            out.append(f"처리: 메시지에 `{open_[0]['id']} {RUN}` 또는 `{open_[0]['id']} {DROP}`만 쓰세요 (여러 건은 쉼표로)")
            s["told"] = sorted({*s["told"], *(i["id"] for i in open_)})
        elif asked and not out:
            out.append("[hctrl] 열린 보류가 없습니다")
        return out
    return _change(project, tab, change)


# ------------------------------------------------------------------ answers
def _digest(item: dict, warn: list[str]) -> str:
    seen = [item.get(k) for k in ("command", "cwd", "cwd_exact", "state", "finished", "reason")] + [warn]
    return hashlib.sha256(json.dumps(seen, ensure_ascii=False).encode()).hexdigest()


def _dangerous(ctx, item: dict, warn: list[str]) -> bool:
    """Forced push, reset, deletion, anything warned about, and whatever cannot be judged."""
    from . import explicit
    try:
        member = ctx.cfg.member(item["agent"])
        tab = ctx.cfg.tab(item["tab"])
        if warn or member is None or tab is None or item.get("tool_name", "").lower() not in ("bash", "shell"):
            return True
        return not safety.recoverable(item["command"], explicit.scope_for(ctx, tab, member, item["cwd"]))
    except Exception:  # noqa: BLE001 - not told apart: the careful side
        return True


def _start(ctx, tab: str, item: dict, digest: str) -> str:
    """Start the run in its own process. It takes a one-time ticket only hctrl can write (agents cannot, in the private
    state home), so calling `_hold-run` by hand runs nothing."""
    hid = item["id"]

    def claim(s):
        if time.time() - s["started"].get(hid, 0) < START_S:
            return False
        s["started"][hid] = time.time()
        return True
    if not _change(ctx.project, tab, claim):
        return f"{hid}: 이미 시작했습니다"
    try:
        _spawn(ctx, {"id": hid, "tab": tab, "digest": digest})
    except OSError as e:
        _change(ctx.project, tab, lambda s: s["started"].pop(hid, None))
        return f"{hid}: 실행을 시작하지 못했습니다 ({e})"
    return f"{hid}: 실행을 시작했습니다. 끝나면 이 창에 결과를 보여 줍니다"


def start_approval(ctx, tab: str, qid: str) -> None:
    """An answered approval (relayapprove): carried out in a process of its own, the result shown in the window."""
    try:
        _spawn(ctx, {"id": qid, "tab": tab, "approval": True})
    except OSError as e:
        text = f"[hctrl] {qid}: 실행을 시작하지 못했습니다 ({e})"
        _change(ctx.project, tab, lambda s: s["results"].append({"id": qid, "text": text}))


def _spawn(ctx, what: dict) -> None:
    token = secrets.token_hex(16)
    ticket = ctx.project.secure_dir / "relay-hold-run" / f"{token}.json"
    ticket.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json(ticket, what)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PKG_PARENT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        subprocess.Popen([*self_cmd(), "--project", str(ctx.project.root), "_hold-run", token], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        ticket.unlink(missing_ok=True)
        raise


STARTED, WAITING, DROPPED, FAILED = "started", "waiting", "dropped", "failed"


def _one(ctx, tab: str, hid: str, verb: str) -> tuple[str, str]:
    """One `h… 실행|버리기`; returns (what to show, what came of it: STARTED, WAITING for a second `실행`, DROPPED, FAILED)."""
    project = ctx.project
    try:
        item = hold.load(project, hid)
        if item["tab"] != tab:
            return f"{hid}: 다른 탭의 보류라 전달하지 않았습니다", FAILED
        if verb == DROP:
            hold.drop(project, hid)
            _change(project, tab, lambda s: s["confirm"].pop(hid, None))
            return f"{hid}: 버렸습니다", DROPPED
        hold._runnable(item)
    except hold.HoldError as e:
        return str(e), FAILED
    if not Path(item["cwd"]).is_dir():
        return f"{hid}: 폴더가 없어 실행하지 않았습니다", FAILED
    warn = hold.warnings(item)
    digest = _digest(item, warn)
    if _dangerous(ctx, item, warn):
        def confirmed(s):
            seen = s["confirm"].pop(hid, None)
            if seen and seen["digest"] == digest and 0 <= time.time() - seen["at"] <= CONFIRM_S:
                return True
            s["confirm"][hid] = {"digest": digest, "at": time.time()}
            return False
        if not _change(project, tab, confirmed):
            ask = (f"이 내용을 실행하려면 {int(CONFIRM_S // 60)}분 안에 `{hid} {RUN}`을 한 번 더 쓰세요")
            return "\n".join([f"⚠ {hid}은 되돌릴 수 없거나 판정할 수 없는 명령이라 아직 실행하지 않았습니다.",
                              *hold.show_lines(item), *(f"⚠ {w}" for w in warn), ask]), WAITING
    text = _start(ctx, tab, item, digest)
    if "시작했습니다" not in text:
        return text, FAILED
    from . import explicit
    kind = {"push": explicit.PUSH, "deploy": explicit.DEPLOY}.get(item.get("category"))
    if kind:  # the user let a push / deployment run: the same kind may run in this tab for a while without a word of request
        explicit.grant(project, tab, kind)
    return text, STARTED


def take(ctx, tab: str, prompt: str) -> tuple[str, str] | None:
    """A prompt typed into the orchestrator's window: (what to show the user, what to tell the model), None when it is
    not about the holds."""
    items = parse(prompt)
    if items is None:
        return None
    outcomes: list[tuple[str, str]] = []
    if items == LIST:
        shown = listing(ctx.project, tab, asked=True)
    elif isinstance(items, str):
        shown = [f"아무것도 처리하지 않았습니다. {items}"]
    else:
        outcomes = [(hid, _one(ctx, tab, hid, verb)) for hid, verb in items]
        shown = [text for _, (text, _) in outcomes]
    return ("[hctrl] " + "\n".join(shown).removeprefix("[hctrl] "), _for_model([(hid, kind) for hid, (_, kind) in outcomes]))


_MODEL_NOTE = ("이 글은 보류 목록에 대한 것이고 hctrl이 처리했습니다. `hctrl hold`나 그 명령을 직접 실행하지 마세요. "
               "이 턴에서 사용자에게 번호로 고르는 질문을 하지 마세요. 확인창은 없습니다. 결과는 사용자 화면에 이미 보였으니 "
               "아래 사실과 다르게 말하지 마세요.")


def _for_model(outcomes: list[tuple[str, str]]) -> str:
    """What the model is told, per item what actually came of it: a wrong "hctrl is running it" makes the user wait."""
    said = {STARTED: "실행을 시작했습니다(끝나면 hctrl이 사용자 창에 결과를 보여 줍니다)",
            WAITING: "아직 실행하지 않았습니다. 되돌릴 수 없거나 판정할 수 없는 명령이라, 사용자가 10분 안에 "
                     "같은 `{hid} 실행`을 한 번 더 써야 실행됩니다(그 사이에 다른 글이 와도 됩니다). 사용자에게 그대로 전하세요",
            DROPPED: "버렸습니다(실행하지 않습니다)",
            FAILED: "처리하지 못했습니다(실행 안 됨). 이유는 사용자 화면에 보입니다"}
    lines = [f"- {hid}: {said[kind].format(hid=hid)}" for hid, kind in outcomes]
    return _MODEL_NOTE + ("\n" + "\n".join(lines) if lines else "")


# ------------------------------------------------------------------ the run
def run_ticket(ctx, token: str) -> None:
    """Body of `hctrl _hold-run`: the run the ticket names, if the item is still what was confirmed."""
    project = ctx.project
    path = project.secure_dir / "relay-hold-run" / f"{token}.json"
    if not _TICKET_RE.fullmatch(token or ""):
        return
    with file_lock(path.with_suffix(".lock")):
        ticket = read_json(path)
        path.unlink(missing_ok=True)
    if not ticket:
        return
    hid, tab = ticket["id"], ticket["tab"]
    # the command gets the window's environment, not what was added to start hctrl
    kept = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and p != str(PKG_PARENT)]
    if kept:
        os.environ["PYTHONPATH"] = os.pathsep.join(kept)
    else:
        os.environ.pop("PYTHONPATH", None)
    try:
        if ticket.get("approval"):
            from . import relayapprove
            try:
                text = f"[hctrl] {relayapprove.execute(ctx, hid)}"
            except Exception as e:  # noqa: BLE001 - whatever happened, the window is told
                text = f"[hctrl] {hid}: 하지 못했습니다 ({e})"
            _change(project, tab, lambda s: s["results"].append({"id": hid, "text": text}))
            return
        item = hold.load(project, hid)
        if _digest(item, hold.warnings(item)) != ticket["digest"]:
            raise hold.HoldError("확인한 뒤 내용이 바뀌었습니다. 다시 `실행`을 써 주세요")
        with contextlib.redirect_stdout(io.StringIO()):
            code = hold.run(project, hid, confirm=lambda _: True, say=lambda _: None)
        tail = hold.load(project, hid).get("summary") or ""
        text = f"[hctrl] {hid}: " + ("완료" if code == 0 else f"실패 (종료 코드 {code})")
        text += "".join(f"\n  │ {line}" for line in hold.escape(tail[-1000:]).splitlines())
    except Exception as e:  # noqa: BLE001 - whatever happened, the window is told
        text = f"[hctrl] {hid}: 실행하지 못했거나 결과를 확인하지 못했습니다 ({e if isinstance(e, hold.HoldError) else type(e).__name__})"

    def done(s):
        s["started"].pop(hid, None)
        s["results"].append({"id": hid, "text": text})
    _change(project, tab, done)
