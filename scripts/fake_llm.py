#!/usr/bin/env python3
"""A fake OpenAI-compatible LLM that fails in chosen ways, to see what an agent CLI makes of it (docs/opencode-stall-probe.md).

The scenario of a chat request is, in this order: the model name when it is a scenario (`s1` .. `s5`), a `[S1]` marker in
the last user message, else --scenario. A title-generation request (model `title`) always gets a normal answer.

    S1   reasoning deltas, then the stream ends: no finish_reason, no [DONE] (the HTTP response itself is complete)
    S1T  like S1 with some answer text before the end
    S1B  reasoning deltas, then the connection is cut inside the HTTP response (a network failure)
    S2   reasoning only, finish_reason=stop, [DONE]: no answer text
    S3   reasoning deltas, then silence with the connection open
    S4   a normal answer (text, stop): the control
    S5   HTTP 503 (the CLI's own retry)

    python3 scripts/fake_llm.py --port 18765
    provider: "@ai-sdk/openai-compatible", baseURL http://127.0.0.1:18765/v1, any apiKey
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCENARIOS = ("S1", "S1T", "S1B", "S2", "S3", "S4", "S5")
REASONING = ("Let me think", " about this", " step by step.")
TEXT = ("Hello", " from the", " fake model.")
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
MARK_RE = re.compile(r"\[(S\d[TB]?)\]", re.I)


def scenario_of(body: dict, default: str) -> str:
    model = str(body.get("model") or "").upper()
    if model == "TITLE":
        return "S4"
    if model in SCENARIOS:
        return model
    users = [m for m in body.get("messages") or [] if isinstance(m, dict) and m.get("role") == "user"]
    if users:
        content = users[-1].get("content")
        text = content if isinstance(content, str) else " ".join(str(p.get("text") or "") for p in content or [] if isinstance(p, dict))
        marks = [m.upper() for m in MARK_RE.findall(text) if m.upper() in SCENARIOS]
        if marks:
            return marks[-1]
    return default


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _log(self, text: str) -> None:
        if not self.server.quiet:
            print(f"{time.time():.3f} {text}", file=sys.stderr, flush=True)

    def _json(self, status: int, data: dict) -> None:
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def _event(self, delta: dict, finish: str | None = None, usage: dict | None = None) -> None:
        obj = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": int(time.time()), "model": "fake",
               "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        if usage:
            obj["usage"] = usage
        self._chunk(f"data: {json.dumps(obj)}\n\n".encode())
        time.sleep(self.server.delay)

    def do_GET(self):
        self._json(200, {"object": "list", "data": [{"id": "m", "object": "model"}]})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        sc = scenario_of(body, self.server.scenario)
        self._log(f"{sc} POST {self.path} model={body.get('model')} stream={bool(body.get('stream'))}")
        self.server.requests.append(sc)
        if sc == "S5":
            return self._json(503, {"error": {"message": "fake 503 overloaded", "type": "server_error"}})
        if not body.get("stream"):
            return self._json(200, {"id": "chatcmpl-fake", "object": "chat.completion", "model": "fake", "usage": USAGE,
                                    "choices": [{"index": 0, "finish_reason": "stop",
                                                 "message": {"role": "assistant", "content": "".join(TEXT)}}]})
        try:
            self._stream(sc)
        except (BrokenPipeError, ConnectionResetError):
            self._log(f"{sc} client closed")

    def _stream(self, sc: str) -> None:
        self.close_connection = True
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")
        self.send_header("connection", "close")
        self.end_headers()
        self._event({"role": "assistant", "content": ""})
        if sc != "S4":
            for piece in REASONING:
                self._event({"reasoning_content": piece})
        if sc in ("S1T", "S4"):
            for piece in TEXT:
                self._event({"content": piece})
        if sc == "S1B":
            self.wfile.write(b"400\r\ndata: {")  # a chunk that announces more than it delivers
            self.wfile.flush()
            return
        if sc == "S3":
            end = time.time() + self.server.hang
            while time.time() < end and not self.server.closing:
                if self._gone():
                    self._log("S3 client closed")
                    return
                time.sleep(0.1)
            return
        if sc in ("S2", "S4"):
            self._event({}, "stop", USAGE)
            self._chunk(b"data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")  # the end of the HTTP response
        self.wfile.flush()

    def _gone(self) -> bool:
        import select
        import socket
        if not select.select([self.connection], [], [], 0)[0]:
            return False
        try:
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True


class FakeLLM(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0, scenario: str = "S4", delay: float = 0.05, hang: float = 3600.0, quiet: bool = True):
        super().__init__(("127.0.0.1", port), Handler)
        self.scenario, self.delay, self.hang, self.quiet = scenario.upper(), delay, hang, quiet
        self.requests: list[str] = []  # the scenario of every request, in order
        self.closing = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/v1"

    def shutdown(self) -> None:
        self.closing = True
        super().shutdown()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=18765)
    ap.add_argument("--scenario", default="S4", choices=SCENARIOS)
    ap.add_argument("--delay", type=float, default=0.3, help="seconds between chunks")
    ap.add_argument("--hang", type=float, default=3600.0, help="S3: how long the connection stays open")
    a = ap.parse_args(argv)
    srv = FakeLLM(a.port, a.scenario, a.delay, a.hang, quiet=False)
    print(f"fake LLM at {srv.url}", file=sys.stderr, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
