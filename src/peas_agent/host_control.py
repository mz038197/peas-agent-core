"""宿主控制一則回答：停止、工具檢查的結果和工具事件。"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import queue
import ssl
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Literal

import httpx
from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableBinding
from langchain_openai import ChatOpenAI
from openai import DefaultAsyncHttpxClient

EndReason = Literal["done", "stopped", "round_limit"]
ToolStatus = Literal["ok", "error", "denied", "stopped"]
# 工具檢查：拿到工具的名字和參數。只有回傳 None 是可以執行；回傳文字是拒絕的原因。
ToolCheck = Callable[[str, dict[str, Any]], str | None]


@dataclass(frozen=True)
class ToolEvent:
    """一個工具開始或結束。同一次使用的兩個事件有同一個 `id`。"""

    phase: Literal["start", "end"]
    id: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    # 下面兩個只有 end 才有；result 是模型拿到的文字。
    status: ToolStatus | None = None
    result: str | None = None


class Stopped(BaseException):
    """宿主停止了回答。

    不是 Exception：摘要的程式遇到 Exception 會重試，停止後不可以再呼叫模型。
    """


class StopSignal:
    """停止一則回答。每次 `Agent.chat` 用新的一個；`stop()` 可以從任何執行緒呼叫，也不會等待。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopped = False
        self._callbacks: list[Callable[[], None]] = []

    @property
    def stopped(self) -> bool:
        return self._stopped

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            callback()

    def _subscribe(self, callback: Callable[[], None]) -> None:
        """停止時呼叫一次；已經停止就馬上呼叫。"""
        with self._lock:
            if not self._stopped:
                self._callbacks.append(callback)
                return
        callback()

    def _unsubscribe(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)


@lru_cache(maxsize=1)
def _ssl_context() -> ssl.SSLContext:
    return httpx.create_ssl_context()


# OpenAI client 建立時，沒有給的這些值會從環境變數拿（openai 2.41.0）。
_FROM_ENVIRONMENT: dict[str, Any] = {
    "_custom_headers": {},
    "organization": None,
    "project": None,
    "admin_api_key": None,
    "webhook_secret": None,
}


def forget_environment(model: ChatOpenAI) -> None:
    """清掉 client 從環境變數拿的值，讓它只用宿主交付的。"""
    for client in (model.root_client, model.root_async_client):
        for name, empty in _FROM_ENVIRONMENT.items():
            setattr(client, name, copy.copy(empty))


def _with_http_client(model: Any, http_client: httpx.AsyncClient) -> Any:
    """同一個模型，改用這次呼叫自己的連線。"""
    if isinstance(model, RunnableBinding):
        return model.model_copy(update={"bound": _with_http_client(model.bound, http_client)})
    client = model.root_async_client.with_options(http_client=http_client)
    # with_options 會再讀一次環境變數；用原本的值。
    for name in _FROM_ENVIRONMENT:
        setattr(client, name, getattr(model.root_async_client, name))
    return model.model_copy(
        update={
            "root_async_client": client,
            "async_client": client.chat.completions,
            # 只有非同步的呼叫才有這個期限；關掉它，和同步的呼叫一樣只看 request_timeout。
            "stream_chunk_timeout": None,
        }
    )


class StoppableModel:
    """可以停止的模型。停止時馬上關掉連線，並丟出 `Stopped`。

    同步的連線在等資料時，別的執行緒不能安全地關掉它。所以呼叫在另一個執行緒的 event loop
    裡進行，停止時取消它。呼叫 `chat` 的執行緒可以有自己的 event loop。
    """

    def __init__(self, model: Any, stop: StopSignal) -> None:
        self._model = model
        self._stop = stop

    def stream(self, messages: list[BaseMessage]) -> Iterator[Any]:
        return self._call(lambda model: model.astream(messages))

    def invoke(self, messages: list[BaseMessage]) -> Any:
        async def once(model: Any) -> AsyncIterator[Any]:
            yield await model.ainvoke(messages)

        return list(self._call(once))[0]

    def _call(self, start: Callable[[Any], AsyncIterator[Any]]) -> Iterator[Any]:
        if self._stop.stopped:
            raise Stopped
        items: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        # 呼叫端自己提早離開時也用它來關掉連線。
        cancel = StopSignal()

        async def run() -> None:
            loop = asyncio.get_running_loop()
            task = asyncio.current_task()
            assert task is not None

            def cancel_task() -> None:
                # event loop 已經結束時，連線也已經關了。
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(task.cancel)

            cancel._subscribe(cancel_task)
            llm = self._model.bound if isinstance(self._model, RunnableBinding) else self._model
            async with DefaultAsyncHttpxClient(
                verify=_ssl_context(), proxy=llm.openai_proxy or None
            ) as http_client:
                async for item in start(_with_http_client(self._model, http_client)):
                    items.put(("item", item))

        def work() -> None:
            try:
                asyncio.run(run())
            except BaseException as e:  # 交給呼叫端的執行緒丟出
                items.put(("error", e))
            else:
                items.put(("end", None))

        def on_stop() -> None:
            cancel.stop()
            items.put(("stopped", None))

        self._stop._subscribe(on_stop)
        try:
            context = contextvars.copy_context()
            threading.Thread(target=context.run, args=(work,), daemon=True).start()
            while True:
                kind, value = items.get()
                if kind == "end":
                    return
                if self._stop.stopped:
                    raise Stopped
                if kind == "error":
                    raise value
                yield value
        finally:
            self._stop._unsubscribe(on_stop)
            cancel.stop()
