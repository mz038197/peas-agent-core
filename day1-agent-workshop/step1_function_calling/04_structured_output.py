"""04 結構化輸出（JSON Schema）。

情境：使用者用口語回報問題，模型把它整理成固定格式的工單。
固定格式的好處：程式可以直接讀取每個欄位，不用自己解析文字。
下午我們會把這種格式的工單送進 Jira。

執行：uv run python step1_function_calling/04_structured_output.py
"""

import json
import os
from enum import Enum
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)

MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
client = genai.Client()


# ── 工單格式 ─────────────────────────────────────────
# 用 Pydantic 定義格式。SDK 會把它轉成 JSON Schema 交給模型。
class Category(str, Enum):
    NETWORK = "網路"
    ACCOUNT = "帳號權限"
    HARDWARE = "硬體"
    SOFTWARE = "軟體"
    OTHER = "其他"


class Priority(str, Enum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class Ticket(BaseModel):
    summary: str = Field(description="一句話的工單標題，20 字以內")
    category: Category
    priority: Priority = Field(description="影響多人或影響營運為 High")
    affected_system: str = Field(description="受影響的系統名稱，不知道就填「未知」")
    steps_to_reproduce: list[str] = Field(description="使用者描述的操作步驟，沒有就給空清單")


reports = [
    "欸我從今天早上開始 VPN 就一直連不上，在家沒辦法開 ERP，業務那邊好幾個人都一樣，很急！",
    "新來的同事小林還沒有 Jira 帳號，麻煩幫他開一下，不急，下週一前就好。",
]

for report in reports:
    response = client.models.generate_content(
        model=MODEL,
        contents=f"把下面的使用者回報整理成 IT 工單：\n{report}",
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=Ticket,
        ),
    )
    ticket: Ticket = response.parsed  # 直接得到 Ticket 物件，不用自己解析

    print(f"使用者回報：{report}")
    print("整理後的工單：")
    print(json.dumps(ticket.model_dump(mode="json"), ensure_ascii=False, indent=2))
    # 因為格式固定，程式可以直接用欄位做判斷。
    if ticket.priority == Priority.HIGH:
        print(f"→ 高優先度！立即通知值班人員：{ticket.summary}")
    print()
