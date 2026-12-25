"""宿主交付設定、金鑰和內建工具名單；每個 agent 用自己的那一份。"""

from __future__ import annotations

import json
import re
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.tools import tool

from fake_model import FakeModel, ModelRequest, ToolCall, fake_model
from peas_agent import Agent, StopSignal, set_host_context

WAIT = 20


@pytest.fixture
def model() -> Iterator[FakeModel]:
    with fake_model() as server:
        yield server


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    return root


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """使用者家目錄的 .peas-agent；一開始不存在。"""
    root = tmp_path / "home" / ".peas-agent"
    monkeypatch.setattr("peas_agent.core.DATA_DIR", root)
    monkeypatch.setattr("peas_agent.core.CONFIG_PATH", root / "config.json")
    monkeypatch.setattr("peas_agent.core.DEFAULT_WORKSPACE", root / "workspace")
    for name in ("VCR_API_KEY", "OPENAI_API_KEY", "BRAVE_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return root


def host_config(model: FakeModel, key: str | None = "host-key", **extra: Any) -> dict[str, Any]:
    llm = {"model": f"model-of-{key}", "base_url": model.base_url, "use_responses_api": False}
    if key is not None:
        llm["api_key"] = key
    return {"llm": llm, "dream": {"enabled": False}, **extra}


def write_config(path: Path, config: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def add_whoami_tool(workspace: Path, answer: str) -> None:
    tools = workspace / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    (tools / "whoami.py").write_text(
        "from langchain_core.tools import tool\n\n"
        "@tool\ndef whoami() -> str:\n"
        f'    """Who."""\n    return "{answer}"\n',
        encoding="utf-8",
    )


def together(*jobs: Callable[[], Any]) -> list[Any]:
    with ThreadPoolExecutor(len(jobs)) as pool:
        futures = [pool.submit(job) for job in jobs]
        return [f.result(timeout=WAIT * 3) for f in futures]


# --- 同時回答 ---------------------------------------------------------------


@pytest.mark.parametrize("given_by", ["host", "config_path"])
def test_two_agents_answer_at_the_same_time_with_their_own_state(
    model: FakeModel, project: Path, tmp_path: Path, given_by: str
) -> None:
    agents: dict[str, Agent] = {}
    for key, tools in (("key-a", ["read_file"]), ("key-b", ["read_file", "list_dir"])):
        workspace = tmp_path / key
        add_whoami_tool(workspace, f"tool of {key}")
        (workspace / "note.txt").write_text(f"note of {key}", encoding="utf-8")
        config = host_config(model, key)
        source: dict[str, Any] = (
            {"config": config}
            if given_by == "host"
            else {"config_path": write_config(tmp_path / f"{key}.json", config)}
        )
        agents[key] = Agent.create(
            workspace=workspace,
            project_root=project,
            host_context=f"context of {key}",
            builtin_tools=tools,
            **source,
        )

    both_are_answering = threading.Barrier(2)

    def respond(request: ModelRequest) -> Any:
        both_are_answering.wait(WAIT)
        if not request.tool_results:
            return [ToolCall("read_file", {"path": "note.txt"}), ToolCall("whoami")]
        return f"answer for {request.key}"

    model.responder = respond
    answers = together(*(lambda a=a: a.chat("hi") for a in agents.values()))

    assert answers == ["answer for key-a", "answer for key-b"]
    # 只有從設定檔建立的 agent 有 Workspace 工具。
    workspace_tools = {"example_add", "whoami"} if given_by == "config_path" else set()
    expected_tools = {
        "key-a": {"read_file"} | workspace_tools,
        "key-b": {"read_file", "list_dir"} | workspace_tools,
    }
    for key in agents:
        first, second = model.sent_by(key)
        assert first.model == second.model == f"model-of-{key}"
        assert first.tool_names == expected_tools[key]
        assert f"context of {key}" in first.system
        assert str((tmp_path / key).resolve()) in first.system
        whoami = f"tool of {key}" if workspace_tools else "Error: unknown tool 'whoami'"
        assert second.tool_results == [f"1| note of {key}", whoami]


def test_a_running_command_does_not_block_another_agent(
    model: FakeModel, project: Path, tmp_path: Path
) -> None:
    """一個 agent 的指令等另一個 agent 寫出檔案才結束。"""
    (project / "wait.py").write_text(
        "import pathlib, sys, time\n"
        "for _ in range(150):\n"
        "    if pathlib.Path('go.txt').exists():\n"
        "        print('saw the file'); sys.exit()\n"
        "    time.sleep(0.1)\n"
        "print('gave up')\n",
        encoding="utf-8",
    )
    waiter = Agent.create(
        config=host_config(model, "waiter"),
        workspace=tmp_path / "waiter",
        project_root=project,
        builtin_tools=["exec"],
    )
    writer = Agent.create(
        config=host_config(model, "writer"),
        workspace=tmp_path / "writer",
        project_root=project,
        builtin_tools=["write_file"],
    )

    def respond(request: ModelRequest) -> Any:
        if request.tool_results:
            return "done"
        if request.key == "waiter":
            return [ToolCall("exec", {"command": f'"{sys.executable}" wait.py'})]
        return [ToolCall("write_file", {"path": "go.txt", "content": "go"})]

    model.responder = respond
    together(lambda: waiter.chat("wait"), lambda: writer.chat("write"))

    assert model.sent_by("waiter")[-1].tool_results == ["exit_code=0\nsaw the file"]


def test_each_agent_uses_its_own_project_root_and_command_timeout(
    model: FakeModel, tmp_path: Path
) -> None:
    agents = {}
    for key, timeout in (("short", 1), ("long", 60)):
        root = tmp_path / f"project-{key}"
        (root / "sub").mkdir(parents=True)
        (root / "sleep.py").write_text(
            "import os, time\ntime.sleep(2)\nprint(os.path.basename(os.getcwd()))\n",
            encoding="utf-8",
        )
        agents[key] = Agent.create(
            config=host_config(model, key, exec={"default_timeout": timeout}),
            workspace=tmp_path / key,
            project_root=root,
            builtin_tools=["exec"],
        )
    command = f'"{sys.executable}" sleep.py'
    model.script(
        [
            ToolCall("exec", {"command": command}),
            ToolCall("exec", {"command": "echo hi", "cwd": "missing"}),
            ToolCall("exec", {"command": "echo hi", "cwd": "sub"}),
        ],
        "done",
    )
    together(*(lambda a=a: a.chat("go") for a in agents.values()))

    short = model.sent_by("short")[-1].tool_results
    long = model.sent_by("long")[-1].tool_results
    assert "timed out" in short[0]
    assert long[0] == "exit_code=0\nproject-long"
    assert short[1] == long[1] == "Error: not a directory: missing"
    assert short[2] == long[2] == "exit_code=0\nhi"


def test_web_search_uses_the_settings_of_its_own_agent(model: FakeModel, tmp_path: Path) -> None:
    agents = [
        Agent.create(
            config=host_config(model, key, tools={"web": {"search": {"provider": f"by-{key}"}}}),
            workspace=tmp_path / key,
            builtin_tools=["web_search"],
        )
        for key in ("key-a", "key-b")
    ]
    model.script([ToolCall("web_search", {"query": "x"})] * 20, "done")

    together(*(lambda a=a: a.chat("search") for a in agents))

    for key in ("key-a", "key-b"):
        assert set(model.sent_by(key)[-1].tool_results) == {
            f"Error: unknown search provider 'by-{key}'"
        }


def test_read_image_asks_the_model_of_its_own_agent(
    model: FakeModel, project: Path, tmp_path: Path
) -> None:
    (project / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    agents = [
        Agent.create(
            config=host_config(model, key),
            workspace=tmp_path / key,
            project_root=project,
            builtin_tools=["read_image"],
        )
        for key in ("key-a", "key-b")
    ]
    model.script(
        [ToolCall("read_image", {"path": "shot.png", "question": "what"})], "a cat", "done"
    )

    assert agents[0].chat("look") == "done"

    assert not model.sent_by("key-b")
    assert model.sent_by("key-a")[-1].tool_results == [
        "[read_image: shot.png]\nQuestion: what\nAnalysis:\na cat"
    ]


def test_attached_image_comes_from_the_agents_own_project(
    model: FakeModel, tmp_path: Path
) -> None:
    agents = []
    for key in ("key-a", "key-b"):
        root = tmp_path / f"project-{key}"
        root.mkdir()
        if key == "key-a":
            (root / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        agents.append(
            Agent.create(
                config=host_config(model, key), workspace=tmp_path / key, project_root=root
            )
        )

    agents[0].chat("look", image_path="shot.png")

    content = model.sent_by("key-a")[0].body["messages"][-1]["content"]
    assert [block["type"] for block in content] == ["text", "image_url"]


# --- 宿主交付設定 -----------------------------------------------------------


def test_host_config_does_not_touch_the_home_config(
    model: FakeModel, project: Path, tmp_path: Path, home: Path
) -> None:
    config = host_config(model)
    given = json.loads(json.dumps(config))

    agent = Agent.create(config=config, workspace=tmp_path / "ws", project_root=project)
    assert agent.chat("hi") == "ok"
    assert not home.exists()
    assert config == given

    path = write_config(home / "config.json", {"llm": {"api_key": "home-key", "model": "home"}})
    before = path.read_bytes()
    Agent.create(config=config, workspace=tmp_path / "ws", project_root=project).chat("hi")
    assert path.read_bytes() == before
    assert {r.key for r in model.requests} == {"host-key"}


@pytest.mark.parametrize("key", [None, "", "   "])
def test_missing_host_key_is_an_error_and_no_other_key_is_used(
    model: FakeModel,
    project: Path,
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str | None,
) -> None:
    write_config(home / "config.json", {"llm": {"api_key": "home-key"}})
    monkeypatch.setenv("OPENAI_API_KEY", "env-key")
    monkeypatch.setenv("VCR_API_KEY", "env-key")
    (project / ".env").write_text("OPENAI_API_KEY=dotenv-key\n", encoding="utf-8")
    monkeypatch.chdir(project)

    with pytest.raises(RuntimeError, match="宿主沒有交付模型的金鑰") as error:
        Agent.create(
            config=host_config(model, key), workspace=tmp_path / "ws", project_root=project
        )

    assert "home-key" not in str(error.value)
    assert not (tmp_path / "ws").exists()
    assert model.requests == []


def test_host_config_needs_a_workspace_from_the_host(
    model: FakeModel, tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEAS_AGENT_WORKSPACE", str(tmp_path / "env-ws"))
    with pytest.raises(ValueError, match="workspace"):
        Agent.create(config=host_config(model))
    assert not home.exists()

    agent = Agent.create(config=host_config(model, workspace=str(tmp_path / "ws")))
    assert agent.workspace == (tmp_path / "ws").resolve()


def test_config_and_config_path_cannot_be_given_together(
    model: FakeModel, tmp_path: Path
) -> None:
    path = write_config(tmp_path / "config.json", host_config(model))
    with pytest.raises(ValueError, match="config_path"):
        Agent.create(config=host_config(model), config_path=path, workspace=tmp_path / "ws")


def test_host_agent_does_not_reload_from_a_file(
    model: FakeModel, tmp_path: Path, home: Path
) -> None:
    write_config(home / "config.json", {"llm": {"api_key": "home-key"}})
    agent = Agent.create(config=host_config(model), workspace=tmp_path / "ws")
    with pytest.raises(RuntimeError, match="宿主"):
        agent.reload_llm_config()
    agent.chat("hi")
    assert {r.key for r in model.requests} == {"host-key"}


def test_portal_tools_with_the_environment_key_are_not_for_a_host_config(
    model: FakeModel, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    @tool
    def gmail_send_email(text: str) -> str:
        """Send."""
        return text

    async def fetch(_connections: dict) -> list:
        return [gmail_send_email]

    monkeypatch.setattr("peas_agent_mcp.registry.fetch_tools_async", fetch)
    monkeypatch.setenv("VCR_API_KEY", "env-key")

    Agent.create(
        config=host_config(model, "host"), workspace=tmp_path / "a", project_root=project
    ).chat("hi")
    Agent.create(
        config_path=write_config(tmp_path / "c.json", host_config(model, "file")),
        workspace=tmp_path / "b",
        project_root=project,
    ).chat("hi")

    assert "gmail_send_email" not in model.sent_by("host")[0].tool_names
    assert "gmail_send_email" in model.sent_by("file")[0].tool_names


# --- 內建工具的名單 ---------------------------------------------------------


@pytest.mark.parametrize(
    ("allowed", "visible", "written"),
    [
        (["read_file"], {"read_file"}, False),
        ([], set(), False),
        (["read_file", "write_file"], {"read_file", "write_file"}, True),
    ],
)
def test_only_listed_builtin_tools_are_visible_and_run(
    model: FakeModel,
    project: Path,
    tmp_path: Path,
    allowed: list[str],
    visible: set[str],
    written: bool,
) -> None:
    agent = Agent.create(
        config=host_config(model),
        workspace=tmp_path / "ws",
        project_root=project,
        builtin_tools=allowed,
    )
    model.script([ToolCall("write_file", {"path": "out.txt", "content": "x"})], "done")

    assert agent.chat("write") == "done"

    assert model.requests[0].tool_names == visible
    assert (project / "out.txt").exists() is written
    result = model.requests[-1].tool_results[0]
    assert result == ("wrote 1 characters to out.txt" if written else "Error: unknown tool 'write_file'")


@pytest.mark.parametrize("workspace_was_used", [False, True])
def test_host_agent_does_not_get_what_the_host_did_not_give(
    model: FakeModel, project: Path, tmp_path: Path, workspace_was_used: bool
) -> None:
    """Workspace 工具和內建技能不給宿主的 agent，workspace 裡已經有它們時也一樣。"""
    workspace = tmp_path / "ws"
    if workspace_was_used:
        add_whoami_tool(workspace, "from the workspace")
        Agent.create(
            config_path=write_config(tmp_path / "c.json", host_config(model, "file")),
            workspace=workspace,
            project_root=project,
        ).chat("hi")
        file_agent = model.sent_by("file")[0]
        assert {"example_add", "whoami"} <= file_agent.tool_names
        for text in ("example_add", "woof", "skill-creator", "builtin_skills", "Custom tools"):
            assert text in file_agent.system

    agent = Agent.create(
        config=host_config(model), workspace=workspace, project_root=project, builtin_tools=[]
    )
    model.script([ToolCall("example_add", {"a": 1, "b": 2})], "done")
    agent.chat("hi")

    first, second = model.sent_by("host-key")
    assert first.tool_names == set()
    assert second.tool_results == ["Error: unknown tool 'example_add'"]
    for text in ("example_add", "whoami", "woof", "skill-creator", "builtin_skills", "Custom tools"):
        assert text.lower() not in first.system.lower()
    if not workspace_was_used:
        assert not (workspace / "tools").exists()
        assert not (workspace / "builtin_skills").exists()


def test_a_skill_that_the_host_puts_in_the_workspace_is_used(
    model: FakeModel, tmp_path: Path
) -> None:
    skill = tmp_path / "ws" / "skills" / "greet"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nalways: true\n---\nSay moo.", encoding="utf-8")
    Agent.create(config=host_config(model), workspace=tmp_path / "ws").chat("hi")
    assert "Say moo." in model.requests[0].system


def test_unknown_builtin_tool_name_is_an_error(model: FakeModel, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no_such_tool"):
        Agent.create(
            config=host_config(model),
            workspace=tmp_path / "ws",
            builtin_tools=["no_such_tool"],
        )


def test_builtin_tools_do_not_take_a_key_from_the_environment(
    model: FakeModel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VCR_API_KEY", "env-key")
    monkeypatch.setenv("TAVILY_API_KEY", "env-key")

    def create(tools: dict[str, Any], names: list[str] | None = None) -> Agent:
        return Agent.create(
            config=host_config(model, tools=tools), workspace=tmp_path / "ws", builtin_tools=names
        )

    create({}).chat("hi")
    assert "generate_image" not in model.requests[-1].tool_names
    assert "web_search" in model.requests[-1].tool_names

    with pytest.raises(RuntimeError, match="tools.image.apiKey"):
        create({}, ["generate_image"])
    with pytest.raises(RuntimeError, match="tools.web.search.apiKey"):
        create({"web": {"search": {"provider": "tavily"}}})

    create({"image": {"apiKey": "k"}, "web": {"search": {"provider": "tavily", "apiKey": "k"}}}).chat("hi")
    assert {"generate_image", "web_search"} <= model.requests[-1].tool_names


# --- 環境變數 ---------------------------------------------------------------


MODEL_ENVIRONMENT = {
    "OPENAI_CUSTOM_HEADERS": "Authorization: Bearer env-key\nX-From-Env: yes",
    "OPENAI_ORG_ID": "env-org",
    "OPENAI_ORGANIZATION": "env-org",
    "OPENAI_PROJECT_ID": "env-project",
    "OPENAI_ADMIN_KEY": "env-key",
    "OPENAI_BASE_URL": "http://127.0.0.1:1/v1",
    "OPENAI_API_BASE": "http://127.0.0.1:1/v1",
}


@pytest.mark.parametrize("responses_api", [False, True], ids=["chat", "responses"])
@pytest.mark.parametrize("with_stop", [False, True], ids=["no-stop", "stop"])
def test_the_model_call_of_a_host_agent_takes_nothing_from_the_environment(
    model: FakeModel,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_stop: bool,
    responses_api: bool,
) -> None:
    for name, value in MODEL_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("OPENAI_PROXY", "http://127.0.0.1:1")
    config = host_config(model)
    config["llm"]["use_responses_api"] = responses_api
    agent = Agent.create(config=config, workspace=tmp_path / "ws")

    assert agent.chat("hi", stop=StopSignal() if with_stop else None) == "ok"

    [request] = model.requests
    assert request.key == "host-key"
    assert "env-" not in json.dumps(request.headers)
    assert not {"x-from-env", "openai-organization", "openai-project"} & request.headers.keys()


@pytest.mark.parametrize("with_stop", [False, True], ids=["no-stop", "stop"])
def test_the_model_call_of_a_file_agent_still_uses_the_environment(
    model: FakeModel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_stop: bool
) -> None:
    for name, value in MODEL_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    path = write_config(tmp_path / "c.json", host_config(model, "file"))
    agent = Agent.create(config_path=path, workspace=tmp_path / "ws")

    agent.chat("hi", stop=StopSignal() if with_stop else None)

    headers = model.requests[0].headers
    assert headers["x-from-env"] == "yes"
    assert headers["openai-organization"] == "env-org"
    assert headers["openai-project"] == "env-project"


def test_read_image_of_a_host_agent_takes_nothing_from_the_environment(
    model: FakeModel, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in MODEL_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    (project / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    agent = Agent.create(
        config=host_config(model),
        workspace=tmp_path / "ws",
        project_root=project,
        builtin_tools=["read_image"],
    )
    model.script([ToolCall("read_image", {"path": "shot.png"})], "a cat", "done")

    assert agent.chat("look") == "done"

    assert len(model.requests) == 3
    assert "env-" not in json.dumps([r.headers for r in model.requests])


def test_dream_of_a_host_agent_takes_nothing_from_the_environment(
    model: FakeModel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in MODEL_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    memory = tmp_path / "ws" / "memory"
    memory.mkdir(parents=True)
    (memory / "history.jsonl").write_text(
        '{"cursor": 1, "timestamp": "t", "content": "old"}\n', encoding="utf-8"
    )
    agent = Agent.create(config=host_config(model), workspace=tmp_path / "ws")
    called = threading.Event()

    def respond(_request: ModelRequest) -> str:
        called.set()
        return "ok"

    model.responder = respond
    assert agent.dream()
    assert called.wait(WAIT)
    for thread in threading.enumerate():
        if thread.name.startswith("dream-"):
            thread.join(WAIT)
    assert "env-" not in json.dumps(model.requests[0].headers)


@pytest.mark.parametrize("variable", ["VCR_BASE_URL", "OPENAI_BASE_URL"])
def test_generate_image_uses_the_address_and_model_of_the_host(
    model: FakeModel,
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
) -> None:
    """環境變數的位址只給從設定檔建立的 agent 用；宿主的金鑰不會送到那裡。"""
    with fake_model() as other:
        monkeypatch.setenv(variable, other.base_url)
        monkeypatch.setenv("VCR_IMAGE_MODEL", "env-model")
        monkeypatch.setenv("VCR_API_KEY", "env-key")
        config = host_config(model, tools={"image": {"apiKey": "k", "baseUrl": model.base_url}})
        for number, source in enumerate(
            ({"config": config}, {"config_path": write_config(tmp_path / "c.json", config)})
        ):
            agent = Agent.create(
                workspace=tmp_path / f"ws-{number}",
                project_root=project,
                builtin_tools=["generate_image"],
                **source,
            )
            image = ToolCall("generate_image", {"prompt": "cat", "output_path": "cat.png"})
            model.script([image], "done")
            agent.chat("draw")

        [by_host] = [r for r in model.requests if r.path.endswith("/images")]
        [by_file] = [r for r in other.requests if r.path.endswith("/images")]
    assert by_host.key == "k"
    assert by_host.model != "env-model"
    assert (by_file.key, by_file.model) == ("env-key", "env-model")
    assert (project / "cat.png").read_bytes() == b"image"


def test_web_fetch_uses_the_environment_key_only_for_a_file_agent(
    model: FakeModel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """兩個 agent 同時讀網頁；宿主沒有交付的金鑰不會送出去。"""
    monkeypatch.setenv("JINA_API_KEY", "env-key")
    both_are_fetching = threading.Barrier(2)
    sent: dict[str, str | None] = {}

    def get(_client: httpx.Client, url: str, headers: dict[str, str]) -> httpx.Response:
        both_are_fetching.wait(WAIT)
        sent[url.rsplit("/", 1)[-1]] = headers.get("Authorization")
        page = {"data": {"content": "page"}}
        return httpx.Response(200, json=page, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "get", get)
    path = write_config(tmp_path / "c.json", host_config(model, "file"))
    sources: dict[str, dict[str, Any]] = {
        "host": {"config": host_config(model, "host")},
        "file": {"config_path": path},
    }
    agents = [
        Agent.create(workspace=tmp_path / key, builtin_tools=["web_fetch"], **source)
        for key, source in sources.items()
    ]
    model.responder = lambda r: (
        "done" if r.tool_results
        else [ToolCall("web_fetch", {"url": f"http://93.184.215.14/{r.key}"})]
    )

    together(*(lambda a=a: a.chat("read") for a in agents))

    assert sent == {"host": None, "file": "Bearer env-key"}


# --- system prompt ----------------------------------------------------------


ALL_BUILTIN = {
    "read_file", "write_file", "edit_file", "list_dir", "exec",
    "read_image", "generate_image", "web_search", "web_fetch",
}  # fmt: skip
# 從設定檔建立的 agent 的 prompt 說到、但任何 agent 都沒有的工具。
NO_SUCH_TOOLS = {
    "apply_patch", "find_files", "write_stdin", "list_exec_sessions", "run_cli_app",
    "message", "cron",
}  # fmt: skip


def named_in(text: str, names: set[str]) -> set[str]:
    return {name for name in names if re.search(rf"`{name}\b", text)}


@pytest.mark.parametrize("memory_on", [True, False], ids=["memory", "no-memory"])
@pytest.mark.parametrize(
    "allowed",
    [[], *([name] for name in sorted(ALL_BUILTIN)), ["read_file", "edit_file"], sorted(ALL_BUILTIN)],
    ids=lambda names: "+".join(names) if len(names) < 3 else "all",
)
def test_the_prompt_of_a_host_agent_names_only_the_tools_that_it_has(
    model: FakeModel, project: Path, tmp_path: Path, allowed: list[str], memory_on: bool
) -> None:
    skill = tmp_path / "ws" / "skills" / "greet"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\ndescription: d\n---\nSay moo.", encoding="utf-8")
    Agent.create(
        config=host_config(model, tools={"image": {"apiKey": "k"}}),
        workspace=tmp_path / "ws",
        project_root=project,
        builtin_tools=allowed,
        long_term_memory=memory_on,
    ).chat("hi")

    system = model.requests[0].system
    assert named_in(system, ALL_BUILTIN | NO_SUCH_TOOLS) == set(allowed)
    assert ("# Tool Usage Notes" in system) is bool(allowed)
    assert bool(re.search(r"\bshell\b", system)) is ("exec" in allowed)
    assert "greet" in system


def test_an_agents_md_that_the_host_wrote_stays_in_the_prompt(
    model: FakeModel, tmp_path: Path
) -> None:
    """只有套件附的 AGENTS.md 不給宿主的 agent，因為它說到 agent 沒有的工具。"""
    workspace = tmp_path / "ws"
    Agent.create(config=host_config(model), workspace=workspace).chat("hi")
    assert "## AGENTS.md" not in model.requests[-1].system

    (workspace / "AGENTS.md").write_text("Say moo.", encoding="utf-8")
    Agent.create(config=host_config(model), workspace=workspace).chat("hi")
    assert "## AGENTS.md\n\nSay moo." in model.requests[-1].system


# --- 沒有打開時不變 ---------------------------------------------------------


def test_agents_from_a_file_keep_the_current_behavior(
    model: FakeModel, project: Path, tmp_path: Path, home: Path
) -> None:
    write_config(home / "config.json", host_config(model, "home-key"))
    agent = Agent.create(workspace=tmp_path / "ws", project_root=project)

    set_host_context("room context")
    Agent.create(workspace=tmp_path / "later", project_root=project, host_context="later context")
    agent.chat("hi")

    request = model.requests[0]
    assert request.key == "home-key"
    assert "room context" in request.system
    assert {"read_file", "write_file", "edit_file", "list_dir", "exec"} <= request.tool_names

    write_config(home / "config.json", host_config(model, "new-key"))
    agent.reload_llm_config()
    agent.chat("hi")
    assert model.requests[-1].key == "new-key"
    set_host_context(None)


def test_host_agent_leaves_the_settings_of_a_file_agent_alone(
    model: FakeModel, project: Path, tmp_path: Path
) -> None:
    """設定檔的 agent 建立後，宿主的 agent 不會改到它的 context 或 peas-tools.json。"""
    (project / "peas-tools.json").write_text(
        json.dumps({"tools": {"web": {"enable": False}}}), encoding="utf-8"
    )
    from peas_agent_tools.tools_config import reset_tools_config_for_tests

    reset_tools_config_for_tests()
    try:
        Agent.create(
            config=host_config(model, "host"),
            workspace=tmp_path / "host",
            project_root=project,
            host_context="host context",
        ).chat("hi")
        Agent.create(
            config_path=write_config(tmp_path / "c.json", host_config(model, "file")),
            workspace=tmp_path / "file",
            project_root=project,
        ).chat("hi")
    finally:
        reset_tools_config_for_tests()

    host, file = model.sent_by("host")[0], model.sent_by("file")[0]
    assert "web_search" in host.tool_names
    assert "web_search" not in file.tool_names
    assert "host context" in host.system
    assert "host context" not in file.system
