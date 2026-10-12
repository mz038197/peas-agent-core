import asyncio
import os
import sys

from google.genai import types

from google.adk import Agent
from google.adk.integrations.openai import OpenAILlm
from google.adk.runners import Runner
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

# 檔名不要叫 mcp.py。直接跑時會蓋掉 mcp 套件。
# adk web 不會載這支。要試連線用：uv run python bank_assistant/vans_mcp.py
try:
    from .agent import _load_env, _session_service
    from .queries import check_watchlist, get_customer, get_exposure, get_registry
except ImportError:
    from agent import _load_env, _session_service
    from queries import check_watchlist, get_customer, get_exposure, get_registry

_load_env()

VANS_MCP_URL = "https://mcp.vanscoding.com/mcp/"

vans_mcp = McpToolset(
    connection_params=StreamableHTTPConnectionParams(
        url=VANS_MCP_URL,
        headers={"Authorization": f"Bearer {os.environ['VCR_API_KEY']}"},
        timeout=30.0,
    ),
)

# 改走本機行程時，把上面的 vans_mcp 註解掉，再打開下面這段。
# Stdio 是 ADK 去啟動一支程式。https 網址不能填在這裡。
# from google.adk.tools.mcp_tool import StdioConnectionParams
# from mcp import StdioServerParameters
#
# vans_mcp = McpToolset(
#     connection_params=StdioConnectionParams(
#         server_params=StdioServerParameters(
#             command="python",
#             args=["你的_mcp_server.py"],
#             env={"VCR_API_KEY": os.environ["VCR_API_KEY"]},
#         ),
#         timeout=30.0,
#     ),
# )

root_agent = Agent(
    name="bank_mcp",
    model=OpenAILlm(
        model=os.environ["MODEL_NAME"],
        base_url=os.environ["BASE_URL"],
        api_key=os.environ["VCR_API_KEY"],
    ),
    instruction=(
        "你是嚴格的授信初審。資料不足就說還要查。不准核貸。"
        "問客戶呼叫 get_customer，問額度呼叫 get_exposure，"
        "問警示呼叫 check_watchlist，問變更登記呼叫 get_registry。"
        "沒呼叫不准講額度、警示、變更。"
        "禾豐這件做完，經辦若要收尾，再用遠端工具："
        "待辦打勾或新建、約人討論、寄信通知群組。"
        "經辦沒交代，不准寄信，不准改日曆，不准刪任務。"
    ),
    tools=[get_customer, get_exposure, check_watchlist, get_registry, vans_mcp],
    generate_content_config=types.GenerateContentConfig(temperature=0),
)


async def _list_remote_tools() -> None:
    tools = await vans_mcp.get_tools()
    print(f"遠端工具 {len(tools)} 支：")
    for tool in tools:
        print(tool.name)
    await vans_mcp.close()


async def _chat() -> None:
    runner = Runner(
        app_name="bank_assistant",
        agent=root_agent,
        session_service=_session_service(),
    )
    print("MCP：本機四支查詢，加上 vans-mcp。輸入一句話。空白行結束。")
    while True:
        text = input("> ")
        if not text.strip():
            break
        await runner.run_debug(text, session_id="mcp")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "list":
        asyncio.run(_list_remote_tools())
    else:
        asyncio.run(_chat())
