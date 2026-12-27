"""`hctrl ui`: local browser UI for projects and config.yaml.

Security model (the UI can rewrite agent permissions, so it is user-only):
- binds 127.0.0.1 only; requests must carry Host 127.0.0.1:<port> / localhost:<port> (DNS rebinding)
- a one-time link token (?t=) is exchanged for an HttpOnly SameSite=Strict cookie; the token dies on use
- every other request needs that cookie; writes need a JSON body and a same-origin Origin header
- the CLI refuses to start it from an hctrl-managed agent/orchestrator pane (cli.cmd_ui)
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.cookies import SimpleCookie
from importlib import resources
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import explicit, hold, roles as roles_mod
from . import loopgen, progress
from .config import (DEFAULT_AGENT_NAMES, DEFAULT_ROLES, DEFAULT_SHELL_NAME, DEFAULT_TAB_BASE, agents_cache_path, check_data, check_file,
                     load_yaml, orch_name, parse_agent_list, parse_yaml,
                     set_new_tab_permissions)
from .herdr import AGENT_KINDS, Herdr, HerdrError
from .project import Project, _expand, find_project, load_registry, register
from .state import LockBusy, State, config_lock, digest
from .templates import rename_refs, tab_flows, work_path_fix

COOKIE = "hctrl_ui"
MAX_BODY = 1 << 20
TOKEN_TTL_S = 120.0


def _str_map(v: Any) -> bool:
    return isinstance(v, dict) and all(isinstance(k, str) and isinstance(x, str) for k, x in v.items())
PING_S = 30.0  # an open page pings this often (ui_page.html)
IDLE_S = 180.0  # no request for this long: the page is closed (background tabs ping ~once a minute)
INTEGRATIONS_TTL_S = 15.0
OPENCODE_TIMEOUT_S = 60
AGENTS_TIMEOUT_S = 90      # `opencode agent list` prints thousands of lines and takes 12-20 s
MODEL_KINDS = ("claude", "opencode", "agy")  # the kinds the page picks a model for
MODELS_TTL_S = 24 * 3600   # the opencode model list cached on disk (refresh button in the page)
MODELS_RETRY_S = 3         # a non-forced load that lost providers is repeated once after this long
MODELS_WAIT_S = 0.5        # a request waits this long for a list still loading (the page polls after)
CLAUDE_MODELS = ["opus", "sonnet", "haiku"]
# importlib.resources: works from a package dir and from inside hctrl.pyz alike
PAGE = resources.files("herdr_ctl") / "ui_page.html"


def session_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "-", name) or "project"


def default_config(project: Project) -> dict:
    """Starting point for a project without config.yaml (same defaults as `hctrl init`)."""
    data = {"session": session_name(project.name),
            "tabs": {f"{DEFAULT_TAB_BASE}1": {
                "orchestrator": {"kind": "claude", "model": "opus"},
                "agents": {DEFAULT_AGENT_NAMES[0]: {"kind": "claude", "model": "sonnet", "role": DEFAULT_ROLES[0]},
                           DEFAULT_AGENT_NAMES[1]: {"kind": "opencode", "role": DEFAULT_ROLES[1]}},
                "shells": {DEFAULT_SHELL_NAME: {}}}}}
    set_new_tab_permissions(data["tabs"][f"{DEFAULT_TAB_BASE}1"])
    return data


def opencode_models(run: Callable[..., Any] = subprocess.run) -> dict[str, list[str]]:
    """`opencode models` → {provider: [provider/model, ...]} (empty when opencode is missing).

    It can take 10-20 s (longer right after opencode plugins change), hence the generous timeout;
    callers run it in the background."""
    try:
        out = run(["opencode", "models"], capture_output=True, text=True, timeout=OPENCODE_TIMEOUT_S).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    grouped: dict[str, list[str]] = {}
    for line in out.splitlines():
        line = line.strip()
        if re.fullmatch(r"[\w.-]+/\S+", line):
            grouped.setdefault(line.split("/", 1)[0], []).append(line)
    return grouped


def opencode_agents(run: Callable[..., Any] = subprocess.run) -> list[str]:
    """`opencode agent list` → selectable primary agent names (empty when opencode is missing/fails).
    opencode 2.x has no such command: the running service's /api/agent or `opencode debug agents` (oc2.list_agents)."""
    from .ocadapter import is_v2
    if is_v2(None, run):
        from . import oc2
        return oc2.list_agents(run=run)
    try:
        out = run(["opencode", "agent", "list"], capture_output=True, text=True, timeout=AGENTS_TIMEOUT_S).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return parse_agent_list(out or "")


# ------------------------------------------------------------------ browser
def is_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def browser_command(url: str) -> list[str] | None:
    """How to open `url`: HC_BROWSER > WSL (wslview / rundll32) > desktop default. None = print only.

    Not explorer.exe: given a URL with a query string (?t=...&p=...) it opens File Explorer instead."""
    custom = os.environ.get("HC_BROWSER")
    if custom is not None:
        return None if custom in ("", "none") else shlex.split(custom) + [url]
    if is_wsl():
        if shutil.which("wslview"):
            return ["wslview", url]
        if shutil.which("rundll32.exe"):  # Windows default browser, no shell parsing of & in the URL
            return ["rundll32.exe", "url.dll,FileProtocolHandler", url]
        return None
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return ["<webbrowser>", url]
    return None


def open_browser(url: str) -> bool:
    cmd = browser_command(url)
    if cmd is None:
        return False
    if cmd[0] == "<webbrowser>":
        return webbrowser.open(url)
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    return True


# ------------------------------------------------------------------- server
class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class UIServer:
    """mode "launcher": project list + open (ends the server, the CLI opens the session in the same
    terminal). mode "session": settings only (we are already inside a herdr session)."""

    def __init__(self, mode: str = "launcher", cwd: Path | None = None, start: Project | None = None,
                 port: int = 0, herdr: Callable[[str | None], Any] | None = None,
                 which: Callable[[str], str | None] | None = None,
                 models: Callable[[], dict[str, list[str]]] | None = None, secret: str | None = None,
                 agents: Callable[[], list[str]] | None = None,
                 agy_models: Callable[[], list[tuple[str, str]]] | None = None):
        self.mode = mode
        self.cwd = (cwd or Path.cwd()).resolve()
        self.start_project = start
        self.herdr = herdr or (lambda session=None: Herdr(session=session))
        self.which = which or shutil.which
        self._models = models or opencode_models
        # opencode model list: loaded in the background (idle → loading → ready | failed)
        self._oc: dict[str, list[str]] = {}
        self._oc_status = "idle"
        self._oc_failed = False  # the last (re)load produced nothing: a kept older list is then not a fresh one
        self._oc_done = threading.Event()
        # an injected model loader (tests) without an agent loader must not spawn the real opencode
        self._agents_fn = agents or (opencode_agents if models is None else (lambda: []))
        self._oc_agents: list[str] = []
        self._oc_agents_status = "idle"
        # agy model list (`agy models`, a couple of seconds): same idea, no disk cache. An injected opencode loader (tests) means no real agy.
        from . import agy as agy_mod
        self._agy_fn = agy_models or (agy_mod.load_models if models is None else (lambda: []))  # raises = could not run
        self._agy: list[tuple[str, str]] = []
        self._agy_status = "idle"
        self._agy_error: str | None = None  # the last load: "run" (could not run / timed out) | "empty" (ran, no list)
        self._agy_done = threading.Event()
        self._integrations: dict | None = None
        self._integrations_at = 0.0  # monotonic time of the last `herdr integration status`
        self._tokens: dict[str, float] = {}  # one-time link token -> expiry (monotonic)
        self.last_seen = time.monotonic()  # last link or API call: an open page pings (see editing)
        self.unsaved = False  # the open page's last ping said it holds edits not saved yet (see editing)
        self.restart_requested = False  # session mode: the page asked the _hc watcher to restart
        # cookie value; a restarted _hc watcher passes the old one (with the old port) so an open page
        # keeps working across the restart
        self.secret = secret or secrets.token_urlsafe(32)
        self.page = PAGE.read_bytes()  # read once: `hctrl update` may replace the .pyz while we serve
        self.choice: Project | None = None
        self.done = threading.Event()
        self._lock = threading.Lock()
        handler = type("Handler", (_Handler,), {"ui": self})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")  # accepted Host / Origin
        self._thread: threading.Thread | None = None

    # lifecycle
    def start(self) -> "UIServer":
        self.refresh_models()  # warm up: `opencode models` is slow
        self.refresh_agents()
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def new_link(self, project: str | None = None) -> str:
        token = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self._lock:
            self._tokens = {t: exp for t, exp in self._tokens.items() if exp > now}
            self._tokens[token] = now + TOKEN_TTL_S
        self.last_seen = now
        url = f"http://127.0.0.1:{self.port}/?t={token}"
        return url + (f"&p={quote(project, safe='')}" if project else "")

    def editing(self) -> bool:
        """An open page holds unsaved edits (its pings, every PING_S even in a background tab, say so).
        Only then does the _hc watcher put off a restart: a page without edits just reloads into the
        new version on the same address."""
        return self.unsaved and time.monotonic() - self.last_seen < IDLE_S

    def redeem(self, token: str) -> bool:
        with self._lock:
            expiry = self._tokens.pop(token, None)
        return expiry is not None and time.monotonic() < expiry

    def wait(self, timeout: float | None = None) -> Project | None:
        self.done.wait(timeout)
        return self.choice

    # projects
    def projects(self) -> dict[str, Project]:
        found = {name: Project(name, _expand(path))
                 for name, path in load_registry().items()}
        if self.start_project and self.start_project.name not in found:
            found[self.start_project.name] = self.start_project
        return found

    def project(self, name: str) -> Project:
        p = self.projects().get(name)
        if p is None:
            raise ApiError(404, f"프로젝트 '{name}'이 없습니다")
        return p

    def running_sessions(self) -> set[str]:
        try:
            return {r["name"] for r in self.herdr(None).session_list() if r["status"] == "running"}
        except (HerdrError, OSError):
            return set()

    def integrations(self, fresh: bool = False) -> dict | None:
        # short-lived cache: checks run on every edit, but an `herdr integration install` done while
        # the page is open must show up on the next load (the _hc server lives as long as the session)
        stale = time.monotonic() - self._integrations_at >= INTEGRATIONS_TTL_S
        if self._integrations is None or fresh or stale:
            self._integrations_at = time.monotonic()
            try:
                self._integrations = self.herdr(None).integration_status()
            except (HerdrError, OSError):
                self._integrations = {}
        return self._integrations or None

    def check(self, project: Project, data: Any) -> list[dict]:
        _, issues = check_data(data, root=project.root, which=self.which, integrations=self.integrations(),
                                primary_agents=self._oc_agents or None)
        return [{"level": i.level, "path": i.path, "message": i.message} for i in issues]

    def _check_fresh(self, project: Project, data: Any) -> list[dict]:
        self.integrations(fresh=True)  # page (re)load: re-read herdr integrations
        return self.check(project, data)

    # ---- opencode model list
    @staticmethod
    def models_cache_path() -> Path:
        from .project import state_home
        return state_home() / "opencode-models.json"

    def refresh_models(self, force: bool = False) -> None:
        """Start loading the opencode model list unless a fresh one is cached (disk) or loading."""
        with self._lock:
            if self._oc_status == "loading":
                return
            if not force and self._oc_status == "ready":
                return
            if not self._oc:
                try:
                    d = json.loads(self.models_cache_path().read_text())
                    if isinstance(d.get("providers"), dict) and d["providers"]:
                        self._oc = d["providers"]  # stale or not, better than nothing while loading
                        if not force and time.time() - float(d.get("at") or 0) < MODELS_TTL_S:
                            self._oc_status = "ready"
                            return
                except (OSError, ValueError, AttributeError, TypeError):
                    pass
            self._oc_status = "loading"
            self._oc_done.clear()
        threading.Thread(target=self._load_models, args=(force,), daemon=True).start()

    def _load_models(self, force: bool = False) -> None:
        def run() -> dict:
            try:
                return self._models()
            except Exception:
                return {}
        got = run()
        old = self._oc
        # `opencode models` prints only the providers it can see: started without its auth file (another
        # HOME / XDG_DATA_HOME, a locked file) it lists just opencode + github-copilot. A load that LOST providers
        # is repeated once; if it still lost them, the older list stays (and is not cached over) unless the user
        # asked for this refresh (↻), which takes opencode's word.
        if got and old and not force and not set(old) <= set(got):
            time.sleep(MODELS_RETRY_S)
            got = run()
            if got and not set(old) <= set(got):
                got = {}
        with self._lock:
            if got:
                self._oc, self._oc_status, self._oc_failed = got, "ready", False
                try:
                    p = self.models_cache_path()
                    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    tmp = p.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"at": time.time(), "providers": got}))
                    os.replace(tmp, p)
                except OSError:
                    pass
            else:  # failed: keep an older list if there is one; never cache an empty result
                self._oc_status = "ready" if self._oc else "failed"
                self._oc_failed = True
            self._oc_done.set()

    # ---- opencode primary agent list (same pattern as the model list, own cache file)
    @staticmethod
    def agents_cache_path() -> Path:
        return agents_cache_path()

    def refresh_agents(self, force: bool = False) -> None:
        with self._lock:
            if self._oc_agents_status == "loading":
                return
            if not force and self._oc_agents_status == "ready":
                return
            if not self._oc_agents:
                try:
                    d = json.loads(self.agents_cache_path().read_text())
                    if isinstance(d.get("agents"), list) and d["agents"]:
                        self._oc_agents = [str(a) for a in d["agents"]]
                        if not force and time.time() - float(d.get("at") or 0) < MODELS_TTL_S:
                            self._oc_agents_status = "ready"
                            return
                except (OSError, ValueError, AttributeError, TypeError):
                    pass
            self._oc_agents_status = "loading"
        threading.Thread(target=self._load_agents, daemon=True).start()

    def _load_agents(self) -> None:
        try:
            got = self._agents_fn()
        except Exception:
            got = []
        with self._lock:
            if got:
                self._oc_agents, self._oc_agents_status = got, "ready"
                try:
                    p = self.agents_cache_path()
                    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    tmp = p.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"at": time.time(), "agents": got}))
                    os.replace(tmp, p)
                except OSError:
                    pass
            else:
                self._oc_agents_status = "ready" if self._oc_agents else "failed"

    def refresh_agy(self, force: bool = False) -> None:
        with self._lock:
            if self._agy_status == "loading" or (self._agy_status == "ready" and not force):
                return
            self._agy_status = "loading"
            self._agy_done.clear()

        def load() -> None:
            try:
                got = list(self._agy_fn())
                error = None if got else "empty"
            except Exception:
                got, error = [], "run"
            with self._lock:
                self._agy_error = error
                if got:
                    self._agy, self._agy_status = got, "ready"
                else:  # failed: an older list stays; the page falls back to typing the id
                    self._agy_status = "ready" if self._agy else "failed"
                self._agy_done.set()
        threading.Thread(target=load, daemon=True).start()

    def _forget_failures(self) -> None:
        """Back to idle for every list whose last load failed, so models() loads it once more. A kept older
        opencode list stays meanwhile."""
        with self._lock:
            if self._agy_status == "failed":
                self._agy_status = "idle"
            if self._oc_status == "failed" or (self._oc_status == "ready" and self._oc_failed):
                self._oc_status = "idle"
            if self._oc_agents_status == "failed":
                self._oc_agents_status = "idle"

    def models(self, wait: float = MODELS_WAIT_S, retry: bool = False) -> dict:
        """`retry` (a freshly opened page, not its polling) reloads the lists that failed."""
        if retry:
            self._forget_failures()
        if self._agy_status == "idle":
            self.refresh_agy()
        if self._agy_status == "loading" and wait:
            self._agy_done.wait(wait)
        if self._oc_status == "idle":  # first use; a failure is retried only on request (↻ / 다시 시도 / a new page)
            self.refresh_models()
        if self._oc_status == "loading" and wait:
            self._oc_done.wait(wait)
        if self._oc_agents_status == "idle":
            self.refresh_agents()
        return {"kinds": list(AGENT_KINDS), "claude": CLAUDE_MODELS, "opencode": self._oc,
                "opencode_status": self._oc_status, "opencode_failed": self._oc_failed, "opencode_agents": list(self._oc_agents),
                "opencode_agents_status": self._oc_agents_status,
                "agy": [[i, label] for i, label in self._agy], "agy_status": self._agy_status, "agy_error": self._agy_error,
                "installed": {k: bool(self.which(k)) for k in MODEL_KINDS}}  # never cached: installed while the page is open

    def templates_api(self, method: str, rest: list[str], body: Any) -> Any:
        """Team templates (templates.py): list / get / save from a saved tab / export / import / copy /
        rename / delete. `scope` is user | project | builtin; GET reads its options from the query string."""
        from . import templates as T
        q = body if isinstance(body, dict) else {}
        pname = str(q.get("project") or "")
        project = self.project(pname) if pname else None
        scope = q.get("scope") or None

        def listing() -> list[dict]:
            return T.list_templates(project)

        def need_project(sc) -> None:
            if sc == "project" and project is None:
                raise ApiError(400, "project 범위는 프로젝트를 지정해야 합니다")
        try:
            if rest == [] and method == "GET":
                return {"templates": listing()}
            if rest == [] and method == "POST":
                name, tab = body.get("name"), str(body.get("tab") or "")
                sc = scope or "user"
                T.path_for(name)  # validate the name first
                T._check_scope(sc, writable=True)
                need_project(sc)
                if project is None:
                    raise ApiError(400, "저장할 탭의 프로젝트를 지정하세요")
                try:
                    path = T.save(name, T.build(project, tab, name), {"project": project.name, "tab": tab},
                                  overwrite=bool(body.get("overwrite")),
                                  description=str(body.get("description") or ""), scope=sc, project=project)
                except FileExistsError:
                    raise ApiError(409, f"템플릿 '{name}'이 이미 있습니다") from None
                share = T.share_status(project, path) if sc == "project" else {}
                return {"name": name, "scope": sc, "path": str(path), **share, "templates": listing()}
            if rest == ["import", "preview"] and method == "POST":
                models = {m for v in self._oc.values() for m in v} if self._oc else None
                return T.preview(str(body.get("text") or ""), project, models)
            if rest == ["import"] and method == "POST":
                sc = body.get("scope") or "user"
                T._check_scope(sc, writable=True)
                need_project(sc)
                try:
                    path = T.commit_import(str(body.get("text") or ""), body.get("name") or None, sc,
                                           bool(body.get("overwrite")), project)
                except FileExistsError:
                    raise ApiError(409, f"템플릿 '{body.get('name') or ''}'이 이미 있습니다 (덮어쓰려면 overwrite)") from None
                share = T.share_status(project, path) if sc == "project" else {}
                return {"name": path.stem, "scope": sc, "path": str(path), **share, "templates": listing()}
            if len(rest) == 1 and method == "GET":
                need_project(scope)
                return T.load(rest[0], scope=scope, project=project)
            if len(rest) == 2 and rest[1] == "export" and method == "GET":
                need_project(scope)
                text, warnings = T.export_text(rest[0], scope, project)
                return {"name": rest[0], "filename": f"{rest[0]}.yaml", "yaml": text, "warnings": warnings}
            if len(rest) == 2 and rest[1] == "copy" and method == "POST":
                src, dst = body.get("from"), body.get("to")
                need_project(src)
                need_project(dst)
                try:
                    path = T.copy_template(rest[0], src, dst, body.get("name") or None, project,
                                           bool(body.get("overwrite")))
                except FileExistsError:
                    raise ApiError(409, f"템플릿 '{body.get('name') or rest[0]}'이 {dst} 범위에 이미 있습니다") from None
                share = T.share_status(project, path) if dst == "project" else {}
                return {"name": path.stem, "scope": dst, "path": str(path), **share, "templates": listing()}
            if len(rest) == 2 and rest[1] == "delete" and method == "POST":
                T.delete(rest[0], body.get("scope") or None, project)
                return {"templates": listing()}
            if len(rest) == 2 and rest[1] == "update" and method == "POST":
                sc = scope or ""
                need_project(sc)
                new = body.get("new_name") or None
                try:
                    path = T.update(rest[0], sc, body, new, project)
                except FileExistsError:
                    raise ApiError(409, f"템플릿 '{new}'이 {sc} 범위에 이미 있습니다") from None
                share = T.share_status(project, path) if sc == "project" else {}
                return {"name": path.stem, "scope": sc, "path": str(path), **share, "templates": listing()}
            if len(rest) == 2 and rest[1] == "rename" and method == "POST":
                T.rename(rest[0], body.get("name"), body.get("scope") or None, project)
                return {"templates": listing()}
        except T.TemplateError as e:
            raise ApiError(400, str(e)) from e
        raise ApiError(404, "없음")

    def update_action(self, rest: list[str]) -> dict:
        """POST /api/update (install the latest release) and /api/update/check (ask GitHub now)."""
        from . import update
        if rest == ["check"]:
            ok = update.check_now() is not None
            if not ok:
                raise ApiError(502, "GitHub에 확인하지 못했습니다 (네트워크를 확인하세요)")
            return {"status": update.status()}
        if rest:
            raise ApiError(404, "없음")
        lines: list[str] = []
        try:
            update.run_update(out=lines.append)
        except update.UpdateError as e:
            raise ApiError(400, str(e)) from e
        except OSError as e:  # urllib errors are OSErrors
            raise ApiError(502, f"다운로드 실패: {e}") from e
        return {"lines": lines, "status": update.status()}

    # -------------------------------------------------------------- API
    def api(self, method: str, path: str, body: Any) -> Any:
        parts = [unquote(p) for p in path.strip("/").split("/")][1:]  # drop "api"
        if parts == ["state"] and method == "GET":
            here = find_project(self.cwd)
            from . import __version__, update
            return {"mode": self.mode, "cwd": str(self.cwd), "cwd_project": here.name if here else None,
                    "start": self.start_project.name if self.start_project else None,
                    "version": __version__, "update": update.status()}
        if parts == ["ping"] and method == "GET":
            from . import __version__, update
            self.unsaved = (body or {}).get("unsaved") == "1"
            # the page reloads when the server got newer; "update" lets an open page show a version that
            # was installed after it loaded ("installed" state: restart applies it)
            return {"ok": True, "version": __version__, "update": update.status()}
        if parts and parts[0] == "update" and method == "POST":
            return self.update_action(parts[1:])
        if parts and parts[0] == "templates":
            return self.templates_api(method, parts[1:], body)
        if parts == ["restart"] and method == "POST":
            if self.mode != "session":
                raise ApiError(400, "세션 밖에서는 hctrl을 다시 실행하면 새 버전이 적용됩니다")
            self.restart_requested = True  # the _hc watcher picks this up within one tick
            return {"ok": True}
        if parts == ["projects"]:
            if method == "GET":
                return self.list_projects()
            if method == "POST":
                return self.add_project(body)
        if parts == ["models"] and method == "GET":
            return self.models(retry=(body or {}).get("retry") == "1")
        if parts == ["models", "refresh"] and method == "POST":
            kind = (body or {}).get("kind")  # none: every list
            if kind is not None and kind not in MODEL_KINDS:
                raise ApiError(400, f"지원하지 않는 kind '{kind}'")
            if kind in (None, "opencode"):
                self.refresh_models(force=True)
                self.refresh_agents(force=True)
            if kind in (None, "agy"):
                self.refresh_agy(force=True)
            return self.models()  # claude's list is in the code: only "installed" is looked up again
        if parts == ["open"] and method == "POST":
            return self.open(body)
        if len(parts) >= 2 and parts[0] == "project":
            project = self.project(parts[1])
            rest = parts[2:]
            if rest == [] and method == "GET":
                return self.get_config(project)
            if rest == ["check"] and method == "POST":
                return {"issues": self.check(project, body.get("data"))}
            if rest == ["loop"] and method == "POST":
                return self.make_loop(project, body)
            if rest == ["loop-test"] and method == "POST":
                return self.loop_test_command(body)
            if rest == ["loop-keep"] and method == "POST":
                return self.loop_keep(body)
            if rest == ["loop-review"] and method == "POST":
                return self.loop_review(body)
            if rest == ["config"] and method == "PUT":
                return self.save_config(project, body)
            if rest == ["draft"] and method == "PUT":
                return self.save_draft(project, body)
            if rest == ["draft", "discard"] and method == "POST":
                return self.discard_draft(project)
            if rest == ["changes"] and method == "GET":
                return self.get_changes(project)
            if rest == ["apply"] and method == "POST":
                return self.apply_changes(project, body)
            if rest == ["tabs"] and method == "GET":
                return self.tab_status(project)
            if len(rest) == 3 and rest[0] == "tab" and rest[2] == "task" and method == "GET":
                return self.tab_task(project, rest[1], (body or {}).get("flow"))
            if len(rest) == 3 and rest[0] == "tab" and method == "POST":
                return self.tab_action(project, rest[1], rest[2], body or {})
            if len(rest) == 2 and rest[0] == "role":
                if method == "GET":
                    return self.get_role(project, rest[1])
                if method == "PUT":
                    return self.put_role(project, rest[1], body)
        raise ApiError(404, "없는 API입니다")

    def list_projects(self) -> list[dict]:
        running = self.running_sessions()
        rows = []
        for name, p in sorted(self.projects().items()):
            session, has_config = None, p.config_path.exists()
            if has_config:
                data, _ = load_yaml(p.config_path)
                session = data.get("session") if isinstance(data, dict) else None
            rows.append({"name": name, "root": str(p.root), "has_config": has_config,
                         "exists": p.root.is_dir(), "running": bool(session and session in running)})
        return rows

    def add_project(self, body: dict) -> dict:
        path = _expand(str(body.get("path") or ""))
        if not path.is_dir():
            raise ApiError(400, f"폴더가 없습니다: {path}")
        name = str(body.get("name") or path.name).strip()
        if not re.fullmatch(r"[\w.-]{1,64}", name):
            raise ApiError(400, "이름은 영문/숫자/._- 64자 이하")
        existing = load_registry().get(name)
        if existing and _expand(existing) != path:
            raise ApiError(409, f"'{name}'은 이미 다른 폴더({existing})에 등록되어 있습니다")
        register(name, path)
        return {"name": name, "root": str(path)}

    def pull_live_titles(self, project: Project) -> None:
        """Running session: tabs renamed in herdr reach config `title` now, not at the watcher's next tick.
        Best effort: whatever goes wrong, the config is served as it is."""
        from .up import pull_titles
        from .watch import say
        try:
            ctx = self.live_ctx(project)
            if ctx is not None:
                for line in pull_titles(ctx, rename_rest=True):
                    say(project, f"[hctrl ui] {line}")  # the watcher will not see this change any more
        except Exception:  # noqa: BLE001 - loading the settings page must not fail for it
            pass

    def get_config(self, project: Project) -> dict:
        self.pull_live_titles(project)  # before reading, so text, data and version agree with it
        text = None
        if project.config_path.exists():
            with config_lock(project):  # never a half-written file
                text = project.config_path.read_text()
        if text is None:
            data, parse_error = default_config(project), None
        else:
            data, issues = parse_yaml(text, project.config_path)
            parse_error = issues[0].message if issues else None
        from .up import git_branch
        git = (project.root / ".git").exists()
        running = False
        if isinstance(data, dict) and data.get("session"):
            running = data["session"] in self.running_sessions()
        return {"name": project.name, "root": str(project.root), "exists": text is not None,
                "version": digest(text) if text is not None else None, "data": data,
                "parse_error": parse_error, "running": running,
                "issues": self._check_fresh(project, data) if data is not None else [],
                "draft": self.load_draft(project), "roles": self.role_summary(project),
                "git": git, "branch": git_branch(project.root) if git else None,  # worktree needs a git repository
                "opencode_major": self._opencode_major()}

    @staticmethod
    def _opencode_major() -> int | None:
        """The installed opencode's major version: what permissions an opencode agent can be given, also one the page is
        about to add (2.x: every one, and "auto" as a new tab's default; 1.x: `auto` only). Cached by ocadapter; None
        when unknown."""
        from .ocadapter import opencode_major
        return opencode_major()

    def role_summary(self, project: Project) -> dict:
        """{member: lines in its role detail (prompt)} for the saved config's agents and orchestrators."""
        cfg, _ = check_file(project.config_path, which=self.which)
        if cfg is None:
            return {}
        out = {}
        for t in cfg.tabs:
            for m in t.members:
                if m.is_agent:
                    try:
                        detail = roles_mod.effective_role(project, m)[1]
                    except (OSError, RuntimeError):
                        detail = ""
                    out[m.name] = len([ln for ln in detail.splitlines() if ln.strip()])
        return out

    # ---- draft: an unfinished config kept outside the project (config.yaml stays valid)
    @staticmethod
    def draft_path(project: Project) -> Path:
        # secure_dir: outside every agent cwd and outside git; `hctrl up` never reads it
        return project.secure_dir / "config.draft.json"

    def load_draft(self, project: Project) -> dict | None:
        try:
            d = json.loads(self.draft_path(project).read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict) or not isinstance(d.get("data"), dict):
            return None
        out = {"data": d["data"], "base": d.get("base"), "saved_at": d.get("saved_at")}
        for key in ("role_texts", "copies"):  # members' role details waiting for the first save
            v = d.get(key)
            out[key] = v if _str_map(v) else {}
        v = d.get("auto_perm")  # agents whose permission the page filled in itself ("tab/agent")
        out["auto_perm"] = [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
        return out

    def save_draft(self, project: Project, body: dict) -> dict:
        data = body.get("data")
        if not isinstance(data, dict):
            raise ApiError(400, "data는 객체여야 합니다")
        pending = {k: body.get(k) or {} for k in ("role_texts", "copies")}
        if not all(_str_map(v) for v in pending.values()):
            raise ApiError(400, "role_texts, copies는 {멤버: 문자열} 객체여야 합니다")
        path = self.draft_path(project)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        rec = {"data": data, "base": body.get("version"), "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"), **pending,
               "auto_perm": body.get("auto_perm") or []}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1))
        os.replace(tmp, path)
        return {"saved_at": rec["saved_at"], "issues": self.check(project, data)}

    def discard_draft(self, project: Project) -> dict:
        self.draft_path(project).unlink(missing_ok=True)
        return {"ok": True}

    # ---- loops: the same rules as `hctrl loop add` (loopgen), applied to the page's unsaved data; nothing is written
    def _loop_data(self, body: dict) -> dict:
        data = body.get("data")
        tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(tabs, dict) or not isinstance(data.get("flows") or {}, dict) or not all(
                isinstance(t, dict) and isinstance(t.get("agents") or {}, dict) and isinstance(t.get("shells") or {}, dict)
                for t in tabs.values()):
            raise ApiError(400, "설정 데이터의 형식이 잘못되었습니다")
        return data

    def make_loop(self, project: Project, body: dict) -> dict:
        data = self._loop_data(body)
        tab, steps, judge, back = (body.get(k) for k in ("tab", "steps", "judge", "fail_to"))
        run, rounds, review = body.get("run"), body.get("rounds"), body.get("review")
        if not all(isinstance(x, str) for x in (tab, judge, back)) or not isinstance(steps, list) \
                or not all(isinstance(s, str) for s in steps) or not isinstance(run or "", str) \
                or (rounds is not None and (not isinstance(rounds, int) or isinstance(rounds, bool))) \
                or (review is not None and not isinstance(review, bool)):
            raise ApiError(400, "tab, steps, judge, fail_to를 확인하세요")
        spec = data["tabs"].get(tab)
        if spec is None:
            raise ApiError(400, f"탭 '{tab}'이 설정에 없습니다")
        try:
            name, flow = loopgen.build_flow(data, tab, steps, judge, back, run=run or None, rounds=rounds,
                                            roles=self._one_liners(project, spec, body.get("role_texts")))
            if review:
                flow = loopgen.set_orch_review({**data, "flows": {**(data.get("flows") or {}), name: flow}}, name, True)
        except loopgen.LoopError as e:
            raise ApiError(400, str(e)) from e
        return {"name": name, "flow": flow}

    def loop_test_command(self, body: dict) -> dict:
        data = self._loop_data(body)
        name, run, keep = body.get("flow"), body.get("run"), body.get("keep")
        if not isinstance(name, str) or not isinstance(run, str) or not isinstance(keep, (bool, type(None))):
            raise ApiError(400, "flow와 run을 확인하세요")
        try:
            return {"flow": loopgen.set_test_command(data, name, run, keep=keep)}
        except loopgen.LoopError as e:
            raise ApiError(400, str(e)) from e

    def loop_keep(self, body: dict) -> dict:
        """Whether registering a test command would keep the agent's verdict unless told (the page's checkbox)."""
        data = self._loop_data(body)
        name = body.get("flow")
        if not isinstance(name, str):
            raise ApiError(400, "flow를 확인하세요")
        try:
            return {"keep": loopgen.keep_default(data, name)}
        except loopgen.LoopError as e:
            raise ApiError(400, str(e)) from e

    def loop_review(self, body: dict) -> dict:
        """The orchestrator's review step of a loop on or off. The page is the user's, who may turn it off."""
        data = self._loop_data(body)
        name, on = body.get("flow"), body.get("on")
        if not isinstance(name, str) or not isinstance(on, bool):
            raise ApiError(400, "flow와 on을 확인하세요")
        try:
            return {"flow": loopgen.set_orch_review(data, name, on)}
        except loopgen.LoopError as e:
            raise ApiError(400, str(e)) from e

    @staticmethod
    def _one_liners(project: Project, tab: dict, role_texts) -> dict[str, str]:
        """Each agent's one-line role as it will be: the page's unsaved role text, else the role file's `# 역할:` line
        (the config's `role` is loopgen's fallback)."""
        out = {}
        root = project.root.resolve()
        for name, spec in (tab.get("agents") or {}).items():
            text = role_texts.get(name) if isinstance(role_texts, dict) else None
            if not isinstance(text, str):
                own = spec.get("role_file") if isinstance(spec, dict) else None
                f = (project.root / own if isinstance(own, str) and own else project.roles_dir / f"{name}.md").resolve()
                try:
                    text = f.read_text() if f.is_relative_to(root) and f.is_file() else ""
                except (OSError, UnicodeDecodeError):
                    text = ""
            first = text.split("\n", 1)[0]
            if first.startswith(roles_mod.ROLE_HEADER):
                out[str(name)] = first[len(roles_mod.ROLE_HEADER):].strip()
        return out

    def sync_orchestrator_rules(self, project: Project) -> list[str]:
        """Running session after a save that changed flows: the orchestrators' rules files list the new ones."""
        from .up import refresh_orchestrator_rules, rules_note
        ctx = self.live_ctx(project)
        if ctx is None:
            return []
        try:
            note = rules_note(refresh_orchestrator_rules(ctx))
        except (OSError, RuntimeError, HerdrError) as e:
            return [f"orchestrator 규칙 파일을 다시 쓰지 못했습니다: {e}"]
        return [note] if note else []

    def save_config(self, project: Project, body: dict) -> dict:
        from .init_cmd import write_config
        data = body.get("data")

        def verify() -> str | None:
            text = project.config_path.read_text() if project.config_path.exists() else None
            if (digest(text) if text is not None else None) != body.get("version"):
                raise ApiError(409, "그 사이 config.yaml이 바뀌었습니다. 새로 불러온 뒤 다시 저장하세요")
            return text

        written: list[str] = []  # digest of exactly what this save wrote

        def write() -> None:
            write_config(project, data)
            written.append(digest(project.config_path.read_text()))

        current = verify()
        issues = self.check(project, data)
        if any(i["level"] == "error" for i in issues):
            raise ApiError(422, "오류가 있어 저장하지 않았습니다")
        renames = body.get("renames") or {}
        if not isinstance(renames, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                    for k, v in renames.items()):
            raise ApiError(400, "renames는 {이전 탭 ID: 새 탭 ID} 객체여야 합니다")
        copies = body.get("copies") or {}
        if not _str_map(copies):
            raise ApiError(400, "copies는 {새 멤버: 원본 멤버} 객체여야 합니다")
        old_cfg = check_file(project.config_path, which=self.which)[0] if current is not None else None
        role_texts = body.get("role_texts") or {}
        if not _str_map(role_texts):
            raise ApiError(400, "role_texts는 {멤버: 역할 상세 전문} 객체여야 합니다")
        member_renames = body.get("member_renames") or {}
        if not _str_map(member_renames):
            raise ApiError(400, "member_renames는 {저장된 이름: 새 이름} 객체여야 합니다")
        tabs = data.get("tabs") if isinstance(data, dict) else None
        renames = {o: n for o, n in renames.items() if o != n and isinstance(tabs, dict) and n in tabs}
        moved: list[str] = []
        paths: list = []  # step texts this save rewrote: the page takes them over
        if renames and current is not None:
            from .tabrename import RenameError, move_work_in_data, rename_tabs
            for old, new in renames.items():
                paths += move_work_in_data(data, old, new)
                tab = tabs.get(new) or {}
                mine = {*(tab.get("agents") or {}), orch_name(new)}
                fix = work_path_fix(old, new)
                role_texts = {k: fix(v) if k in mine else v for k, v in role_texts.items()}
            old_data, _ = load_yaml(project.config_path)
            session = old_data.get("session") if isinstance(old_data, dict) else None
            live = bool(session) and session in self.running_sessions()
            try:
                moved = rename_tabs(project, renames, write, self.herdr(session) if live else None, live,
                                    verify=verify)
            except RenameError as e:
                raise ApiError(409, str(e)) from e
        else:
            with config_lock(project):
                verify()  # again: a title may have been pulled from herdr while this save was being checked
                write()
        self.discard_draft(project)  # the draft is now the saved config
        self.sync_start_modes(project)  # before the titles: a changed start mode changes the "[무인 …]" tag
        renamed = moved + self.sync_live_titles(project)
        followed: list[str] = []
        if member_renames:  # before the role texts: a renamed member keeps its own file
            new_cfg, _ = check_file(project.config_path, which=self.which)
            try:
                followed = roles_mod.follow_member_renames(project, old_cfg, new_cfg, member_renames)
            except OSError as e:
                followed = [f"역할 상세를 옮기지 못했습니다: {e}"]
        kept: list[str] = []
        copied = self.copy_roles(project, old_cfg, copies, kept) + self.write_role_texts(project, role_texts, kept)
        if old_cfg is not None and (old_cfg.raw.get("flows") or {}) != ((data or {}).get("flows") or {}):
            followed += self.sync_orchestrator_rules(project)
        return {"version": written[0], "issues": issues, "renamed": renamed,
                "copied": copied, "role_kept": kept, "followed": followed, "roles": self.role_summary(project),
                "paths": paths}

    def sync_start_modes(self, project: Project) -> None:
        """The UI runs as the user: a saved "start mode" reaches the runtime mode file at once (only while
        the file is still the config's own; an `hctrl auto` interval or its end is left alone)."""
        from types import SimpleNamespace
        from . import unattended as ua
        cfg, _ = check_file(project.config_path, which=self.which)
        if cfg is None:
            return
        explicit.write_deploy_commands(project, cfg.deploy_commands)
        for t in cfg.tabs:
            if t.orchestrator is not None and not t.closed:
                ua.sync_baseline(SimpleNamespace(project=project), t)

    def write_role_texts(self, project: Project, texts: dict[str, str], kept: list[str] | None = None) -> list[str]:
        """Role details written in the page before the member was saved (team template text, tab copy
        edited in the page, a new member): create each one's role file. An existing file is never
        overwritten; its member goes to `kept` so the page can say so."""
        if not texts:
            return []
        cfg, _ = check_file(project.config_path, which=self.which)
        done = []
        for name, text in texts.items():
            m = cfg.member(name) if cfg else None
            if m is None or m.type == "shell":
                continue
            try:
                if roles_mod.write_role_text(project, name, text, roles_mod.role_file(project, m),
                                             reason="hctrl ui (저장 전 작성)"):
                    done.append(name)
                elif kept is not None:
                    kept.append(name)
            except (OSError, RuntimeError):
                continue
        return done

    def copy_roles(self, project: Project, old_cfg, copies: dict[str, str],
                   kept: list[str] | None = None) -> list[str]:
        """Tab copy: give each new member its source's role detail (as its own file, with history).
        Sources come from the config as it was before this save; a member that already has a role
        file keeps it."""
        if not copies or old_cfg is None:
            return []
        new_cfg, _ = check_file(project.config_path, which=self.which)
        refs = self._copy_refs(old_cfg, new_cfg, copies)
        done = []
        for new, src in copies.items():
            m, s = (new_cfg.member(new) if new_cfg else None), old_cfg.member(src)
            if m is None or s is None or m.type == "shell" or s.type == "shell" or new == src:
                continue
            try:
                if not roles_mod.role_file(project, s).exists():
                    continue
                if roles_mod.role_file(project, m).exists():
                    if kept is not None:
                        kept.append(new)
                    continue
                one, detail = roles_mod.effective_role(project, s)
                if m.tab != s.tab:  # names and paths in the text follow the copy
                    detail = rename_refs(work_path_fix(s.tab, m.tab)(detail), refs.get(m.tab, {}))
                roles_mod.write_role(project, m, one, detail, actor="user", reason=f"탭 복사: {src}")
            except (OSError, RuntimeError):  # unreadable source / role_file outside the project
                continue
            done.append(new)
        return done

    @staticmethod
    def _copy_refs(old_cfg, new_cfg, copies: dict[str, str]) -> dict[str, dict[str, str]]:
        """New tab → {name in the source's texts: name in the copy} for its agents and flows (the page copies a tab's
        flows in tab_flows order)."""
        out: dict[str, dict[str, str]] = {}
        if new_cfg is None:
            return out
        for new, src in copies.items():
            m, s = new_cfg.member(new), old_cfg.member(src)
            if m is not None and s is not None and m.tab != s.tab and m.type != "shell":
                out.setdefault(m.tab, {})[src] = new
        for tab, names in out.items():
            source = old_cfg.member(next(iter(names))).tab
            was, now = tab_flows(old_cfg.raw, source), tab_flows(new_cfg.raw, tab)
            if len(was) == len(now):
                names.update(zip(was, now))
        return out

    def sync_live_titles(self, project: Project) -> list[str]:
        """Running session: apply tab titles now (other changes go through `hctrl changes`)."""
        from .up import Ctx, sync_titles
        cfg, _ = check_file(project.config_path, which=self.which)
        if cfg is None or cfg.session not in self.running_sessions():
            return []
        try:
            return sync_titles(Ctx(project, cfg, self.herdr(cfg.session), State(project)))
        except HerdrError:
            return []

    # ---- applying saved changes to a running session (same steps as `hctrl changes`)
    def live_ctx(self, project: Project):
        from .up import Ctx
        cfg, _ = check_file(project.config_path, which=self.which)
        if cfg is None or cfg.session not in self.running_sessions():
            return None
        return Ctx(project, cfg, self.herdr(cfg.session), State(project))

    def get_changes(self, project: Project) -> dict:
        from .watch import default_actions, detect, with_errors
        ctx = self.live_ctx(project)
        if ctx is None:
            return {"running": False, "changes": []}
        return {"running": True, "changes": [{"name": c.name, "type": c.type, "detail": c.detail, "error": c.error,
                                              "error_at": c.error_at, "actions": default_actions(c)}
                                             for c in with_errors(project, detect(ctx))]}

    def apply_changes(self, project: Project, body: dict) -> dict:
        from .watch import apply_change, default_actions, detect, record_failure, save_pending, with_errors
        ctx = self.live_ctx(project)
        if ctx is None:
            raise ApiError(409, "세션이 실행 중이 아니거나 저장된 설정에 오류가 있습니다")
        chosen = body.get("actions") or {}
        results, remaining = [], []
        for ch in with_errors(project, detect(ctx)):
            action = chosen.get(ch.name, "skip")
            if action not in default_actions(ch) or action == "skip":
                remaining.append(ch)
                continue
            try:
                results.append(apply_change(ctx, ch, action))
            except (RuntimeError, KeyError, HerdrError, LockBusy) as e:
                results.append(f"{ch.name}: ✘ {e}")
                record_failure(project, ch, e, echo=True)
                remaining.append(ch)
        save_pending(project, remaining)
        return {"results": results, **self.get_changes(project)}

    # ---- finishing / reopening / restarting a tab (tabops.py, same as hctrl down/tab/restart)
    def tab_status(self, project: Project) -> dict:
        """Per tab: ended?, open windows?, agents and their live status (when the session runs)."""
        cfg, _ = check_file(project.config_path, which=self.which)
        if cfg is None:
            return {"running": False, "tabs": {}}
        from .up import load_sessions
        running = cfg.session in self.running_sessions()
        st = State(project)
        sessions = load_sessions(project)
        live = {}
        if running:
            try:
                live = {a["name"]: a.get("agent_status") for a in self.herdr(cfg.session).agent_list() if a.get("name")}
            except HerdrError:
                live = {}
        tabs = {}
        try:
            ptable = progress.sample(project, cfg, self.herdr(cfg.session), st) if running else {}
        except (OSError, HerdrError):
            ptable = {}
        for t in cfg.tabs:
            members = [{"name": m.name, "type": m.type,
                        "progress": progress.line(ptable, m.name, live.get(m.name)),
                        "status": (live.get(m.name) or ("창 있음" if st.member(m.name) else None)) if m.is_agent
                        else ("창 있음" if st.member(m.name) else None)} for m in t.members]
            tabs[t.name] = {"closed": t.closed, "open": any(st.member(m.name) for m in t.members),
                            "holds": len(hold.items(project, t.name, hold.UNRESOLVED)),
                            "auto": self.auto_data(project, cfg, st, t) if t.orchestrator is not None and not t.closed else None,
                            "worktree": (st["worktrees"].get(t.name) or {}).get("branch"),
                            "sessions": sorted(n for n in sessions if n in {m.name for m in t.members}),
                            "members": members}
        return {"running": running, "tabs": tabs}

    def auto_data(self, project: Project, cfg, st, t) -> dict | None:
        """The tab's unattended state (same function as `hctrl auto`), None when it cannot be read."""
        from . import unattended as ua
        from .up import Ctx
        try:
            return ua.status_data(Ctx(project, cfg, self.herdr(cfg.session), st), t)
        except (OSError, HerdrError, KeyError, ValueError):
            return None

    def tab_auto(self, project: Project, ctx, t, action: str, body: dict) -> dict:
        """`hctrl auto on/off` as the user (same functions as the CLI)."""
        from . import unattended as ua
        from .orchestrator import ScopeError
        if t.orchestrator is None:
            raise ApiError(409, f"탭 '{t.name}'에는 orchestrator가 없어 무인 모드를 쓸 수 없습니다")
        try:
            if action == "auto-off":
                lines = ua.auto_off(ctx, t, "user", "사용자")
            else:
                def num(k):
                    v = body.get(k)
                    if v in (None, ""):
                        return None
                    if isinstance(v, bool) or not isinstance(v, int):
                        raise ValueError(f"{k}는 정수여야 합니다")
                    return v
                ua.auto_on(ctx, t, "user", str(body.get("mode")), for_text=body.get("for") or None,
                           answers=num("answers"), steps=num("steps"), flood_guard=body.get("flood_guard", True) is not False)
                lines = ua.status_lines(ctx, t)
        except ScopeError as e:
            raise ApiError(409, str(e)) from e
        except ValueError as e:
            raise ApiError(400, str(e)) from e
        return {"ok": True, "lines": lines, **self.tab_status(project)}

    def _tab_ctx(self, project: Project):
        from .up import Ctx
        cfg, issues = check_file(project.config_path, which=self.which)
        if cfg is None or any(i.level == "error" for i in issues):
            raise ApiError(409, "저장된 설정에 오류가 있습니다 (먼저 고쳐서 저장하세요)")
        return Ctx(project, cfg, self.herdr(cfg.session), State(project))

    def _task_of(self, ctx, t, flow) -> tuple[Path, str | None]:
        from . import approval, taskcmd
        try:
            path = taskcmd.resolve_path(ctx, t, str(flow) if flow else None)
        except (ValueError, RuntimeError) as e:
            raise ApiError(409, str(e)) from e
        return path, approval.read_text(path)

    def tab_task(self, project: Project, tab: str, flow=None) -> dict:
        """The tab's task.md as the page shows it before [작업 승인]."""
        from . import approval
        ctx = self._tab_ctx(project)
        t = ctx.cfg.tab(tab)
        if t is None:
            raise ApiError(404, f"탭 '{tab}'이 저장된 설정에 없습니다")
        path, text = self._task_of(ctx, t, flow)
        state = approval.STATE_LABELS[approval.state(project, t.name, str(path), text)]
        return {"path": str(path), "text": text, "sha256": None if text is None else approval.task_sha(text),
                "state": state}

    def approve_task(self, ctx, t, body: dict) -> dict:
        """Approval by the user of the text the page showed (its sha256)."""
        from . import approval, loopcmd
        try:
            with loopcmd.start_lock(ctx.project):
                path, text = self._task_of(ctx, t, body.get("flow"))
                if text is None or approval.task_sha(text) != body.get("sha256"):
                    raise ApiError(409, "화면을 연 뒤 task.md가 바뀌었습니다")
                if not loopcmd.has_done_criteria(text):
                    raise ApiError(409, "`완료 기준` 제목과 그 내용이 없어 승인하지 않습니다")
                approval.approve(ctx.project, t.name, str(path), text)
        except LockBusy as e:
            raise ApiError(409, str(e)) from e
        return {"ok": True, "lines": ["작업을 승인했습니다"]}

    def tab_action(self, project: Project, tab: str, action: str, body: dict) -> dict:
        from . import tabops as T
        ctx = self._tab_ctx(project)
        t = ctx.cfg.tab(tab)
        if t is None:
            raise ApiError(404, f"탭 '{tab}'이 저장된 설정에 없습니다")
        if action in ("auto-on", "auto-off"):
            return self.tab_auto(project, ctx, t, action, body)
        if action == "task-approve":
            return self.approve_task(ctx, t, body)
        worktree = body.get("worktree") or "keep"
        if worktree not in ("keep", "remove", "force"):
            raise ApiError(400, "worktree는 keep/remove/force 중 하나")
        live = ctx.cfg.session in self.running_sessions()
        try:
            if action == "plan":  # what ending / deleting would remove, and the worktree's merge state
                info = T.worktree_info(ctx, t)
                return {"files": T.clean_plan(ctx, t), "flows": T.delete_plan(ctx, t), "worktree": info,
                        "worktree_summary": T.worktree_summary(info) if info else None}
            if action in ("finish", "reopen", "restart") and not live and not (action == "finish" and t.closed):
                raise ApiError(409, "세션이 실행 중이 아닙니다 (hctrl로 프로젝트를 연 뒤 다시 하세요)")
            if action == "finish":
                mode = body.get("mode")
                if mode not in T.MODES:
                    raise ApiError(400, "mode는 close/end/delete 중 하나")
                lines = T.finish(ctx, t.name, mode, worktree, body.get("delete_branch", True) is not False)
            elif action == "reopen":
                lines = T.reopen(ctx, t.name, resume=body.get("resume", True) is not False)
            elif action == "restart":
                from .watch import restart
                reset = bool(body.get("reset"))
                resume = body.get("resume", True) is not False
                handoff = body.get("handoff", True) is not False
                name = body.get("name")
                if reset:
                    if name:
                        raise ApiError(400, "초기화(다른 주제로 새로 시작)는 탭 전체에서만 쓸 수 있습니다")
                    lines = T.reset_tab(ctx, t.name, verbose=False)
                elif name:
                    m = ctx.cfg.member(str(name))
                    if m is None or m.tab != t.name or not m.is_agent:
                        raise ApiError(400, f"탭 '{t.name}'의 agent가 아닙니다: {name}")
                    lines = [restart(ctx, m.name, resume=resume, handoff=handoff)]
                else:
                    lines = T.restart_tab(ctx, t.name, resume=resume, handoff=handoff)
            else:
                raise ApiError(404, "없는 동작입니다")
        except T.WorktreeNotMerged as e:
            return {"ok": False, "worktree": e.info, "error": str(e)}
        except (T.TabOpError, RuntimeError, KeyError, HerdrError, LockBusy) as e:
            raise ApiError(409, e.args[0] if isinstance(e, KeyError) and e.args else str(e)) from e
        text = project.config_path.read_text() if project.config_path.exists() else None
        return {"ok": True, "lines": lines, "version": digest(text) if text is not None else None,
                **self.tab_status(project)}

    def _member(self, project: Project, name: str):
        cfg, _ = check_file(project.config_path, which=self.which)
        if cfg is None:
            raise ApiError(409, "저장된 설정에 오류가 있어 역할을 편집할 수 없습니다 (먼저 저장하세요)")
        m = cfg.member(name)
        if m is None or m.type == "shell":
            raise ApiError(404, f"저장된 설정에 agent '{name}'이 없습니다 (먼저 저장하세요)")
        return m

    def get_role(self, project: Project, name: str) -> dict:
        m = self._member(project, name)
        one, detail = roles_mod.effective_role(project, m)
        cfg, _ = check_file(project.config_path, which=self.which)
        return {"one": one, "detail": detail, "type": m.type, "auto": roles_mod.auto_rules(cfg, m)}

    def put_role(self, project: Project, name: str, body: dict) -> dict:
        m = self._member(project, name)
        one, detail = body.get("one"), body.get("detail")
        if not isinstance(one, str) or not isinstance(detail, str):
            raise ApiError(400, "one, detail은 문자열이어야 합니다")
        roles_mod.write_role(project, m, one, detail, actor="user", reason="hctrl ui")
        return self.get_role(project, name)

    def open(self, body: dict) -> dict:
        if self.mode != "launcher":
            raise ApiError(409, "이미 herdr 세션 안입니다. 다른 프로젝트는 일반 터미널에서 hctrl로 여세요")
        project = self.project(str(body.get("name") or ""))
        cfg, issues = check_file(project.config_path, which=self.which)
        if cfg is None:
            raise ApiError(409, "설정이 없거나 오류가 있어 열 수 없습니다: "
                           + "; ".join(i.message for i in issues if i.level == "error"))
        self.choice = project
        self.done.set()
        return {"ok": True, "message": "터미널로 돌아가세요. 세션을 엽니다."}


class _Handler(BaseHTTPRequestHandler):
    ui: UIServer
    server_version = "hctrl-ui"

    def log_message(self, *args) -> None:  # keep the terminal quiet
        pass

    def _send(self, status: int, body: bytes, ctype: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: Any) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.ui.hosts

    def _authed(self) -> bool:
        jar = SimpleCookie(self.headers.get("Cookie", ""))
        got = jar[COOKIE].value if COOKIE in jar else ""
        return secrets.compare_digest(got, self.ui.secret)

    def _guard(self) -> bool:
        if not self._host_ok():
            self._json(403, {"error": "허용되지 않은 Host"})
            return False
        return True

    def do_GET(self) -> None:
        if not self._guard():
            return
        url = urlsplit(self.path)
        q = parse_qs(url.query)
        if url.path == "/" and "t" in q:
            if not self.ui.redeem(q["t"][0]):
                self._send(403, "링크가 만료되었습니다. 터미널에서 다시 여세요.".encode(), "text/plain; charset=utf-8")
                return
            target = "/" + (f"#/project/{quote(q['p'][0], safe='')}" if q.get("p") else "")
            cookie = f"{COOKIE}={self.ui.secret}; HttpOnly; SameSite=Strict; Path=/"
            self._send(303, b"", "text/plain", {"Location": target, "Set-Cookie": cookie})
            return
        if not self._authed():
            self._send(403, "인증되지 않았습니다. 터미널에 표시된 링크로 여세요.".encode(), "text/plain; charset=utf-8")
            return
        if url.path == "/":
            self._send(200, self.ui.page, "text/html; charset=utf-8")
            return
        self._dispatch("GET", url.path, {k: v[0] for k, v in q.items()})

    def _write(self, method: str) -> None:
        if not self._guard():
            return
        if not self._authed():
            self._json(403, {"error": "인증되지 않았습니다"})
            return
        origin = self.headers.get("Origin")
        if origin and origin not in tuple("http://" + h for h in self.ui.hosts):
            self._json(403, {"error": "허용되지 않은 Origin"})
            return
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            self._json(415, {"error": "JSON만 받습니다"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= MAX_BODY:
            self._json(413, {"error": "요청 길이가 잘못되었거나 너무 큽니다"})
            return
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):  # RecursionError: deeply nested
            self._json(400, {"error": "JSON 형식 오류"})
            return
        if not isinstance(body, dict):
            self._json(400, {"error": "JSON 객체여야 합니다"})
            return
        self._dispatch(method, urlsplit(self.path).path, body)

    def do_POST(self) -> None:
        self._write("POST")

    def do_PUT(self) -> None:
        self._write("PUT")

    def _dispatch(self, method: str, path: str, body: Any) -> None:
        self.ui.last_seen = time.monotonic()
        if not path.startswith("/api/"):
            self._json(404, {"error": "없음"})
            return
        try:
            data = json.dumps(self.ui.api(method, path, body), ensure_ascii=False, default=str)
        except ApiError as e:
            self._json(e.status, {"error": str(e)})
            return
        except Exception as e:  # never a traceback in the user's terminal / _hc pane
            self._json(500, {"error": f"{type(e).__name__}: {e}"})
            return
        self._send(200, data.encode(), "application/json; charset=utf-8")


# ------------------------------------------------------------------ runners
def announce(server: UIServer, project: str | None = None) -> str:
    """Open the one-time link. The token is printed only when no browser could be opened: terminal
    text can be read back by other processes (e.g. `herdr pane read` on the _hc pane)."""
    url = server.new_link(project)
    if open_browser(url):
        print(f"✔ hctrl UI: 브라우저를 열었습니다 (http://127.0.0.1:{server.port}, 끝내려면 Ctrl+C)", flush=True)
    else:
        print(f"✔ hctrl UI: {url}\n  브라우저에서 이 주소를 {int(TOKEN_TTL_S // 60)}분 안에 여세요 "
              "(한 번만 쓸 수 있습니다. 끝내려면 Ctrl+C)", flush=True)
    return url


def run_launcher(cwd: Path, start: Project | None = None) -> Project | None:
    """Serve the launcher until a project is chosen (returned) or Ctrl+C (None)."""
    server = UIServer("launcher", cwd=cwd, start=start).start()
    try:
        announce(server, start.name if start else None)
        return server.wait()
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return None
    finally:
        server.stop()


def run_settings(project: Project | None) -> int:
    """Settings-only UI (inside a herdr session). Runs until Ctrl+C."""
    server = UIServer("session", cwd=project.root if project else None, start=project).start()
    try:
        announce(server, project.name if project else None)
        server.done.wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0
