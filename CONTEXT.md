# PEAS Agent

學生在 workspace 裡跟一個 ReAct agent 對話。這個 agent 能用的工具來自內建工具、Portal 工具和 Workspace 工具。宿主也可以給它宿主 MCP 工具。宿主直接給設定時，只有內建工具和宿主 MCP 工具。

## Language

**內建工具**:
Agent 自己帶的工具，例如讀檔、執行指令。
_Avoid_: builtin、平台工具

**Workspace 工具**:
使用者放在自己 workspace 裡的工具。同名時留下順序是內建工具、宿主 MCP 工具、Portal 工具、Workspace 工具，後面的被跳過。
_Avoid_: 自訂工具、外掛、學生工具

**宿主**:
建立並控制 agent 的程式，例如 VCStage。它決定 agent 的設定、可以用的工具和工具檢查。
_Avoid_: 平台、server、CLI

**宿主 MCP 工具**:
從宿主指定的 MCP server 載入的工具，例如 VCStage 的「我的工具」。它的連線只由宿主給，不寫在專案根的 Portal 設定。
_Avoid_: Portal 工具、Workspace 工具

**工具檢查**:
對話裡每次執行工具以前，宿主決定可不可以執行的規則。它不問使用者。Dream 整理記憶時用的工具不經過它。
_Avoid_: 確認、授權、允許

**工具輪**:
一則回答裡，模型要求使用工具，再拿到結果的一次來回。一個工具輪可以有好幾個工具。
_Avoid_: 輪（程式裡也指使用者的一則訊息和它的回答）、次數

**Vans MCP Portal**:
遠端服務，提供 Notion、日曆、Gmail、Discord 這些能力。`peas-agent-mcp` 是連過去的客戶端，不是這個服務本身。
_Avoid_: MCP server、peas-agent-mcp、vans-mcp

**專案根**:
這次 agent 讀取學生專案檔案的資料夾。Portal 連線設定也放在這裡。每次建立 agent 都依當時的專案根讀取。
_Avoid_: 工作目錄、cwd、workspace

**Portal 工具**:
從 Vans MCP Portal 載入、給這個 agent 在對話裡呼叫的工具。它和內建工具、Workspace 工具、宿主 MCP 工具是不同的來源。Portal 連不上時，對話仍可用其他來源的工具。Dream 整理記憶時不使用 Portal 工具。
_Avoid_: MCP 工具、遠端工具
