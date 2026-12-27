# peas-agent-core

PEAS Agent Workshop 核心套件：LangChain ReAct agent、workspace 工具、記憶整併、Skills 與 JSONL session。

## 安裝

```bash
uv add peas-agent-core
```

或在本 repo 開發：

```bash
uv sync
```

## 設定

建立 `~/.peas-agent/config.json`：

```json
{
  "workspace": "~/.peas-agent/workspace",
  "token_budget": 100000,
  "exec": {
    "default_timeout": 120
  },
  "llm": {
    "api_key": "sk-...",
    "model": "gpt-5.4-mini",
    "temperature": 0.7,
    "base_url": "",
    "use_responses_api": true,
    "output_version": "responses/v1",
    "reasoning": { "effort": "medium", "summary": "auto" }
  }
}
```

`use_responses_api` 為 `true` 時走 OpenAI `/v1/responses`（Agent Studio 右欄可串流「思考過程」）。若代理不支援 Responses API，設為 `false` 即可退回 Chat Completions。啟動時會自動 deep-merge 缺漏欄位至既有 `config.json`（不覆蓋你已設定的值）。

`exec.default_timeout` 為 shell `exec` 工具未指定 `timeout` 時的秒數（預設 120）。`read_image` 需使用支援 vision 的 `llm.model`（與 CLI `/image` 相同）。

也可透過環境變數 `PEAS_AGENT_WORKSPACE` 或 CLI `-w` 覆寫 workspace。

`workspace` is the agent workspace. It stores durable agent files such as `SOUL.md`, `USER.md`, `AGENTS.md`, `memory/`, `sessions/`, `skills/`, and `tools/`.

The runtime project root is not stored in `config.json`. PEAS Agent infers it from the directory where you launch the CLI by walking upward until it finds `.git`, `pyproject.toml`, or `uv.lock`. If no marker is found, it uses the current directory. Normal coding use does not require extra flags:

```bash
cd C:\path\to\my-project
uv run peas-agent
```

Launching from an initialized project subdirectory still resolves to the parent project root:

```bash
cd C:\path\to\my-project\src\feature
uv run peas-agent
```

Launching from an empty project root also works because no marker falls back to the current directory:

```bash
mkdir C:\path\to\empty-project
cd C:\path\to\empty-project
uv run peas-agent
```

Use `--project-root` / `--project` only when the host process must launch from one directory while asking the agent to work in another:

```bash
uv run peas-agent --project-root C:\path\to\my-project
```

Relative file paths, image paths, and shell commands default to the project root. Prefer project-relative paths for ordinary project files. Use absolute paths for files outside the project root, agent workspace files, or host/debug paths that must be unambiguous. Agent settings and memory remain under `workspace`.

## CLI

```bash
uv run peas-agent
uv run peas-agent -w ./my-workspace -s chat.jsonl
```

## Python API

```python
from peas_agent import Agent

agent = Agent.create(workspace="./my-workspace", session_name="chat.jsonl")
reply = agent.chat("你好")
```

宿主（建立並控制 agent 的程式）可以直接交付設定和內建工具的名單。同一個程式裡的 agent 可以同時回答，各自用自己的設定：

```python
agent = Agent.create(
    config={"llm": {"api_key": key, "model": "gpt-5.4-mini"}},
    workspace="./agents/helper",
    builtin_tools=["read_file", "list_dir"],
    mcp_servers={"my-tools": {"url": "http://127.0.0.1:8000/mcp", "headers": {"X-Code": code}}},
)
```

- `config`：格式和 `config.json` 相同，沒寫的項目用預設值。這時不讀也不寫 `~/.peas-agent/config.json`，`llm.api_key` 和 workspace 一定要給，也不載入 Portal 工具、Workspace 工具和內建技能。
- `builtin_tools`：可以用的內建工具。省略是預設的全部工具，`[]` 是沒有內建工具。
- `mcp_servers`：直接交付的 MCP server（streamable HTTP）。它的工具只給這個 agent。同名時留下順序是內建工具、宿主 MCP 工具、Portal 工具、Workspace 工具。每個 server 可以加上 `"tools": [...]`，只給名單裡的工具；省略是全部，`[]` 是沒有，也不連線。接不上的 server 不會中斷，它的名稱和原因在 `agent.mcp_failed`。名單裡有、但 server 沒有的工具在 `agent.mcp_missing`。工具的結果和錯誤會先拿掉 header 的值，再交給模型。
- `tool_check`：每次執行工具以前呼叫 `tool_check(name, args)`。回傳 `None` 才會執行；回傳文字就不執行，模型拿到這段原因。它丟出錯誤時也不執行。
- `max_tool_rounds`：一則回答最多幾個工具輪。到了上限還要用工具時，agent 停下來，之後可以請它繼續。
- `max_images`：每次呼叫模型最多帶對話裡最新的幾張圖片，這一則訊息的也算。已經換成摘要的訊息，圖片也算。省略是只帶這一則訊息的圖片。
- `long_term_memory=False`：每個對話分開。不啟動 Dream，不讀也不寫 workspace 的記憶，也不讀 `SOUL.md` 和 `USER.md`。對話太長時，摘要取代最舊的部分，只存在那個對話。
- `session_file`：對話檔的路徑。省略時存在 workspace 的 `sessions/`。
- `save_session=False`：不讀也不寫對話檔。

一則訊息可以有好幾張圖片：

```python
agent.chat("比較這兩張", image_paths=["a.png", "b.jpg"])
```

路徑可以是絕對路徑，也可以是相對於專案根。格式是 PNG、JPEG 或 WebP。只有一張時也可以用 `image_path`。對話檔只存路徑和格式，所以之後還要用圖片時，檔案要留著。檔案不見時，模型只收到文字。

宿主可以看到工具的進度，也可以從別的執行緒停止回答：

```python
from peas_agent import StopSignal

stop = StopSignal()  # 每則訊息用新的一個
reply = agent.chat("你好", stop=stop, on_tool_event=lambda e: print(e.phase, e.name, e.status))
agent.end_reason  # "done"、"stopped" 或 "round_limit"
```

`stop.stop()` 會中斷模型的呼叫，已經開始的工具會做完。使用者的訊息和做完的工具結果留在對話裡，沒說完的文字不留。

串流 callback（例如 Agent Studio Shell）：`on_token`、`on_reasoning`、`on_stream_reset` 為 optional keyword 參數。

## 開發

```bash
uv sync --group dev
uv run pytest
```

## 與 Streamlit Shell 的關係

Phase 1 僅提供獨立核心套件。`dataset-streamlit-shell` 整合將於 Phase 2 進行。
