"""Unattended mode for agy work agents (step 2). agy has no approval hook: a dialog is a screen. The hc tab's watcher looks at
the screens of agy agents in tabs whose mode is on, turns a dialog into the same request the claude hook makes
(`unattended.run_hook`, run in a `hctrl _agy-hook <agent>` child that waits for the orchestrator's answer: policy deny list,
paths outside the work folder, guard rails and the answer/approve split all stay in that one function) and presses the key of
the answer. The keys are the option NUMBERS of the one choice that was decided: never an "always allow" / "Persist to
settings.json" option (agy.FORBIDDEN_OPTION_RE), whatever the screen offers.

One request per dialog (its digest): the child is started once; when the dialog is gone (a person answered, or it timed out and
was left to the person) the child is stopped and its open question closed. Right before a key is pressed the screen is read again:
if it no longer shows that very dialog nothing is sent."""
from __future__ import annotations

import json
import subprocess
import time

from . import agy
from . import unattended as ua
from .herdr import HerdrError, read_screen
from .selfcmd import self_cmd

CHECK_S = 2.0


def check_interval_s() -> float:
    import os
    return float(os.environ.get("HC_AGY_RESP_S", CHECK_S))


def spawn_hook(project, name: str, payload: str) -> subprocess.Popen:
    from .oc2bridge import _clean_env  # no HERDR_* of the hc pane: the hook judges the agent's pane, not ours
    proc = subprocess.Popen([*self_cmd(), "--project", str(project.root), "_agy-hook", name], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=_clean_env())
    try:
        proc.stdin.write(payload)
        proc.stdin.close()
    except OSError:
        pass
    return proc


def payload_for(d: dict, cwd: str | None) -> str:
    """The PermissionRequest input unattended.run_hook reads."""
    if d["kind"] == "choice":
        tool, ti = "AskUserQuestion", {"questions": [{"question": d["question"], "options": [{"label": o} for o in d["options"]],
                                                       "multiSelect": False}]}
    else:
        tool, ti = d["tool_name"], d["tool_input"]
    return json.dumps({"hook_event_name": ua.HOOK_EVENT, "tool_name": tool, "tool_input": ti, "cwd": cwd}, ensure_ascii=False)


def key_for(d: dict, out: str) -> str | None:
    """The key to press for the hook's answer (None: nothing to press = the person decides)."""
    try:
        dec = json.loads(out)["hookSpecificOutput"]["decision"]
    except (ValueError, KeyError, TypeError):
        return None
    if d["kind"] == "choice":
        if dec.get("behavior") != "allow":
            return None  # a refusal of a question: skipping is a decision for the person
        ans = (dec.get("updatedInput") or {}).get("answers") or {}
        label = ans.get(d["question"])
        key = d["keys"].get(label) if isinstance(label, str) else None
        return key if key and not agy.FORBIDDEN_OPTION_RE.search(label) else None
    if d["kind"] != "permission":
        return None
    return {"allow": d.get("allow"), "deny": d.get("deny")}.get(dec.get("behavior"))


class AgyResponder:
    def __init__(self, project, h, spawn=spawn_hook):
        self.project, self.h = project, h
        self.spawn = spawn
        self.st: dict[str, dict] = {}

    def tick(self, ctx, now: float | None = None) -> list[str]:
        now = time.time() if now is None else now
        said: list[str] = []
        try:
            live = {a["name"]: a for a in self.h.agent_list() if a.get("name")}
        except HerdrError:
            return said
        names = set()
        for tab in ctx.cfg.open_tabs:
            if ua.effective_mode(ctx, tab) == "off":
                continue
            for m in tab.members:
                if m.type != "agent" or m.kind != "agy" or m.name not in live:
                    continue
                names.add(m.name)
                try:
                    self._one(ctx, tab, m, live[m.name], now, said)
                except HerdrError:
                    continue
        for name in [n for n in self.st if n not in names]:  # agent gone, or the mode went off
            self._drop(name, "무인 모드 off 또는 agent 없음")
        return said

    # ------------------------------------------------------------------
    def _drop(self, name: str, why: str) -> None:
        """Forget this agent's dialog: stop its hook child and close the question it left open."""
        s = self.st.pop(name, None)
        if not s:
            return
        proc = s.get("proc")
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
                self._close_question(proc.pid, why)
            try:
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass

    def _close_question(self, pid: int, why: str) -> None:
        def close(c):
            if c.get("status") != "pending":
                return False
            c.update(status="expired", closed_reason=why)
        for q in ua.all_questions(self.project):
            if q.get("hook_pid") == pid and q.get("status") == "pending":
                cur = ua.update(self.project, q["id"], close)
                if cur and cur.get("status") == "expired":
                    ua.audit(self.project, "handled_on_screen", cur)

    def _screen(self, ctx, name: str, pane: str):
        return agy.parse_dialog(read_screen(self.h, pane, 60))

    def _one(self, ctx, tab, m, a, now, said) -> None:
        name = m.name
        if a.get("agent_status") == "working":  # a dialog is never up while it works
            self._drop(name, "화면에서 직접 처리됨")
            return
        pane = (ctx.state.member(name) or {}).get("pane_id") or a.get("pane_id")
        if not pane:
            return
        d = self._screen(ctx, name, pane)
        s = self.st.get(name)
        if d is None:
            self._drop(name, "화면에서 직접 처리됨")
            return
        if s is not None and s["key"] != d["key"]:
            self._drop(name, "화면에서 직접 처리됨")  # another dialog now: the old one was dealt with
            s = None
        if s is None:
            s = self.st[name] = {"key": d["key"], "proc": None, "done": False, "told": False}
            if d["kind"] == "unknown":
                ua.audit(self.project, "escalated", {"agent": name, "tab": tab.name, "tool_name": "agy"},
                         reason="agy 승인 화면의 종류를 몰라 사용자가 처리합니다")
                self.h.notify(f"hctrl: {name} 승인 요청 → 사용자", "agy 화면을 직접 처리하세요")
                s["done"] = True
                return
            if d["kind"] == "permission" and ua.effective_mode(ctx, tab) != "approve":
                s["done"] = True  # answer mode: approvals stay with the person (the claude hook does the same)
                return
            cwd = (ctx.state.member(name) or {}).get("cwd")
            s["proc"] = self.spawn(self.project, name, payload_for(d, cwd))
            return
        if s["done"] or s["proc"] is None:
            return
        proc = s["proc"]
        if proc.poll() is None:
            return
        out = (proc.stdout.read() if proc.stdout else "") or ""
        s["done"] = True
        key = key_for(d, out.strip()) if out.strip() else None
        if key is None:
            return  # escalated, timed out, mode off ...: the dialog stays for the person (run_hook told them)
        d2 = self._screen(ctx, name, pane)  # the last look before a key goes in
        if d2 is None or d2["key"] != d["key"]:
            return
        self.h.agent_send_keys(name, key)
        ua.audit(self.project, "agy_key", {"agent": name, "tab": tab.name}, key=key, dialog=d["kind"],
                 what=d["text"][:200])
        said.append(f"[hctrl watch] agy '{name}': {d['text'][:80]} → 키 {key}")
