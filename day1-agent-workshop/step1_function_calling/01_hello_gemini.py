"""01 透過 Vertex AI 呼叫 Gemini。

目的：確認每個人的環境都通。
執行：uv run python step1_function_calling/01_hello_gemini.py
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from google import genai

# 讀取課程資料夾的 .env。
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
# 有些電腦設定了別的 Google 憑證。拿掉它，改用 gcloud 登入的帳號。
os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)

MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")

# 不用傳參數。Client 會從環境變數讀取 Vertex AI 的設定：
#   GOOGLE_GENAI_USE_VERTEXAI、GOOGLE_CLOUD_PROJECT、GOOGLE_CLOUD_LOCATION
client = genai.Client()

response = client.models.generate_content(
    model=MODEL,
    contents="用一句繁體中文自我介紹。",
)

print(f"模型：{MODEL}")
print(f"專案：{os.environ.get('GOOGLE_CLOUD_PROJECT')}")
print(f"回答：{response.text}")
