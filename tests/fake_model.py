"""本機連接埠上的假模型（Chat Completions 格式）。給從 Agent.create / Agent.chat 測的測試用。"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class ToolCall:
    """假模型的回答：要求使用一個工具。"""

    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class ModelRequest:
    """假模型收到的一次呼叫。"""

    key: str
    body: dict[str, Any]

    @property
    def model(self) -> str:
        return str(self.body.get("model"))

    @property
    def tool_names(self) -> set[str]:
        return {t["function"]["name"] for t in self.body.get("tools") or []}

    @property
    def system(self) -> str:
        return str(self.body["messages"][0]["content"])

    @property
    def tool_results(self) -> list[str]:
        return [str(m["content"]) for m in self.body["messages"] if m["role"] == "tool"]


Reply = str | list[ToolCall]


class FakeModel:
    """`responder` 決定每次的回答；它在 server 的執行緒裡執行，可以在裡面等待。"""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.requests: list[ModelRequest] = []
        self.responder: Callable[[ModelRequest], Reply] = lambda _request: "ok"

    def sent_by(self, key: str) -> list[ModelRequest]:
        return [r for r in self.requests if r.key == key]

    def script(self, *replies: Reply) -> None:
        """依序回答；同一把金鑰各自從第一個開始。"""
        used: dict[str, int] = {}

        def respond(request: ModelRequest) -> Reply:
            index = used.get(request.key, 0)
            used[request.key] = index + 1
            return replies[index]

        self.responder = respond


def _message(reply: Reply) -> dict[str, Any]:
    if isinstance(reply, str):
        return {"role": "assistant", "content": reply}
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "index": i,
                "id": f"call_{i}",
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.args)},
            }
            for i, c in enumerate(reply)
        ],
    }


@contextmanager
def fake_model() -> Iterator[FakeModel]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            key = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            request = ModelRequest(key=key, body=json.loads(raw))
            model.requests.append(request)
            message = _message(model.responder(request))
            finish = "tool_calls" if message.get("tool_calls") else "stop"
            base = {"id": "fake", "created": 0, "model": request.model}
            if request.body.get("stream"):
                chunk = {
                    **base,
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": message, "finish_reason": finish}],
                }
                payload = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
                content_type = "text/event-stream"
            else:
                completion = {
                    **base,
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                }
                payload = json.dumps(completion).encode()
                content_type = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    model = FakeModel(f"http://127.0.0.1:{server.server_port}/v1")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield model
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
