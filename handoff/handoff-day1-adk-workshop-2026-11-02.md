# Handoff：AI Agent 工作坊第一天範例程式（2026-11-02）

## 背景

使用者是講師，正在準備兩天的「AI Agent 企業流程整合進階工作坊」。課表是一張圖片：`C:\Users\mz038\Desktop\messageImage_1793595496953.jpg`。

課程走 Google 生態系：Vertex AI、BigQuery、Cloud SQL、Workspace、Apps Script、IAM、Cloud Logging。學員來自臺灣保健領域的企業（課表提到「GDP 合規」，尚未確認指的是 PIC/S GDP 還是 GDPR 的筆誤）。

使用者一開始不熟 Vertex AI，已經建立這個理解：**Vertex AI 是企業呼叫 Gemini 的管理入口（IAM、日誌、帳單、資料區域），也是部署 Agent 的地方（Agent Engine）**。說明時用比喻：Gemini 是大腦或引擎，ADK 是造車工具，Vertex AI 是車廠或門禁卡加帳本。後續說明請沿用這套比喻。

## 已達成的共識

- **框架**：用 Google ADK 建 Agent，大腦是 Vertex AI 上的 Gemini。課表本身只寫「Gemini/Vertex AI」，ADK 是我們的選擇。
- **第一天範圍**
  - Agent 在本機用 `adk web` 執行，**不部署**。部署到 Agent Engine 移到 Day 2，第一天最多由講師示範一次。
  - Jira：查詢，加上「領任務」（指派 + 改成 In Progress）。這是課表「IT 支援 Agent」往專案管理方向的延伸。
  - GitHub：只做「問了才查」。主動監控（Webhook、排程）留給 Day 2 下午的「收到警報 → 分析 → 開單 → 通知」情境。
- **示範情境**：開發者說「我要領任務」→ Agent 查 Jira 未指派工單 → 經確認後指派並開始 → 用工單編號找相關 PR → 回報 CI 狀態。
- **寫入操作**：領任務前必須先向使用者確認。Day 2 安全課會用到這一點，也會示範工單內容造成的間接 Prompt Injection。
- **可視化**：課表沒有提到。目前解讀為 `adk web` 顯示的 ReAct 步驟，但**尚未向主辦方確認**（另外兩種可能是 Jira 看板，或另做儀表板）。

## 規劃中的專案結構（尚未動工，使用者已理解並同意介紹內容）

```
day1-agent-workshop/
├── README.md               課前環境設定（含 GCP / Vertex AI 設定）
├── requirements.txt        google-adk、requests
├── .env.example            GOOGLE_GENAI_USE_VERTEXAI=TRUE、GOOGLE_CLOUD_PROJECT、GOOGLE_CLOUD_LOCATION、JIRA_*、GITHUB_*
├── setup/
│   ├── seed_jira.py        建立 SUP 專案約 20 張 IT 工單（未指派、進行中、已完成混合）
│   └── seed_github.py      建立示範 repo、GitHub Actions、3～4 個 PR（分支名稱含 SUP-x，CI 有過有不過）
├── step1_function_calling/ 上午 2：不用 ADK，直接用 google-genai SDK（vertexai=True）
│                            假工具 get_server_status；手動版與自動版 function calling；JSON Schema 結構化輸出
├── step2_jira_agent/       下午 4 前半：ADK + search_tickets、get_ticket、assign_and_start
└── step3_full_agent/       下午 4 後半：再加 list_pull_requests、find_related_pr、get_ci_status
```

- 每個 step 都要能獨立執行，學員卡住時可以直接跳到下一個 step。
- Agent 的 instruction：用繁體中文回答、寫入操作前先確認、發現 CI 失敗要主動提醒。
- Step 3 跑完後安排約 10 分鐘「讓 Vertex AI 被看見」：在 GCP Console 看用量和日誌；切換 `.env` 的 `GOOGLE_GENAI_USE_VERTEXAI` 示範同一個 Agent 改走 AI Studio；預告 Day 2 的 Agent Engine。

## 動工前待使用者回答的問題（下一個 session 先問這些）

1. 要不要附 Mock 備案（本機假 Jira 和 GitHub，用環境變數切換）？我的建議是要。
2. Jira Cloud 免費站台、API Token、GitHub 帳號都要由使用者本人準備，程式寫好後要附逐步說明。
3. 程式放在哪個資料夾？可能就是 `C:\Users\mz038\Desktop\peas-agent\peas-agent-core`，需要確認。
4. GCP 專案由學員共用一個，還是每人一個？
5. （向主辦方確認）學員人數和 Python 程度、「可視化」的意思、GDP 的定義、學員公司是否真的使用 Jira 和 GitHub。

## 技術注意事項（寫程式前要先查證，以最新文件為準）

- Jira 搜尋要用 `GET /rest/api/3/search/jql`，舊的 `/rest/api/3/search` 已停用。
- Jira v3 的工單描述和留言要用 ADF（Atlassian Document Format），請在工具內部封裝好。
- 領任務需要三個步驟：用 Email 查 accountId → 指派 → 查詢可用的 transition 再執行。
- 認證：Jira 用 Email + API Token（Basic Auth）；GitHub 用 fine-grained PAT。
- ADK 目錄慣例：`agent.py` 裡定義 `root_agent`，`__init__.py` 匯入 agent，在上一層目錄執行 `adk web`。另外要確認目前 ADK 版本是否有工具層級的確認機制（例如 `require_confirmation`），沒有的話就用 instruction 處理。
- Gemini 模型名稱要用上課當時可用的版本，不要寫死舊版。
- 工具回傳要精簡，只留 key、標題、狀態、負責人，不要把 Jira 原始 JSON 整包丟給模型。
- 和下午 3 MCP 單元的銜接：先手寫工具，再改接 Atlassian 官方 Remote MCP Server（OAuth）或社群版 `mcp-atlassian`（API Token），在 ADK 裡用 `MCPToolset`。

## 建議使用的 Skills

- `research`：動工前查證 ADK（目錄結構、`MCPToolset`、工具確認機制、Agent Engine 部署）、Jira REST v3、GitHub checks API 的最新用法。
- `wizard`：引導使用者完成只有本人能做的設定，包括 Jira 站台和 Token、GitHub PAT、GCP 專案、啟用 Vertex AI API、`gcloud auth application-default login`。
- `run`：寫完後實際執行 `adk web`，確認示範腳本能跑通。
- `prototype`：如果要先快速驗證 Mock 備案的設計，可以使用。
