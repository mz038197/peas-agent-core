"""宿主關掉長期記憶和 Dream 後，每個對話分開；宿主也決定對話存在哪裡。"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fake_model import FakeModel, ModelRequest, ToolCall, fake_model
from peas_agent import Agent

# 預算的一半是 30000 字；system prompt 大約用掉一萬多字。
BUDGET = 60000
FILLER = "填" * 5000
SUMMARY = "摘要：學生的貓叫麻糬"


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with fake_model() as server:
        yield server


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "home" / ".peas-agent"
    monkeypatch.setattr("peas_agent.core.DATA_DIR", root)
    monkeypatch.setattr("peas_agent.core.CONFIG_PATH", root / "config.json")
    monkeypatch.setattr("peas_agent.core.DEFAULT_WORKSPACE", root / "workspace")


def make_agent(model: FakeModel, tmp_path: Path, **options: Any) -> Agent:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    config = {
        "llm": {
            "api_key": "host-key",
            "model": "m",
            "base_url": model.base_url,
            "use_responses_api": False,
        },
        "token_budget": BUDGET,
        **options.pop("config", {}),
    }
    return Agent.create(
        **{
            "workspace": tmp_path / "workspace",
            "project_root": project,
            "config": config,
            "builtin_tools": [],
            "long_term_memory": False,
            **options,
        }
    )


def is_summary_call(request: ModelRequest) -> bool:
    """聊天用串流，摘要不用。"""
    return not request.body.get("stream")


def answer_with_summary(request: ModelRequest) -> str:
    return SUMMARY if is_summary_call(request) else "ok"


def sent_text(request: ModelRequest) -> str:
    return json.dumps(request.body["messages"], ensure_ascii=False)


def chat_until_summary(agent: Agent, model: FakeModel) -> int:
    """聊到第一次摘要為止；回傳送出的訊息數。"""
    for turn in range(20):
        agent.chat(f"第{turn}則 {FILLER}")
        if any(is_summary_call(r) for r in model.requests):
            return turn + 1
    raise AssertionError("沒有做摘要")


def dream_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("dream-")]


# --- Dream ------------------------------------------------------------------


@pytest.mark.parametrize("memory_on", [True, False])
def test_dream_starts_only_with_long_term_memory(
    model: FakeModel, tmp_path: Path, memory_on: bool
) -> None:
    workspace = tmp_path / f"dream-workspace-{memory_on}"
    agent = make_agent(
        model,
        tmp_path,
        workspace=workspace,
        long_term_memory=memory_on,
        config={"dream": {"enabled": True, "cross_session_timing": "each_chat"}},
    )
    from peas_agent.dream_scheduler import _schedulers

    try:
        agent.chat("hi")
        started = f"dream-scheduler-{workspace.name}" in dream_threads()
        assert started is memory_on
        assert len(model.requests) == 1
    finally:
        scheduler = _schedulers.pop(str(workspace.resolve()), None)
        if scheduler is not None:
            scheduler.stop()


def test_dream_by_hand_calls_no_model_when_memory_is_off(
    model: FakeModel, tmp_path: Path
) -> None:
    (tmp_path / "workspace" / "memory").mkdir(parents=True)
    (tmp_path / "workspace" / "memory" / "history.jsonl").write_text(
        '{"cursor": 1, "timestamp": "t", "content": "old"}\n', encoding="utf-8"
    )
    agent = make_agent(model, tmp_path)
    assert agent.dream() is False
    assert dream_threads() == []
    with pytest.raises(RuntimeError, match="長期記憶"):
        agent.memory_summary()
    assert model.requests == []


# --- 對話分開 ---------------------------------------------------------------


def write_long_term_memory(workspace: Path) -> list[str]:
    """別的對話留在 workspace 的內容。"""
    memory = workspace / "memory"
    memory.mkdir(parents=True)
    (memory / "MEMORY.md").write_text("從前的 MEMORY", encoding="utf-8")
    (memory / "history.jsonl").write_text(
        '{"cursor": 1, "timestamp": "t", "content": "從前的 HISTORY"}\n', encoding="utf-8"
    )
    (workspace / "SOUL.md").write_text("從前的 SOUL", encoding="utf-8")
    (workspace / "USER.md").write_text("從前的 USER", encoding="utf-8")
    return ["從前的 MEMORY", "從前的 HISTORY", "從前的 SOUL", "從前的 USER"]


@pytest.mark.parametrize("memory_on", [True, False])
def test_the_model_sees_the_memory_files_only_with_long_term_memory(
    model: FakeModel, tmp_path: Path, memory_on: bool
) -> None:
    workspace = tmp_path / "workspace"
    remembered = write_long_term_memory(workspace)
    (workspace / "AGENTS.md").write_text("宿主寫的指示", encoding="utf-8")
    make_agent(
        model, tmp_path, long_term_memory=memory_on, config={"dream": {"enabled": False}}
    ).chat("hi")
    system = model.requests[0].system
    assert [text in system for text in remembered] == [memory_on] * 4
    assert "宿主寫的指示" in system


def test_the_prompt_does_not_promise_a_memory_that_is_off(
    model: FakeModel, tmp_path: Path
) -> None:
    make_agent(model, tmp_path).chat("hi")
    system = model.requests[0].system
    assert "history.jsonl" not in system
    assert "Long-term memory:" not in system
    assert "長期事實會" not in system


def test_a_new_chat_gets_nothing_from_another_chat_or_its_summary(
    model: FakeModel, tmp_path: Path
) -> None:
    model.responder = answer_with_summary
    first = make_agent(model, tmp_path, session_name="a.jsonl")
    chat_until_summary(first, model)
    assert SUMMARY in sent_text(model.requests[-1])

    for name in ("b.jsonl", "a.jsonl"):
        make_agent(model, tmp_path, session_name=name).chat("新的問題")
        seen = sent_text(model.requests[-1])
        # 同一個對話看得到自己的內容，別的對話看不到。
        assert (SUMMARY in seen) is (name == "a.jsonl")
        assert ("填填" in seen) is (name == "a.jsonl")
    assert not (tmp_path / "workspace" / "memory" / "history.jsonl").exists()


@pytest.mark.parametrize("first_has_memory", [True, False])
def test_an_agent_with_memory_does_not_collect_a_separate_chat(
    model: FakeModel, tmp_path: Path, first_has_memory: bool
) -> None:
    """同一個 workspace 有另一個開著長期記憶的 agent，它會歸檔別的對話。"""
    model.responder = answer_with_summary
    dream = {"enabled": False, "cross_session_timing": "each_chat"}
    first = make_agent(
        model,
        tmp_path,
        session_name="a.jsonl",
        long_term_memory=first_has_memory,
        config={"dream": {"enabled": False}},
    )
    first.chat("我的貓叫麻糬")
    other = make_agent(
        model, tmp_path, session_name="b.jsonl", long_term_memory=True, config={"dream": dream}
    )
    other.chat("hi")
    assert (SUMMARY in model.requests[-1].system) is first_has_memory


# --- 很長的對話 -------------------------------------------------------------


def test_a_summary_replaces_the_oldest_part_and_survives_a_reopen(
    model: FakeModel, tmp_path: Path
) -> None:
    model.responder = answer_with_summary
    agent = make_agent(model, tmp_path)
    turns = chat_until_summary(agent, model)
    summary_call, last = model.requests[-2:]
    assert "第0則" in sent_text(summary_call)
    assert SUMMARY in last.system
    assert "第0則" not in sent_text(last)
    assert f"第{turns - 1}則" in sent_text(last)
    assert len(sent_text(last)) < BUDGET / 2

    reopened = make_agent(model, tmp_path)
    reopened.chat("還記得嗎")
    seen = sent_text(model.requests[-1])
    assert SUMMARY in seen
    assert "第0則" not in seen
    assert f"第{turns - 1}則" in seen
    # 宿主仍然看得到全部的舊訊息。
    texts = [str(m.content) for m in reopened.history]
    assert [t for t in texts if t.startswith("第0則")]
    assert len(texts) == (turns + 1) * 2


def test_the_next_summary_continues_from_the_previous_one(
    model: FakeModel, tmp_path: Path
) -> None:
    count = 0

    def respond(request: ModelRequest) -> str:
        nonlocal count
        if not is_summary_call(request):
            return "ok"
        count += 1
        return f"摘要-{count}-"

    model.responder = respond
    agent = make_agent(model, tmp_path)
    for turn in range(12):
        agent.chat(f"第{turn}則 {FILLER}")
    summaries = [r for r in model.requests if is_summary_call(r)]
    assert 2 <= len(summaries) < 6
    assert "摘要-1-" in sent_text(summaries[1])
    assert "第0則" not in sent_text(summaries[1])
    last = model.requests[-1].system
    assert f"摘要-{count}-" in last and "摘要-1-" not in last


def test_a_turn_larger_than_the_budget_is_summarized_in_parts(
    model: FakeModel, tmp_path: Path
) -> None:
    tools = tmp_path / "workspace" / "tools"
    tools.mkdir(parents=True)
    (tools / "big.py").write_text(
        "from langchain_core.tools import tool\n\n"
        "@tool\ndef big() -> str:\n"
        '    """Big."""\n    return "開頭" + "大" * 100000 + "結尾"\n',
        encoding="utf-8",
    )
    model.script([ToolCall("big")], "done")
    # 只有從設定檔建立的 agent 有 Workspace 工具。
    path = tmp_path / "config.json"
    path.write_text(json.dumps(make_agent(model, tmp_path).config), encoding="utf-8")
    agent = Agent.create(
        workspace=tmp_path / "workspace",
        project_root=tmp_path / "project",
        config_path=path,
        builtin_tools=[],
        long_term_memory=False,
    )
    agent.chat("用工具")
    model.responder = lambda r: "很長" * 50000 if is_summary_call(r) else "ok"
    del model.requests[:]
    assert agent.chat("然後呢") == "ok"
    parts = [sent_text(r) for r in model.requests if is_summary_call(r)]
    assert len(parts) > 1
    assert "開頭" in parts[0] and "結尾" in parts[-1]
    assert all(len(p) < BUDGET for p in parts)
    assert len(sent_text(model.requests[-1])) < BUDGET / 2


@pytest.mark.parametrize("room", [2000, 5], ids=["part-of-the-summary", "no-room"])
def test_a_long_message_after_a_summary_shortens_the_summary_for_that_message(
    model: FakeModel, tmp_path: Path, room: int
) -> None:
    """`room` 是預算扣掉 prompt 和這則訊息後，還可以放摘要的字數。"""
    summary = "開頭" + "摘" * 5000 + "結尾"
    model.responder = lambda r: summary if is_summary_call(r) else "ok"
    agent = make_agent(model, tmp_path)
    chat_until_summary(agent, model)
    prompt = model.requests[0].system
    assert summary in model.requests[-1].system

    long_message = "長" * (BUDGET // 2 - len(prompt) - room)
    assert agent.chat(long_message) == "ok"
    messages = model.requests[-1].body["messages"]
    assert messages[-1]["content"] == long_message
    assert sum(len(m["content"]) for m in messages) <= BUDGET // 2
    assert "結尾" not in messages[0]["content"]
    assert ("開頭摘" in messages[0]["content"]) is (room == 2000)
    if room == 5:
        assert messages[0]["content"] == prompt

    # 對話檔裡的摘要是完整的；重新打開後，下一則短的訊息用它做新的摘要。
    reopened = make_agent(model, tmp_path)
    assert reopened.runtime.session_summary.text == summary
    for later in (agent, reopened):
        del model.requests[:]
        later.chat("短的問題")
        summary_call, last = model.requests
        assert summary in sent_text(summary_call)
        assert summary in last.system


def test_a_message_that_is_too_long_alone_is_an_error_without_a_model_call(
    model: FakeModel, tmp_path: Path
) -> None:
    model.responder = answer_with_summary
    agent = make_agent(model, tmp_path)
    chat_until_summary(agent, model)
    prompt = model.requests[0].system
    before = list(agent.history)
    del model.requests[:]

    with pytest.raises(RuntimeError, match="超過預算"):
        agent.chat("長" * (BUDGET // 2 - len(prompt) + 1))

    assert model.requests == []
    assert agent.history == before
    assert agent.chat("短的問題") == "ok"
    assert SUMMARY in model.requests[-1].system


@pytest.mark.parametrize("reply", ["", "   "])
def test_a_failed_summary_loses_nothing(
    model: FakeModel, tmp_path: Path, reply: str
) -> None:
    model.responder = lambda r: reply if is_summary_call(r) else "ok"
    agent = make_agent(model, tmp_path)
    with pytest.raises(RuntimeError, match="摘要"):
        chat_until_summary(agent, model)

    model.responder = answer_with_summary
    del model.requests[:]
    assert agent.chat(FILLER) == "ok"
    summary_call = next(r for r in model.requests if is_summary_call(r))
    assert "第0則" in sent_text(summary_call)


def test_a_chat_that_had_memory_shows_its_archived_part_again(
    model: FakeModel, tmp_path: Path
) -> None:
    """開著記憶時的摘要在 history.jsonl，關掉後讀不到，所以從原本的訊息重做。"""
    model.responder = answer_with_summary
    config = {"dream": {"enabled": False}}
    chat_until_summary(
        make_agent(model, tmp_path, long_term_memory=True, config=config), model
    )
    del model.requests[:]
    make_agent(model, tmp_path).chat("還記得嗎")
    assert "第0則" in sent_text(model.requests[0])


# --- 對話存在哪裡 -----------------------------------------------------------


@pytest.mark.parametrize("memory_on", [True, False])
def test_the_host_chooses_the_file_of_the_chat(
    model: FakeModel, tmp_path: Path, memory_on: bool
) -> None:
    file = tmp_path / "chats" / "agent-1" / "chat.jsonl"
    options = {
        "session_file": file,
        "long_term_memory": memory_on,
        "config": {"dream": {"enabled": False}},
    }
    make_agent(model, tmp_path, **options).chat("第一句")
    rows = [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]
    assert [r.get("role") for r in rows] == [None, "user", "assistant"]
    assert list((tmp_path / "workspace" / "sessions").iterdir()) == []

    make_agent(model, tmp_path, **options).chat("第二句")
    assert "第一句" in sent_text(model.requests[-1])


def test_a_chat_that_is_not_saved_leaves_no_file(model: FakeModel, tmp_path: Path) -> None:
    make_agent(model, tmp_path).chat("存下來的話")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    model.responder = answer_with_summary
    agent = make_agent(model, tmp_path, save_session=False)
    assert agent.session_path is None
    agent.chat("只問一次")
    assert "存下來的話" not in sent_text(model.requests[-1])
    chat_until_summary(agent, model)
    assert "只問一次" not in sent_text(model.requests[-1])
    assert SUMMARY in sent_text(model.requests[-1])

    after = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert after == before


@pytest.mark.parametrize(
    "options",
    [
        {"session_name": "a.jsonl", "session_file": "b.jsonl"},
        {"session_name": "a.jsonl", "save_session": False},
        {"session_file": "b.jsonl", "save_session": False},
    ],
)
def test_the_place_of_a_chat_must_be_clear(
    model: FakeModel, tmp_path: Path, options: dict[str, Any]
) -> None:
    with pytest.raises(ValueError, match="session"):
        make_agent(model, tmp_path, **options)


def test_a_session_file_with_broken_lines_still_opens(
    model: FakeModel, tmp_path: Path
) -> None:
    file = tmp_path / "chat.jsonl"
    model.responder = answer_with_summary
    turns = chat_until_summary(make_agent(model, tmp_path, session_file=file), model)
    lines = file.read_text(encoding="utf-8").splitlines()
    # 只剩資訊行、第一則和寫到一半的一行；摘要的範圍比剩下的訊息長。
    file.write_text("\n".join([*lines[:2], lines[2][:10]]), encoding="utf-8")
    agent = make_agent(model, tmp_path, session_file=file)
    assert turns > 1 and len(agent.history) == 1
    agent.chat("第一個新問題")
    agent.chat("第二個新問題")
    assert "第一個新問題" in sent_text(model.requests[-1])

    # 資訊行壞掉：沒有摘要，但是訊息都在。
    rest = file.read_text(encoding="utf-8").splitlines()[1:]
    for broken in ("{", '{"_type": "metadata", "session_summary": 5}',
                   '{"_type": "metadata", "session_summary": {"text": "x", "until": "y"}}'):
        file.write_text("\n".join([broken, *rest]), encoding="utf-8")
        make_agent(model, tmp_path, session_file=file).chat("還在嗎")
        assert "第一個新問題" in sent_text(model.requests[-1])
        assert "第0則" in sent_text(model.requests[-1])


# --- 存檔失敗 ---------------------------------------------------------------


def files_beside(file: Path) -> list[str]:
    return [p.name for p in file.parent.iterdir()]


def test_a_save_that_fails_while_writing_keeps_the_old_file(
    model: FakeModel, tmp_path: Path
) -> None:
    file = tmp_path / "chats" / "chat.jsonl"
    make_agent(model, tmp_path, session_file=file).chat("第一句")
    before = file.read_bytes()

    # 半個字元不能寫成 UTF-8，所以存檔在寫到一半時失敗。
    model.responder = lambda _request: "\ud800"
    with pytest.raises(UnicodeEncodeError):
        make_agent(model, tmp_path, session_file=file).chat("第二句", on_token=lambda _t: None)
    assert file.read_bytes() == before
    assert files_beside(file) == ["chat.jsonl"]


@pytest.mark.parametrize("failures", [2, None])
def test_a_save_waits_a_short_time_for_a_program_that_reads_the_file(
    model: FakeModel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: int | None
) -> None:
    """`failures` 是換檔失敗的次數；None 是一直失敗。"""
    file = tmp_path / "chats" / "chat.jsonl"
    agent = make_agent(model, tmp_path, session_file=file)
    agent.chat("第一句")
    before = file.read_bytes()
    calls = 0

    def busy_replace(source: Any, target: Any) -> None:
        nonlocal calls
        calls += 1
        if failures is None or calls <= failures:
            raise PermissionError("另一個程式正在讀這個檔案")
        real_replace(source, target)

    real_replace = os.replace
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", busy_replace)
        if failures is None:
            with pytest.raises(PermissionError):
                agent.chat("第二句")
            assert file.read_bytes() == before
        else:
            assert agent.chat("第二句") == "ok"
            assert "第二句" in file.read_text(encoding="utf-8")
    assert files_beside(file) == ["chat.jsonl"]

    # 之後的存檔包含上一次沒有存到的訊息。
    agent.chat("第三句")
    saved = file.read_text(encoding="utf-8")
    assert all(text in saved for text in ("第一句", "第二句", "第三句"))


def test_the_next_save_removes_what_a_killed_program_left(
    model: FakeModel, tmp_path: Path
) -> None:
    file = tmp_path / "chats" / "chat.jsonl"
    file.parent.mkdir()
    (file.parent / "chat.jsonl.tmp").write_text("寫到一半", encoding="utf-8")
    make_agent(model, tmp_path, session_file=file).chat("第一句")
    assert files_beside(file) == ["chat.jsonl"]
    assert "寫到一半" not in file.read_text(encoding="utf-8")
