"""本機連接埠上的假模型（Chat Completions 和 Responses API 格式）。給從 Agent.create / Agent.chat 測的測試用。"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# 生圖（`/images`）的回答；不經過 `responder`。
IMAGE_BASE64 = "aW1hZ2U="


@dataclass
class ToolCall:
    """假模型的回答：要求使用一個工具。"""

    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class Hang:
    """假模型的回答：說出 `text` 以後不結束，直到呼叫端關掉連線。空的 `text` 是還沒開始回答。"""

    text: str = ""


@dataclass
class ModelRequest:
    """假模型收到的一次呼叫。"""

    key: str
    body: dict[str, Any]
    # 名稱是小寫。
    headers: dict[str, str] = field(default_factory=dict)
    path: str = ""

    @property
    def model(self) -> str:
        return str(self.body.get("model"))

    @property
    def tool_names(self) -> set[str]:
        return {(t.get("function") or t)["name"] for t in self.body.get("tools") or []}

    @property
    def system(self) -> str:
        return str(self.body["messages"][0]["content"])

    @property
    def tool_results(self) -> list[str]:
        return [str(m["content"]) for m in self.body["messages"] if m["role"] == "tool"]


Reply = str | list[ToolCall] | Hang


class FakeModel:
    """`responder` 決定每次的回答；它在 server 的執行緒裡執行，可以在裡面等待。"""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.requests: list[ModelRequest] = []
        self.responder: Callable[[ModelRequest], Reply] = lambda _request: "ok"
        # 呼叫端關掉了 `Hang` 的連線。
        self.hang_closed = threading.Event()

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


def _response_items(reply: Reply, number: int) -> list[dict[str, Any]]:
    if isinstance(reply, str):
        part = {"type": "output_text", "text": reply, "annotations": []}
        return [
            {
                "type": "message",
                "id": f"msg_{number}",
                "role": "assistant",
                "status": "completed",
                "content": [part],
            }
        ]
    assert isinstance(reply, list)
    return [
        {"type": "reasoning", "id": f"rs_{number}", "summary": []},
        *(
            {
                "type": "function_call",
                "id": f"fc_{number}_{i}",
                "call_id": f"call_{number}_{i}",
                "name": c.name,
                "arguments": json.dumps(c.args),
                "status": "completed",
            }
            for i, c in enumerate(reply)
        ),
    ]


def _responses_events(request: ModelRequest, reply: Reply, number: int) -> bytes:
    """Responses API 的串流；`Hang` 只有開頭的部分。"""
    base = {
        "id": f"resp_{number}",
        "object": "response",
        "created_at": 0,
        "model": request.model,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }
    events: list[dict[str, Any]] = [
        {"type": "response.created", "response": {**base, "status": "in_progress", "output": []}}
    ]
    hang = isinstance(reply, Hang)
    items = _response_items(reply.text if isinstance(reply, Hang) else reply, number)
    for index, item in enumerate(items):
        at = {"output_index": index}
        started = {**item, "status": "in_progress"}
        if item["type"] == "message":
            started["content"] = []
        if item["type"] == "function_call":
            started["arguments"] = ""
        events.append({"type": "response.output_item.added", "item": started, **at})
        if item["type"] == "message":
            text_at = {"item_id": item["id"], "content_index": 0, **at}
            text = item["content"][0]["text"]
            events.append({"type": "response.output_text.delta", "delta": text, "logprobs": [], **text_at})
        if item["type"] == "function_call":
            events.append(
                {
                    "type": "response.function_call_arguments.delta",
                    "delta": item["arguments"],
                    "item_id": item["id"],
                    **at,
                }
            )
        if not hang:
            events.append({"type": "response.output_item.done", "item": item, **at})
    if not hang:
        usage = {
            "input_tokens": 1,
            "output_tokens": 1,
            "total_tokens": 2,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }
        done = {**base, "status": "completed", "output": items, "usage": usage}
        events.append({"type": "response.completed", "response": done})
    return b"".join(
        f"event: {e['type']}\ndata: {json.dumps({**e, 'sequence_number': i})}\n\n".encode()
        for i, e in enumerate(events)
    )


@contextmanager
def fake_model() -> Iterator[FakeModel]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            key = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            headers = {name.lower(): value for name, value in self.headers.items()}
            request = ModelRequest(key, json.loads(raw), headers, self.path)
            model.requests.append(request)
            if self.path.endswith("/images"):
                self.send_payload(json.dumps({"data": [{"b64_json": IMAGE_BASE64}]}).encode())
                return
            reply = model.responder(request)
            if self.path.endswith("/responses") and not (request.body.get("stream") or isinstance(reply, Hang)):
                events = _responses_events(request, reply, len(model.requests)).decode()
                last = events.strip().rsplit("data: ", 1)[1]
                self.send_payload(json.dumps(json.loads(last)["response"]).encode())
                return
            if self.path.endswith("/responses") or isinstance(reply, Hang):
                self.send_stream(request, reply)
                return
            message = _message(reply)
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
            self.send_payload(payload, content_type)

        def send_payload(self, payload: bytes, content_type: str = "application/json") -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def send_stream(self, request: ModelRequest, reply: Reply) -> None:
            self.close_connection = True
            if reply != Hang():
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                if self.path.endswith("/responses"):
                    payload = _responses_events(request, reply, len(model.requests))
                else:
                    assert isinstance(reply, Hang)
                    chunk = {
                        "id": "fake",
                        "created": 0,
                        "model": request.model,
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": _message(reply.text)}],
                    }
                    payload = f"data: {json.dumps(chunk)}\n\n".encode()
                self.wfile.write(payload)
            if isinstance(reply, Hang):
                self.connection.settimeout(30)
                try:
                    closed = self.connection.recv(1) == b""
                except TimeoutError:
                    closed = False
                except OSError:
                    closed = True
                if closed:
                    model.hang_closed.set()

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
