"""The test run itself must not touch the user's opencode: no real `opencode service start`, no request to the real
service (a run once left 22 sessions titled 'hctrl o1' / 'hctrl x-orch' in it), no real XDG directories."""
import os
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path

import pytest

from herdr_ctl import oc2
import conftest
from conftest import REAL_OPENCODE_SERVICE, RealOpencodeBlocked, make_ctx, make_project


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    """A script that leaves a mark when run, made to count as the real opencode: if the guard failed, only this runs."""
    mark = tmp_path / "ran"
    exe = tmp_path / "realbin" / "opencode"
    exe.parent.mkdir()
    exe.write_text(f"#!/bin/sh\necho \"$@\" >> {mark}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{exe.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(conftest, "FAKE_ROOTS", [])
    monkeypatch.setattr(conftest, "BLOCKED_OPENCODE", [])
    return exe, mark


@pytest.mark.parametrize("args", [["models"], ["debug", "agents"], ["agent", "list"], ["service", "start"], ["--version"]])
def test_no_opencode_command_is_run(stand_in, args):
    exe, mark = stand_in
    for name in ("opencode", str(exe)):
        with pytest.raises(RealOpencodeBlocked):
            subprocess.run([name, *args], capture_output=True)
        with pytest.raises(RealOpencodeBlocked):
            subprocess.Popen([name, *args])
    assert not mark.exists() and len(conftest.BLOCKED_OPENCODE) == 4


def test_a_link_to_opencode_is_refused_too(stand_in, tmp_path):
    exe, mark = stand_in
    (tmp_path / "oc").symlink_to(exe)
    with pytest.raises(RealOpencodeBlocked):
        subprocess.run([str(tmp_path / "oc"), "models"])
    assert not mark.exists()


def test_a_tests_own_fake_still_runs(tmp_path):
    exe = tmp_path / "opencode"
    exe.write_text("#!/bin/sh\necho 1.19.4\n")
    exe.chmod(0o755)
    assert subprocess.run([str(exe), "--version"], capture_output=True, text=True).stdout.strip() == "1.19.4"


@pytest.mark.skipif(shutil.which("opencode") is None, reason="no opencode on this machine")
def test_child_processes_find_the_stand_in(tmp_path):
    r = subprocess.run(["bash", "-c", "opencode models"], capture_output=True, text=True)
    assert r.returncode == 127 and "never run the real opencode" in r.stderr


def test_ui_server_without_models_does_not_run_opencode(stand_in, tmp_path, monkeypatch):
    from herdr_ctl.ui import UIServer
    _, mark = stand_in
    threads = []

    class Recorded(threading.Thread):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            threads.append(self)
    monkeypatch.setattr(threading, "Thread", Recorded)
    s = UIServer("launcher", cwd=tmp_path, herdr=lambda session=None: None, which=conftest.always_found).start()
    try:
        for t in threads[:-1]:  # the loaders; the last one is the HTTP server
            t.join(20)
    finally:
        s.stop()
    ran = [argv[1:] for argv in conftest.BLOCKED_OPENCODE]
    assert ["models"] in ran and ["agent", "list"] in ran  # both were tried, both refused
    assert not mark.exists()


def test_the_guard_outlives_the_test_that_started_a_thread(stand_in, monkeypatch):
    exe, mark = stand_in
    monkeypatch.undo()  # what a test's teardown does; a loader thread may run after it
    monkeypatch.setattr(conftest, "FAKE_ROOTS", [])
    got = []

    def late():
        try:
            subprocess.run([str(exe), "models"])
        except RealOpencodeBlocked as e:
            got.append(e)
    t = threading.Thread(target=late)
    t.start()
    t.join(10)
    assert got and not mark.exists()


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
