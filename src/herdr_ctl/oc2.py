"""opencode 2.x, basic mode (measured on 2.4.3, docs/opencode2-probe.md A3·A5·E).

2.x runs every TUI against one shared background service (fixed port, `opencode service ...`). The per-agent
`OPENCODE_CONFIG` of 1.x never reaches that service, and the TUI refuses `-m` / `--agent`. So hctrl creates the agent's
conversation itself through the service's HTTP API before it starts the TUI:

    POST /api/session                           agent, model, permissions, location  (the conversation = the agent)
    PUT  /api/session/<id>/instructions/entries/hctrl-brief    the sealed brief (role and rules)
    opencode -s <id>                            the TUI attaches to that conversation

The session id is the agent's identity (kept in sessions.json like claude's conversation ids) and what `restart`
continues. hctrl never stops the service: it is shared by every opencode on the machine.
Unattended mode (watching permission/question requests) is not part of this module (P2).
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import safety

BRIEF_KEY = "hctrl-brief"
BRIEF_MAX_BYTES = 262144  # the service refuses a larger instruction entry (413)
HTTP_TIMEOUT_S = 15.0
SERVICE_START_TIMEOUT_S = 40.0
SERVICE_READY_WAIT_S = 15.0
AGENTS_TIMEOUT_S = 20.0

# opencode 2.4.3's own default rules besides "* allow" (`opencode debug agents`, build agent). A session's `* allow`
# comes after them and overrides them (measured: `.env` was read without asking), so auto/bypass put them back.
PROTECTED_DEFAULTS = (("skill", "*@sha256:*", "ask"), ("read", "*.env", "ask"), ("read", "*.env.*", "ask"),
                      ("read", "*.env.example", "allow"), ("browser", "*", "deny"), ("skill", "browser", "deny"))

# `hctrl auto on` always asks (same patterns as the 1.x adapter)
# `*` is opencode's wildcard (any characters); a trailing ` *` is optional. Same set as the 1.x adapter: only the shapes the CLI lets an
# orchestrator use (cli.orch_auto_on_form_ok); a bare `* auto on` would also stop `hctrl send x "... auto on ..."`.
ASK_PATTERNS = ("hctrl auto on *", "herdr_ctl auto on *")


class OcError(RuntimeError):
    """The opencode service refused or could not be reached. `status` is the HTTP status (None: no answer)."""

    def __init__(self, msg: str, status: int | None = None, tag: str | None = None):
        super().__init__(msg)
        self.status = status
        self.tag = tag


# ------------------------------------------------------------------ service
def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "opencode"


def read_service() -> dict | None:
    """{url, password, pid, ...} from service.json (it exists only while the service runs), or None."""
    try:
        data = json.loads((state_dir() / "service.json").read_text())
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and isinstance(data.get("url"), str) and data["url"]:
        return data
    return None


class Service:
    """Direct HTTP to the service (Basic auth `opencode:<password>`)."""

    def __init__(self, url: str, password: str | None):
        self.url = url.rstrip("/")
        self.password = password or ""

    def request(self, method: str, path: str, body=None, query: dict | None = None, timeout: float = HTTP_TIMEOUT_S):
        url = self.url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method)
        token = base64.b64encode(f"opencode:{self.password}".encode()).decode()
        req.add_header("Authorization", f"Basic {token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            tag, msg = None, ""
            try:
                err = json.loads(e.read().decode(errors="replace"))
                tag, msg = err.get("_tag"), str(err.get("message") or "")
            except (ValueError, AttributeError):
                pass
            raise OcError(f"opencode 서비스 오류 {e.code} {method} {path}: {tag or ''} {msg}".strip(), e.code, tag) from e
        except (urllib.error.URLError, OSError) as e:
            raise OcError(f"opencode 서비스에 연결하지 못했습니다 ({self.url}): {getattr(e, 'reason', e)}") from e
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            return {}

    def alive(self) -> bool:
        try:
            self.request("GET", "/api/info", timeout=5.0)
            return True
        except OcError:
            return False


def current_service() -> Service | None:
    """The running service (service.json present and answering), or None."""
    rec = read_service()
    if rec is None:
        return None
    svc = Service(rec["url"], rec.get("password"))
    return svc if svc.alive() else None


def _start_failure(output: str, code: int) -> str:
    """What `opencode service start` printed, as one line for the user: the error itself, not its stack trace."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", output)
    lines = [s for s in (x.strip() for x in text.splitlines()) if s and not s.startswith("at ")]
    busy = re.search(r"port (\d+)\b[^\n]*?already in use(?: by PID (\d+))?", text)
    if busy and busy.group(2):
        port, pid = busy.groups()
        return (f"포트 {port}를 다른 프로세스(PID {pid})가 쓰고 있습니다. `ps -p {pid} -o pid,lstart,args`로 무엇인지 확인하고, "
                "필요 없으면 종료한 뒤 `hctrl restart <agent>`를 실행하세요")
    errors = [s for s in lines if re.match(r"(\w*Error|error)\b.*:", s)]
    return (errors or lines[-1:] or [f"종료 코드 {code}"])[0]


def ensure_service(binary: str | None = None, run=subprocess.run, sleep=time.sleep) -> Service:
    """The running service; started with `opencode service start` (2~4 s) when there is none. A service.json that
    is left behind with nothing answering is recovered the same way. Never stops the service."""
    svc = current_service()
    if svc is not None:
        return svc
    exe = binary or shutil.which("opencode")
    if not exe:
        raise OcError("opencode 실행 파일이 PATH에 없습니다")
    try:
        r = run([exe, "service", "start"], capture_output=True, text=True, timeout=SERVICE_START_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        raise OcError(f"opencode 서비스를 시작하지 못했습니다: {e}") from e
    if r.returncode != 0:
        raise OcError("opencode 서비스를 시작하지 못했습니다 (opencode service start): "
                      + _start_failure(r.stderr or r.stdout or "", r.returncode))
    deadline = time.time() + SERVICE_READY_WAIT_S
    while True:
        svc = current_service()
        if svc is not None:
            return svc
        if time.time() >= deadline:
            raise OcError("opencode 서비스가 시작됐지만 응답하지 않습니다 (opencode service status로 확인하세요)")
        sleep(0.5)


# ----------------------------------------------------------------- mapping
def permissions_for(m, ctx=None, directory: str | None = None) -> list[dict]:
    """hctrl `permission` -> session permission rules {action, resource, effect}. They are added after opencode's own
    defaults (the `.env` ask rules, browser deny, ...). 2.x allows everything by default, so ask/edit/readonly must
    say what asks. Later rules win: the orchestrator's `hctrl auto on` ask is last.
    `auto` and `bypass` are `*` allow (not the --auto flag: it breaks `prompt --wait`, probe E6) followed by the
    defaults a `*` allow would otherwise override (PROTECTED_DEFAULTS).

    An auto/bypass agent also asks for what may be dangerous (coarse patterns; the project's bridge judges each request
    and answers, docs/hctrl_nonstop.md §3.4.2). ask/edit already ask for every shell command. `ctx` adds the state folder
    to protect.

    A readonly ORCHESTRATOR may read without asking: allow rules, then asks for the forms of those commands that write or
    run something (the bridge judges them), then `hctrl *` and its own handoff file (§3.3, §3.4.8). `directory` is the
    session's folder: the service names a file in it by its relative path (§9.5)."""
    perm = m.permission or ("readonly" if m.type == "orch" else "edit")

    def rule(action, resource, effect):
        return {"action": action, "resource": resource, "effect": effect}
    if perm == "ask":
        rules = [rule("shell", "*", "ask"), rule("edit", "*", "ask")]
    elif perm == "readonly":
        rules = [rule("edit", "*", "ask"), rule("shell", "*", "ask")]
        if m.type == "orch":
            rules += [rule("shell", pat, "allow") for pat in safety.READ_ALLOW_PATTERNS]
            rules += [rule("shell", pat, "ask") for pat in safety.READ_EXCLUDE_PATTERNS]
        rules.append(rule("shell", "hctrl *", "allow"))
        if m.type == "orch":
            rules += [rule("edit", pat, "allow") for pat in _handoff_resources(m, ctx, directory)]
    elif perm in ("auto", "bypass"):
        rules = [rule("*", "*", "allow")] + [rule(*r) for r in PROTECTED_DEFAULTS]
        if m.type in ("agent", "orch"):
            rules += [rule("shell", pat, "ask") for pat in safety.opencode_shell_patterns(m.deploy)]
            rules += [rule("edit", pat, "ask") for pat in _protected_edits(ctx)]
        if m.type == "orch":  # an instruction that names push or rm is not the command (and needs no bridge)
            rules.append(rule("shell", "hctrl *", "allow"))
    else:  # edit
        rules = [rule("edit", "*", "allow"), rule("shell", "*", "ask")]
        if m.type in ("agent", "orch"):  # hctrl's and claude's settings and state are asked about, and refused (§3.4.7)
            rules += [rule("edit", pat, "ask") for pat in _protected_edits(ctx)]
    if m.type == "orch":
        rules += [rule("shell", pat, "ask") for pat in ASK_PATTERNS]
    return rules


def _handoff_resources(m, ctx, directory: str | None) -> list[str]:
    """The orchestrator's handoff file as the service names it: relative inside the session's folder, else absolute."""
    if ctx is None:
        return []
    path = str(ctx.project.handoff_dir / f"{m.name}.md")
    rel = os.path.relpath(path, directory) if directory else ".."
    return [path] if rel.split(os.sep)[0] == ".." else [rel, path]


def _protected_edits(ctx) -> list[str]:
    return safety.opencode_edit_patterns(str(ctx.project.secure_dir) if ctx is not None else "")


def model_object(model: str | None) -> dict | None:
    """'provider/model' (or 'provider/model#variant') -> the session API's {id, providerID[, variant]}."""
    if not model or "/" not in model:
        return None
    prov, rest = model.split("/", 1)
    variant = None
    if "#" in rest:
        rest, variant = rest.split("#", 1)
    if not prov or not rest:
        return None
    out = {"id": rest, "providerID": prov}
    if variant:
        out["variant"] = variant
    return out


def launch_args(session_id: str, user_args: list[str]) -> list[str]:
    """The TUI's own args: the conversation, then what the user configured. Never -m / --agent / --auto
    (the 2.x TUI refuses the first two and --auto breaks `prompt --wait`)."""
    return ["-s", session_id, *user_args]


# ---------------------------------------------------------------- sessions
def put_brief(svc: Service, session_id: str, text: str) -> None:
    svc.request("PUT", f"/api/experimental/session/{session_id}/instructions/entries/{BRIEF_KEY}", {"value": text})


def create_session(svc: Service, m, directory: str, title: str, brief_text: str, warn=lambda s: None, ctx=None) -> str:
    """A new conversation for member `m`: agent, model, permissions and the brief. Returns its id.
    An unknown primary agent is dropped with a warning (1.x also fell back to its default agent)."""
    body: dict = {"title": title, "location": {"directory": directory}, "permissions": permissions_for(m, ctx, directory)}
    model = model_object(m.model)
    if model:
        body["model"] = model
    if m.primary_agent:
        body["agent"] = m.primary_agent
    try:
        res = svc.request("POST", "/api/session", body)
    except OcError as e:
        if "agent" not in body or e.status not in (400, 404, 422):
            raise
        warn(f"primary_agent '{m.primary_agent}'을(를) opencode가 받지 않아 기본 agent로 시작합니다 ({e})")
        body.pop("agent")
        res = svc.request("POST", "/api/session", body)
    sid = (res.get("data") or res).get("id") if isinstance(res, dict) else None
    if not isinstance(sid, str) or not sid:
        raise OcError("opencode 서비스가 세션을 만들었지만 ID를 알려 주지 않았습니다")
    put_brief(svc, sid, brief_text)
    return sid


def session_exists(svc: Service, session_id: str) -> bool:
    try:
        svc.request("GET", f"/api/session/{urllib.parse.quote(session_id)}")
        return True
    except OcError as e:
        if e.status == 404:
            return False
        raise


def sync_session(svc: Service, session_id: str, m, brief_text: str, warn=lambda s: None, ctx=None,
                 directory: str | None = None) -> None:
    """Continuing a conversation after a config change: bring its permissions, brief, agent and model up to date.
    Each step is best effort (a failing one is a warning: the conversation still continues)."""
    steps = [("권한", lambda: svc.request("PATCH", f"/api/session/{session_id}", {"permissions": permissions_for(m, ctx, directory)})),
             ("brief", lambda: put_brief(svc, session_id, brief_text))]
    if m.primary_agent:
        steps.append(("agent", lambda: svc.request("POST", f"/api/session/{session_id}/agent", {"agent": m.primary_agent})))
    model = model_object(m.model)
    if model:
        steps.append(("모델", lambda: svc.request("POST", f"/api/session/{session_id}/model", {"model": model})))
    for what, fn in steps:
        try:
            fn()
        except OcError as e:
            warn(f"이어 가는 대화의 {what}을(를) 새 설정으로 바꾸지 못했습니다: {e}")


def switch_model(svc: Service, session_id: str, model_obj: dict) -> None:
    """The conversation's next requests (and a retry in progress) go to `model_obj` ({id, providerID[, variant]})."""
    svc.request("POST", f"/api/session/{session_id}/model", {"model": model_obj})


def session_model(svc: Service, session_id: str) -> dict | None:
    """The model the conversation uses now, or None when it has none of its own / cannot be told."""
    res = svc.request("GET", f"/api/session/{urllib.parse.quote(session_id)}")
    data = (res.get("data") or res) if isinstance(res, dict) else {}
    model = data.get("model") if isinstance(data, dict) else None
    return model if isinstance(model, dict) and model.get("id") and model.get("providerID") else None


# ------------------------------------------------------------------ agents
def parse_agents(data) -> list[str]:
    """Primary, non-hidden agent names from `debug agents` (a list) or GET /api/agent ({data: [...]})."""
    items = data.get("data") if isinstance(data, dict) else data
    out: list[str] = []
    for a in items if isinstance(items, list) else []:
        if isinstance(a, dict) and a.get("mode") == "primary" and not a.get("hidden") and isinstance(a.get("id"), str) \
                and a["id"] not in out:
            out.append(a["id"])
    return out


def list_agents(directory: str | None = None, run=subprocess.run) -> list[str]:
    """Selectable primary agent names. The running service answers GET /api/agent in milliseconds; without one
    `opencode debug agents` (JSON, 10-20 s) does. Empty when neither works."""
    directory = directory or os.getcwd()
    svc = current_service()
    if svc is not None:
        try:
            return parse_agents(svc.request("GET", "/api/agent", query={"location[directory]": directory}))
        except OcError:
            pass
    try:
        r = run(["opencode", "debug", "agents"], capture_output=True, text=True, timeout=AGENTS_TIMEOUT_S, cwd=directory)
        return parse_agents(json.loads(r.stdout or "[]"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
