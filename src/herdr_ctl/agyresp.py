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

from . import agy, agywork, relay
from . import unattended as ua
from .herdr import HerdrError, read_screen
from .selfcmd import self_cmd

CHECK_S = 2.0
TELL_OPTION = "tell Antigravity CLI what to do differently"  # agy 1.6.6: `tab` on "No" opens a line for the reason
REASON_MAX = 500
NO_REASON = "거절만 전달했습니다. 거절 이유는 agy에 전달되지 않았습니다"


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
            off = ua.effective_mode(ctx, tab) == "off"
            for m in tab.members:
                if m.type != "agent" or m.kind != "agy" or m.name not in live \
                        or (off and not relay.active(ctx, tab, m)):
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
        window = relay.active(ctx, tab, m)  # unattended mode is off and the user may answer in the orchestrator's window
        if a.get("agent_status") == "working" and not window:  # a dialog is never up while it works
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
        call = agywork.match(self.project, name, d, relay.SHOW_MAX) if window else None
        ident = d["key"] + (f":{call[0]}" if call else "")  # the same words asked again are another request
        if s is not None and s["key"] != ident:
            self._drop(name, "화면에서 직접 처리됨")  # another dialog now: the old one was dealt with
            s = None
        if s is None:
            s = self.st[name] = {"key": ident, "proc": None, "done": False, "call": call}
            if call is None and window:
                s["done"] = s["unmatched"] = True  # the window names this agent instead (relay._scan_stuck)
                return
            if d["kind"] == "unknown":
                ua.audit(self.project, "escalated", {"agent": name, "tab": tab.name, "tool_name": "agy"},
                         reason="agy 승인 화면의 종류를 몰라 사용자가 처리합니다")
                self.h.notify(f"hctrl: {name} 승인 요청 → 사용자", "agy 화면을 직접 처리하세요")
                s["done"] = True
                return
            if d["kind"] == "permission" and ua.effective_mode(ctx, tab) != "approve" and call is None:
                s["done"] = True  # answer mode: approvals stay with the person (the claude hook does the same)
                return
            cwd = (ctx.state.member(name) or {}).get("cwd")
            if call:
                body = json.dumps({"hook_event_name": ua.HOOK_EVENT, "tool_name": call[1], "tool_input": call[2],
                                   "cwd": cwd}, ensure_ascii=False)
            else:  # unattended mode, as before
                body = payload_for(d, cwd)
            s["proc"] = self.spawn(self.project, name, body)
            return
        if s["done"] or s["proc"] is None:
            return
        proc = s["proc"]
        if proc.poll() is None:
            return
        out = (proc.stdout.read() if proc.stdout else "") or ""
        s["done"] = True
        if s["call"]:
            self._answer(ctx, tab, name, pane, d, s["call"], out.strip(), said)
            return
        key = key_for(d, out.strip()) if out.strip() else None
        if key is None:
            return  # escalated, timed out, mode off ...: the dialog stays for the person (run_hook told them)
        if not self._still(ctx, name, pane, d, None):  # the last look before a key goes in
            return
        self._press(tab, name, d, key, said)

    def _still(self, ctx, name: str, pane: str, d: dict, call) -> bool:
        """Is the very dialog, of the very call, still up? The screen is read before the record: a later dialog's call
        is recorded before the dialog shows."""
        d2 = self._screen(ctx, name, pane)
        if d2 is None or d2["key"] != d["key"] or d2.get("touched"):
            return False
        if call is None:
            return True
        now = agywork.match(self.project, name, d2, relay.SHOW_MAX)
        return now is not None and now[0] == call[0]

    def _press(self, tab, name: str, d: dict, key: str, said: list) -> None:
        self.h.agent_send_keys(name, key)
        ua.audit(self.project, "agy_key", {"agent": name, "tab": tab.name}, key=key, dialog=d["kind"],
                 what=d["text"][:200])
        said.append(f"[hctrl watch] agy '{name}': {d['text'][:80]} → 키 {key}")

    def _answer(self, ctx, tab, name, pane, d, call, out: str, said: list) -> None:
        """The answer to a request that was shown with the call's own words."""
        try:
            dec = json.loads(out)["hookSpecificOutput"]["decision"]
        except (ValueError, KeyError, TypeError):
            return
        if not self._still(ctx, name, pane, d, call):
            return
        if d["kind"] == "choice":
            if dec.get("behavior") == "allow":
                self._choose(ctx, tab, name, pane, call[2]["questions"], (dec.get("updatedInput") or {}).get("answers"),
                             said)
            return
        key = d.get("allow") if dec.get("behavior") == "allow" else d.get("deny")
        if key is None:
            return
        message = str(dec.get("message") or "")
        reason = " ".join(message.split("] ", 1)[-1].split())[:REASON_MAX] if dec.get("behavior") == "deny" else ""
        if not reason or reason == "거절됨":
            self._press(tab, name, d, key, said)
            return
        for _ in range(int(key) - 1):  # the cursor starts on `1.`
            self.h.agent_send_keys(name, "down")
        self.h.agent_send_keys(name, "tab")
        time.sleep(0.5)
        if TELL_OPTION in read_screen(self.h, pane, 30):
            self.h.pane_send_text(pane, f"[hctrl 거절 사유] {reason}")
            time.sleep(0.5)
            self._press(tab, name, d, "enter", said)
            return
        self._press(tab, name, d, key, said)
        self._say_no_reason(name)

    def _say_no_reason(self, name: str) -> None:
        mine = [q for q in ua.all_questions(self.project) if q["agent"] == name]
        if mine:
            qid = max(mine, key=lambda q: q["created"])["id"]
            ua.update(self.project, qid, lambda c: c.update(at_window=True, closed_reason=NO_REASON, told=None,
                                                            window_shown=None))

    def _choose(self, ctx, tab, name, pane, items: list, answers, said: list) -> None:
        """Press the chosen numbers question by question, looking at each one before its keys."""
        picks = []
        for item in items:
            labels = [o["label"] for o in item["options"]]
            val = str((answers or {}).get(item["question"]) or "")
            chosen = val.split(", ") if item["multiSelect"] else [val]
            if not all(c in labels for c in chosen):
                return
            picks.append([str(labels.index(c) + 1) for c in chosen])
        for i, (item, keys) in enumerate(zip(items, picks)):
            d = self._screen(ctx, name, pane)
            if d is None or d["kind"] != "choice" or d["step"] != f"{i + 1}/{len(items)}" or d.get("touched") \
                    or "".join(d["question"].split()) != "".join(item["question"].split()):
                return  # not what was answered: the rest is the person's
            for key in keys:
                self._press(tab, name, d, key, said)
            if item["multiSelect"]:  # numbers only tick: go on, or submit all
                self._press(tab, name, d, "right" if i + 1 < len(items) else "enter", said)
            time.sleep(0.7)
