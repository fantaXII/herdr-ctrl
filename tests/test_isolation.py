"""The test run itself must not touch the user's opencode: no real `opencode service start`, no request to the real
service (a run once left 22 sessions titled 'hctrl o1' / 'hctrl x-orch' in it), no real XDG directories."""
import os
import urllib.request
from pathlib import Path

import pytest

from herdr_ctl import oc2
from conftest import REAL_OPENCODE_SERVICE, make_ctx, make_project


def test_xdg_directories_are_per_test(tmp_path):
    for var in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        assert Path(os.environ[var]).parent == tmp_path, var
    assert Path(os.environ["XDG_CONFIG_HOME"]).parent == tmp_path  # (only the live tests keep the real one, see conftest)
    assert not (Path(os.environ["XDG_STATE_HOME"]) / "opencode" / "service.json").exists()
    assert oc2.read_service() is None and oc2.current_service() is None


def test_a_service_start_without_its_own_run_is_refused(monkeypatch):
    spawned = []
    monkeypatch.setattr(oc2.shutil, "which", lambda n: "/usr/bin/opencode")
    monkeypatch.setattr(oc2.subprocess, "run", lambda *a, **k: spawned.append(a))
    with pytest.raises(oc2.OcError, match="실제 opencode service start를 실행하지 않습니다"):
        oc2.ensure_service()
    assert spawned == []  # nothing was started


def test_the_2x_start_path_fails_cleanly_without_a_service(tmp_path, monkeypatch):
    """What CI sees (no opencode, no service): a 2.x agent is not started and the reason is reported, no crash."""
    from herdr_ctl import ocadapter
    from herdr_ctl.up import up
    monkeypatch.setattr(ocadapter, "detect", lambda project, binary=None, run=None: {"path": "/x", "version": "2.4.3", "major": 2})
    report = up(make_ctx(make_project(tmp_path)), start_watch=False)
    assert "시작 실패" in report.attention["x2"]


@pytest.mark.skipif(REAL_OPENCODE_SERVICE is None, reason="no real opencode service on this machine")
def test_the_users_real_service_cannot_be_reached():
    with pytest.raises(AssertionError, match="real opencode service"):
        urllib.request.urlopen(REAL_OPENCODE_SERVICE + "/api/info", timeout=2)
    with pytest.raises(AssertionError, match="real opencode service"):
        oc2.Service(REAL_OPENCODE_SERVICE, "x").request("GET", "/api/session")
    with pytest.raises(AssertionError, match="real opencode service"):  # the same service under another spelling
        urllib.request.urlopen(REAL_OPENCODE_SERVICE.replace("127.0.0.1", "localhost") + "/api/info", timeout=2)


def test_other_local_servers_are_still_reachable(tmp_path):
    """A fake service on another port is what the 2.x tests use: the guard must not get in their way."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/x", timeout=5).status == 200
    finally:
        srv.shutdown()
