"""MCP 工具：Portal 工具和宿主 MCP 工具。

`langchain-mcp-adapters` 給的工具只支援非同步的呼叫。這裡讓它們可以用 `invoke` 呼叫，結果是文字，
而且不含連線的 header 值。
"""

from __future__ import annotations

import asyncio
import contextvars
import json
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import quote

import anyio
from langchain_core.tools import ToolException

# 一次工具呼叫最多等幾秒。vans-mcp 產生圖片最久等 240 秒。
CALL_SECONDS = 300.0

HIDDEN = "[已隱藏]"
# 比這個短的值不當作金鑰；拿掉像 "1" 這樣的值會破壞正常的結果。
_SHORTEST_SECRET = 6


def outside_event_loop[T](work: Callable[[], T]) -> T:
    """執行一個自己會開 event loop 的函式。呼叫的執行緒已經在跑 event loop 時，換一個執行緒。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return work()
    context = contextvars.copy_context()
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(context.run, work).result()


def header_secrets(servers: Iterable[Any]) -> tuple[str, ...]:
    """這些連線的 header 值，和值裡用空白分開的部分（例如 Bearer 後面的金鑰），長的在前面。"""
    found: set[str] = set()
    for server in servers:
        headers = server.get("headers") if isinstance(server, Mapping) else None
        if not isinstance(headers, Mapping):
            continue
        for value in headers.values():
            for part in (str(value).strip(), *str(value).split()):
                # "Bearer" 是格式的名稱，不是金鑰。
                if len(part) >= _SHORTEST_SECRET and part.lower() != "bearer":
                    found |= {part, json.dumps(part)[1:-1], quote(part, safe="")}
    return tuple(sorted(found, key=len, reverse=True))


def hide(text: str, secrets: Iterable[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, HIDDEN)
    return text


def describe_error(error: BaseException) -> str:
    """錯誤的文字。非同步的套件把真正的原因包在 ExceptionGroup 裡。"""
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return str(error) or type(error).__name__


def callable_tools(tools: Iterable[Any], secrets: tuple[str, ...]) -> list[Any]:
    """讓只支援非同步呼叫的工具可以用 `invoke`。其他的工具不變。"""
    return [
        _callable_tool(tool, secrets)
        if getattr(tool, "coroutine", None) is not None and getattr(tool, "func", None) is None
        else tool
        for tool in tools
    ]


def _callable_tool(tool: Any, secrets: tuple[str, ...]) -> Any:
    coroutine = tool.coroutine
    with_artifact = tool.response_format == "content_and_artifact"

    async def call(arguments: dict[str, Any]) -> Any:
        # anyio，不是 asyncio.timeout：MCP client 結束時還會送一個請求，只有 anyio 也會取消它。
        with anyio.move_on_after(CALL_SECONDS):
            return await coroutine(**arguments)
        raise ToolException(
            f"no answer within {CALL_SECONDS:g} seconds. The server can still be at work on it. "
            "Tell the user before you try again."
        )

    def run(**arguments: Any) -> str:
        try:
            result = outside_event_loop(lambda: asyncio.run(call(arguments)))
        except Exception as error:  # noqa: BLE001 - 原本的錯誤可能含 header 的值
            failure = hide(describe_error(error), secrets)
        else:
            return hide(_as_text(result[0] if with_artifact else result), secrets)
        raise ToolException(failure)

    return tool.model_copy(
        update={
            "func": run,
            "coroutine": None,
            "response_format": "content",
            "handle_tool_error": False,
        }
    )


def _as_text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(_block_text(block) for block in content)
    return str(content)


def _block_text(block: Any) -> str:
    if not isinstance(block, dict):
        return str(block)
    if block.get("type") == "text":
        return str(block.get("text", ""))
    if "base64" in block:
        # 檔案的內容太長，也不是文字。
        return f"[{block.get('type')}: {block.get('mime_type')}]"
    return json.dumps(block, ensure_ascii=False)


def load_portal_tools(project_root: Path) -> tuple[list[Any], str | None]:
    """依專案根重讀 Portal 設定並載入工具。失敗時回傳警告，不中斷對話。"""
    from peas_agent_mcp import (
        ensure_mcp_config,
        get_vans_mcp_tools,
        reset_mcp_config_for_tests,
    )
    from peas_agent_mcp.client import servers_to_connections
    from peas_agent_mcp.mcp_config import get_servers

    secrets: tuple[str, ...] = ()
    try:
        # 套件會記住第一次讀到的設定；每次載入都先清掉，改讀這個專案根。
        reset_mcp_config_for_tests()
        config = ensure_mcp_config(project_root=project_root)
        secrets = header_secrets(servers_to_connections(get_servers(config)).values())
        return callable_tools(outside_event_loop(get_vans_mcp_tools), secrets), None
    except Exception as e:
        reason = hide(describe_error(e), secrets)
        return [], f"Portal 工具載入失敗，已略過：{reason}"


def load_host_tools(servers: Mapping[str, Mapping[str, Any]]) -> tuple[list[Any], dict[str, str]]:
    """宿主 MCP 工具，和接不上的 server（名稱 → 原因）。"""
    if not servers:
        return [], {}
    from peas_agent_mcp import load_tools_from_connections

    loaded = outside_event_loop(lambda: asyncio.run(load_tools_from_connections(servers)))
    return callable_tools(loaded.tools, header_secrets(servers.values())), dict(loaded.failed)
