# Jira Cloud、GitHub REST 與 Jira MCP 查證（Day 1 IT support agent）

- 查證日期：2026-11-03
- 範圍：Jira Cloud REST API v3、GitHub REST API、Atlassian 官方 MCP server、`sooperset/mcp-atlassian`。
- 來源：只用一手來源。「實測」表示本文作者在 2026-11-03 用 curl 對公開站台或公開 repo 測過。
- 「未查證」表示一手來源沒有寫，或本文沒有測。

## 摘要表

| 主題 | 結論 | 對課程的影響 |
|---|---|---|
| Jira 搜尋 | 用 `GET /rest/api/3/search/jql`。舊的 `/rest/api/3/search` 與 `/rest/api/2/search` 回傳 `410 Gone`（實測）。 | 不要用舊範例。分頁用 `nextPageToken`。 |
| `fields` 預設值 | `/search/jql` 的 `fields` 預設只回 `id`。 | 一定要傳 `fields=summary,status,assignee`。 |
| description | 是 ADF（JSON 樹）。 | 寫一個遞迴函式收集 `text` 節點。 |
| 找自己的 accountId | `GET /rest/api/3/myself` 最簡單。 | 用 email 找人會受隱私設定影響。 |
| 指派 | `PUT /rest/api/3/issue/{key}/assignee`，body `{"accountId": "..."}`。 | 回 `204`。 |
| 轉狀態 | 先 `GET .../transitions`，用 `to.name == "In Progress"` 找 `id`，再 `POST`。 | 不要寫死 transition id。 |
| 建專案 | API 存在，需要 *Administer Jira* 權限。Free 方案上未實測。 | seed script 可以試；失敗就手動建 `SUP`。 |
| Jira 驗證 | Basic（email + API token）。token 1 到 365 天到期。 | 有 scope 的 token 要改打 `api.atlassian.com/ex/jira/{cloudId}`。 |
| Jira 限流 | API token 流量只受 burst 限制（GET 100 req/s），另有單一 issue 寫入限制。 | 20 位學員不會碰到上限，除非同時改同一張單。 |
| GitHub CI 狀態 | GitHub Actions 產生 check runs，不產生 commit status。combined status 會是 `pending` 且 `total_count: 0`（實測）。 | 不要用 `/status` 判斷 Actions。 |
| GitHub check runs 權限 | `/commits/{ref}/check-runs` **不支援 fine-grained PAT**，只支援 GitHub App token。 | **改計畫**：改用 `GET /actions/runs?head_sha=`（fine-grained PAT 可用，`Actions: read`）。 |
| GitHub 搜尋 | `GET /search/issues`，每分鐘 30 次（已驗證）。未驗證只有 10 次。 | 全班共用 IP 時，不要用未驗證呼叫。 |
| Atlassian 官方 MCP | URL 是 `https://mcp.atlassian.com/v2/mcp`。OAuth 2.1 為主。API token 要管理員開啟。v2 預設只露出少數工具，其他工具走 `discover` / `execute*`。 | ADK 用 `?tools=all` 才會拿到平面工具清單。Free 方案可用性未查證。 |
| `mcp-atlassian` | 最新 `v0.23.1`（2026-08-19）。`uvx mcp-atlassian`。有 `jira_assign_issue`。 | 建議設 `TOOLSETS=default` 或 `ENABLED_TOOLS`，不然會載入全部工具。 |

---

## A. Jira Cloud REST API v3

### A1. 搜尋：`GET /rest/api/3/search/jql`

參數：

- `jql`：必須是有限制的查詢（bounded query）。`order by key desc` 這種沒有條件的查詢會被拒絕。來源：[OpenAPI spec](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json)、[Issue search](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-search/)
- `nextPageToken`：第一頁不要傳。最後一頁的回應不含 `nextPageToken`。來源：同上
- `maxResults`：預設 `50`。只要 `id` 或 `key` 時，一頁可以回比較多。spec 寫 "It returns max 5000 issues"。來源：同上
- `fields`：逗號分隔。**預設是 `id`**。可用 `*all`、`*navigable`。來源：同上
- 其他：`expand`、`properties`（最多 5 個）、`fieldsByKeys`、`failFast`、`reconcileIssues`（最多 50 個 id，用於寫入後立即讀取）。來源：同上
- 搜尋結果可能不會立即包含剛剛的修改。要強一致性時，用 `reconcileIssues`。來源：同上

回應形狀（實測於 `ecosystem.atlassian.net`）：

```json
{"issues":[{"id":"598143","key":"ACJIRA-2736","fields":{"summary":"..."}}],
 "nextPageToken":"Ch0jU3Ry...","isLast":false}
```

舊端點已移除：

- spec 把 `GET /rest/api/3/search` 標為 `deprecated` 與 "Currently being removed"，並連到 [CHANGE-2046](https://developer.atlassian.com/changelog/#CHANGE-2046)。
- 實測：`GET https://ecosystem.atlassian.net/rest/api/3/search?...` 回 `410 Gone`。錯誤訊息是 "The requested API has been removed. Please migrate to the /rest/api/3/search/jql API."
- 實測：`/rest/api/2/search` 也回 `410`。
- **確切移除日期：未查證。** CHANGE-2046 的內文沒有在現有 changelog 頁面上出現。

2026-10-08 的變更：`/search/jql` 對自訂 JQL 函式重新做直接驗證，錯的 JQL 回 `400`。來源：[Jira Cloud platform changelog](https://developer.atlassian.com/cloud/jira/platform/changelog/)

範例 JQL（專案 SUP、未指派、狀態 To Do）：

```
project = SUP AND assignee IS EMPTY AND status = "To Do" ORDER BY created ASC
```

```python
import httpx

auth = (EMAIL, API_TOKEN)
r = httpx.get(
    f"{JIRA_URL}/rest/api/3/search/jql",
    params={
        "jql": 'project = SUP AND assignee IS EMPTY AND status = "To Do" ORDER BY created ASC',
        "fields": "summary,status,assignee,priority",
        "maxResults": 20,
    },
    auth=auth,
)
data = r.json()
for issue in data["issues"]:
    print(issue["key"], issue["fields"]["summary"])
# 下一頁：params["nextPageToken"] = data.get("nextPageToken")
```

`status = "To Do"` 用狀態名稱。若站台語言不是英文，名稱可能不同。這一點未查證。

### A2. 取得單張 issue：`GET /rest/api/3/issue/{key}`

- `fields`：逗號分隔。可用 `*all`、`*navigable`，或用 `-description` 排除。來源：[OpenAPI spec](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json)
- `expand=renderedFields` 會回 HTML 版本的欄位值。來源：同上
- v3 的 `description` 是 ADF。實測回應：`{"type":"doc","version":1,"content":[{"type":"paragraph","content":[{"type":"text","text":"..."}]}]}`。
- ADF 的根節點有 `version`、`type: "doc"`、`content`。block 節點放在 `content`。inline 節點包含 `text`、`hardBreak`、`mention` 等。節點有順序。來源：[ADF structure](https://developer.atlassian.com/cloud/jira/platform/apis/document/structure/)
- 實測看到 `inlineCard` 節點。它沒有 `text`，只有 `attrs.url`。

最簡單的攤平方法：遞迴收集 `text`，在 block 節點後面加換行。

```python
BLOCKS = {"paragraph", "heading", "listItem", "codeBlock", "blockquote", "tableRow"}

def adf_to_text(node) -> str:
    if node is None:
        return ""
    if isinstance(node, list):
        return "".join(adf_to_text(n) for n in node)
    t = node.get("type")
    if t == "text":
        return node.get("text", "")
    if t == "hardBreak":
        return "\n"
    if t in ("mention", "emoji"):
        return node.get("attrs", {}).get("text", "")
    if t == "inlineCard":
        return node.get("attrs", {}).get("url", "")
    out = adf_to_text(node.get("content", []))
    return out + "\n" if t in BLOCKS else out

r = httpx.get(f"{JIRA_URL}/rest/api/3/issue/SUP-12",
              params={"fields": "summary,status,assignee,description"}, auth=auth)
print(adf_to_text(r.json()["fields"]["description"]))
```

上面的函式是本文寫的範例，不是 Atlassian 的程式碼。

### A3. 找 accountId

`GET /rest/api/3/user/search?query=`：

- `query` 用前綴比對 `displayName` 與 `emailAddress`。來源：[OpenAPI spec](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json)
- 需要 *Browse users and groups* 全域權限。沒有權限時回空陣列，不回錯誤。來源：同上
- 回應會套用使用者的隱私設定。email 可能被隱藏。來源：同上
- 在 Jira 中，被隱藏的欄位不會出現在 user 物件裡。來源：[Profile visibility](https://developer.atlassian.com/cloud/jira/platform/profile-visibility/)
- managed account（已驗證網域的帳號）預設對 "Anyone" 與 "Organization" 隱藏 email。來源：同上
- 用完整 email 是否一定找得到被隱藏 email 的人：**未查證**。舊 `/search` 的 `jql` 參數說明提到「部分比對找不到，完全比對才可以」，但 `/user/search` 的說明沒有這句話。

`GET /rest/api/3/myself`：

- 回傳 token 擁有者的 `accountId`、`displayName`、`emailAddress`。只要能存取 Jira 就能用。來源：[OpenAPI spec](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json)
- 「認領給自己」用這個端點就夠了。

```bash
curl -s -u "$EMAIL:$API_TOKEN" "$JIRA_URL/rest/api/3/myself"
```

JQL 也可以用 `assignee = currentUser()`。來源：同上（`/search/jql` 的 `jql` 參數說明）

### A4. 指派：`PUT /rest/api/3/issue/{key}/assignee`

- body：`{"accountId": "5b10ac8d82e05b22cc7d4ef5"}`。
- `accountId: null` 表示取消指派。`"-1"` 表示指派給專案預設負責人。
- 權限：*Browse Projects* 與 *Assign Issues*。
- 來源：[OpenAPI spec](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json)、[Issues](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/)

```python
me = httpx.get(f"{JIRA_URL}/rest/api/3/myself", auth=auth).json()["accountId"]
r = httpx.put(f"{JIRA_URL}/rest/api/3/issue/SUP-12/assignee",
              json={"accountId": me}, auth=auth)
r.raise_for_status()  # 成功時是 204，沒有 body（204 未在本文實測）
```

### A5. 轉狀態：transitions

`GET /rest/api/3/issue/{key}/transitions`：

- 回 `{"transitions":[{"id":"21","name":"...","to":{"name":"In Progress","statusCategory":{"key":"indeterminate"...}}}]}`。來源：[OpenAPI spec](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json)
- 注意：spec 範例中的 `name`（transition 名稱）和 `to.name`（目標狀態）不一樣。範例是 `"name":"Close Issue"`、`"to":{"name":"In Progress"}`。所以要比對 `to.name`。
- 沒有 *Transition issues* 權限時，清單是空的。來源：同上
- 參數：`expand=transitions.fields`、`transitionId`、`includeUnavailableTransitions`、`sortByOpsBarAndStatus`。來源：同上

`POST /rest/api/3/issue/{key}/transitions`：

- body 最少是 `{"transition": {"id": "21"}}`。可以加 `fields`、`update`（例如 ADF 留言）。來源：同上
- 權限：*Browse projects* 與 *Transition issues*。來源：同上

```python
ts = httpx.get(f"{JIRA_URL}/rest/api/3/issue/SUP-12/transitions", auth=auth).json()["transitions"]
target = next((t for t in ts if t["to"]["name"].lower() == "in progress"), None)
if target is None:
    raise RuntimeError(f"No transition to In Progress. Options: {[t['to']['name'] for t in ts]}")
httpx.post(f"{JIRA_URL}/rest/api/3/issue/SUP-12/transitions",
           json={"transition": {"id": target["id"]}}, auth=auth).raise_for_status()
```

備案：用 `to.statusCategory.key == "indeterminate"`。spec 範例裡 "In Progress" 類別的 key 是 `"in-flight"`，與一般認知的 `indeterminate` 不同。所以這個備案的值**未查證**，建議只用名稱比對。

### A6. seed script：建立 issue 與專案

建立 issue：`POST /rest/api/3/issue`。

- `description`、`environment` 與多行文字欄位要用 ADF。單行文字欄位用字串。來源：[OpenAPI spec](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json)
- 權限：*Browse projects* 與 *Create issues*。來源：同上

```python
body = {
    "fields": {
        "project": {"key": "SUP"},
        "issuetype": {"name": "Task"},
        "summary": "VPN 無法連線",
        "description": {
            "type": "doc", "version": 1,
            "content": [{"type": "paragraph",
                         "content": [{"type": "text", "text": "使用者回報 VPN 在 08:00 後斷線。"}]}],
        },
    }
}
r = httpx.post(f"{JIRA_URL}/rest/api/3/issue", json=body, auth=auth)
print(r.json()["key"])
```

spec 範例用 `{"id": ...}`。用 `{"key": "SUP"}` 與 `{"name": "Task"}` 是常見寫法，但本文**未在 2026-11-03 實測**。issue type 名稱要先用 `GET /rest/api/3/issue/createmeta/{projectIdOrKey}/issuetypes` 確認（端點存在於 spec，本文未實測）。

建立專案：`POST /rest/api/3/project`。

- 需要 *Administer Jira* 全域權限。來源：[OpenAPI spec](https://developer.atlassian.com/cloud/jira/platform/swagger-v3.v3.json)
- body 範例：`key`、`name`、`leadAccountId`、`projectTypeKey`、`projectTemplateKey`。來源：同上
- `software` 類型的 template 有 `com.pyxis.greenhopper.jira:gh-simplified-kanban-classic`、`...gh-simplified-agility-kanban` 等。來源：同上

```python
httpx.post(f"{JIRA_URL}/rest/api/3/project", auth=auth, json={
    "key": "SUP", "name": "IT Support", "leadAccountId": me,
    "projectTypeKey": "software",
    "projectTemplateKey": "com.pyxis.greenhopper.jira:gh-simplified-kanban-classic",
}).raise_for_status()
```

**Free 方案能不能用 API 建專案：未查證。** spec 沒有說 Free 方案的限制。建立網站的人通常是管理員，所以權限上應該可以，但本文沒有實測。建議 seed script 先檢查 `GET /rest/api/3/project/SUP`，不存在才建立；建立失敗時，請講師手動建立。kanban 範本的 "To Do" 與 "In Progress" 狀態名稱也未實測。

### A7. 驗證與方案限制

Basic auth：

- 格式是 `email:api_token`，再做 base64，放在 `Authorization: Basic ...`。curl 可用 `-u email:token`。來源：[Basic auth for REST APIs](https://developer.atlassian.com/cloud/jira/platform/basic-auth-for-rest-apis/)
- 密碼驗證已停用。來源：同上

token 類型與到期：

- 有兩種：有 scope 的 token（建議）和沒有 scope 的 token（classic）。來源：[Manage API tokens](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/)
- 預設一年到期。可設定 1 到 365 天。來源：同上
- 2024-12-15 以前建立的 token，在 2026-03-14 到 2026-05-12 之間到期。來源：同上
- 有 scope 的 token 要打 `https://api.atlassian.com/ex/jira/{cloudId}`，不能打 `https://<site>.atlassian.net`。來源：同上
- `cloudId` 可從 `https://<site>.atlassian.net/_edge/tenant_info` 取得（實測回 `{"cloudId":"..."}`）。這個端點的官方文件：未查證。
- 建立或撤銷 token 時，用密碼登入的帳號要做 OTP 驗證。來源：同上

課堂建議：用沒有 scope 的 token，直接打 `https://<site>.atlassian.net`。這樣比較簡單。設定短的到期日（例如 7 天）。

Free 方案：

- 最多 10 位使用者。檔案空間 2 GB。Automation 每月 150 步驟。權限與角色功能有限制。來源：[Explore Jira Cloud plans](https://support.atlassian.com/jira-cloud-administration/docs/explore-jira-cloud-plans/)
- Atlassian 可以停用不活躍的 Free 網站。來源：同上
- 20 位學員不能都加入同一個 Free 網站。每位學員要自己建網站，或分組（每組最多 10 人）。

### A8. 限流

來源：[Rate limiting](https://developer.atlassian.com/cloud/jira/platform/rate-limiting/)（頁面更新日 2026-11-03）

- 有三種限制：每小時點數配額、每秒 burst 限制、單一 issue 寫入限制。
- 點數配額從 2026-03-02 開始執行。但頁面說 API token 流量「不受影響」，只受 burst 限制。
- burst 預設：GET 100 req/s、POST 100 req/s、PUT 50 req/s、DELETE 50 req/s。範圍是每個租戶、每個端點、每個方法。
- 單一 issue 寫入：2 秒內 20 次，30 秒內 100 次。
- `429` 時看 `Retry-After` 與 `RateLimit-Reason`。用指數退避加 jitter。

對 20 位學員的影響：

- 每人自己的網站時，彼此不影響。
- 共用一個網站時，每秒 100 次 GET 也夠用。
- 風險是 agent 在迴圈中重複寫入同一張單。在工具中加 retry 上限。

---

## B. GitHub REST

### B1. 找 PR

`GET /repos/{owner}/{repo}/pulls`：

- `head` 格式是 `user:ref-name` 或 `organization:ref-name`。`state` 預設 `open`。`per_page` 最多 100。來源：[Pulls](https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28)
- fine-grained PAT 可用，需要 `Pull requests: read`。公開 repo 可不帶驗證。來源：同上

```bash
curl -s -H "Authorization: Bearer $GH_TOKEN" -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/OWNER/REPO/pulls?state=all&head=OWNER:feature/SUP-12-vpn"
```

`head` 是完全比對分支名稱，還是前綴比對：未查證。分支名稱不固定時，用搜尋 API。

`GET /search/issues`：

- `q` 用 qualifier。`is:pr` 只找 PR。`in:title` 只比對標題。`head:` 依分支名稱篩選。來源：[Searching issues and pull requests](https://docs.github.com/en/search-github/searching-on-github/searching-issues-and-pull-requests)
- 文件範例說 `head:change` 會找到「分支名稱以 change 開頭」的 PR。來源：同上
- GitHub App 用 user token 時，`q` 必須有 `is:issue` 或 `is:pull-request`，不然回 `422`。來源：[Search](https://docs.github.com/en/rest/search/search?apiVersion=2022-11-28)
- fine-grained PAT 可用，不需要任何權限。來源：同上
- 限流：已驗證每分鐘 30 次。未驗證每分鐘 10 次。來源：同上

```bash
# 標題有 SUP-12
curl -s -H "Authorization: Bearer $GH_TOKEN" \
  "https://api.github.com/search/issues?q=repo:OWNER/REPO+is:pr+SUP-12+in:title"
# 分支以 SUP-12 開頭
curl -s -H "Authorization: Bearer $GH_TOKEN" \
  "https://api.github.com/search/issues?q=repo:OWNER/REPO+is:pr+head:SUP-12"
```

搜尋結果的項目沒有 head SHA。要再呼叫 `GET /repos/{owner}/{repo}/pulls/{number}`，讀 `head.sha`。這是 Pulls API 的標準欄位，本文未逐字引用。

### B2. CI 狀態

結論：**GitHub Actions 產生 check runs，不產生 commit status。**

- 原文："GitHub Actions generates checks, not commit statuses, when workflows are run." 來源：[About status checks](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/about-status-checks)
- 實測：`actions/checkout` 的 `main` 最新 commit。`/check-runs` 回 `total_count: 96`，`app.slug` 是 `github-actions`。`/status` 回 `state: "pending"`、`total_count: 0`。
- 所以只用 `/status` 會一直看到 `pending`。

`GET /repos/{owner}/{repo}/commits/{ref}/check-runs`：

- `ref` 可以是 SHA、分支或 tag。參數有 `check_name`、`status`、`filter`（`latest` 或 `all`）、`per_page`（最多 100）。來源：[Check runs](https://docs.github.com/en/rest/checks/runs?apiVersion=2022-11-28)
- `status`：`queued`、`in_progress`、`completed`、`waiting`、`requested`、`pending`。
- `conclusion`：`success`、`failure`、`neutral`、`cancelled`、`skipped`、`timed_out`、`action_required` 或 `null`。
- 一個 ref 有超過 1000 個 check suite 時，只看最新的 1000 個。
- **這個端點只支援 GitHub App user token 與 installation token。不支援 fine-grained PAT。** 需要 `Checks: read`。公開 repo 可以不帶驗證。來源：同上
- 用 fine-grained PAT 呼叫公開 repo 的這個端點會怎樣：未查證。

`GET /repos/{owner}/{repo}/commits/{ref}/status`：

- 只合併 commit status。`state` 是 `failure`、`pending` 或 `success`。沒有 status 時是 `pending`。來源：[Commit statuses](https://docs.github.com/en/rest/commits/statuses?apiVersion=2022-11-28)
- fine-grained PAT 可用，需要 `Commit statuses: read`。來源：同上

建議給學員的做法：

- 用 `GET /repos/{owner}/{repo}/actions/runs?head_sha={sha}`。
- 它支援 fine-grained PAT，需要 `Actions: read`。公開 repo 可不帶驗證。來源：[Workflow runs](https://docs.github.com/en/rest/actions/workflow-runs?apiVersion=2022-11-28)
- 參數有 `head_sha`、`branch`、`event`。來源：同上
- 它只看 GitHub Actions，不看其他 CI。對本課程夠用。

```python
h = {"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json"}
pr = httpx.get(f"https://api.github.com/repos/{OWNER}/{REPO}/pulls/7", headers=h).json()
sha = pr["head"]["sha"]
runs = httpx.get(f"https://api.github.com/repos/{OWNER}/{REPO}/actions/runs",
                 params={"head_sha": sha}, headers=h).json()["workflow_runs"]
for run in runs:
    print(run["name"], run["status"], run["conclusion"])
```

`workflow_runs[].name`、`status`、`conclusion` 欄位名稱是本文依 API 慣例寫的，未逐字對照 schema。

GitHub 限流：

- 未驗證：每小時 60 次，依來源 IP 計算。來源：[Rate limits for the REST API](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api?apiVersion=2022-11-28)
- 已驗證：每位使用者每小時 5,000 次。來源：同上
- 次要限制：同時最多 100 個請求。每 60 秒最多 90 秒 CPU 時間。來源：同上
- 教室共用一個對外 IP 時，未驗證的呼叫會很快用完 60 次。**每位學員都要用自己的 token。**

API 版本：docs 頁面的 curl 範例現在用 `X-GitHub-Api-Version: 2026-03-10`。本文查的是 `2022-11-28` 版本的文件。兩版之間對上述端點的差異：未查證。

### B3. fine-grained PAT 權限

來源：各端點頁面的「Fine-grained access tokens」區塊，以及 [Permissions required for fine-grained PATs](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens?apiVersion=2022-11-28)。

學員的 agent（只讀）：

| 用途 | 端點 | 權限 |
|---|---|---|
| 列出 PR、讀 PR | `GET /repos/{o}/{r}/pulls` | Pull requests: read |
| 搜尋 PR | `GET /search/issues` | 不需要權限 |
| Actions 結果 | `GET /repos/{o}/{r}/actions/runs` | Actions: read |
| commit status | `GET /repos/{o}/{r}/commits/{ref}/status` | Commit statuses: read |
| check runs | `GET /repos/{o}/{r}/commits/{ref}/check-runs` | **fine-grained PAT 不支援** |

講師的 seed script（寫入）：

| 用途 | 端點 | 權限 |
|---|---|---|
| 建 repo | `POST /user/repos` | Administration: write，或 Repository creation: write（擇一） |
| 用 API 寫檔 | `PUT /repos/{o}/{r}/contents/{path}` | Contents: write；寫 workflow 檔時另加 Workflows: write |
| 建分支 | `POST /repos/{o}/{r}/git/refs` | Contents: write；文件同時把它列在 Workflows: write |
| 開 PR | `POST /repos/{o}/{r}/pulls` | Pull requests: write |

- `git push` 寫入 `.github/workflows/` 也需要 Workflows: write。這一點是 git 行為，本文沒有在 REST 文件中找到原文：未查證。
- fine-grained PAT 一定會帶 Metadata: read：未查證（本文未讀到原文）。
- PAT 選「Only select repositories」時，之後新建的 repo 不會自動加入：未查證。seed script 建議用「All repositories」或用 classic PAT。

---

## C. Jira MCP server

### C1. Atlassian 官方 MCP server（Atlassian MCP / Rovo MCP）

文件已搬到 `support.atlassian.com/atlassian-ai-gateway/`。舊網址 `atlassian-rovo-mcp-server/` 會轉址。

端點與版本：

- 目前的 URL：`https://mcp.atlassian.com/v2/mcp`。來源：[Get started](https://support.atlassian.com/atlassian-ai-gateway/docs/get-started-with-the-atlassian-remote-mcp-server/)
- 2027-03-01 起，v1 的使用會自動改用 v2 工具。舊 URL 有 `https://mcp.atlassian.com/v1/mcp` 與 `.../v1/mcp/authv2`。來源：[Upgrade v1 to v2](https://support.atlassian.com/atlassian-ai-gateway/docs/how-to-upgrade-from-atlassian-mcp-v1-to-atlassian-mcp-v2/)
- 傳輸：文件的 Claude Code 範例是 `claude mcp add --transport http ...`。文件沒有寫「SSE」或「Streamable HTTP」這兩個字。`/v1/sse` 沒有出現在文件中。所以 v2 用 Streamable HTTP 是本文的推論：**未查證**。

工具曝露方式（重要）：

- v2 預設只送出少數「Primary」工具。其他工具要用 `discover` 找，再用 `executeRead`、`executeWrite`、`executeDestructive` 執行。來源：[Supported tools](https://support.atlassian.com/atlassian-ai-gateway/docs/supported-tools/)
- 用 `https://mcp.atlassian.com/v2/mcp?tools=all` 可以拿到分頁的平面工具清單。來源：同上
- 每個工具呼叫都需要 `cloudId`。先呼叫 `getAccessibleAtlassianResources`。來源：同上

Jira 工具名稱（v2）：來源：[Supported tools](https://support.atlassian.com/atlassian-ai-gateway/docs/supported-tools/)

| 用途 | 工具 | 權限群組 / scope |
|---|---|---|
| JQL 搜尋 | `searchJiraIssuesUsingJql` | `search_jira` / `search:jira:agent-interface` |
| 取得 issue | `getJiraIssue` | `read_jira` / `read:jira:agent-interface` |
| 列出 transitions | `listJiraIssueTransitions` | `read_jira` |
| 轉狀態 | `transitionJiraIssue` | `write_jira` / `write:jira:agent-interface` |
| 修改 issue | `editJiraIssue` | `write_jira` |
| 找 accountId | `lookupJiraAccountId`、`getJiraCurrentUser` | `read_jira` |
| 目前使用者 | `atlassianUserInfo` | 通用 |

- 沒有專門的 assign 工具。指派應該用 `editJiraIssue` 改 `assignee` 欄位：**未查證**（文件只寫 "Edit an existing work item"）。
- `delete_jira` 群組預設關閉，要管理員開啟。來源：同上
- 管理員以權限群組為單位開啟或關閉工具。來源：同上

驗證：

- OAuth 2.1 是主要且預設的方式。來源：[Configure OAuth 2.1](https://support.atlassian.com/atlassian-ai-gateway/docs/configure-oauth-2-1/)
- **API token 也支援，但要組織管理員開啟。** 設定位置：Atlassian Administration > Connectors > Atlassian MCP server > Authentication。來源：[Configure authentication via API token](https://support.atlassian.com/atlassian-ai-gateway/docs/configure-authentication-via-api-token/)、[Control Atlassian MCP server settings](https://support.atlassian.com/security-and-access-policies/docs/control-atlassian-mcp-server-settings/)
- 個人 API token 用 `Authorization: Basic base64(email:api_token)`。服務帳號 API key 用 `Authorization: Bearer <api_key>`。來源：同上
- 要用有 scope 的 token。沒有 scope 的舊 token、或把個人 token 當 Bearer 送出時，`tools/list` 只會回 Teamwork Graph 工具。來源：[KB：只回 Teamwork Graph 工具](https://support.atlassian.com/rovo/kb/rovo-mcp-server-only-returns-teamwork-graph-tools-when-using-api-token/)（2026-07-20 更新）
- API token 不綁定 `cloudId`。工具呼叫要自己傳 `cloudId`。來源：[Configure authentication via API token](https://support.atlassian.com/atlassian-ai-gateway/docs/configure-authentication-via-api-token/)
- 有些工具在 API token 模式下不能用。來源：同上

```json
{
  "mcpServers": {
    "atlassian-mcp": {
      "url": "https://mcp.atlassian.com/v2/mcp",
      "headers": { "Authorization": "Basic BASE64_ENCODED_EMAIL_AND_TOKEN" }
    }
  }
}
```

網域 allowlist：

- OAuth 2.1 會檢查 client 的 redirect 網域。預設允許 Atlassian 支援的網域清單。管理員可以加網域，或封鎖整份清單。來源：[Available Atlassian MCP server domains](https://support.atlassian.com/security-and-access-policies/docs/available-atlassian-mcp-server-domains/)
- 可以加 `http://localhost:*/**`，讓本機 client 完成 OAuth。來源：同上
- API token 模式不檢查網域 allowlist，只受 IP allowlist 限制。來源：[Control Atlassian MCP server settings](https://support.atlassian.com/security-and-access-policies/docs/control-atlassian-mcp-server-settings/)
- 疑難排解頁提到 OAuth 回呼用 `http://localhost:3334`。來源：[Troubleshoot](https://support.atlassian.com/atlassian-ai-gateway/docs/troubleshoot-and-verify-your-setup/)

費用與方案：

- MCP 呼叫會用 Rovo credits。單一產品的查詢與寫入（例如讀一張 Jira 單、更新一張單）標為 Free。跨產品與統一搜尋（例如 `search`）要算 credits。來源：[How Rovo credits work](https://support.atlassian.com/rovo/docs/rovo-usage-limits/)
- Rovo credits 包含在所有「付費」的 Jira 與 Confluence 方案中。來源：同上
- 組織若用 gmail.com 或 outlook.com 這類一般網域註冊，Atlassian 不能開啟 Rovo。來源：同上
- 2026-12-03 起，Rovo credits 的超額計費生效。來源：同上
- **Jira Free 方案能不能用 Atlassian MCP：未查證。** 不用 Rovo 的 MCP 工具是否受上面 gmail 限制：**未查證**。

課堂建議：官方 MCP 適合「展示」，不適合讓 20 位學員各自設定。原因：OAuth 流程、管理員開關、Free 方案不確定、v2 的 `discover`/`execute` 間接工具。

### C2. `sooperset/mcp-atlassian`

- 最新版本：`v0.23.1`，GitHub release 與 PyPI 都在 2026-08-19 發布（本文用 `gh api` 與 PyPI JSON 查）。來源：[Releases](https://github.com/sooperset/mcp-atlassian/releases)、[PyPI](https://pypi.org/project/mcp-atlassian/)
- `requires-python = ">=3.10"`，相依 `fastmcp>=3.2.4,<4.0.0`。來源：[pyproject.toml @ v0.23.1](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/pyproject.toml)
- 不是 Atlassian 官方產品。來源：[README](https://github.com/sooperset/mcp-atlassian)

執行與 Jira Cloud 環境變數：來源：[README](https://github.com/sooperset/mcp-atlassian)、[configuration.mdx](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/docs/configuration.mdx)

```bash
JIRA_URL=https://your-site.atlassian.net \
JIRA_USERNAME=you@example.com \
JIRA_API_TOKEN=xxxx \
TOOLSETS=default \
uvx mcp-atlassian
```

- Server/Data Center 用 `JIRA_PERSONAL_TOKEN`。
- `JIRA_PROJECTS_FILTER=SUP`：只看指定專案。
- `READ_ONLY_MODE=true`：關閉寫入工具。
- `ENABLED_TOOLS=jira_search,jira_get_issue`：只開指定工具。也可用 `--enabled-tools`。
- `TOOLSETS=default`：只開 6 個核心 toolset（約 23 個工具）。也可用 `--toolsets`。
- `TOOLSETS` 與 `ENABLED_TOOLS` 同時設定時，取交集。
- 文件說「v0.22.0 會把預設改成 6 個核心 toolset」。但 `v0.23.1` 的原始碼在 `TOOLSETS` 沒設定時仍然回傳全部 toolset，並印出警告。來源：[toolsets.py @ v0.23.1](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/src/mcp_atlassian/utils/toolsets.py)。**請明確設定 `TOOLSETS`。**
- toolset 名稱全部打錯時，不開任何工具（fail-closed）。來源：同上

傳輸：來源：[http-transport.mdx](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/docs/http-transport.mdx)、[configuration.mdx](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/docs/configuration.mdx)

- `TRANSPORT`：`stdio`（預設）、`sse`（路徑 `/sse`）、`streamable-http`（路徑 `/mcp`）。
- `PORT` 預設 `8000`，`HOST` 預設 `0.0.0.0`。
- `--stateless` 只能和 `streamable-http` 一起用。
- HTTP 模式支援每個請求帶自己的憑證（multi-user）。

```bash
uvx mcp-atlassian --transport streamable-http --port 9000 -vv
# client 連 http://localhost:9000/mcp
```

Jira 工具名稱：來源：[tools-reference.mdx](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/docs/tools-reference.mdx)、[servers/jira.py @ v0.23.1](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/src/mcp_atlassian/servers/jira.py)

- 工具名稱的前綴 `jira_` 來自 `main_mcp.mount(jira_mcp, namespace="jira")`。來源：[servers/main.py](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/src/mcp_atlassian/servers/main.py)

| 用途 | 工具 | toolset（核心?） |
|---|---|---|
| JQL 搜尋 | `jira_search` | `jira_issues`（是） |
| 取得 issue | `jira_get_issue` | `jira_issues`（是） |
| 修改 issue | `jira_update_issue` | `jira_issues`（是） |
| **指派** | `jira_assign_issue` | `jira_issues`（是） |
| 找可指派的人 | `jira_search_assignable_users` | `jira_issues`（是） |
| 列出 transitions | `jira_get_transitions` | `jira_transitions`（是） |
| 轉狀態 | `jira_transition_issue` | `jira_transitions`（是） |
| 使用者資料 | `jira_get_user_profile` | `jira_users`（否） |

- **有支援指派。** `jira_assign_issue` 呼叫 `PUT /issue/{key}/assignee`。參數 `assignee` 可以是 email、顯示名稱或 accountId；傳空值表示取消指派。原始碼註解說它比用 `jira_update_issue` 改 assignee 更可靠。來源：[servers/jira.py](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/src/mcp_atlassian/servers/jira.py)
- `jira_assign_issue` 沒有出現在 `tools-reference.mdx` 的 toolset 表中。文件比原始碼舊。
- `jira_transition_issue` 需要 `transition_id`，不接受狀態名稱。要先呼叫 `jira_get_transitions`。來源：同上
- Cloud 的 `jira_search` 使用 `POST rest/api/3/search/jql` 與 `nextPageToken`。來源：[jira/search.py](https://github.com/sooperset/mcp-atlassian/blob/v0.23.1/src/mcp_atlassian/jira/search.py)

課堂建議設定（只開 Day 1 需要的工具）：

```bash
TOOLSETS=default
ENABLED_TOOLS=jira_search,jira_get_issue,jira_get_transitions,jira_transition_issue,jira_assign_issue
JIRA_PROJECTS_FILTER=SUP
```

---

## 未查證清單

1. CHANGE-2046 的確切移除日期（只確認已回 `410`）。
2. Free 方案上用 `POST /rest/api/3/project` 建專案是否成功。
3. kanban 範本的狀態名稱是否為 "To Do" 與 "In Progress"。
4. `/user/search` 用完整 email 能否找到隱藏 email 的使用者。
5. `statusCategory.key` 對 "In Progress" 的值（spec 範例是 `in-flight`）。
6. `_edge/tenant_info` 的官方文件（只有實測）。
7. 用 fine-grained PAT 呼叫公開 repo 的 `/check-runs` 會怎樣。
8. `pulls?head=` 是完全比對還是前綴比對。
9. GitHub API 版本 `2026-03-10` 與 `2022-11-28` 對本文端點的差異。
10. fine-grained PAT 的 Metadata: read 是否自動加入；`git push` workflow 檔需要 Workflows: write 的原文。
11. Atlassian MCP v2 的傳輸名稱（Streamable HTTP）。
12. Atlassian MCP 在 Jira Free 方案、gmail 網域組織上能否使用。
13. Atlassian MCP 用 `editJiraIssue` 指派的方法。
