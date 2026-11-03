"""02 手動版 Function Calling。

重點：模型不會執行工具。模型只會回答「請幫我呼叫這個工具」。
真正執行工具的是我們的程式。

流程：
  1. 程式把問題和工具清單送給模型。
  2. 模型回傳「要呼叫的工具和參數」。
  3. 程式執行工具，把結果送回模型。
  4. 重複 2～3，直到模型直接回答文字。

執行：uv run python step1_function_calling/02_manual_fc.py
"""

import json
import os
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)

MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
client = genai.Client()


# ── 工具：假的伺服器狀態查詢 ──────────────────────────────
# 真實情況會去查監控系統。這裡用固定的資料，讓每個人的結果都一樣。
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
    return FAKE_SERVERS.get(server_name, {"error": f"找不到伺服器 {server_name}"})


# 工具名稱 → 真正要執行的函式。模型只給名稱，程式靠這張表找到函式。
TOOLS = {"get_server_status": get_server_status}

config = types.GenerateContentConfig(
    tools=[get_server_status],  # SDK 會從函式的名稱、參數和 docstring 產生工具說明
    # 關掉自動執行。這樣才看得到每一個步驟。
    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
)

question = "VPN 和 ERP 資料庫現在正常嗎？有問題的話，建議我先處理哪一個？"
print(f"使用者：{question}\n")

# contents 是整段對話紀錄。每一輪都要把新的內容加進去。
contents = [types.Content(role="user", parts=[types.Part.from_text(text=question)])]

for round_no in range(1, 6):  # 最多 5 輪，避免無限迴圈
    response = client.models.generate_content(model=MODEL, contents=contents, config=config)

    # 重要：把模型的完整回覆加回對話紀錄。
    # Gemini 3 的回覆裡有一段看不見的「思考簽章」，少了它，下一輪會回傳 400 錯誤。
    contents.append(response.candidates[0].content)

    if not response.function_calls:
        # 模型不再要求呼叫工具，代表它準備好回答了。
        print(f"[第 {round_no} 輪] 模型直接回答：\n{response.text}")
        break

    result_parts = []
    for call in response.function_calls:
        print(f"[第 {round_no} 輪] 模型要求呼叫：{call.name}({json.dumps(call.args, ensure_ascii=False)})")
        result = TOOLS[call.name](**call.args)  # 由我們的程式執行工具
        print(f"            程式執行結果：{json.dumps(result, ensure_ascii=False)}")
        result_parts.append(types.Part.from_function_response(name=call.name, response={"result": result}))

    # 把工具結果送回模型。
    contents.append(types.Content(role="user", parts=result_parts))
    print()
