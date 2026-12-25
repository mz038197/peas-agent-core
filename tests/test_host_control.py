"""宿主檢查工具、看到進度、停止回答和限制工具輪；從 Agent.create / Agent.chat 測。"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from fake_model import FakeModel, Hang, ModelRequest, ToolCall, fake_model
from peas_agent import Agent, StopSignal, ToolEvent

WAIT = 20
APIS = pytest.mark.parametrize("responses_api", [False, True], ids=["chat", "responses"])


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with fake_model() as server:
        yield server


@pytest.fixture
def create(model: FakeModel, tmp_path: Path) -> Callable[..., Agent]:
    """建立有 Workspace 工具的 agent，所以設定放在檔案。Workspace 工具 `note(text)` 把文字加到 notes.txt，`broken()` 會出錯，
    `slow()` 做出 started 檔案，等到有 go 檔案才結束。"""
    workspace = tmp_path / "ws"
    (workspace / "tools").mkdir(parents=True)
    (workspace / "tools" / "note.py").write_text(
        "from pathlib import Path\n"
        "from langchain_core.tools import tool\n\n"
        "@tool\ndef note(text: str) -> str:\n"
        '    """Write a note."""\n'
        f"    with open({str(tmp_path / 'notes.txt')!r}, 'a', encoding='utf-8') as f:\n"
        "        f.write(text + '\\n')\n"
        "    return f'noted {text}'\n",
        encoding="utf-8",
    )
    (workspace / "tools" / "broken.py").write_text(
        "from langchain_core.tools import tool\n\n"
        "@tool\ndef broken() -> str:\n"
        '    """Fail."""\n'
        "    raise ValueError('no luck')\n",
        encoding="utf-8",
    )
    (workspace / "tools" / "slow.py").write_text(
        "import time\n"
        "from pathlib import Path\n"
        "from langchain_core.tools import tool\n\n"
        "@tool\ndef slow() -> str:\n"
        '    """Wait."""\n'
        f"    folder = Path({str(tmp_path)!r})\n"
        "    (folder / 'started').touch()\n"
        f"    end = time.monotonic() + {WAIT}\n"
        "    while not (folder / 'go').exists() and time.monotonic() < end:\n"
        "        time.sleep(0.01)\n"
        "    return 'slow is done'\n",
        encoding="utf-8",
    )
    project = tmp_path / "project"
    project.mkdir()

    def make(*, responses_api: bool = False, config: dict[str, Any] | None = None, **options: Any) -> Agent:
        llm = {
            "api_key": "host-key",
            "model": "m",
            "base_url": model.base_url,
            "use_responses_api": responses_api,
        }
        path = tmp_path / "config.json"
        path.write_text(
            json.dumps({"llm": llm, "dream": {"enabled": False}, **(config or {})}), encoding="utf-8"
        )
        return Agent.create(
            config_path=path,
            workspace=workspace,
            project_root=project,
            builtin_tools=["write_file"],
            **options,
        )

    return make


@pytest.fixture
def notes(tmp_path: Path) -> Callable[[], list[str]]:
    path = tmp_path / "notes.txt"
    return lambda: path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def note(text: str) -> ToolCall:
    return ToolCall("note", {"text": text})


def transcript(request: ModelRequest) -> list[tuple[str, str]]:
    """模型看到的對話，不含 system。檢查每個工具要求後面都有自己的結果。"""
    out: list[tuple[str, str]] = []
    if "messages" in request.body:
        rows = request.body["messages"][1:]
        waiting: list[str] = []
        for row in rows:
            if row["role"] == "tool":
                waiting.remove(row["tool_call_id"])
                out.append(("tool", row["content"]))
                continue
            assert waiting == []
            if row.get("tool_calls"):
                waiting = [c["id"] for c in row["tool_calls"]]
                out.extend(("call", c["function"]["arguments"]) for c in row["tool_calls"])
            else:
                out.append((row["role"], row["content"]))
        assert waiting == []
        return out
    called: list[str] = []
    answered: list[str] = []
    for item in request.body["input"]:
        kind = item.get("type", "message")
        if kind == "function_call":
            called.append(item["call_id"])
            out.append(("call", item["arguments"]))
        elif kind == "function_call_output":
            answered.append(item["call_id"])
            out.append(("tool", item["output"]))
        elif kind == "message" and item["role"] not in ("system", "developer"):
            content = item["content"]
            text = content if isinstance(content, str) else "".join(c["text"] for c in content)
            out.append((item["role"], text))
    assert sorted(called) == sorted(answered)
    return out


# --- 工具檢查 ---------------------------------------------------------------


@pytest.mark.parametrize("tool_name", ["note", "write_file"])
def test_a_denied_tool_does_not_run_and_the_model_gets_the_reason(
    model: FakeModel, create: Callable[..., Agent], notes: Any, tmp_path: Path, tool_name: str
) -> None:
    asked: list[tuple[str, dict[str, Any]]] = []

    def check(name: str, args: dict[str, Any]) -> str | None:
        asked.append((name, dict(args)))
        denied = "secret" in json.dumps(args)
        args.clear()  # 宿主改自己拿到的參數，不會改到工具
        return "這個檔案是機密" if denied else None

    def call(text: str) -> ToolCall:
        if tool_name == "note":
            return note(text)
        return ToolCall("write_file", {"path": f"{text}.txt", "content": "x"})

    agent = create(tool_check=check)
    model.script([call("secret"), call("plain")], "answer")

    assert agent.chat("go") == "answer"
    assert agent.end_reason == "done"
    assert asked == [(tool_name, call("secret").args), (tool_name, call("plain").args)]
    denied, allowed = model.requests[1].tool_results
    assert "這個檔案是機密" in denied
    assert not allowed.startswith("Error")
    if tool_name == "note":
        assert notes() == ["plain"]
    else:
        assert [p.name for p in (tmp_path / "project").iterdir()] == ["plain.txt"]


def _raise(_name: str, _args: dict[str, Any]) -> str | None:
    raise KeyError("bug in the host")


def _cancelled(_name: str, _args: dict[str, Any]) -> str | None:
    raise asyncio.CancelledError


@pytest.mark.parametrize("check", [_raise, _cancelled, lambda *_: True, lambda *_: ""])
def test_a_check_without_a_clear_yes_denies(
    model: FakeModel, create: Callable[..., Agent], notes: Any, check: Any
) -> None:
    agent = create(tool_check=check)
    model.script([note("a")], "answer")

    assert agent.chat("go") == "answer"
    assert notes() == []
    assert model.requests[1].tool_results[0].startswith("Error: tool note was not run")


# --- 工具事件 ---------------------------------------------------------------


def test_the_host_hears_each_tool_start_and_end_once(
    model: FakeModel, create: Callable[..., Agent]
) -> None:
    events: list[ToolEvent] = []
    agent = create(tool_check=lambda _name, args: "no" if args.get("text") == "bad" else None)
    model.script([note("a"), note("bad"), ToolCall("broken"), ToolCall("missing")], "answer")

    agent.chat("go", on_tool_event=events.append)

    assert [(e.phase, e.name, e.status) for e in events] == [
        ("start", "note", None),
        ("end", "note", "ok"),
        ("start", "note", None),
        ("end", "note", "denied"),
        ("start", "broken", None),
        ("end", "broken", "error"),
        ("start", "missing", None),
        ("end", "missing", "error"),
    ]
    starts, ends = events[::2], events[1::2]
    assert [e.id for e in starts] == [e.id for e in ends]
    assert len({e.id for e in starts}) == 4
    assert [e.args for e in starts] == [{"text": "a"}, {"text": "bad"}, {}, {}]
    assert [e.result for e in ends] == model.requests[1].tool_results


def test_a_failed_notification_keeps_the_reply(
    model: FakeModel, create: Callable[..., Agent], notes: Any
) -> None:
    def fail(_event: ToolEvent) -> None:
        raise RuntimeError("the screen is gone")

    agent = create()
    model.script([note("a")], "answer")

    assert agent.chat("go", on_tool_event=fail) == "answer"
    assert notes() == ["a"]


# --- 停止 -------------------------------------------------------------------


@APIS
async def test_stop_closes_the_connection_and_the_next_message_works(
    model: FakeModel, create: Callable[..., Agent], responses_api: bool
) -> None:
    """宿主有自己的 event loop，在執行緒裡呼叫 chat，從 event loop 停止。"""
    agent = create(responses_api=responses_api)
    model.script([note("a")], Hang("half a sen"), "answer")
    stop = StopSignal()
    talking = asyncio.Event()
    loop = asyncio.get_running_loop()
    chat = asyncio.create_task(
        asyncio.to_thread(
            agent.chat,
            "first",
            stop=stop,
            on_token=lambda _t: loop.call_soon_threadsafe(talking.set),
        )
    )
    await asyncio.wait_for(talking.wait(), WAIT)
    stop.stop()

    assert await asyncio.wait_for(chat, WAIT) == ""
    assert agent.end_reason == "stopped"
    assert await asyncio.to_thread(model.hang_closed.wait, WAIT)
    assert len(model.requests) == 2

    # 新的 agent 從檔案讀同一個對話，看到的也一樣。
    assert await asyncio.to_thread(agent.chat, "second", stop=StopSignal()) == "answer"
    assert agent.end_reason == "done"
    expected = [
        ("user", "first"),
        ("call", '{"text": "a"}'),
        ("tool", "noted a"),
        ("user", "second"),
    ]
    assert transcript(model.requests[2]) == expected
    model.script("again")
    create(responses_api=responses_api).chat("third")
    assert transcript(model.requests[3]) == [*expected, ("assistant", "answer"), ("user", "third")]


@APIS
def test_stop_works_while_the_model_is_silent(
    model: FakeModel, create: Callable[..., Agent], responses_api: bool
) -> None:
    agent = create(responses_api=responses_api)
    stop = StopSignal()

    def respond(_request: ModelRequest) -> Hang:
        threading.Timer(0.2, stop.stop).start()
        return Hang()

    model.responder = respond
    started = time.monotonic()
    assert agent.chat("first", stop=stop) == ""
    assert time.monotonic() - started < WAIT
    assert agent.end_reason == "stopped"
    assert model.hang_closed.wait(WAIT)
    assert len(model.requests) == 1


def test_stop_before_the_first_call_keeps_the_message(
    model: FakeModel, create: Callable[..., Agent]
) -> None:
    agent = create()
    stop = StopSignal()
    stop.stop()

    assert agent.chat("first", stop=stop) == ""
    assert agent.end_reason == "stopped"
    assert model.requests == []

    assert agent.chat("second") == "ok"
    assert transcript(model.requests[0]) == [("user", "first"), ("user", "second")]


@APIS
def test_a_running_tool_finishes_and_no_other_tool_starts(
    model: FakeModel, create: Callable[..., Agent], notes: Any, tmp_path: Path, responses_api: bool
) -> None:
    stop = StopSignal()
    events: list[ToolEvent] = []
    model.script([ToolCall("slow"), note("b"), note("c")], "answer")
    agent = create(responses_api=responses_api)

    def stop_while_the_tool_runs() -> None:
        end = time.monotonic() + WAIT
        while not (tmp_path / "started").exists() and time.monotonic() < end:
            time.sleep(0.01)
        stop.stop()
        (tmp_path / "go").touch()

    threading.Thread(target=stop_while_the_tool_runs).start()
    assert agent.chat("first", stop=stop, on_tool_event=events.append) == ""
    assert agent.end_reason == "stopped"
    assert len(model.requests) == 1
    assert notes() == []
    assert [(e.phase, e.name, e.status) for e in events] == [
        ("start", "slow", None),
        ("end", "slow", "ok"),
    ]

    assert agent.chat("second") == "answer"
    seen = transcript(model.requests[1])
    assert seen[0] == ("user", "first")
    assert [text for kind, text in seen if kind == "tool"] == [
        "slow is done",
        "[Tool not run: the user stopped the reply]",
        "[Tool not run: the user stopped the reply]",
    ]
    assert seen[-1] == ("user", "second")


def test_stop_during_the_check_does_not_start_the_tool(
    model: FakeModel, create: Callable[..., Agent], notes: Any
) -> None:
    stop = StopSignal()
    events: list[ToolEvent] = []

    def check(_name: str, _args: dict[str, Any]) -> None:
        stop.stop()

    agent = create(tool_check=check)
    model.script([note("a")], "answer")

    assert agent.chat("go", stop=stop, on_tool_event=events.append) == ""
    assert agent.end_reason == "stopped"
    assert notes() == []
    assert [e.status for e in events] == [None, "stopped"]
    assert len(model.requests) == 1


@pytest.mark.parametrize("long_term_memory", [True, False])
def test_stop_during_the_summary_call(
    model: FakeModel, create: Callable[..., Agent], long_term_memory: bool
) -> None:
    """對話太長時先呼叫模型寫摘要；停止也中斷它，不重試，也不把對話當作已經整理。"""
    agent = create(config={"token_budget": 60000}, long_term_memory=long_term_memory)
    model.script("x" * 40000)
    agent.chat("long")

    stop = StopSignal()

    def respond(request: ModelRequest) -> Any:
        assert not request.body.get("stream")
        threading.Timer(0.2, stop.stop).start()
        return Hang()

    model.responder = respond
    assert agent.chat("second", stop=stop) == ""
    assert agent.end_reason == "stopped"
    assert model.hang_closed.wait(WAIT)
    assert len(model.requests) == 2
    assert agent.last_consolidated == 0

    # 下一則訊息再寫一次摘要，然後正常回答。
    model.responder = lambda r: "answer" if r.body.get("stream") else "summary"
    assert agent.chat("third", stop=StopSignal()) == "answer"
    assert agent.end_reason == "done"
    assert transcript(model.requests[-1])[-1] == ("user", "third")


def test_stop_ends_only_its_own_agent(
    model: FakeModel, create: Callable[..., Agent]
) -> None:
    stopped, other = create(session_name="a.jsonl"), create(session_name="b.jsonl")
    stop = StopSignal()
    both = threading.Barrier(3)
    release = threading.Event()

    def respond(request: ModelRequest) -> Any:
        both.wait(WAIT)
        if transcript(request)[-1] == ("user", "stop me"):
            return Hang()
        release.wait(WAIT)
        return "answer"

    model.responder = respond
    results: dict[str, str] = {}
    threads = [
        threading.Thread(target=lambda: results.update(a=stopped.chat("stop me", stop=stop))),
        threading.Thread(target=lambda: results.update(b=other.chat("go on", stop=StopSignal()))),
    ]
    for t in threads:
        t.start()
    both.wait(WAIT)
    stop.stop()
    threads[0].join(WAIT)
    assert results == {"a": ""}
    release.set()
    threads[1].join(WAIT)
    assert results == {"a": "", "b": "answer"}
    assert (stopped.end_reason, other.end_reason) == ("stopped", "done")


async def test_chat_with_a_stop_signal_works_inside_a_running_event_loop(
    model: FakeModel, create: Callable[..., Agent]
) -> None:
    assert create().chat("hi", stop=StopSignal()) == "ok"


def test_a_model_error_is_still_an_error(
    model: FakeModel, create: Callable[..., Agent]
) -> None:
    import openai

    agent = create()
    agent.chat("hi")
    model.responder = lambda _request: 1 / 0  # server 關掉連線，沒有回答
    with pytest.raises(openai.APIConnectionError):
        agent.chat("hi", stop=StopSignal())
    assert agent.end_reason is None


# --- 工具輪的上限 -----------------------------------------------------------


@APIS
def test_the_round_limit_stops_and_the_user_can_ask_to_go_on(
    model: FakeModel, create: Callable[..., Agent], notes: Any, responses_api: bool
) -> None:
    agent = create(responses_api=responses_api, max_tool_rounds=2)
    model.script([note("1"), note("2")], [note("3")], [note("4")], [note("5")], "answer")

    assert agent.chat("go") == ""
    assert agent.end_reason == "round_limit"
    assert notes() == ["1", "2", "3"]
    assert len(model.requests) == 3

    # 每則回答重新算。
    assert agent.chat("continue") == "answer"
    assert agent.end_reason == "done"
    assert notes() == ["1", "2", "3", "5"]
    assert transcript(model.requests[3])[-3:] == [
        ("call", '{"text": "4"}'),
        ("tool", "[Tool not run: the limit of tool rounds for one reply was reached]"),
        ("user", "continue"),
    ]


def test_an_answer_after_the_last_allowed_round_is_a_normal_end(
    model: FakeModel, create: Callable[..., Agent]
) -> None:
    agent = create(max_tool_rounds=2)
    model.script([note("1")], [note("2")], "answer")

    assert agent.chat("go") == "answer"
    assert agent.end_reason == "done"


def test_the_round_limit_must_be_positive(create: Callable[..., Agent]) -> None:
    with pytest.raises(ValueError):
        create(max_tool_rounds=0)


def test_without_a_limit_there_is_no_limit(
    model: FakeModel, create: Callable[..., Agent], notes: Any
) -> None:
    model.script(*([note(str(i))] for i in range(15)), "answer")
    assert create().chat("go") == "answer"
    assert len(notes()) == 15
