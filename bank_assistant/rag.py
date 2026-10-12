import asyncio
import csv
import os
from pathlib import Path

from google.genai import types
from llama_index.embeddings.openai import OpenAIEmbedding

from google.adk import Agent
from google.adk.integrations.openai import OpenAILlm
from google.adk.runners import Runner
from google.adk.tools.retrieval.files_retrieval import FilesRetrieval

# adk web 不會載這支。要試 RAG 用：uv run python bank_assistant/rag.py
try:
    from .agent import _load_env, _session_service
except ImportError:
    from agent import _load_env, _session_service

_load_env()

if not os.environ.get("EMBEDDING_MODEL", "").strip():
    raise SystemExit("請在 .env 設定 EMBEDDING_MODEL。填 Vans 的 embedding 模型 id。")

_ROOT = Path(__file__).resolve().parents[1]
_REGULATIONS = Path(__file__).resolve().parent / "regulations"
_CABINET = _ROOT / "storage" / "cabinet.csv"
_FIELDS = ["公司", "申請萬元", "狀態", "上限"]

_embedding = OpenAIEmbedding(
    model=os.environ["EMBEDDING_MODEL"],
    api_key=os.environ["VCR_API_KEY"],
    api_base=os.environ["BASE_URL"],
)

search_regulations = FilesRetrieval(
    name="search_documents",
    description="查週轉金辦法。問單筆上限時一定要先呼叫。",
    input_dir=str(_REGULATIONS),
    embedding_model=_embedding,
)


def set_basis(limit_wan: str) -> str:
    """把辦法查到的單筆上限寫進草稿櫃。limit_wan 是萬元數字，不要帶單位。"""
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


root_agent = Agent(
    name="bank_rag",
    model=OpenAILlm(
        model=os.environ["MODEL_NAME"],
        base_url=os.environ["BASE_URL"],
        api_key=os.environ["VCR_API_KEY"],
    ),
    instruction=(
        "你是嚴格的授信初審。不准核貸。"
        "問單筆上限時，必須先呼叫 search_documents。"
        "沒有查到文件，就說還沒查到辦法，不准寫上限。"
        "查到的萬元數字才可以呼叫 set_basis，寫進草稿櫃。"
        "辦法檔裡沒有的數字，不准寫進去。"
    ),
    tools=[search_regulations, set_basis],
    generate_content_config=types.GenerateContentConfig(temperature=0),
)


async def _chat() -> None:
    runner = Runner(
        app_name="bank_assistant",
        agent=root_agent,
        session_service=_session_service(),
    )
    print("RAG：先查 regulations，再寫 cabinet.csv 的上限。空白行結束。")
    while True:
        text = input("> ")
        if not text.strip():
            break
        await runner.run_debug(text, session_id="rag")


if __name__ == "__main__":
    asyncio.run(_chat())
