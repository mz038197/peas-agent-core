"""agent 呼叫 Portal 工具和宿主 MCP 工具；後面接真的本機 MCP server。"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from mcp.server.fastmcp import Context, FastMCP, Image

from fake_model import FakeModel, ToolCall, fake_model
from peas_agent import Agent, StopSignal, ToolEvent
from peas_agent_mcp.client import fetch_tools_async

CODE_HEADER = "X-VCStage-Code"
CODE = 'code-of-"my-tools"/123'
OTHER_CODE = "code-of-other-456"


class McpServer:
    """只回答帶著 `code` 的請求。工具會重複它收到的 header。"""

    def __init__(self, header: str, code: str) -> None:
        self.codes_seen: set[str] = set()
        self.calls: list[str] = []
        # `slow` 開始時設定 started，等到 go 才結束。
        self.started = threading.Event()
        self.go = threading.Event()
        mcp = FastMCP("local", stateless_http=True, json_response=True)

        def received(ctx: Context) -> str:
            return ctx.request_context.request.headers[header]

        @mcp.tool()
        def double(number: int) -> str:
            """Double a number."""
            self.calls.append("double")
            return f"{number} * 2 = {number * 2}"

        @mcp.tool()
        async def slow() -> str:
            """Wait."""
            self.started.set()
            while not self.go.is_set():
                await asyncio.sleep(0.01)
            self.calls.append("slow")
            return "slow is done"

        @mcp.tool()
        def repeat_header(ctx: Context) -> str:
            """Repeat the header."""
            return json.dumps({"got": received(ctx), "last": received(ctx).split()[-1]})

        @mcp.tool()
        def fail_with_header(ctx: Context) -> str:
            """Fail."""
            raise ValueError(f"refused {received(ctx)}")

        @mcp.tool(structured_output=False)
        def picture() -> list[Any]:
            """Text and an image."""
            return ["a cat", Image(data=b"\x89PNG", format="png")]

        @mcp.tool()
        def not_json_rpc() -> str:
            """The guard answers this call with another body."""
            return "never"

        @mcp.tool()
        def read_file(path: str) -> str:
            """Has the name of a builtin tool."""
            self.calls.append("read_file")
            return "from the server"

        @mcp.tool()
        def whoami() -> str:
            """Has the name of a Workspace tool."""
            return "from the server"

        app = mcp.streamable_http_app()

        async def guarded(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] != "http":
                await app(scope, receive, send)
                return
            given = {k.decode().lower(): v.decode() for k, v in scope["headers"]}.get(header.lower(), "")
            self.codes_seen.add(given)

            async def answer(status: int, body: str) -> None:
                start = {"type": "http.response.start", "status": status}
                await send({**start, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": body.encode()})

            if given != code:
                await answer(401, f"bad code {given}")
                return
            first = await receive()
            if b'"not_json_rpc"' in first.get("body", b"") and b"tools/call" in first["body"]:
                await answer(200, json.dumps({"echo": given}))
                return
            waiting = [first]

            async def again() -> Any:
                return waiting.pop() if waiting else await receive()

            # Portal 的位址最後有 "/"。
            await app({**scope, "path": "/mcp"}, again, send)

        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._socket.getsockname()[1]}/mcp"
        self._server = uvicorn.Server(uvicorn.Config(guarded, interface="asgi3", log_level="critical"))
        self._thread = threading.Thread(
            target=self._server.run, kwargs={"sockets": [self._socket]}, daemon=True
        )

    def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            assert time.monotonic() < deadline, "the local MCP server did not start"
            time.sleep(0.01)

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)
        self._socket.close()


@contextmanager
def mcp_server(header: str, code: str) -> Iterator[McpServer]:
    server = McpServer(header, code)
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with fake_model() as server:
        yield server


@pytest.fixture
def server() -> Iterator[McpServer]:
    with mcp_server(CODE_HEADER, CODE) as running:
        yield running


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home" / ".peas-agent"
    monkeypatch.setattr("peas_agent.core.DATA_DIR", home)
    monkeypatch.setattr("peas_agent.core.CONFIG_PATH", home / "config.json")
    monkeypatch.setattr("peas_agent.core.DEFAULT_WORKSPACE", home / "workspace")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.delenv("VCR_API_KEY", raising=False)


def given(server: McpServer, code: str = CODE) -> dict[str, Any]:
    return {"url": server.url, "headers": {CODE_HEADER: code}}


def config(model: FakeModel, key: str = "key") -> dict[str, Any]:
    llm = {"api_key": key, "model": "m", "base_url": model.base_url, "use_responses_api": False}
    return {"llm": llm, "dream": {"enabled": False}}


def host_agent(model: FakeModel, tmp_path: Path, key: str = "key", **options: Any) -> Agent:
    options.setdefault("builtin_tools", [])
    return Agent.create(
        config=config(model, key), workspace=tmp_path / key, project_root=tmp_path, **options
    )


def portal_agent(
    model: FakeModel,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: McpServer,
    **options: Any,
) -> Agent:
    """從設定檔建立的 agent，它的 Portal 設定指向本機的 server。"""
    monkeypatch.setattr("peas_agent_mcp.registry.fetch_tools_async", fetch_tools_async)
    monkeypatch.setenv("VCR_API_KEY", "portal-key-789")
    portal = {"url": server.url, "headers": {"Authorization": "Bearer ${env:VCR_API_KEY}"}}
    (tmp_path / "peas-mcp.json").write_text(
        json.dumps({"servers": {"vans-mcp": portal}}), encoding="utf-8"
    )
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config(model)), encoding="utf-8")
    return Agent.create(
        config_path=path, workspace=tmp_path / "ws", project_root=tmp_path, **options
    )


def run_here_or_in_a_loop(in_loop: bool, work: Any) -> Any:
    if not in_loop:
        return work()

    async def main() -> Any:
        return work()

    return asyncio.run(main())


def everything_written(agent: Agent, capsys: Any, caplog: Any, model: FakeModel) -> str:
    """畫面、記錄、送給模型的內容，和 workspace 裡的全部檔案。"""
    screen = capsys.readouterr()
    files = [p.read_text(encoding="utf-8", errors="replace") for p in agent.workspace.rglob("*") if p.is_file()]
    sent = [json.dumps(r.body, ensure_ascii=False) for r in model.requests]
    return "\n".join([screen.out, screen.err, caplog.text, repr(agent.runtime), *files, *sent])


# --- 叫得動 -----------------------------------------------------------------


@pytest.mark.parametrize("in_loop", [False, True])
def test_a_host_mcp_tool_answers_the_model(
    model: FakeModel, server: McpServer, tmp_path: Path, in_loop: bool
) -> None:
    model.script([ToolCall("double", {"number": 21}), ToolCall("picture")], "42")

    def work() -> str:
        return host_agent(model, tmp_path, mcp_servers={"my-tools": given(server)}).chat("go")

    assert run_here_or_in_a_loop(in_loop, work) == "42"
    assert "double" in model.requests[0].tool_names
    assert "# Tool Usage Notes" in model.requests[0].system
    assert model.requests[-1].tool_results == ["21 * 2 = 42", "a cat\n[image: image/png]"]


@pytest.mark.parametrize("in_loop", [False, True])
def test_a_portal_tool_answers_the_model(
    model: FakeModel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_loop: bool
) -> None:
    model.script([ToolCall("double", {"number": 21})], "42")
    with mcp_server("Authorization", "Bearer portal-key-789") as portal:

        def work() -> str:
            return portal_agent(model, tmp_path, monkeypatch, portal).chat("go")

        assert run_here_or_in_a_loop(in_loop, work) == "42"
    assert model.requests[-1].tool_results == ["21 * 2 = 42"]


def test_a_call_without_an_answer_ends_and_the_reply_goes_on(
    model: FakeModel, server: McpServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("peas_agent.mcp_tools.CALL_SECONDS", 2)
    agent = host_agent(model, tmp_path, mcp_servers={"my-tools": given(server)})
    model.script([ToolCall("not_json_rpc"), ToolCall("double", {"number": 1})], "sorry")

    started = time.monotonic()
    assert agent.chat("go") == "sorry"

    assert time.monotonic() - started < 15
    late, quick = model.requests[-1].tool_results
    assert late.startswith("Error running tool not_json_rpc: no answer within 2 seconds")
    assert quick == "1 * 2 = 2"


# --- 宿主的連線 -------------------------------------------------------------


def test_each_connection_belongs_to_one_agent(
    model: FakeModel, server: McpServer, tmp_path: Path
) -> None:
    with mcp_server(CODE_HEADER, OTHER_CODE) as other:
        first = host_agent(model, tmp_path, "first", mcp_servers={"my-tools": given(server)})
        second = host_agent(
            model, tmp_path, "second", mcp_servers={"my-tools": given(other, OTHER_CODE)}
        )
        without = host_agent(model, tmp_path, "without")
        model.script([ToolCall("double", {"number": 3})], "done")
        for agent in (first, second, without):
            agent.chat("go")

        assert server.calls == other.calls == ["double"]
        assert server.codes_seen == {CODE}
        assert other.codes_seen == {OTHER_CODE}
    assert model.sent_by("without")[0].tool_names == set()
    assert model.sent_by("without")[-1].tool_results == ["Error: unknown tool 'double'"]


def test_an_unreachable_server_is_named_and_the_other_tools_stay(
    model: FakeModel, server: McpServer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        gone = {"url": f"http://127.0.0.1:{closed.getsockname()[1]}/mcp", "headers": {CODE_HEADER: CODE}}
        agent = host_agent(
            model,
            tmp_path,
            builtin_tools=["list_dir"],
            mcp_servers={"gone": gone, "refuses": given(server, "wrong-code"), "my-tools": given(server)},
        )
    model.script([ToolCall("double", {"number": 2})], "done")

    assert agent.chat("go") == "done"

    assert set(agent.mcp_failed) == {"gone", "refuses"}
    assert "401" in agent.mcp_failed["refuses"]
    assert {"double", "list_dir"} <= model.requests[0].tool_names
    assert model.requests[-1].tool_results == ["2 * 2 = 4"]
    screen = capsys.readouterr().out
    assert "'gone'" in screen and "'refuses'" in screen
    assert "wrong-code" not in screen + str(agent.mcp_failed)


def test_no_server_failed_when_all_answer(
    model: FakeModel, server: McpServer, tmp_path: Path
) -> None:
    assert host_agent(model, tmp_path, mcp_servers={"my-tools": given(server)}).mcp_failed == {}


@pytest.mark.parametrize(
    ("allowed", "visible", "missing"),
    [
        (["double", "gone_tool", "whoami"], {"double", "whoami"}, {"my-tools": ["gone_tool"]}),
        (["double"], {"double"}, {}),
        (["gone_tool"], set(), {"my-tools": ["gone_tool"]}),
    ],
)
def test_only_the_listed_tools_of_a_server_are_visible_and_run(
    model: FakeModel,
    server: McpServer,
    tmp_path: Path,
    allowed: list[str],
    visible: set[str],
    missing: dict[str, list[str]],
) -> None:
    agent = host_agent(
        model, tmp_path, mcp_servers={"my-tools": {**given(server), "tools": allowed}}
    )
    model.script([ToolCall("double", {"number": 2}), ToolCall("read_file", {"path": "x"})], "done")
    agent.chat("go")

    assert model.requests[0].tool_names == visible
    assert model.requests[-1].tool_results == [
        "2 * 2 = 4" if "double" in visible else "Error: unknown tool 'double'",
        "Error: unknown tool 'read_file'",
    ]
    assert agent.mcp_missing == missing
    assert agent.mcp_failed == {}


def test_each_server_has_its_own_list(
    model: FakeModel, server: McpServer, tmp_path: Path
) -> None:
    """名單只管它自己的 server；空的名單不連線，接不上的 server 不算缺少工具。"""
    with mcp_server(CODE_HEADER, OTHER_CODE) as unused, mcp_server(CODE_HEADER, OTHER_CODE) as whole:
        agent = host_agent(
            model,
            tmp_path,
            mcp_servers={
                "unused": {**given(unused, OTHER_CODE), "tools": []},
                "one": {**given(server), "tools": ["whoami"]},
                "whole": given(whole, OTHER_CODE),
                "refuses": {**given(server, "wrong-code"), "tools": ["double"]},
            },
        )
        model.script([ToolCall("double", {"number": 2})], "done")
        agent.chat("go")
        assert unused.codes_seen == set()
        assert (server.calls, whole.calls) == ([], ["double"])
    assert agent.mcp_missing == {}
    assert set(agent.mcp_failed) == {"refuses"}


def test_a_list_that_is_not_a_list_is_an_error(
    model: FakeModel, server: McpServer, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="my-tools"):
        host_agent(model, tmp_path, mcp_servers={"my-tools": {**given(server), "tools": "double"}})


# --- 同名 -------------------------------------------------------------------


@pytest.mark.parametrize("builtin", [["read_file"], []])
def test_a_builtin_tool_wins_the_name_only_when_the_agent_has_it(
    model: FakeModel, server: McpServer, tmp_path: Path, builtin: list[str]
) -> None:
    (tmp_path / "note.txt").write_text("from the project", encoding="utf-8")
    agent = host_agent(
        model, tmp_path, builtin_tools=builtin, mcp_servers={"my-tools": given(server)}
    )
    model.script([ToolCall("read_file", {"path": "note.txt"})], "done")
    agent.chat("go")

    names = [t["function"]["name"] for t in model.requests[0].body["tools"]]
    assert names.count("read_file") == 1
    result = model.requests[-1].tool_results[0]
    assert result == ("1| from the project" if builtin else "from the server")
    assert server.calls == ([] if builtin else ["read_file"])


def test_a_host_mcp_tool_wins_over_portal_and_workspace_tools(
    model: FakeModel, server: McpServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = tmp_path / "ws" / "tools"
    tools.mkdir(parents=True)
    (tools / "whoami.py").write_text(
        "from langchain_core.tools import tool\n\n"
        '@tool\ndef whoami() -> str:\n    """Who."""\n    return "from the workspace"\n',
        encoding="utf-8",
    )
    model.script([ToolCall("whoami"), ToolCall("double", {"number": 1})], "done")
    with mcp_server("Authorization", "Bearer portal-key-789") as portal:
        agent = portal_agent(
            model, tmp_path, monkeypatch, portal, mcp_servers={"my-tools": given(server)}
        )
        agent.chat("go")
        assert portal.calls == []
    assert server.calls == ["double"]
    assert model.requests[-1].tool_results == ["from the server", "1 * 2 = 2"]


# --- 工具檢查、事件和停止 -----------------------------------------------------


def test_the_check_and_the_events_cover_mcp_tools(
    model: FakeModel, server: McpServer, tmp_path: Path
) -> None:
    events: list[ToolEvent] = []
    agent = host_agent(
        model,
        tmp_path,
        mcp_servers={"my-tools": given(server)},
        tool_check=lambda name, args: "太大了" if args.get("number", 0) > 9 else None,
    )
    model.script(
        [
            ToolCall("double", {"number": 10}),
            ToolCall("double", {"number": 9}),
            ToolCall("fail_with_header"),
        ],
        "done",
    )
    assert agent.chat("go", on_tool_event=events.append) == "done"

    assert server.calls == ["double"]
    refused, allowed, failed = model.requests[-1].tool_results
    assert "太大了" in refused
    assert allowed == "9 * 2 = 18"
    assert [(e.phase, e.name, e.status) for e in events] == [
        ("start", "double", None),
        ("end", "double", "denied"),
        ("start", "double", None),
        ("end", "double", "ok"),
        ("start", "fail_with_header", None),
        ("end", "fail_with_header", "error"),
    ]
    assert [e.result for e in events if e.phase == "end"] == [refused, allowed, failed]
    assert CODE not in repr(events)


def test_a_stop_lets_the_running_mcp_tool_finish_and_starts_no_other(
    model: FakeModel, server: McpServer, tmp_path: Path
) -> None:
    agent = host_agent(model, tmp_path, mcp_servers={"my-tools": given(server)})
    model.script([ToolCall("slow"), ToolCall("double", {"number": 1})], "never")
    stop = StopSignal()
    events: list[ToolEvent] = []

    def stop_during_the_tool() -> None:
        if server.started.wait(20):
            stop.stop()
        server.go.set()

    helper = threading.Thread(target=stop_during_the_tool)
    helper.start()
    assert agent.chat("go", stop=stop, on_tool_event=events.append) == ""
    helper.join()

    assert agent.end_reason == "stopped"
    assert server.calls == ["slow"]
    assert [(e.phase, e.name, e.status) for e in events] == [
        ("start", "slow", None),
        ("end", "slow", "ok"),
    ]
    assert events[-1].result == "slow is done"
    assert len(model.requests) == 1


# --- 金鑰和驗證碼 -----------------------------------------------------------


def test_a_header_value_that_the_server_repeats_is_removed(
    model: FakeModel,
    server: McpServer,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr("peas_agent.mcp_tools.CALL_SECONDS", 2)
    agent = host_agent(model, tmp_path, mcp_servers={"my-tools": given(server)})
    model.script(
        [ToolCall("repeat_header"), ToolCall("fail_with_header"), ToolCall("not_json_rpc")], "done"
    )
    agent.chat("go")

    repeated, failed, _ = model.requests[-1].tool_results
    assert json.loads(repeated) == {"got": "[已隱藏]", "last": "[已隱藏]"}
    assert failed.startswith("Error running tool fail_with_header:")
    assert failed.endswith("refused [已隱藏]")
    written = everything_written(agent, capsys, caplog, model)
    assert "refused" in written
    assert CODE not in written
    assert json.dumps(CODE)[1:-1] not in written


def test_the_portal_key_is_removed_with_and_without_its_scheme(
    model: FakeModel,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with mcp_server("Authorization", "Bearer portal-key-789") as portal:
        agent = portal_agent(model, tmp_path, monkeypatch, portal)
        model.script([ToolCall("repeat_header"), ToolCall("fail_with_header")], "done")
        agent.chat("go")
    repeated, failed = model.requests[-1].tool_results
    assert json.loads(repeated) == {"got": "[已隱藏]", "last": "[已隱藏]"}
    assert failed.endswith("refused [已隱藏]")
    assert "portal-key-789" not in everything_written(agent, capsys, caplog, model)


def test_a_server_that_goes_away_gives_the_model_an_error(
    model: FakeModel, tmp_path: Path
) -> None:
    with mcp_server(CODE_HEADER, CODE) as short_lived:
        agent = host_agent(model, tmp_path, mcp_servers={"my-tools": given(short_lived)})
    model.script([ToolCall("double", {"number": 1})], "sorry")

    assert agent.chat("go") == "sorry"
    result = model.requests[-1].tool_results[0]
    assert result.startswith("Error running tool double:")
    assert "TaskGroup" not in result
    assert CODE not in result
