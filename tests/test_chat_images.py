"""一則訊息的好幾張圖片，和對話裡最新的 N 張圖片；從 Agent.create / Agent.chat 測。"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from fake_model import FakeModel, ModelRequest, ToolCall, fake_model
from peas_agent import Agent

PNG = b"\x89PNG\r\n\x1a\n"
BUDGET = 12_000
FILLER = "天" * 900
APIS = pytest.mark.parametrize("responses_api", [False, True], ids=["chat", "responses"])


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with fake_model() as server:
        yield server


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


@pytest.fixture
def create(model: FakeModel, project: Path, tmp_path: Path) -> Callable[..., Agent]:
    """每次都打開同一個對話檔。"""

    def make(*, responses_api: bool = False, key: str = "host-key", **options: Any) -> Agent:
        return Agent.create(
            **{
                "config": {
                    "llm": {
                        "api_key": key,
                        "model": "m",
                        "base_url": model.base_url,
                        "use_responses_api": responses_api,
                    },
                    "token_budget": BUDGET,
                    # 不啟動 Dream 排程；它的執行緒會留到別的測試。
                    "dream": {"enabled": False},
                },
                "workspace": tmp_path / "workspace",
                "project_root": project,
                "builtin_tools": ["list_dir"],
                "long_term_memory": False,
                "session_file": tmp_path / "chat.jsonl",
                **options,
            }
        )

    return make


def picture(project: Path, name: str) -> str:
    """做一張假圖片；它的內容有自己的名字，所以測試看得出模型收到哪一張。"""
    (project / name).write_bytes(PNG + name.encode())
    return name


def seen(request: ModelRequest) -> list[list[str]]:
    """模型收到的每則使用者訊息：文字照原樣，圖片是 `<檔名>`。"""
    rows = request.body.get("messages") or request.body["input"]
    out = []
    for row in rows:
        if row.get("role") != "user":
            continue
        assert set(row) <= {"role", "content", "type"}
        content = row["content"]
        if isinstance(content, str):
            out.append([content])
            continue
        parts = []
        for block in content:
            if block["type"] in ("text", "input_text"):
                parts.append(block["text"])
                continue
            assert block["type"] in ("image_url", "input_image")
            url = block["image_url"]
            url = url if isinstance(url, str) else url["url"]
            head, data = url.split(",", 1)
            raw = base64.b64decode(data)
            assert head.startswith("data:image/") and raw.startswith(PNG)
            parts.append(f"<{raw.removeprefix(PNG).decode()}>")
        out.append(parts)
    return out


def images(request: ModelRequest) -> list[str]:
    return [part for row in seen(request) for part in row if part.startswith("<")]


def user_rows(tmp_path: Path) -> list[dict[str, Any]]:
    lines = (tmp_path / "chat.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    return [
        {k: v for k, v in row.items() if k != "timestamp"} for row in rows if row.get("role") == "user"
    ]


# --- 沒有打開選項 -----------------------------------------------------------


@APIS
def test_without_the_option_only_this_message_has_its_image(
    model: FakeModel, create: Callable[..., Agent], project: Path, tmp_path: Path, responses_api: bool
) -> None:
    agent = create(responses_api=responses_api)
    agent.chat("看", image_path=picture(project, "a.png"))
    agent.chat("再看", image_path="gone.png")
    agent.chat("還有呢")

    assert seen(model.requests[0]) == [["看", "<a.png>"]]
    note = "看\n\n[此回合曾附圖，路徑：a.png]（media_type=image/png）"
    gone = "再看\n\n[此回合曾附圖，路徑：gone.png]（media_type=image/png）"
    assert seen(model.requests[1]) == [[note], ["再看"]]
    assert seen(model.requests[2]) == [[note], [gone], ["還有呢"]]
    assert user_rows(tmp_path) == [
        {"role": "user", "content": "看", "image_path": "a.png", "media_type": "image/png"},
        {"role": "user", "content": "再看", "image_path": "gone.png", "media_type": "image/png"},
        {"role": "user", "content": "還有呢"},
    ]
    create(responses_api=responses_api).chat("回來了")
    assert seen(model.requests[3]) == [[note], [gone], ["還有呢"], ["回來了"]]


# --- 一則訊息的好幾張圖片 ---------------------------------------------------


@APIS
def test_one_message_can_have_several_images_in_order(
    model: FakeModel, create: Callable[..., Agent], project: Path, tmp_path: Path, responses_api: bool
) -> None:
    agent = create(responses_api=responses_api)
    names = [picture(project, name) for name in ("c.png", "a.jpg", "b.webp")]
    # 宿主也可以給絕對路徑。
    agent.chat("比較", image_paths=[names[0], project / names[1], names[2]])
    assert seen(model.requests[0]) == [["比較", "<c.png>", "<a.jpg>", "<b.webp>"]]
    assert user_rows(tmp_path) == [
        {
            "role": "user",
            "content": "比較",
            "images": [
                {"path": "c.png", "media_type": "image/png"},
                {"path": str(project / "a.jpg"), "media_type": "image/jpeg"},
                {"path": "b.webp", "media_type": "image/webp"},
            ],
        }
    ]

    # 沒有打開選項：下一則只看得到路徑，重新打開也一樣。
    agent.chat("然後呢")
    create(responses_api=responses_api).chat("然後呢")
    for request in model.requests[1:]:
        assert images(request) == []
        assert all(name in seen(request)[0][0] for name in names)


def test_one_image_in_the_list_is_saved_like_the_single_image(
    create: Callable[..., Agent], project: Path, tmp_path: Path
) -> None:
    create().chat("看", image_paths=[picture(project, "a.png")])
    assert user_rows(tmp_path) == [
        {"role": "user", "content": "看", "image_path": "a.png", "media_type": "image/png"}
    ]


def test_the_images_of_a_message_must_be_clear(create: Callable[..., Agent]) -> None:
    with pytest.raises(ValueError, match="image_paths"):
        create().chat("看", image_path="a.png", image_paths=["b.png"])
    with pytest.raises(ValueError, match="image_paths"):
        create().chat("看", image_paths="a.png")
    with pytest.raises(ValueError, match="max_images"):
        create(max_images=0)


# --- 對話裡最新的 N 張 ------------------------------------------------------


@APIS
def test_the_model_gets_the_newest_images_each_in_its_own_message(
    model: FakeModel, create: Callable[..., Agent], project: Path, tmp_path: Path, responses_api: bool
) -> None:
    agent = create(responses_api=responses_api, max_images=10)
    for turn in range(4):
        agent.chat(f"第{turn}則", image_paths=[picture(project, f"{turn}{i}.png") for i in "abc"])
    agent.chat("都看到了嗎")

    # 12 張裡最新的 10 張；第 0 則只剩最後一張。
    expected = [
        ["第1則", "<1a.png>", "<1b.png>", "<1c.png>"],
        ["第2則", "<2a.png>", "<2b.png>", "<2c.png>"],
        ["第3則", "<3a.png>", "<3b.png>", "<3c.png>"],
    ]
    for request in model.requests[3:5]:
        oldest, *others = seen(request)
        assert others[:3] == expected
        assert oldest[1:] == ["<0c.png>"]
        assert oldest[0].startswith("第0則") and "0a.png" in oldest[0] and "0b.png" in oldest[0]
        assert "0c.png" not in oldest[0]

    assert "base64" not in (tmp_path / "chat.jsonl").read_text(encoding="utf-8")
    create(responses_api=responses_api, max_images=10).chat("都看到了嗎")
    assert seen(model.requests[5])[:4] == seen(model.requests[4])[:4]


def test_this_message_counts_too(
    model: FakeModel, create: Callable[..., Agent], project: Path
) -> None:
    agent = create(max_images=2)
    agent.chat("舊的", image_path=picture(project, "old.png"))
    agent.chat("新的", image_paths=[picture(project, f"{i}.png") for i in (1, 2, 3)])
    assert images(model.requests[1]) == ["<2.png>", "<3.png>"]


@APIS
def test_the_images_stay_after_a_tool(
    model: FakeModel, create: Callable[..., Agent], project: Path, responses_api: bool
) -> None:
    agent = create(responses_api=responses_api, max_images=10)
    agent.chat("第一張", image_path=picture(project, "a.png"))
    model.script([ToolCall("list_dir", {"path": "."})], "看完了", "ok")
    agent.chat("第二張", image_path=picture(project, "b.png"))
    before, after = model.requests[1:3]
    assert seen(before) == seen(after) == [["第一張", "<a.png>"], ["第二張", "<b.png>"]]
    agent.chat("再問")
    assert images(model.requests[3]) == ["<a.png>", "<b.png>"]


def test_a_chat_of_an_older_version_gives_its_images(
    model: FakeModel, create: Callable[..., Agent], project: Path, tmp_path: Path
) -> None:
    rows = [
        {"_type": "metadata", "key": "session", "metadata": {}, "last_consolidated": 0},
        {"role": "user", "content": "看", "image_path": picture(project, "a.png"), "media_type": "image/png"},
        {"role": "assistant", "content": "好"},
    ]
    (tmp_path / "chat.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    create(max_images=10).chat("再問")
    assert seen(model.requests[0]) == [["看", "<a.png>"], ["再問"]]


@APIS
def test_a_missing_file_does_not_stop_the_reply(
    model: FakeModel, create: Callable[..., Agent], project: Path, responses_api: bool
) -> None:
    agent = create(responses_api=responses_api, max_images=2)
    agent.chat("三張", image_paths=[picture(project, f"{i}.png") for i in (1, 2, 3)])
    (project / "3.png").unlink()
    assert agent.chat("還有一張", image_paths=["never.png"]) == "ok"
    # 不見的圖片不佔位置。
    first, second = seen(model.requests[1])
    assert first[1:] == ["<1.png>", "<2.png>"] and "3.png" in first[0]
    assert len(second) == 1 and second[0].startswith("還有一張") and "never.png" in second[0]


def test_text_that_looks_like_an_image_note_is_only_text(
    model: FakeModel, create: Callable[..., Agent], project: Path, tmp_path: Path
) -> None:
    text = f"你說\n\n[此回合曾附圖，路徑：{picture(project, 'a.png')}]"
    create(max_images=10).chat(text)
    create(max_images=10).chat("然後呢")
    assert seen(model.requests[1]) == [[text], ["然後呢"]]
    assert user_rows(tmp_path)[0] == {"role": "user", "content": text}


def test_each_agent_has_its_own_limit(
    model: FakeModel, create: Callable[..., Agent], project: Path, tmp_path: Path
) -> None:
    limits = {"none": None, "one": 1, "ten": 10}
    agents = {
        key: create(key=key, max_images=limit, session_file=tmp_path / f"{key}.jsonl")
        for key, limit in limits.items()
    }
    for name in ("a.png", "b.png"):
        picture(project, name)
        for agent in agents.values():
            agent.chat("看", image_path=name)
    for agent in agents.values():
        agent.chat("再問")
    assert {key: images(model.sent_by(key)[-1]) for key in agents} == {
        "none": [],
        "one": ["<b.png>"],
        "ten": ["<a.png>", "<b.png>"],
    }


# --- 摘要以後 ---------------------------------------------------------------


@APIS
@pytest.mark.parametrize("memory", [False, True], ids=["summary", "long-term-memory"])
def test_images_of_summarized_messages_are_still_sent(
    model: FakeModel, create: Callable[..., Agent], project: Path, responses_api: bool, memory: bool
) -> None:
    options = {"responses_api": responses_api, "max_images": 3, "long_term_memory": memory}
    model.responder = lambda request: "ok" if request.body.get("stream") else "摘要"
    agent = create(**options)
    agent.chat("最早的", image_paths=[picture(project, "0.png"), picture(project, "1.png")])
    agent.chat("第二張", image_path=picture(project, "2.png"))

    def chats() -> list[ModelRequest]:
        return [r for r in model.requests if r.body.get("stream")]

    for turn in range(14):
        agent.chat(f"填{turn} {FILLER}")
    assert len(model.requests) - len(chats()) >= 2, "至少要做兩次摘要"

    earlier, *kept = seen(chats()[-1])
    assert earlier[1:] == ["<0.png>", "<1.png>", "<2.png>"]
    assert "較早的圖片" in earlier[0]
    assert all(len(row) == 1 and row[0].startswith("填") for row in kept)

    # 新的圖片把最舊的擠掉，重新打開以後也一樣。
    agent.chat("新的", image_path=picture(project, "3.png"))
    create(**options).chat("再問")
    for request in chats()[-2:]:
        assert images(request) == ["<1.png>", "<2.png>", "<3.png>"]
        assert seen(request)[0][1:] == ["<1.png>", "<2.png>"]
        assert ["新的", "<3.png>"] in seen(request)
