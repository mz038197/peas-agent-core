# Handoff：AI Agent 工作坊第一天（2026-11-03）

上一份交接：`handoff/handoff-day1-adk-workshop-2026-11-02.md`。那份的背景、比喻（Gemini 是大腦、ADK 是造車工具、Vertex AI 是車廠加門禁卡和帳本）、示範情境仍然有效。本份只寫之後的進度與決定。

## 使用者的偏好

- 使用者看不懂太技術的說明時會直說「聽沒有懂」。請用比喻和表格，一次只講一件事。
- 使用者要求「一步步往下」。每完成一段就停下來報告，問要不要繼續。
- 寫作規則見 `AGENTS.md`（約 80% ASD-STE100，繁體中文）。
- 能用指令完成的事，Agent 直接做；只有瀏覽器登入、授權、填信用卡和做決定才交給使用者。使用者不喜歡被要求自己跑 wizard 腳本。
- Token 不可以貼在對話裡。做法：Agent 建好 `.env` 的欄位，用 `notepad.exe` 打開，請使用者貼上存檔。

## 已完成的環境（講師）

| 項目 | 狀態 |
|---|---|
| GCP 專案 | `adk-workshop-day1`，已連結帳單、啟用 Vertex AI API、ADC quota project 已設定 |
| gcloud | 591.0.0，裝在 `%LOCALAPPDATA%\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd` |
| 模型 | `gemini-3.5-flash`（`gemini-2.5-flash` 已於 2026-10-20 退役） |
| Jira | `https://mz038197.atlassian.net`，專案 `SUP`（Kanban classic，company-managed），SUP-1～SUP-20 已建立 |
| GitHub | `mz038197/it-support-demo`（公開、template repo），PR #1～#3 已建立，CI 結果：SUP-3 通過、SUP-5 失敗、SUP-8 通過 |
| `day1-agent-workshop/.env` | 已填 GCP、Jira。`GITHUB_TOKEN` 還是空的 |

注意：使用者的 Windows 使用者環境變數有 `GOOGLE_APPLICATION_CREDENTIALS`（nanobot 用）。它會蓋過 ADC。課程程式一律在開頭 `os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)`。不要刪除使用者的這個變數。

另外：`vans-mcp-swerver` 專案的帳單已經依使用者決定解除（帳單帳戶專案數量上限 5 個）。

## 已完成的程式

全部在 `day1-agent-workshop/`（本身是獨立的 uv 專案，ADK 2.13.0、genai 2.34.0）：

- `pyproject.toml`、`.env.example`
- `step1_function_calling/01～04`：全部用 Vertex AI 實際跑過，成功。
- `setup/seed_github.py`：用 `gh api` 在學員的 repo 建立 3 個 PR，可重複執行。
- `setup/seed_jira.py`：建立 SUP 專案和 20 張工單，編號固定，可重複執行。SUP-20 是 Day 2 用的有毒工單（說明中藏有 prompt injection）。
- `setup-guide.html`：學員課前設定頁面，A～D 四段都寫完。已發佈：https://claude.ai/artifact/KU7WKoAoKVcwNpXoRAkKbD （每次修改都要用 Artifact 工具重新發佈同一個檔案路徑）。

範本 repo 的原始內容只存在 GitHub 上（`mz038197/it-support-demo` 的 main），沒有放進本 repo。

尚未 commit。目前分支 `google_adk`。

## 和 11-02 規劃不同的決定

- 資料夾從 3 個 step 改成 5 個：`step2_adk_basics`（下午 3）、`step3_jira_agent`、`step4_full_agent`、`step5_jira_mcp`（下午 4）。完整教學流程見已發佈的教案：https://claude.ai/artifact/P1BVN1uKpPMqSno39scu72 （本機檔案在舊 scratchpad，可能已清除；需要修改時用 Artifact read 取回）。
- 上午 2 用 `google-genai` SDK，不用 ADK，目的是讓學員看到手動的 function calling 迴圈。
- Mock 備案用 FastAPI 假伺服器（不用 Docker），用 `.env` 切換 base URL。step5（MCP）不支援 Mock。
- 每位學員有自己的 GCP 專案、Jira 站台（免費版一個站台最多 10 人）、GitHub repo（用範本複製）。
- 學員建立 repo 和 PR 用 `gh` 的登入；Agent 程式上課時只用唯讀 fine-grained PAT（Pull requests: Read、Actions: Read，只選 `it-support-demo`）。這可以當作 Day 2 權限管理的例子。
- 學員頁面的「可以請 Agent 做」寫成通用提示詞，不指定特定 Agent。
- Jira MCP：學員用社群版 `mcp-atlassian`，Atlassian 官方 Remote MCP 只由講師示範。

## 查證結果（寫程式前必讀）

- `docs/research/2026-11-03-adk-genai.md`
- `docs/research/2026-11-03-jira-github-mcp.md`

最影響寫程式的幾點：

- 查 CI 結果用 `GET /repos/{repo}/actions/runs?head_sha=`。`/commits/{ref}/check-runs` 不接受 fine-grained PAT；`/commits/{sha}/status` 對 Actions 永遠是 pending。
- Jira 搜尋用 `/rest/api/3/search/jql`，`fields` 預設只有 `id`，要明確指定。找 transition 用 `to.name`。
- 「待處理」的 JQL：`project = SUP AND assignee IS EMPTY AND statusCategory = "To Do"`（已驗證）。
- 工具層級確認：`FunctionTool(f, require_confirmation=True)`，2.13.0 才是穩定版。
- Gemini 3 手動 FC 要把 `response.candidates[0].content` 整個加回 history。

## 待辦（依建議順序）

1. 使用者還沒回答：SUP-20（有毒工單）第一天要保留，還是改成 Day 2 才用參數建立。
2. 寫 `step2_adk_basics`（下午 3）：`get_server_status` 放進 ADK，`adk web` 看 Events；示範 `tool_context.state`。
3. 寫 `step3_jira_agent`：`search_tickets`、`get_ticket`、`assign_and_start`（`/myself` → assignee → transition，`require_confirmation`）。
4. 寫 `step4_full_agent`：加 `list_pull_requests`、`find_related_pr`、`get_ci_status`。寫之前請使用者產生唯讀 GitHub Token（照 `setup-guide.html` 的 D5），用它驗證 D5 的權限是否足夠。
5. 寫 `step5_jira_mcp`：`MCPToolset` + `uvx mcp-atlassian`，明確設定 `TOOLSETS`/`ENABLED_TOOLS` 和 `tool_filter`。
6. 寫 `mock_server/`（FastAPI），`.env` 加 `USE_MOCK`。
7. 寫 `README.md` 和 `check_env.py`。
8. 用 `adk web` 完整演練一次。
9. 每完成一段，同步更新 `setup-guide.html` 並重新發佈。

## 尚未驗證

- 學員用範本建立 repo 後，Actions 是否自動執行（`setup-guide.html` D4 的常見問題是推測）。
- `gh auth login --web` 由 Agent 執行並轉告代碼的流程（D2）。
- 唯讀 PAT 是否足夠查 PR 和 Actions runs（D5）。
- `adk web` 的確認對話框和 Events 頁面的實際畫面。
- B1 寫的「上課費用約幾十元新臺幣」是估計值。

使用者有別的 GitHub 測試帳號時，可以用它走一遍 D2～D6。

## 還要向主辦方確認（沿用 11-02）

上課時間與人數、Python 程度、「可視化」的意思、GDP 的定義、學員公司是否用 Jira 和 GitHub。

## 建議使用的 Skills

- `run`：寫完 step2～step5 後實際執行 `adk web` 驗證。
- `research`：需要再查 ADK、MCP 或 API 細節時使用，結果放 `docs/research/`。
- `prototype`：設計 Mock 伺服器前若要先驗證做法。
- `claude-in-chrome`：使用者說「看我的瀏覽器」時使用（本 session 已連上 Claude in Chrome；若 Orca 環境下失效，見記憶 `orca-chrome-oauth-token.md`）。
- `artifact-design`（透過 Artifact quickstart）：修改 `setup-guide.html` 或教案頁面時。
- `wizard`：只在學員需要大量網頁操作、Agent 不在場時才考慮；講師自己的設定請直接用指令完成。
