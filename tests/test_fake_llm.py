"""scripts/fake_llm.py: each scenario ends its stream the way docs/opencode-stall-probe.md says."""
import http.client
import json
import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from fake_llm import FakeLLM, scenario_of  # noqa: E402


@pytest.fixture
def srv():
    s = FakeLLM(delay=0, hang=30)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def ask(srv, marker, timeout=30, quiet=None):
    """`timeout`: to connect and get the response headers. `quiet`: then the read timeout for what follows."""
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=timeout)
    conn.request("POST", "/v1/chat/completions", json.dumps({"model": "m", "stream": True,
                 "messages": [{"role": "user", "content": f"hello {marker}"}]}), {"content-type": "application/json"})
    sock = conn.sock  # getresponse() may let go of it; the response reads from the same socket
    res = conn.getresponse()
    if quiet is not None:
        sock.settimeout(quiet)
    return res


def deltas(raw: bytes):
    return [json.loads(ln[6:])["choices"][0] for ln in raw.decode().splitlines()
            if ln.startswith("data: ") and ln != "data: [DONE]"]


def kinds(choices):
    return {k for c in choices for k, v in c["delta"].items() if k != "role" and v}


@pytest.mark.parametrize("marker,want,finish,done", [
    ("[S1]", {"reasoning_content"}, None, False), ("[S1T]", {"reasoning_content", "content"}, None, False),
    ("[S2]", {"reasoning_content"}, "stop", True), ("[S4]", {"content"}, "stop", True), ("", {"content"}, "stop", True)])
def test_streams(srv, marker, want, finish, done):
    raw = ask(srv, marker).read()
    choices = deltas(raw)
    assert kinds(choices) == want and choices[-1]["finish_reason"] == finish and (b"[DONE]" in raw) is done


def test_s1b_cuts_the_response(srv):
    with pytest.raises((http.client.IncompleteRead, ConnectionError)):
        ask(srv, "[S1B]").read()


def test_s3_stays_open_and_silent(srv):
    res = ask(srv, "[S3]", quiet=0.5)
    with pytest.raises((socket.timeout, TimeoutError)):
        res.read()


def test_s5_is_a_503(srv):
    assert ask(srv, "[S5]").status == 503 and srv.requests == ["S5"]


def test_which_scenario():
    msg = lambda text: {"model": "m", "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}]}  # noqa: E731
    assert scenario_of(msg("x [s3]"), "S4") == "S3" and scenario_of(msg("x"), "S2") == "S2"
    assert scenario_of({**msg("[S3]"), "model": "title"}, "S1") == "S4" and scenario_of({"model": "s1"}, "S4") == "S1"
