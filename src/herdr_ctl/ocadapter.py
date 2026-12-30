"""opencode adapters (PLAN B-0): one per major version, only what differs between versions lives here.

Version first: `opencode --version` of the executable that will actually run (cached by its path, mtime and
size), then the adapter for that major version. No adapter (2.x: basic mode only, see oc2.py; version unknown)
means "unattended mode not supported": nothing is installed, the agent's questions and approvals stay with the
user, and `hctrl check`/`hctrl status` say so. ADAPTERS holds the *unattended-mode* adapters (1.x: a plugin;
2.x: the bridge, oc2bridge.py); whether the basic mode takes the 2.x path is `is_v2()`.

An adapter owns (B-0 1~5): the plugin code it generates and how it answers (1), the config keys that load
the plugin (2), the confirmation-dialog rules (3, orchestrator side, later), the translation of an opencode
request into hctrl's common request format and back (4), and what the screen looks like (5).
Everything else — question store, `hctrl _perm-hook` judgement (`policy_escalation`), who is running a
command, intervals, late answers, summaries — is the common code in unattended.py.

1.x (measured on 1.19.4, docs/unattended-probe.md): the plugin hook `permission.ask` is never called, so the
generated plugin listens to the events `permission.asked` / `question.asked`, asks `hctrl _oc-hook`, and
answers through the SDK client: permission once|reject, question reply|reject. "always" is never sent.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from .project import Project, state_home
from .selfcmd import PKG_PARENT, self_cmd
from .state import read_json, write_json

LOOP_STALL, THINK_STALL = "unknown-finish", "reasoning-only"  # `stall` records of the 1.x plugin / 2.x bridge
# 2.x gives these up as `execution.failed` without calling them retryable: a stream that broke off (measured, probe doc)
STALL_ERRORS = ("provider.invalid-output", "provider.transport")
ADAPTER_VERSION = 5  # part of the work agents' fingerprint: bump when the generated plugin changes (5: the window)
WINDOW_ADAPTER = 5  # the first one whose plugin asks with the mode off and says when a dialog was answered on screen
VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
# permission kinds an orchestrator may decide (everything else, e.g. external_directory, webfetch, goes to the user)
DECIDABLE = {"bash": "Bash", "edit": "Edit", "write": "Write", "patch": "Edit", "multiedit": "Edit"}
FILE_PERMS = ("edit", "write", "patch", "multiedit")


# ------------------------------------------------------------------- version
VERSION_RETRY_S = 60.0  # a failed `--version` is asked again after this long (kept in memory only, never in the cache)
_version_failed: dict[tuple, float] = {}  # (path, mtime, size) -> when it failed


def version_cache_path(project: Project | None = None) -> Path:
    """One cache for every project (the executable is the same): `opencode --version` takes ~2.5 s."""
    from .project import state_home
    return state_home() / "opencode-version.json"


def find_binary() -> str | None:
    return shutil.which("opencode")  # herdr starts the PATH's `opencode` too: one executable, version detected


def detect(project: Project, binary: str | None = None, run=subprocess.run) -> dict:
    """{path, mtime, size, version, major} of the opencode that would run (version None when unknown).
    Cached by path + mtime + size: replacing the executable re-checks."""
    path = binary or find_binary()
    if not path:
        return {"path": None, "version": None, "major": None}
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
    except OSError:
        return {"path": path, "version": None, "major": None}
    cache = read_json(version_cache_path(project))
    if isinstance(cache, dict) and cache.get("path") == real and cache.get("mtime") == st.st_mtime \
            and cache.get("size") == st.st_size and cache.get("version"):
        return cache
    key = (real, st.st_mtime, st.st_size)
    if time.monotonic() - _version_failed.get(key, -VERSION_RETRY_S - 1) < VERSION_RETRY_S:
        return {"path": real, "version": None, "major": None}
    ver = None
    try:
        r = run([real, "--version"], capture_output=True, text=True, timeout=20)
        m = VERSION_RE.search(r.stdout or "")
        ver = m.group(0) if m else None
    except (OSError, subprocess.SubprocessError):
        ver = None
    rec = {"path": real, "mtime": st.st_mtime, "size": st.st_size, "version": ver,
           "major": int(ver.split(".")[0]) if ver else None}
    if ver is None:  # slow or broken just now (e.g. right after a reboot): never a lasting fact
        _version_failed[key] = time.monotonic()
        return rec
    try:
        write_json(version_cache_path(project), rec)
    except OSError:
        pass
    return rec


def adapter_for(project: Project, binary: str | None = None):
    """The adapter for the installed opencode, or None (unsupported: 2.x, or the version could not be read)."""
    cls = ADAPTERS.get(detect(project, binary).get("major"))
    return cls() if cls else None


ASSUMED_MAJOR: int | None = None  # set by `_oc-prompt` / `_oc-guard`: their caller is that opencode's own plugin


def opencode_major(project: Project | None = None, binary: str | None = None, run=subprocess.run) -> int | None:
    """Major version of the opencode on PATH (None when unknown). 2 = the basic-mode path of oc2.py."""
    if ASSUMED_MAJOR and binary is None:
        return ASSUMED_MAJOR
    try:
        return detect(project, binary, run).get("major")  # the version cache ignores the project
    except Exception:  # noqa: BLE001 - a version that cannot be read must never break config checks
        return None


def is_v2(project: Project | None = None, run=subprocess.run) -> bool:
    return opencode_major(project, None, run) == 2


def support_line(project: Project, binary: str | None = None) -> tuple[bool, str]:
    """(unattended mode supported, text) for `hctrl check` / `hctrl status`."""
    d = detect(project, binary)
    if d.get("version") is None:
        return False, ("opencode 버전을 확인하지 못했습니다: 무인 모드를 적용하지 않습니다 "
                       "(opencode agent의 질문/승인은 사용자에게 넘어갑니다)")
    if d["major"] in ADAPTERS:
        return True, f"opencode {d['version']}: 무인 모드 지원 ({d['major']}.x)"
    return False, (f"opencode {d['version']}: 무인 모드 미지원 (지원: {', '.join(f'{k}.x' for k in sorted(ADAPTERS))}). "
                   "opencode agent의 질문/승인은 사용자에게 넘어갑니다")


def support_notes(cfg, project: Project) -> list[str]:
    """Version and support line for `hctrl check` / `hctrl status`: only when an opencode work agent sits in a tab
    with an orchestrator (where unattended mode would matter)."""
    ok, text = support_line(project)
    if opencode_major(project) == 2:  # 2.x: shown for every opencode member (basic mode and the bridge), not only unattended tabs
        if any(m.kind == "opencode" for t in cfg.open_tabs for m in t.members):
            return [text]
        return []
    if not any(m.kind == "opencode" for t in cfg.open_tabs if t.orchestrator is not None for m in t.agents):
        return []
    return [("" if ok else "⚠ ") + text]


QUOTA_MSG_RE = re.compile(r"insufficient_quota|exceeded your current quota|Insufficient credits", re.I)


# 2.x error types that are a usage limit no retry changes (2.4.3 bundle, docs/cli-gap-probe.md 2.x 한도): QuotaExceeded maps to
# provider.quota, or to free-limit (FreeUsageLimitError), go-limit (GoUsageLimitError), budget-limit / model-budget-limit
# (BudgetLimitError); a ChatGPT subscription's sharing limit to chatgpt-limit / chatgpt-workspace-limit.
QUOTA_TYPES = frozenset({"provider.quota", "provider.free-limit", "provider.go-limit", "provider.budget-limit",
                         "provider.model-budget-limit", "provider.chatgpt-limit", "provider.chatgpt-workspace-limit"})


def is_quota_error(e: dict) -> bool:
    """An error record no retry changes (measured docs/cli-gap-probe.md 1.2/1.3): a 2.x limit type (QUOTA_TYPES), 1.x/2.x
    status 402, or a quota/credit message. A plain 429 (rate limit) is not one."""
    if e.get("name") in QUOTA_TYPES or e.get("statusCode") == 402:
        return True
    return bool(QUOTA_MSG_RE.search(f"{e.get('message') or ''} {e.get('responseBody') or ''}"))


class _AdapterBase:
    """What 1.x and 2.x share: where hctrl keeps its per-agent files, and how an LLM failure record is read."""
    uses_plugin = True

    @staticmethod
    def dir(project: Project) -> Path:
        return project.secure_dir / "opencode"

    def llm_path(self, project: Project, name: str) -> Path:
        return self.dir(project) / f"{name}-llm.json"

    def llm_status(self, project: Project, name: str, since: float) -> tuple[str, str] | None:
        """('limit'|'auth'|'retry', reason) from the last record newer than `since`, or None. A retryable API error, 429, or
        5xx is 'retry'; 401/403 is 'auth'; 402, 2.x `provider.quota` and a quota/credit message are 'limit' (told, never
        resumed); other non-retryable errors are not for hctrl to resume. An error followed by a turn
        that ended normally (`done`) is over."""
        rec = read_json(self.llm_path(project, name))
        events = rec.get("events") if isinstance(rec, dict) else None
        if not isinstance(events, list):
            return None
        last = [e for e in events if isinstance(e, dict) and e.get("type") in ("error", "interrupted", "stall", "done")
                and e.get("ts", 0) >= since]
        if not last or last[-1].get("type") in ("interrupted", "done"):  # stopped by the user, or it went on
            return None
        e = last[-1]
        code, msg = e.get("statusCode"), str(e.get("message") or e.get("name") or "")
        reason = f"{e.get('name') or 'error'} {code or ''} {msg}".strip()
        if e.get("type") == "stall":  # a loop hctrl's plugin cut; a turn that only thought is think_stall's, not an error
            return ("retry", reason) if e.get("name") == LOOP_STALL else None
        if is_quota_error(e):
            return "limit", reason  # retrying cannot help: the quota / balance is used up
        if code in (401, 403):
            return "auth", reason
        if (e.get("final") and e.get("name") in STALL_ERRORS) or e.get("isRetryable") or (isinstance(code, int) and (code == 429 or code >= 500)):
            return "retry", reason
        return None

    def quota_retry(self, project: Project, name: str, since: float) -> str | None:
        """The quota / credit message while opencode 1.x retries it without end (a `insufficient_quota` 429 is no error there:
        the agent stays `working` and the plugin only records `retry` events with that message), else None. True only while the
        newest record at or after `since` is such a retry: any later error / done / interrupted ends it."""
        rec = read_json(self.llm_path(project, name))
        events = [e for e in (rec.get("events") if isinstance(rec, dict) else None) or []
                  if isinstance(e, dict) and e.get("ts", 0) >= since and e.get("type") in ("retry", "error", "interrupted", "stall", "done")]
        if not events or events[-1].get("type") != "retry":
            return None
        msg = str(events[-1].get("message") or "")
        return msg if QUOTA_MSG_RE.search(msg) else None

    def _newest(self, project: Project, name: str, since: float) -> dict:
        rec = read_json(self.llm_path(project, name))
        events = [e for e in (rec.get("events") if isinstance(rec, dict) else None) or []
                  if isinstance(e, dict) and e.get("ts", 0) >= since]
        return events[-1] if events else {}

    def done_ts(self, project: Project, name: str, since: float) -> float | None:
        """ts of the newest `done` record (a turn that ended normally) at or after `since`."""
        rec = read_json(self.llm_path(project, name))
        events = rec.get("events") if isinstance(rec, dict) else None
        ts = [e.get("ts", 0) for e in events or [] if isinstance(e, dict) and e.get("type") == "done" and e.get("ts", 0) >= since]
        return max(ts) if ts else None

    def own_abort(self, project: Project, name: str, since: float) -> bool:
        """The newest record is a loop hctrl's own plugin cut: the `interrupted` on screen is not the user's."""
        e = self._newest(project, name, since)
        return (e.get("type") == "stall" and e.get("name") == LOOP_STALL) or (e.get("type") == "error" and bool(e.get("loop")))

    def think_stall(self, project: Project, name: str, since: float) -> float | None:
        """ts of the newest record when it says the last turn ended with thinking only (recorded for orchestrators)."""
        e = self._newest(project, name, since)
        return e.get("ts", 0) if e.get("type") == "stall" and e.get("name") == THINK_STALL else None

    def interrupted(self, project: Project, name: str, since: float) -> bool:
        """The newest record at or after `since` says the turn was stopped (the user's Esc: `interrupted`, or an abort)."""
        e = self._newest(project, name, since)
        return bool(e) and (e.get("type") == "interrupted" or "abort" in str(e.get("name") or "").lower())

    def last_error_ts(self, project: Project, name: str, since: float) -> float | None:
        """ts of the newest `error`/`stall` record (see llm_status) at or after `since`: the identity of "this error"."""
        rec = read_json(self.llm_path(project, name))
        events = rec.get("events") if isinstance(rec, dict) else None
        ts = [e.get("ts", 0) for e in events or [] if isinstance(e, dict) and e.get("type") in ("error", "stall") and e.get("ts", 0) >= since]
        return max(ts) if ts else None

    # What an open permission/question dialog looks like on the TUI (1.x and 2.x show the same words).
    # (1.x also has the box that follows "Reject": "Reject permission ... enter confirm  esc cancel")
    REQUEST_RE = re.compile(r"Allow once|Allow always|Permission required|esc dismiss|Reject permission|esc cancel", re.I)
    # The idle prompt's footer (`tab agents  ctrl+p commands`, measured on 1.19.4 and 2.4.3). An open dialog replaces it,
    # and so does a screen that is not the prompt at all: its absence means "cannot tell", never "stale".
    PROMPT_RE = re.compile(r"ctrl\+p")

    def open_request(self, ctx, name: str, screen: str) -> bool | None:
        """Is a permission/question waiting for an answer? True/False, None when that cannot be told."""
        from . import unattended as ua
        if ua.open_hook_question(ctx.project, name):
            return True
        return bool(self.REQUEST_RE.search(screen or ""))

    def at_prompt(self, ctx, name: str, screen: str) -> bool:
        """Is the TUI sitting at its ordinary input prompt (nothing running, nothing asking)? 1.x: the footer is on screen."""
        return bool(self.PROMPT_RE.search(screen or ""))

    def stale_blocked(self, ctx, name: str, screen: str) -> bool:
        """True only when this `blocked` agent is certainly not waiting for anyone: no request is open AND the TUI is at its
        input prompt. herdr keeps `blocked` after the work is over in some cases (a failed run that left no retryable record,
        a request that was never reported as answered): such an agent refuses `herdr agent prompt` but takes typed input.
        Anything uncertain is False (the old behaviour: an approval wait)."""
        return self.open_request(ctx, name, screen) is False and self.at_prompt(ctx, name, screen)

    def llm_blocked(self, ctx, name: str, since: float, screen: str) -> tuple[str, str] | None:
        """herdr reports an LLM failure as `blocked` (the TUI plugin treats `session.error` as blocked; 2.x keeps it until
        the next input). ('auth'|'retry', reason) when this blocked agent has an LLM-error record newer than `since` and
        nothing is waiting for an answer; None otherwise (a real approval wait, or not certain: keep the old behaviour)."""
        hit = self.llm_status(ctx.project, name, since)
        if hit is None or self.open_request(ctx, name, screen) is not False:
            return None
        return hit


# ---------------------------------------------------------------- 1.x adapter
class OpenCodeV1(_AdapterBase):
    major = 1
    # screen (B-0 5): the bottom row animates (`⬝⬝■■ esc interrupt`) and counts down `[retrying in 9s attempt #3]`
    MASK_RE = re.compile(r"esc interrupt|retrying (in \d+s )?attempt|^\s*[⬝■]+\s|^\s*[┃│]?\s*[⠁-⣿]\s")  # `⠦ Thinking` too

    # -- 1. plugin
    def plugin_path(self, project: Project, m) -> Path:
        return self.dir(project) / f"{m.name}-plugin.js"

    def handles(self, ctx, m) -> bool:
        """Is this work agent's plugin installed (written at its start)?"""
        return self.plugin_path(ctx.project, m).exists()

    def orch_can_confirm(self, ctx, o) -> bool:
        return self.orch_plugin_path(ctx.project, o).exists()

    def ready_path(self, project: Project, name: str) -> Path:
        return self.dir(project) / f"{name}-ready"

    def plugin_source(self, ctx, m, tab) -> str:
        """The JS file loaded through OPENCODE_CONFIG. It lives in the private state home (never in the project or
        ~/.config/opencode) and is rewritten at every agent start."""
        p = ctx.project
        hook = [*self_cmd(), "--project", str(p.root), "_oc-hook", m.name]
        # pypath goes IN FRONT of the PYTHONPATH the agent inherited (a guard/sitecustomize there must stay)
        cfg = {"agent": m.name, "hook": hook, "pypath": str(PKG_PARENT), "mode_file": str(p.secure_dir / f"unattended-{tab.name}.json"),
               "window": (tab.orchestrator.kind or "claude") in ("claude", "opencode", "agy"),
               "llm_file": str(self.llm_path(p, m.name)), "ready_file": str(self.ready_path(p, m.name)),
               "log_file": str(self.dir(p) / f"{m.name}-plugin.log")}
        return PLUGIN_JS.replace("__RECORD__", RECORD_JS).replace("__CFG__", json.dumps(cfg, ensure_ascii=False))

    def record_plugin_path(self, project: Project, m) -> Path:
        return self.dir(project) / f"{m.name}-record-plugin.js"  # not plugin_path: that one means "handles requests"

    def write_record_plugin(self, ctx, m) -> Path:
        """A work agent of a tab without an orchestrator: only the record of LLM failures and of the user's stop (hctrl's
        auto-resume reads it). It looks at events and answers nothing."""
        p = ctx.project
        cfg = {"llm_file": str(self.llm_path(p, m.name)), "log_file": str(self.dir(p) / f"{m.name}-plugin.log")}
        path = self.record_plugin_path(p, m)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for old in (self.plugin_path(p, m), self.ready_path(p, m.name)):  # left from a tab that had an orchestrator
            old.unlink(missing_ok=True)
        src = RECORD_PLUGIN_JS.replace("__RECORD__", RECORD_JS).replace("__CFG__", json.dumps(cfg, ensure_ascii=False))
        if not path.exists() or path.read_text() != src:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(src)
            os.replace(tmp, path)
        return path

    def write_plugin(self, ctx, m, tab) -> Path:
        path = self.plugin_path(ctx.project, m)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        src = self.plugin_source(ctx, m, tab)
        if not path.exists() or path.read_text() != src:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(src)
            os.replace(tmp, path)
        try:
            self.ready_path(ctx.project, m.name).unlink()  # a fresh start must show a fresh marker
        except FileNotFoundError:
            pass
        return path

    # -- 2. config keys
    @staticmethod
    def config_entries(plugin: Path) -> dict:
        return {"plugin": [f"file://{plugin}"]}

    # -- 3. confirmation-dialog rules (orchestrator): `hctrl auto on` always asks; every other hctrl command stays
    # as the user's own permission config has it (last matching rule wins; these keys come after the user's)
    # opencode's bash patterns are Wildcard.match: `*` = any characters (also none), `?` = one character, anchored at both ends
    # (a trailing ` *` is optional, so `hctrl auto on *` also matches a bare `hctrl auto on` but not `hctrl auto only`) — no `:*` form
    # as in Claude Code. One prefix per command name: `hctrl auto on ...`. No `*` before `auto`: it matches any text, so
    # `hctrl send x "... auto on ..."` would stop at a dialog. Other shapes (`hctrl --project P auto on`, `hctrl auto --tab X on
    # approve`) are refused by cmd_auto itself (cli.orch_auto_on_form_ok).
    ASK_PATTERNS = ("hctrl auto on *", "herdr_ctl auto on *")

    def orch_plugin_path(self, project: Project, m) -> Path:
        return self.dir(project) / f"{m.name}-plugin.js"

    def orch_entries(self, ctx, m, tab) -> dict:
        """OPENCODE_CONFIG keys for an opencode orchestrator: the guard plugin, the ask rules, and the /hctrl:auto command."""
        p = ctx.project
        block = (m.permission or "") == "auto"  # --auto answers every dialog itself: only the plugin can stop `hctrl auto on`
        cfg = {"block_auto_on": block, "think_stall": True, "ready_file": str(self.ready_path(p, m.name)),
               "llm_file": str(self.llm_path(p, m.name)), "log_file": str(self.dir(p) / f"{m.name}-plugin.log"),
               "guard": [*self_cmd(), "--project", str(p.root), "_oc-guard", m.name, "--major", "1"], "pypath": str(PKG_PARENT),
               "private": [str(p.secure_dir), str(state_home())]}
        path = self.orch_plugin_path(p, m)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        src = ORCH_PLUGIN_JS.replace("__RECORD__", RECORD_JS).replace("__CFG__", json.dumps(cfg))
        if not path.exists() or path.read_text() != src:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(src)
            os.replace(tmp, path)
        try:
            self.ready_path(p, m.name).unlink()
        except FileNotFoundError:
            pass
        return {"plugin": [f"file://{path}"],
                "permission": {"bash": {pat: "ask" for pat in self.ASK_PATTERNS}},
                "command": {"hctrl:auto": {"description": "무인 모드를 켭니다 (hctrl auto on). 인자 예: approve 6h, answer 3h, approve 답변 50회 지시 40회",
                                           "template": AUTO_COMMAND}}}

    # -- 4. opencode request -> common request (and back)
    def to_common(self, kind: str, props: dict, directory: str | None) -> dict | None:
        """The PermissionRequest-shaped payload `unattended.run_hook` judges, or None when this request must
        stay with the user (a kind an orchestrator does not decide)."""
        if kind == "question":
            items = []
            for q in props.get("questions") or []:
                if not isinstance(q, dict):
                    return None
                items.append({"question": q.get("question"), "header": q.get("header"),
                              "multiSelect": bool(q.get("multiple")),
                              "options": [{"label": o.get("label"), "description": o.get("description")}
                                          for o in q.get("options") or [] if isinstance(o, dict)]})
            return {"hook_event_name": "PermissionRequest", "tool_name": "AskUserQuestion",
                    "tool_input": {"questions": items}, "cwd": directory}
        perm = props.get("permission")
        tool = DECIDABLE.get(perm)
        if tool is None:
            return None
        meta = props.get("metadata") if isinstance(props.get("metadata"), dict) else {}
        pats = [x for x in props.get("patterns") or [] if isinstance(x, str)]
        if perm == "bash":
            cmd = meta.get("command") or (pats[0] if pats else None)
            if not isinstance(cmd, str) or not cmd:
                return None
            return {"hook_event_name": "PermissionRequest", "tool_name": tool, "tool_input": {"command": cmd},
                    "cwd": directory}
        path = meta.get("filepath") or meta.get("path") or (pats[0] if pats else None)
        return {"hook_event_name": "PermissionRequest", "tool_name": tool,
                "tool_input": {"file_path": path} if path else {}, "cwd": directory}

    @staticmethod
    def from_decision(kind: str, out: str, props: dict | None = None) -> dict:
        """hctrl's decision (the claude-shaped JSON run_hook prints, "" = the user decides) -> what the plugin sends."""
        if not out:
            return {}
        try:
            dec = json.loads(out)["hookSpecificOutput"]["decision"]
        except (ValueError, KeyError, TypeError):
            return {}
        allow = dec.get("behavior") == "allow"
        if kind == "permission":
            return {"reply": "once" if allow else "reject"}  # never "always"
        if not allow:
            return {"reject": True}
        ans = (dec.get("updatedInput") or {}).get("answers") or {}
        qs = (dec.get("updatedInput") or {}).get("questions") or []
        try:
            return {"answers": [[p for p in str(ans[q["question"]]).split(", ") if p] for q in qs]}
        except (KeyError, TypeError):
            return {}


# ---------------------------------------------------------------- 2.x adapter
class OpenCodeV2(_AdapterBase):
    """opencode 2.x (measured on 2.4.3, docs/opencode2-probe.md). No plugin: the project's bridge (oc2bridge.py) reads the
    service's event stream, asks `hctrl _oc-hook <agent>` for a decision (the same common path as 1.x: this adapter
    translates) and answers over the service's REST API. Requests of a session that is not a work agent's are left
    to the user."""
    major = 2
    uses_plugin = False
    # the TUI's own animation (measured live on 2.4.3): a braille spinner at the line start (`⠙ Thinking…`, `⠏ <tool command>`),
    # the bottom row `⬝⬝⬝⬝⬝⬝⬝⬝ esc interrupt   11.2K (5%) · $0.01` (token count and cost keep changing while it works)
    MASK_RE = re.compile(r"esc interrupt|^\s*[┃│]?\s*[⠁-⣿]\s|^\s*[⬝■]+\s|retrying|ctrl\+b to move")
    TOOLS = {"shell": ("Bash", "command"), "edit": ("Edit", "file_path")}  # 2.x action -> claude tool, input key

    def handles(self, ctx, m) -> bool:
        """The bridge takes this agent's requests once the agent has a session of its own."""
        from .up import load_sessions
        return m.name in load_sessions(ctx.project)

    def orch_can_confirm(self, ctx, o) -> bool:
        """The orchestrator's session carries the `hctrl auto on` ask rules (P1 writes them when it starts or continues)."""
        from .up import load_sessions
        return o.name in load_sessions(ctx.project)

    def open_request(self, ctx, name: str, screen: str) -> bool | None:
        """The service knows exactly: the session's open permission and form lists (measured: both empty after an LLM
        failure). None when the service or the session is not reachable."""
        from . import oc2
        from . import unattended as ua
        from .up import load_sessions
        if ua.open_hook_question(ctx.project, name):
            return True
        rec = load_sessions(ctx.project).get(name)
        svc = oc2.current_service() if rec else None
        if svc is None:
            return None
        try:
            for path in ("permission", "form"):
                res = svc.request("GET", f"/api/session/{rec['id']}/{path}")
                items = res.get("data") if isinstance(res, dict) else None
                if not isinstance(items, list):
                    return None
                if items:
                    return True
        except oc2.OcError:
            return None
        return False

    def at_prompt(self, ctx, name: str, screen: str) -> bool:
        """The service knows whether the session is running: `time.busy` is set when a run starts and `time.idle` when it
        ends (measured on 2.4.3: busy > idle while running, idle >= busy after a run, however it ended)."""
        data = self._session(ctx, name)
        t = data.get("time") if isinstance(data, dict) else None
        if not isinstance(t, dict):
            return False
        busy, idle = t.get("busy"), t.get("idle")
        return isinstance(idle, (int, float)) and (busy is None or (isinstance(busy, (int, float)) and idle >= busy))

    def _session(self, ctx, name: str) -> dict | None:
        from . import oc2
        from .up import load_sessions
        rec = load_sessions(ctx.project).get(name)
        svc = oc2.current_service() if rec else None
        try:
            data = svc.request("GET", f"/api/session/{rec['id']}").get("data") if svc else None
        except oc2.OcError:
            return None
        return data if isinstance(data, dict) else None

    def llm_blocked(self, ctx, name: str, since: float, screen: str) -> tuple[str, str] | None:
        """Besides the common rule: the session's own `outcome` says its last run failed (measured: `failed` after an LLM
        error, `succeeded` after a normal turn)."""
        hit = super().llm_blocked(ctx, name, since, screen)
        if hit is None:
            return None
        data = self._session(ctx, name)
        return hit if data and data.get("outcome") == "failed" else None

    def to_common(self, kind: str, props: dict, directory: str | None) -> dict | None:
        """The PermissionRequest-shaped payload `unattended.run_hook` judges, or None when this request must stay with
        the user (an action the orchestrator does not decide, a form that is not a question, free-text fields)."""
        if kind == "question":
            if (props.get("metadata") or {}).get("kind") != "question":
                return None
            items = []
            for f in props.get("fields") or []:
                if not isinstance(f, dict) or not isinstance(f.get("options"), list):
                    return None
                items.append({"question": f.get("description") or f.get("title"), "header": f.get("title"),
                              "multiSelect": f.get("type") == "multiselect",
                              "options": [{"label": o.get("label") or o.get("value"), "description": o.get("description")}
                                          for o in f["options"] if isinstance(o, dict)]})
            if not items:
                return None
            return {"hook_event_name": "PermissionRequest", "tool_name": "AskUserQuestion",
                    "tool_input": {"questions": items}, "cwd": directory,
                    **({"request_id": props.get("id")} if props.get("hctrl_relay") else {})}
        action = props.get("action")
        tool = self.TOOLS.get(action)
        res = props.get("resources")
        one = isinstance(res, list) and len(res) == 1 and isinstance(res[0], str) and bool(res[0])
        common = {"hook_event_name": "PermissionRequest", "cwd": directory}
        if not props.get("hctrl_relay"):  # nobody but the orchestrator to ask: only what it may decide
            if tool is None or not one:
                return None
            return {**common, "tool_name": tool[0], "tool_input": {tool[1]: res[0]}}
        common["request_id"] = props.get("id")
        texts = [r for r in res if isinstance(r, str) and r] if isinstance(res, list) else []
        command = props.get("hctrl_command")
        if action == "shell":
            shown = command or "\n".join(texts)
            if not shown:
                return None
            return {**common, "tool_name": "Bash", "tool_input": {"command": shown}, **({} if one else {"user_only": True})}
        if tool and one:
            return {**common, "tool_name": tool[0], "tool_input": {tool[1]: res[0]}}
        if not isinstance(action, str) or not action:
            return None
        return {**common, "tool_name": action, "tool_input": {"resources": texts}, "user_only": True}

    @staticmethod
    def from_decision(kind: str, out: str, props: dict | None = None) -> dict:
        """hctrl's decision (the claude-shaped JSON run_hook prints, "" = the user decides) -> what the bridge sends:
        {"decision": "once"|"reject"[, "message"]} for a permission, {"answer": {key: value|[values]}} or
        {"cancel": True} for a question form. "always" is never produced."""
        if not out:
            return {}
        try:
            dec = json.loads(out)["hookSpecificOutput"]["decision"]
        except (ValueError, KeyError, TypeError):
            return {}
        allow = dec.get("behavior") == "allow"
        if kind == "permission":
            res = {"decision": "once" if allow else "reject"}
            if not allow and dec.get("message"):
                res["message"] = str(dec["message"])[:500]  # the model reads it as the tool's error
            return res
        if not allow:
            return {"cancel": True}
        ans = (dec.get("updatedInput") or {}).get("answers") or {}
        qs = (dec.get("updatedInput") or {}).get("questions") or []
        fields = (props or {}).get("fields") or []
        if len(qs) != len(fields):
            return {}
        answer = {}
        try:
            for q, f in zip(qs, fields):
                labels = {o.get("label"): o.get("value") for o in f.get("options") or [] if isinstance(o, dict)}
                val = str(ans[q["question"]])
                if f.get("type") == "multiselect":
                    answer[f["key"]] = [labels.get(p, p) for p in val.split(", ") if p]
                else:
                    answer[f["key"]] = labels.get(val, val)
        except (KeyError, TypeError):
            return {}
        return {"answer": answer}


ADAPTERS = {1: OpenCodeV1, 2: OpenCodeV2}


def llm_blocked_now(ctx, name: str, since: float) -> tuple[str, str] | None:
    """('auth'|'retry', reason) when the opencode agent `name` is `blocked` only because of an LLM error newer than
    `since` (see `_AdapterBase.llm_blocked`), else None. Reads the agent's screen; the caller checked it is blocked."""
    from .herdr import HerdrError
    m = ctx.cfg.member(name)
    rec = ctx.state.member(name) or {}
    ad = adapter_for(ctx.project) if m is not None and m.kind == "opencode" else None
    if ad is None or not rec.get("pane_id"):
        return None
    try:
        screen = ctx.h.pane_read(rec["pane_id"], lines=80, source="visible")
    except HerdrError:
        return None
    return ad.llm_blocked(ctx, name, since, screen)


def stale_blocked_now(ctx, name: str) -> bool:
    """True when the opencode agent `name` (blocked as herdr sees it) is certainly waiting for nobody (see
    `_AdapterBase.stale_blocked`). One sample; the caller decides how long it must hold. False for anything else,
    including claude agents and every case that cannot be told."""
    from .herdr import HerdrError
    m = ctx.cfg.member(name)
    rec = ctx.state.member(name) or {}
    ad = adapter_for(ctx.project) if m is not None and m.kind == "opencode" else None
    if ad is None or not rec.get("pane_id"):
        return False
    try:
        screen = ctx.h.pane_read(rec["pane_id"], lines=80, source="visible")
    except HerdrError:
        return False
    return ad.stale_blocked(ctx, name, screen)


def unattended_capable(ctx, m) -> bool:
    """Can this work agent's questions/approvals be handled by hctrl? claude (hook), or opencode whose version has an
    adapter and whose plugin is installed for this start."""
    if m is None or m.type != "agent":
        return False
    if m.kind in ("claude", "agy"):  # agy: the hc tab answers its dialogs through the screen (agyresp)
        return True
    if m.kind == "opencode":
        ad = adapter_for(ctx.project)
        return ad is not None and ad.handles(ctx, m)
    return False


# ---------------------------------------------------------------- the hook entry (hctrl _oc-hook <agent>)
def handle_hook(ctx, agent: str, text: str) -> str:
    """stdin of `_oc-hook`: {"kind": "permission"|"question", "properties": {...}, "directory": "..."}.
    Returns the JSON the plugin acts on ("{}" = leave it to the user). Never raises."""
    from . import unattended as ua
    try:
        data = json.loads(text)
        kind = data["kind"]
        if kind == "handled":  # answered on screen: the plugin stopped the process that was waiting
            _handled(ctx, agent, str((data.get("properties") or {}).get("id") or ""))
            return "{}"
        if kind not in ("permission", "question"):
            return "{}"
        ad = adapter_for(ctx.project)
        if ad is None:
            return "{}"
        common = ad.to_common(kind, data.get("properties") or {}, data.get("directory"))
        if common is None:
            m = ctx.cfg.member(agent)
            tab = ctx.cfg.tab(m.tab) if m else None
            if tab is not None and ua.effective_mode(ctx, tab) == "approve":
                perm = (data.get("properties") or {}).get("permission")
                ua.audit(ctx.project, "escalated", {"agent": agent, "tab": tab.name, "tool_name": perm},
                         reason=f"opencode 권한 종류 '{perm}'은 사용자가 처리합니다")
            return "{}"
        common["oc_request"] = (data.get("properties") or {}).get("id")
        out = ua.run_hook(ctx, agent, json.dumps(common), kinds=("opencode",))
        return json.dumps(ad.from_decision(kind, out, data.get("properties") or {}), ensure_ascii=False)
    except Exception:  # noqa: BLE001 - any doubt: the user's dialog stays
        return "{}"


def _handled(ctx, agent: str, request: str) -> None:
    """Close the request a dialog of `agent` had (1.x): nothing waits for its answer any more."""
    from . import relay
    from . import unattended as ua

    def close(c):
        if c.get("status") != "pending":
            return False
        c.update(status="expired", closed_reason=relay.handled_reason(agent))
    for q in ua.all_questions(ctx.project):
        if request and q["agent"] == agent and q.get("oc_request") == request and q["status"] == "pending":
            cur = ua.update(ctx.project, q["id"], close)
            if cur:
                ua.audit(ctx.project, "handled_on_screen", cur, via="opencode")


AUTO_COMMAND = """사용자가 `/hctrl:auto`를 직접 실행했습니다. 무인 모드를 켜는 일만 합니다. 인자: $ARGUMENTS

1. 필요한 값을 정합니다.
   - 모드: `answer`(작업 agent의 질문에만 대신 답) 또는 `approve`(질문과 권한 승인 모두).
   - 끝나는 기준은 하나만: 시간(`--for 1h`, 최대 24h) 또는 횟수(`--answers N --steps N`, 답변 N회·지시 N회).
   - 인자에 모드와 기준이 모두 있으면 묻지 않고 2단계로 갑니다. 예: `approve 6h` → `hctrl auto on approve --for 6h`,
     `answer 답변 50회 지시 40회` → `hctrl auto on answer --answers 50 --steps 40`.
   - 일부만 있거나 인자가 없으면 모자란 것만 묻습니다. `question` 도구가 있으면 그것으로 한 번(질문 2개)에 묻고, 없으면 질문 문장으로 묻고
     답을 기다립니다. 모드: answer / approve. 끝나는 기준: 1시간(추천) / 3시간 / 6시간 / 직접 입력(시간, 예 90m·12h, 또는 "답변 N회, 지시 N회").
2. `hctrl auto on <모드> (--for <시간> | --answers N --steps N)`를 **한 번만** bash로 실행합니다.
   실행 전에 "확인창이 뜹니다. 화면에서 허용해 주세요"라고 알립니다. 확인창은 hctrl이 아니라 사용자가 처리합니다.
   거절되거나 오류가 나면 다시 시도하지 말고 그대로 보고합니다. 오류가 "권한이 auto" 때문이라면 이 창에서는 켤 수 없습니다.
   사용자에게 "UI의 탭 화면 [무인 모드 켜기]나 터미널의 `hctrl auto on …`으로 켜세요"라고 안내하고 끝냅니다 (다른 경로로 우회하지 않습니다).
3. `hctrl auto`를 실행해 결과(모드, 남은 시간이나 예산, 폭주 감지)를 짧게 보고합니다.
4. 이 명령에서는 그 밖의 명령을 실행하지 않습니다.
"""

# ------------------------------------------------------------------ the plugin
# Shared by the 1.x plugins: <name>-llm.json. `done` = a turn ended normally (the orchestrator resume counts from 0 again);
# the readers of failures skip it, and it is never written for a turn that had an error or was stopped. An Esc while opencode waits to retry leaves no session.error and no
# `interrupted` on screen (docs/opencode-stall-probe.md 4): a retry, then idle, with the last answer neither finished
# nor failed, is that stop.
RECORD_JS = r'''function record(rec) {  // what an LLM failure or the user's stop looked like (hctrl's auto-resume reads it)
  try {
    const cur = readJSON(CFG.llm_file) || { events: [] };
    cur.events = [...(cur.events || []), { ts: Date.now() / 1000, ...rec }].slice(-20);
    const tmp = CFG.llm_file + ".tmp";
    fs.writeFileSync(tmp, JSON.stringify(cur));
    fs.renameSync(tmp, CFG.llm_file);
  } catch (e) { log("record failed: " + e); }
}

const retried = new Set();  // sessions that waited to retry in the running turn
const answers = new Map();  // session -> its newest assistant message
const kinds = new Map();    // message -> what it holds: reasoning, text, tool
const loops = new Map();    // session -> answers in a row that ended `unknown` without a tool call
const counted = new Set();  // those already counted (message.updated comes more than once)
const thought = new Set();  // answers already recorded as thinking only
const errored = new Set();  // sessions whose running turn reported an error (until the next turn)
const finished = new Set(); // answers already recorded as done
const cut = new Map();      // session this plugin aborted -> "aborting", then "idle" (until its next turn)
const children = new Set(); // sub-agent sessions: their end is not the end of the agent's turn
const ctxErrs = new Map();  // session -> ContextOverflowError session.errors in a row without a normal answer in between
const ctxFinal = new Set(); // compaction answers already recorded as the end of a conversation
const LOOP_MAX = 3;
const CTX_MAX = (CFG && CFG.ctx_loop_max) || 5;
let client = null;

// opencode 1.x takes a stream that ended without finish_reason for a finished step and asks again, without end
// (docs/opencode-stall-probe.md 3): after LOOP_MAX of those the turn is aborted, and written down first.
function cutLoop(sid) {
  loops.delete(sid);
  retried.delete(sid);
  if (!client) return;
  if (!children.has(sid)) record({ type: "stall", name: "unknown-finish", message: "finish=unknown " + LOOP_MAX + "회 반복" });
  abortTurn(sid);
}

// opencode compacts and retries an overflowing request without end when even the compacted conversation does not fit
// (a limit below the system prompt, measured): after CTX_MAX errors in a row the turn is aborted and the end is written down
// as a final marker (hctrl restarts the agent in a new conversation, ctxlimit.py).
function cutContext(sid, message) {
  ctxErrs.delete(sid);
  retried.delete(sid);
  if (!client) return;
  record({ type: "error", name: "ContextOverflowError", final: true, loop: true, message: message });
  abortTurn(sid);
}

function abortTurn(sid) {
  cut.set(sid, "aborting");
  const failed = (e) => { cut.delete(sid); log("abort failed: " + e); };  // a later abort is the user's again
  try {
    Promise.resolve(client.session.abort({ path: { id: sid } })).then((r) => { if (r && r.error) failed(JSON.stringify(r.error)); }, failed);
  } catch (e) { failed(e); }
}

function observe(t, p) {
  const sid = p.sessionID || (p.info && p.info.sessionID) || (p.part && p.part.sessionID);
  if ((t === "session.created" || t === "session.updated") && p.info && p.info.parentID) children.add(p.info.id);
  else if (t === "message.part.updated" && p.part) {
    const k = p.part.type;
    if (k === "reasoning" || k === "tool" || (k === "text" && String(p.part.text || "").trim())) {
      if (!kinds.has(p.part.messageID)) kinds.set(p.part.messageID, new Set());
      kinds.get(p.part.messageID).add(k);
      if (kinds.size > 50) kinds.delete(kinds.keys().next().value);
    }
  } else if (t === "message.updated" && p.info && p.info.role === "assistant") {
    const m = p.info;
    answers.set(sid, m);
    if ((m.mode === "compaction" || m.summary) && m.error && m.error.name === "ContextOverflowError") {
      if (!ctxFinal.has(m.id) && !children.has(sid)) {  // the summary itself did not fit: the conversation cannot go on
        ctxFinal.add(m.id);
        if (ctxFinal.size > 50) ctxFinal.delete(ctxFinal.values().next().value);
        record({ type: "error", name: "ContextOverflowError", final: true, compaction: true,
                 message: m.error.data && m.error.data.message });
      }
    } else if (!m.summary && !m.error && m.finish && m.finish !== "unknown" && m.finish !== "error") ctxErrs.delete(sid);
    if (m.finish === "unknown" && !counted.has(m.id)) {
      counted.add(m.id);
      const tool = kinds.has(m.id) && kinds.get(m.id).has("tool");
      loops.set(sid, tool ? 0 : (loops.get(sid) || 0) + 1);
      if (loops.get(sid) >= LOOP_MAX) cutLoop(sid);
    } else if (m.finish && m.finish !== "unknown") loops.delete(sid);
  } else if (t === "session.status" && p.status && p.status.type === "busy") {
    if (cut.get(sid) === "idle") cut.delete(sid);
    errored.delete(sid);
  } else if (t === "session.status" && p.status && p.status.type === "retry") {
    retried.add(sid);
    record({ type: "retry", attempt: p.status.attempt, message: p.status.message });
  } else if (t === "session.error") {
    retried.delete(sid);
    errored.add(sid);  // the newest answer may be an earlier, finished one: this turn is not done
    if (cut.has(sid) && p.error && p.error.name === "MessageAbortedError") return;  // our own abort, not the user's Esc
    if (p.error) record({ type: "error", name: p.error.name, message: p.error.data && p.error.data.message,
                          statusCode: p.error.data && p.error.data.statusCode, isRetryable: p.error.data && p.error.data.isRetryable });
    if (p.error && p.error.name === "ContextOverflowError" && !children.has(sid)) {
      const n = (ctxErrs.get(sid) || 0) + 1;
      ctxErrs.set(sid, n);
      if (n >= CTX_MAX) cutContext(sid, p.error.data && p.error.data.message);
    }
  } else if (t === "session.idle" || (t === "session.status" && p.status && p.status.type === "idle")) {
    const m = answers.get(sid);
    loops.delete(sid);
    if (cut.has(sid)) cut.set(sid, "idle");
    if (retried.delete(sid) && m && !m.finish && !m.error) record({ type: "interrupted" });
    const k = m && kinds.get(m.id);
    const onlyThought = !!m && (m.finish === "stop" || m.finish === "length") && !!k && k.has("reasoning") && !k.has("text") && !k.has("tool");
    if (CFG.think_stall && !children.has(sid) && onlyThought && !m.error && !m.summary && !thought.has(m.id)) {
      thought.add(m.id);  // idle is announced twice
      record({ type: "stall", name: "reasoning-only", message: "생각만 하고 답 없이 끝남" });
    }
    if (!children.has(sid) && m && m.finish && m.finish !== "unknown" && m.finish !== "error" && !m.error && !m.summary
        && !onlyThought && !errored.has(sid) && !cut.has(sid) && !finished.has(m.id)) {
      finished.add(m.id);
      ctxErrs.delete(sid);
      record({ type: "done" });
    }
  }
}'''

RECORD_PLUGIN_JS = r'''// generated by hctrl (opencode 1.x: records only, answers nothing). Rewritten at every agent start: do not edit.
import fs from "node:fs";
const CFG = __CFG__;
const log = (m) => { try { fs.appendFileSync(CFG.log_file, new Date().toISOString() + " " + m + "\n"); } catch {} };
const readJSON = (p) => { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return null; } };

__RECORD__

export default {
  id: "hctrl.record",
  server: async (input) => {
    client = input && input.client;
    return {
      event: async ({ event }) => {
        try { observe(event && event.type, (event && event.properties) || {}); } catch (e) { log("event failed: " + e); }
      },
    };
  },
};
'''

PLUGIN_JS = r'''// generated by hctrl (unattended mode, opencode 1.x adapter). Rewritten at every agent start: do not edit.
import fs from "node:fs";
const CFG = __CFG__;

const log = (m) => { try { fs.appendFileSync(CFG.log_file, new Date().toISOString() + " " + m + "\n"); } catch {} };
const readJSON = (p) => { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return null; } };
const modeOn = () => { const m = readJSON(CFG.mode_file); return !!m && (m.mode === "questions" || m.mode === "approve"); };

__RECORD__

export default {
  id: "hctrl.unattended",
  server: async (input) => {
    try { fs.writeFileSync(CFG.ready_file, String(Date.now() / 1000)); } catch {}
    client = input.client;
    const waiting = new Map();  // request id -> the hctrl process that is deciding it

    async function decide(kind, props) {
      const id = props.id;
      let proc;
      try {
        proc = Bun.spawn(CFG.hook, { stdin: new Blob([JSON.stringify({ kind, properties: props, directory: input.directory })]),
                                      stdout: "pipe", stderr: "ignore",
                                      env: { ...process.env, PYTHONPATH: CFG.pypath + (process.env.PYTHONPATH ? ":" + process.env.PYTHONPATH : "") } });
        waiting.set(id, proc);
        const out = (await new Response(proc.stdout).text()).trim();
        await proc.exited;
        if (!waiting.has(id)) return;      // a person answered first (killed below)
        waiting.delete(id);
        const r = out ? JSON.parse(out) : {};
        if (kind === "permission" && (r.reply === "once" || r.reply === "reject")) {  // "always" is never sent
          const res = await input.client.postSessionIdPermissionsPermissionId({
            path: { id: props.sessionID, permissionID: id }, body: { response: r.reply } });
          if (res && res.error) log("permission reply: " + JSON.stringify(res.error).slice(0, 200));  // NotFound: handled on screen
        } else if (kind === "question" && Array.isArray(r.answers)) {
          const res = await input.client._client.post({ url: "/question/{requestID}/reply", path: { requestID: id }, body: { answers: r.answers } });
          if (res && res.error) log("question reply: " + JSON.stringify(res.error).slice(0, 200));
        } else if (kind === "question" && r.reject) {
          const res = await input.client._client.post({ url: "/question/{requestID}/reject", path: { requestID: id } });
          if (res && res.error) log("question reject: " + JSON.stringify(res.error).slice(0, 200));
        }
      } catch (e) {
        log(kind + " failed: " + e);          // never stop opencode: the dialog simply stays for the user
      } finally {
        waiting.delete(id);
        try { if (proc && proc.exitCode === null) proc.kill(); } catch {}
      }
    }

    function cancel(id) {  // answered on screen (or by anyone else): stop waiting
      const p = waiting.get(id);
      if (!p) return;
      waiting.delete(id);
      try { p.kill(); } catch {}
      if (CFG.window) Bun.spawn(CFG.hook, { stdin: new Blob([JSON.stringify({ kind: "handled", properties: { id } })]), stdout: "ignore", stderr: "ignore",
        env: { ...process.env, PYTHONPATH: CFG.pypath + (process.env.PYTHONPATH ? ":" + process.env.PYTHONPATH : "") } });
    }

    return {
      event: async ({ event }) => {
        try {
          const t = event && event.type, p = (event && event.properties) || {};
          if (t === "permission.asked" && (CFG.window || modeOn())) void decide("permission", p);
          else if (t === "question.asked" && (CFG.window || modeOn())) void decide("question", p);
          else if (t === "permission.replied" || t === "question.replied" || t === "question.rejected") cancel(p.requestID);
          else observe(t, p);
        } catch (e) { log("event failed: " + e); }
      },
    };
  },
};
'''


# the orchestrator's plugin (1.x): it answers no questions, it only keeps `hctrl auto on` behind the user.
# A model cannot run /hctrl:auto by itself (opencode has no tool for commands), but oh-my-openagent's `skill` tool
# tries: any non-bash tool call naming hctrl:auto is refused. For bash: the confirmation dialog comes from the ask
# patterns `hctrl auto on *` / `herdr_ctl auto on *` (command fragments starting exactly with `hctrl ` or `herdr_ctl `; every other
# shape, e.g. `--project P` before auto or options between auto and on, is refused by the CLI itself, and by this plugin).
# Whatever else would run `auto on` (/usr/bin/hctrl, python3 -m herdr_ctl.cli, env X=1 hctrl, sh -c "…") would not match
# them, and with a permissive bash default would run without any dialog, so the plugin refuses those under every
# permission. Under --auto (every dialog answered by opencode itself) all forms are refused. `hctrl auto`,
# `hctrl auto off` and a mere mention inside quotes (echo, grep …) are fine.
ORCH_PLUGIN_JS = r'''// generated by hctrl (unattended mode, opencode 1.x adapter, orchestrator). Rewritten at every start: do not edit.
import fs from "node:fs";
import { spawnSync } from "node:child_process";
const CFG = __CFG__;
const log = (m) => { try { fs.appendFileSync(CFG.log_file, new Date().toISOString() + " " + m + "\n"); } catch {} };
const readJSON = (p) => { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return null; } };

__RECORD__

const AUTO_ON = /(^|[\s\/])(hctrl|herdr_ctl(?:\.cli)?)\s+(\S+\s+)*auto\s+on\b/;   // an invocation
const AUTO_ON_QUOTED = /(^|[\s\/(`])(hctrl|herdr_ctl(?:\.cli)?)\s+(\S+\s+)*auto\s+on\b/;  // inside quotes, `$(` and ` start a command
const INTERP = new Set(["sh", "bash", "zsh", "dash", "ksh", "fish", "eval", "source", ".", "xargs", "exec", "python", "python3",
  "node", "bun", "perl", "ruby", "php", "lua", "env", "nohup", "time", "command", "builtin", "sudo", "su", "timeout", "watch"]);
const ASK_FORM = /^(hctrl|herdr_ctl)\s+auto\s+on\b/;  // the shapes the ask patterns cover (= cli.orch_auto_on_form_ok)
const MENTION_OK = new Set(["hctrl", "herdr_ctl", "echo", "printf", "grep", "egrep", "fgrep", "rg", "cat", "less", "head", "tail", "man", "which", "type", "ls", "diff", "wc"]);

// split into command fragments: at unquoted ; & | newline ( ) ` and $( ; keep what was quoted apart from the rest
function fragments(cmd) {
  const out = [];
  let raw = "", bare = "", quoted = "", q = null, subst = false;
  const flush = (cut = "") => { if (raw.trim()) out.push({ raw: raw.trim(), bare: bare.trim(), quoted, subst, cut }); raw = bare = quoted = ""; subst = false; };
  for (let i = 0; i < cmd.length; i++) {
    const c = cmd[i];
    if (q === "'") { if (c === "'") { q = null; raw += c; bare += '""'; } else { raw += c; quoted += c; } continue; }
    if (q === '"') {
      if (c === "\\") { raw += c + (cmd[i + 1] || ""); quoted += cmd[i + 1] || ""; i++; continue; }
      if (c === '"') { q = null; raw += c; bare += '""'; continue; }
      if (c === "`" || (c === "$" && cmd[i + 1] === "(")) subst = true;   // runs inside double quotes
      raw += c; quoted += c; continue;
    }
    if (c === "\\") { raw += c + (cmd[i + 1] || ""); bare += c + (cmd[i + 1] || ""); i++; continue; }
    if (c === "'" || c === '"') { q = c; raw += c; continue; }
    if (c === "$" && cmd[i + 1] === "(") { flush("$("); i++; continue; }
    if (";&|\n()`".includes(c)) { flush(c); continue; }
    raw += c; bare += c;
  }
  flush();
  return out;
}
function word(f) {   // the command word: first token that is not VAR=value, without its directory
  for (const t of f.bare.split(/\s+/)) { if (!t || /^[A-Za-z_][A-Za-z0-9_]*=/.test(t)) continue; return t.replace(/^.*\//, ""); }
  return "";
}
// "ok" | "ask" (only the dialog form: allowed) | "refuse" (a form the dialog does not cover)
// the words of a fragment as the shell would pass them, and whether each still has something to expand
function words(raw) {
  const out = [];
  let v = null, x = false, q = null;
  const add = (c) => { v = (v || "") + c; };
  const end = () => { if (v !== null) out.push({ v, x }); v = null; x = false; };
  for (let i = 0; i < raw.length; i++) {
    const c = raw[i];
    if (q === "'") { if (c === "'") q = null; else add(c); continue; }
    if (c === "\\") { if (raw[i + 1] !== "\n") add(raw[i + 1] || ""); i++; continue; }
    if (q === '"') { if (c === '"') q = null; else { if (c === "$" || c === "`") x = true; add(c); } continue; }
    if (c === "'" || c === '"') { q = c; add(""); continue; }
    if (/\s/.test(c)) { end(); continue; }
    if ("$*?[{".includes(c)) x = true;
    add(c);
  }
  end();
  return out;
}
// an hctrl whose first words are written so that the ask patterns, which read the text, cannot see `auto on`
function disguised(cmd, frags, depth) {
  const interp = frags.some((f) => INTERP.has(word(f)));
  return frags.some((f) => {
    const w = words(f.raw);
    let i = 0;
    while (i < w.length && /^[A-Za-z_][A-Za-z0-9_]*=/.test(w[i].v)) i++;
    const head = w[i];
    if (interp && depth < 3 && w.some((a) => /\s/.test(a.v) && /hctrl|herdr_ctl/.test(a.v) && classify(a.v, depth + 1) !== "ok")) return true;
    if (head && INTERP.has(head.v.replace(/^.*\//, ""))) {
      const at = w.findIndex((a, n) => n > i && /(^|\/)(hctrl|herdr_ctl)$/.test(a.v));
      if (at < 0) return false;
      i = at;
    }
    if (!w[i]) return false;
    const a = w[i + 1], b = w[i + 2];
    if (w[i].x && a && b && a.v === "auto" && b.v === "on") return true;
    if (!/(^|\/)(hctrl|herdr_ctl)$/.test(w[i].v)) return false;
    if (a && a.x) return true;
    if ((f.cut === "$(" || f.cut === "`") && w.length - i < 3 && (!a || a.v === "auto")) return true;
    if (!a || a.v !== "auto" || !b) return false;
    // not the literal spelling: fine only if the checks below see it (and it is not one the patterns seem to cover)
    return b.x || (b.v === "on" && !/^(hctrl|herdr_ctl) auto on(\s|$)/.test(f.raw)
      && (!AUTO_ON.test(f.bare) || /^(hctrl|herdr_ctl)\s/.test(f.raw)));
  });
}
function classify(cmd, depth = 0) {
  const frags = fragments(cmd);
  if (disguised(cmd, frags, depth)) return "refuse";
  if (!/auto\s*on/.test(cmd)) return "ok";
  const dynamic = frags.some((f) => INTERP.has(word(f)) && /auto\s+on/.test(cmd));
  let res = "ok";
  for (const f of frags) {
    const direct = AUTO_ON.test(f.bare);
    const mention = !direct && AUTO_ON_QUOTED.test(" " + f.quoted);
    if (direct) {
      const askForm = /^(hctrl|herdr_ctl)\s/.test(f.raw) && ASK_FORM.test(f.bare);
      if (!askForm) return "refuse";
      res = "ask";
    } else if (mention) {
      if (!(MENTION_OK.has(word(f)) && !f.subst && !dynamic)) return "refuse";   // sh -c "…", env -S "…", echo "…" | sh
    }
  }
  return res;
}

// what is worth asking hctrl about: a `_…` word, hctrl's private state, the caller's ids
const GUARDED = /(^|[\s"'=.\\\/])_[a-z]|oc-tui|HERDR_PANE_ID|OPENCODE_SESSION_ID|\.herdr-flow/;
// this process's word is what the window takes: no tool of the model may speak for it (hctrl reads the command)
function guard(tool, args) {
  if (!["bash", "edit", "write", "patch", "apply_patch", "multiedit"].includes(tool)) return;
  const text = JSON.stringify(args);
  if (!GUARDED.test(text) && !CFG.private.some((p) => text.includes(p))) return;
  let out = null;
  try {
    const env = { ...process.env, PYTHONPATH: CFG.pypath + (process.env.PYTHONPATH ? ":" + process.env.PYTHONPATH : "") };
    const p = spawnSync(CFG.guard[0], CFG.guard.slice(1), { env, input: JSON.stringify({ tool, args }), timeout: 15000, encoding: "utf8" });
    if (p.status === 0) out = JSON.parse(p.stdout.trim().split("\n").pop());
  } catch (e) { log("guard failed: " + e); }
  if (!out && /_oc-|oc-tui/.test(text)) out = { refuse: "hctrl: 확인하지 못해 거절합니다 (hctrl 내부 상태)" };
  if (out && out.refuse) { log("blocked " + tool + " by guard"); throw new Error(out.refuse); }
}

export default {
  id: "hctrl.orchestrator",
  server: async (input) => {
    client = input && input.client;
    try { fs.writeFileSync(CFG.ready_file, String(Date.now() / 1000)); } catch {}
    return {
      event: async ({ event }) => {
        try {
          observe(event && event.type, (event && event.properties) || {});  // records only: nothing else is done with events
        } catch (e) { log("event failed: " + e); }
      },
      "tool.execute.before": async (input, output) => {
        guard(input.tool, (output && output.args) || {});
        const args = JSON.stringify((output && output.args) || {});
        if (input.tool !== "bash" && /hctrl:auto/.test(args)) {
          log("blocked " + input.tool + " naming hctrl:auto");
          throw new Error("hctrl: /hctrl:auto is a command only the user can run (typed in this window)");
        }
        if (input.tool === "bash") {
          const cmd = String((output.args || {}).command || "");
          const v = classify(cmd);
          if (v === "ask" && CFG.block_auto_on) {
            log("blocked bash (--auto): " + cmd);
            throw new Error("hctrl: this orchestrator runs with --auto, so `hctrl auto on` cannot be confirmed here. "
              + "Ask the user to turn it on in the UI tab screen or in a terminal.");
          }
          if (v === "refuse") {
            log("blocked bash: " + cmd);
            throw new Error("hctrl: 무인 모드는 hctrl auto on …(확인창) 형태로만 켤 수 있습니다");
          }
        }
      },
    };
  },
};
'''
