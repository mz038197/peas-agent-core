import asyncio
import csv
import os
import sys
from pathlib import Path

from google.genai import types

from google.adk import Agent
from google.adk.integrations.openai import OpenAILlm
from google.adk.runners import Runner
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

# 檢索在 MCP 伺服器裡。agent 只連過去。
# 先開伺服器：uv run python bank_assistant/rag_mcp.py server
# 再跑 agent：uv run python bank_assistant/rag_mcp.py
try:
    from .agent import _load_env, _session_service
except ImportError:
    from agent import _load_env, _session_service

_load_env()

_ROOT = Path(__file__).resolve().parents[1]
_REGULATIONS = Path(__file__).resolve().parent / "regulations"
_CABINET = _ROOT / "storage" / "cabinet.csv"
_FIELDS = ["公司", "申請萬元", "狀態", "上限"]
RAG_MCP_URL = "http://127.0.0.1:8011/mcp"

_model = OpenAILlm(
    model=os.environ["MODEL_NAME"],
    base_url=os.environ["BASE_URL"],
    api_key=os.environ["VCR_API_KEY"],
)


def _set_basis(limit_wan: str) -> str:
    text = str(limit_wan).strip().replace("萬", "")
    if not text.isdigit():
        return "上限要是萬元數字。先查辦法。"
    _CABINET.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, str]] = []
    if _CABINET.exists():
        with _CABINET.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    found = False
    for row in rows:
        if row.get("公司") == "禾豐食品":
            row["上限"] = text
            found = True
    if not found:
        rows.append(
            {"公司": "禾豐食品", "申請萬元": "800", "狀態": "草稿", "上限": text}
        )
    try:
        with _CABINET.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
    except PermissionError:
        return "cabinet.csv 正被 Excel 開著。關掉再寫。"
    return f"已把禾豐上限寫成 {text} 萬。"


def _serve() -> None:
    if not os.environ.get("EMBEDDING_MODEL", "").strip():
        raise SystemExit("請在 .env 設定 EMBEDDING_MODEL。填 Vans 的 embedding 模型 id。")
    from llama_index.core import SimpleDirectoryReader
    from llama_index.core import VectorStoreIndex
    from llama_index.embeddings.openai import OpenAIEmbedding
    from mcp.server.fastmcp import FastMCP

    embedding = OpenAIEmbedding(
        model=os.environ["EMBEDDING_MODEL"],
        api_key=os.environ["VCR_API_KEY"],
        api_base=os.environ["BASE_URL"],
    )
    retriever = VectorStoreIndex.from_documents(
        SimpleDirectoryReader(str(_REGULATIONS)).load_data(),
        embed_model=embedding,
    ).as_retriever()
    server = FastMCP("rag", host="127.0.0.1", port=8011)

    @server.tool()
    def search_documents(query: str) -> str:
        """查週轉金辦法。問單筆上限時一定要先呼叫。"""
        nodes = retriever.retrieve(query)
        if not nodes:
            return "辦法裡沒有查到。"
        return "\n".join(node.get_content() for node in nodes)

    @server.tool()
    def set_basis(limit_wan: str) -> str:
        """把辦法查到的單筆上限寫進草稿櫃。limit_wan 是萬元數字，不要帶單位。"""
        return _set_basis(limit_wan)

    print(f"RAG MCP 在 {RAG_MCP_URL}")
    server.run(transport="streamable-http")


root_agent = Agent(
    name="bank_rag_mcp",
    model=_model,
    instruction=(
        "你是嚴格的授信初審。不准核貸。"
        "問單筆上限時，必須先呼叫 search_documents。"
        "沒有查到文件，就說還沒查到辦法，不准寫上限。"
        "查到的萬元數字才可以呼叫 set_basis，寫進草稿櫃。"
        "辦法檔裡沒有的數字，不准寫進去。"
    ),
    tools=[
        McpToolset(
            connection_params=StreamableHTTPConnectionParams(
                url=RAG_MCP_URL,
                timeout=30.0,
            ),
        )
    ],
    generate_content_config=types.GenerateContentConfig(temperature=0),
)


async def _chat() -> None:
    runner = Runner(
        app_name="bank_assistant",
        agent=root_agent,
        session_service=_session_service(),
    )
    print(f"RAG：連 {RAG_MCP_URL}。先開 server。空白行結束。")
    while True:
        text = input("> ")
        if not text.strip():
            break
        await runner.run_debug(text, session_id="rag")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "server":
        _serve()
    else:
        asyncio.run(_chat())
