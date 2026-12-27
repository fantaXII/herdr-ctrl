#!/usr/bin/env python3
"""A fake OpenAI-compatible LLM that makes tool calls, to try hctrl's approval path with no account
(docs/hctrl_nonstop.md §9.0). `scripts/fake_llm.py` cannot call tools.

    python3 scripts/fake_tool_llm.py <port> <log.jsonl>

For every marker in the last user message it makes one tool call, one per turn, then answers "DONE":
`[CMD]git push[/CMD]` calls the shell tool; `[TOOL:read]{"path": ".env"}[/TOOL]` calls that tool.
Every request body is appended to the log: what a refused call returned to the model is in its `tool` messages.
"""
from __future__ import annotations

import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# whichever opens first wins, so a [CMD] inside a tool's payload (a subagent's prompt) is that payload's
MARK_RE = re.compile(r"\[(?:TOOL:([a-z_]+)\](.*?)\[/TOOL|CMD\](.*?)\[/CMD)\]", re.S)


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return " ".join(str(p.get("text") or "") for p in content or [] if isinstance(p, dict))


def reply(body: dict) -> dict:
    """The assistant message for a request: the next tool call that is still due, or the final text."""
    msgs = body.get("messages") or []
    tools = [t["function"]["name"] for t in body.get("tools") or [] if isinstance(t, dict) and t.get("function")]
    shell = next((t for t in tools if t in ("shell", "bash")), None)
    users = [m for m in msgs if m.get("role") == "user"]
    marks = MARK_RE.findall(text_of(users[-1].get("content"))) if users else []
    done = 0
    for m in reversed(msgs):
        if m.get("role") == "user":
            break
        done += m.get("role") == "tool"
    if shell and done < len(marks):
        tool, payload, command = marks[done]
        payload = payload if tool else command
        name, args = (tool, payload.strip()) if tool else (
            shell, json.dumps({"command": payload.strip("\n"), "description": "probe"}))
        return {"role": "assistant", "tool_calls": [{"index": 0, "id": f"call_{done}_{time.time_ns()}",
                                                     "type": "function", "function": {"name": name, "arguments": args}}]}
    return {"role": "assistant", "content": "DONE"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    log_path = "llm.jsonl"

    def log_message(self, *a):
        pass

    def _json(self, obj) -> None:
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json({"object": "list", "data": [{"id": "m1", "object": "model"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time(), "body": body}, ensure_ascii=False) + "\n")
        message = reply(body)
        finish = "tool_calls" if "tool_calls" in message else "stop"
        head = {"id": "x", "created": int(time.time()), "model": body.get("model")}
        usage = {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}
        if not body.get("stream"):
            self._json({**head, "object": "chat.completion", "usage": usage,
                        "choices": [{"index": 0, "message": message, "finish_reason": finish}]})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for choice, extra in (({"index": 0, "delta": message}, {}),
                              ({"index": 0, "delta": {}, "finish_reason": finish}, {"usage": usage})):
            chunk = {**head, "object": "chat.completion.chunk", "choices": [choice], **extra}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def main() -> None:
    Handler.log_path = sys.argv[2]
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()


if __name__ == "__main__":
    main()
