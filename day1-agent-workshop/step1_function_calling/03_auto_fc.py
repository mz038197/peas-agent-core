"""03 自動版 Function Calling。

和 02 用同一個工具、同一個問題。
差別：02 的迴圈由我們自己寫，這裡由 SDK 自動完成。

執行：uv run python step1_function_calling/03_auto_fc.py
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)

MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
client = genai.Client()

FAKE_SERVERS = {
    "erp-db": {"status": "degraded", "cpu_percent": 97, "note": "CPU 長時間過高"},
    "vpn-gw": {"status": "down", "cpu_percent": 0, "note": "03:12 起無回應"},
    "mail": {"status": "ok", "cpu_percent": 23, "note": ""},
}


def get_server_status(server_name: str) -> dict:
    """查詢一台伺服器目前的狀態。

    Args:
        server_name: 伺服器名稱，可用的值是 erp-db、vpn-gw、mail。

    Returns:
        包含 status（ok、degraded、down）、cpu_percent 和 note 的 dict。
    """
    print(f"  （SDK 自動呼叫了 get_server_status('{server_name}')）")
    return FAKE_SERVERS.get(server_name, {"error": f"找不到伺服器 {server_name}"})


# 用 chat 物件。它會自己記住對話紀錄，也會自動執行工具。
chat = client.chats.create(
    model=MODEL,
    config=types.GenerateContentConfig(tools=[get_server_status]),
)

question = "VPN 和 ERP 資料庫現在正常嗎？有問題的話，建議我先處理哪一個？"
print(f"使用者：{question}\n")

response = chat.send_message(question)  # 一行就完成 02 的整個迴圈
print(f"\n模型回答：\n{response.text}\n")

# SDK 在背後做了什麼？看對話紀錄就知道。
print("── 對話紀錄（SDK 在背後完成的步驟）──")
for i, content in enumerate(chat.get_history(), start=1):
    for part in content.parts:
        if part.function_call:
            kind = f"要求呼叫工具 {part.function_call.name}({dict(part.function_call.args)})"
        elif part.function_response:
            kind = f"工具結果 {part.function_response.name}"
        elif part.text and not part.thought:
            kind = "文字"
        else:
            continue
        print(f"{i:>2}. {content.role:<5} {kind}")
