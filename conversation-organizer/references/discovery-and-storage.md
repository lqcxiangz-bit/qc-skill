# 四大 Agent 存储指纹与动态寻址手册

当 `organizer.py discover` 在默认路径找不到某个 Agent 时，Agent 必须按照本文档的**指纹特征**与**动态寻址步骤**去定位该 Agent 的实际数据目录，而不能假设路径固定。

---

## 一、各 Agent 的默认路径与验证指纹

### 1. Antigravity (`antigravity`)
- **热接口（优先，在 Antigravity 内部运行时自动生效）**：
  - 环境变量：`ANTIGRAVITY_LS_ADDRESS` + `ANTIGRAVITY_CSRF_TOKEN`
  - 接口：`POST http://$ANTIGRAVITY_LS_ADDRESS/product.v1.ConversationService/{ListConversations,GetConversation,UpdateConversation}`
- **离线数据目录默认候选**：
  - 环境变量：`ANTIGRAVITY_DATA_DIR`
  - Windows / macOS / Linux：`~/.gemini/antigravity`
- **确认指纹（满足其一即可）**：
  - 存在 `conversation_summaries.db`（内含 `conversation_summaries` 表）
  - 存在 `annotations/` 目录（含 `*.pbtxt`）且存在 `brain/` 目录（含 `<uuid>/.system_generated/logs/transcript.jsonl`）
- **标题写入位置（离线模式）**：
  - `<root>/annotations/<id>.pbtxt`（更新 `title:"..."` 与 `tags:"..."`，保留 `last_user_view_time` 等其余字段）
  - `<root>/conversation_summaries.db`（更新 `conversation_summaries.title`）

### 2. Codex (`codex`)
- **默认候选目录**：
  - 环境变量：`CODEX_HOME`
  - Windows / macOS / Linux：`~/.codex`
  - 备选：`~/.config/codex`、`%APPDATA%/Codex`、`~/Library/Application Support/Codex`
- **确认指纹（必须同时满足）**：
  - 目录内存在匹配 `state_*.sqlite`（如 `state_5.sqlite`）或 `state.sqlite` 的 SQLite 文件
  - 该库内存在 `threads` 表，且包含 `id`、`name`、`title`、`thread_source`、`archived` 列
- **多轮消息来源**：
  - 优先读 `thread_history_*.sqlite` 中的 `thread_items`（`item_type = 'userMessage'`），以 SQLite 只读 URI（`?mode=ro&immutable=1`）秒开，无需复制大库
  - 回退读 `threads.rollout_path` 指向的 JSONL 文件，或 `threads.first_user_message`
- **标题写入位置**：
  - `state_*.sqlite`：`UPDATE threads SET name = ? WHERE id = ? AND thread_source = 'user'`
  - `session_index.jsonl`（若存在）：更新或追加对应 `id` 的 `thread_name`

### 3. WorkBuddy (`workbuddy`)
- **默认候选目录**：
  - 环境变量：`WORKBUDDY_HOME`、`WORKBUDDY_CONFIG_DIR`
  - Windows / macOS / Linux：`~/.workbuddy`、`~/.workbuddy-ai`
  - 备选：`%APPDATA%/WorkBuddy`、`~/Library/Application Support/WorkBuddy`
- **确认指纹（必须满足）**：
  - 目录内存在 `workbuddy.db`（或其他含 `sessions` 表的 SQLite 文件）
  - `sessions` 表包含 `id`、`title`、`custom_title`、`cwd`、`deleted_at` 列
- **多轮消息来源**：
  - `<root>/projects/<encoded-cwd>/<session-id>.jsonl`（筛选 `type == "message"` 且 `role == "user"` / `role == "assistant"`）
- **标题写入位置**：
  - `workbuddy.db`：`UPDATE sessions SET custom_title = ?, title = ? WHERE id = ? AND deleted_at IS NULL`

### 4. Claude Code (`claude-code`)
- **默认候选目录**：
  - 环境变量：`CLAUDE_CONFIG_DIR`
  - Windows / macOS / Linux：`~/.claude`
  - 备选：`~/.config/claude`、`%APPDATA%/Claude`
- **确认指纹（必须满足）**：
  - 目录内存在 `projects/` 子目录
  - `projects/*/` 下存在 UUID 格式的 `*.jsonl` 会话文件（排除 `agent-*.jsonl` 子代理日志）
- **多轮消息来源**：
  - 直接解析 `<root>/projects/<slug>/<session-id>.jsonl` 中的用户与助手消息，并扫描文件末尾的 `type == "custom-title"` 记录作为当前自定义标题；若同目录存在 `sessions-index.json` 也会一并读取
- **标题写入位置**：
  - 向 `<session-id>.jsonl` 末尾追加一行：`{"type":"custom-title","customTitle":"<新标题>","sessionId":"<session-id>"}`
  - 若同目录存在 `sessions-index.json`，同步更新对应条目的 `customTitle`

---

## 二、找不到默认路径时的动态寻址步骤（Discovery Playbook）

当 `organizer.py discover` 对某个目标 Agent 返回 `status: "not_found"`，而用户确认本机装了这个工具时，按以下 4 步动态定位：

### 步骤 1：查环境变量与配置文件
检查当前环境是否存在自定义目录变量或配置文件：
- PowerShell：`Get-ChildItem Env: | Where-Object { $_.Name -match 'CODEX|CLAUDE|WORKBUDDY|ANTIGRAVITY|GEMINI' }`
- macOS / Linux：`env | grep -iE 'codex|claude|workbuddy|antigravity|gemini'`

### 步骤 2：查运行中的进程或可执行文件位置
很多桌面端会从安装目录或启动参数暴露自定义 `--user-data-dir` / 配置根目录：
- PowerShell：`Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'codex|claude|workbuddy|antigravity' } | Select-Object Name, CommandLine`
- macOS / Linux：`ps aux | grep -iE 'codex|claude|workbuddy|antigravity'`

### 步骤 3：按指纹文件名精准搜索（限制深度，避免全盘卡死）
在用户主目录（`~`）、应用数据目录（`%APPDATA%` / `%LOCALAPPDATA%` / `~/Library/Application Support` / `~/.config`）以及常见数据盘根目录下，按指纹文件名搜索（深度 3～5 层）：

| 目标 Agent | 指纹文件名 |
| :--- | :--- |
| Antigravity | `conversation_summaries.db`、`antigravity_state.pbtxt` |
| Codex | `state_*.sqlite`、`session_index.jsonl`、`thread_history_*.sqlite` |
| WorkBuddy | `workbuddy.db`、`edge-sync-mapping-*.db` |
| Claude Code | `sessions-index.json` 或 `projects/*/*.jsonl`（目录名含 `claude`） |

示例（PowerShell）：
```powershell
Get-ChildItem "$env:USERPROFILE", "$env:APPDATA", "$env:LOCALAPPDATA" -Recurse -Depth 4 -Filter "workbuddy.db" -ErrorAction SilentlyContinue
```
示例（macOS / Linux）：
```bash
find ~ -maxdepth 4 \( -name "workbuddy.db" -o -name "state_*.sqlite" -o -name "conversation_summaries.db" \) 2>/dev/null
```

### 步骤 4：指纹校验并记住路径
找到候选根目录 `<found_path>` 后，**务必交给脚本做结构校验**（确认不是同名无关文件），通过后自动写入 `~/.conversation-organizer.json`：

```bash
python "<skill_dir>/scripts/organizer.py" discover --root <agent>="<found_path>" --save-paths
```

此后在该机器上的每次调用（包括定时任务）都会自动命中该路径。

---

## 三、如何同步安装到 4 个 Agent 的全局 Skills 目录

只需将整个 `conversation-organizer/` 文件夹复制（或软链接）到各 Agent 的全局 skills 目录即可，**无需修改任何一行代码**：

| Agent | 全局 Skills 目录 |
| :--- | :--- |
| Antigravity | `~/.gemini/config/skills/conversation-organizer/` |
| Codex | `~/.codex/skills/conversation-organizer/` |
| WorkBuddy | `~/.workbuddy/skills/conversation-organizer/` |
| Claude Code | `~/.claude/skills/conversation-organizer/` |
