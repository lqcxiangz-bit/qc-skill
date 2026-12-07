---
name: conversation-organizer
description: >-
  Cross-agent universal skill to discover, inspect, and standardize conversation
  titles across Antigravity, Codex, Claude Code, and WorkBuddy using the 【分类】
  naming convention (no emoji). Works from any of the four agents on Windows,
  macOS, or Linux without hardcoded local paths, including dynamic fingerprint
  discovery when data directories are in non-default locations. Use when the
  user asks to organize, rename, clean up, or standardize chat history in one
  or multiple agents (e.g. "规整对话名字", "整理所有Agent历史对话", "刷一遍Codex对话",
  "规范化标题", or scheduled nightly cleanup).
---

# 跨 Agent 通用对话命名规整指南（Conversation Organizer）

本 Skill 支持在 **Antigravity、Codex、Claude Code、WorkBuddy** 任意一个 Agent 中执行，并可同时发现、读取和规整本机上**全部 4 个 Agent** 的历史对话标题，且不写死任何机器路径，支持跨系统（Windows / macOS / Linux）与自定义存储路径的动态寻址。

---

## 一、统一命名规范

### 1. 标题格式

严格采用 **纯中文分类标签前缀（不加 Emoji）**：

```text
【<分类>】<核心对象 + 具体动作/主题>
```

示例：
- `【开发】HR项目三端同步检查与本地启动`
- `【视频】MMB俱乐部11周年庆怀旧视频策划与剪辑`
- `【自媒体】视频号竞品拆解与《一曲人间》账号转型规划`
- `【排障】Voicebox显存占用排查`

### 2. 核心原则

- **不加 Emoji**：标题直接以 `【分类】` 开头，保持各端侧边栏对齐清爽。
- **全中文为主**：保留常见英文专有名词（如 `Skill`、`GitHub`、`Voicebox`、`MCP`、`Obsidian`、`CLI`、`Codex`、`prompt-web` 等）。
- **精准指代，拒绝泛化**：严禁保留“启动这个系统”“审查项目代码”“新视频剪辑”这类模糊标题，必须结合工作目录（`cwd`）和多轮对话内容补全具体的**项目名、片名、工具名或对象名**。
- **看全貌而非只看首句**：多轮对话常在中途切换或深化主题，必须综合首/中/尾多轮用户输入与最后回复来定名。
- **精简可读**：正文字数控制在 **12～22 个中文字符**左右（不含 `【分类】`）。
- **不删除、不擅自归档**：默认仅修改标题（支持标签的 Agent 同步写标签），纯寒暄/测试对话保留在主列表并归入 `【闲聊】`。

### 3. 分类与标签映射

支持系统标签的 Agent（如 Antigravity）同步写入 `tags`（第 1 个固定为主分类名，可追加 1～2 个高频实体标签）：

| 分类前缀 | 主标签 | 适用场景 |
| :--- | :--- | :--- |
| `【视频】` | `视频` | 短视频/纪录片剪辑、脚本生成、成片渲染、反推分镜 |
| `【自媒体】` | `自媒体` | 账号定位、竞品拆解、数据复盘、内容转型规划 |
| `【内容】` | `内容` | 科普/音乐脚本评审、文章解读、文档结构化整理与交付 |
| `【微信】` | `微信` | 微信群资料整理、聊天记录/视频提取、朋友圈分析 |
| `【开发】` | `开发` | 具体代码项目开发、重构、同步、部署、自动化管线维护 |
| `【配置】` | `配置` | 安装软件/Skill/CLI、系统设置、环境配置与磁盘清理 |
| `【排障】` | `排障` | 网络故障、显存占用、同步异常、登录失效等故障定位 |
| `【调研】` | `调研` | AI 模型/报价/额度对比、技术方案调研、能力咨询 |
| `【运维】` | `运维` | 定时任务管理、日常巡检、自动化调度与恢复 |
| `【闲聊】` | `闲聊` | 纯打招呼、简单测试、无明确主题的随手问答 |

---

## 二、标准执行流程

本 Skill 的核心工具是零依赖 Python 3 脚本：[scripts/organizer.py](./scripts/organizer.py)（使用相对于本 `SKILL.md` 的路径定位它，切勿写死绝对路径）。

### 第 1 步：探测本机已安装的 Agent 与数据路径

先运行自动探测：

```bash
python "<skill_dir>/scripts/organizer.py" discover
```

脚本会按以下优先级对 `antigravity`、`codex`、`claude-code`、`workbuddy` 逐一探测并做**指纹校验**：
1. 命令行显式覆盖 `--root <agent>=<path>`
2. 本机用户覆盖缓存 `~/.conversation-organizer.json`
3. 各 Agent 官方环境变量（`ANTIGRAVITY_LS_ADDRESS`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`WORKBUDDY_HOME` 等）
4. 跨平台标准默认目录（`~`、`$XDG_CONFIG_HOME`、`%APPDATA%`、`~/Library/Application Support` 等）

**如果目标 Agent 显示 `not_found`（未在默认位置找到）**：
- **不要直接放弃！** 请阅读 [references/discovery-and-storage.md](./references/discovery-and-storage.md) 中的「动态寻址手册」，按**进程路径 → 配置文件 → 用户目录指纹文件搜索**的顺序定位该 Agent 的实际数据目录。
- 找到候选目录后，用以下命令验证指纹并持久化到本地缓存（下次自动识别）：
  ```bash
  python "<skill_dir>/scripts/organizer.py" discover --root <agent>="<found_path>" --save-paths
  ```

### 第 2 步：只读拉取待规整对话与上下文

拉取所有已发现 Agent（或用户指定的某几个 Agent）的活跃用户对话。此步骤为**纯只读**，不会影响正在运行的桌面端：

```bash
# 仅筛查未符合【分类】格式的对话（日常增量 / 夜间定时推荐）
python "<skill_dir>/scripts/organizer.py" list --agents all --only-unformatted --out "<tmp_dir>/conv_digest.json"

# 或指定某个 Agent 全量巡检
python "<skill_dir>/scripts/organizer.py" list --agents codex --out "<tmp_dir>/codex_digest.json"
```

### 第 3 步：研读真实内容并拟定计划

读取导出的 JSON，结合 `cwdOrProject`、`sampledPrompts`（首/中/尾多轮输入）、`lastAssistant` 和 `pathHints` 为每条对话提炼精准的 `【分类】标题` 与 `tags`。

将计划保存为 UTF-8 JSON 数组（每条包含 `agent`、`id`、`title`、`tags`）：

```json
[
  {
    "agent": "codex",
    "id": "01a1c95d-...",
    "title": "【开发】HR项目三端同步与代码一致性检查",
    "tags": ["开发", "HR项目"]
  }
]
```

### 第 4 步：预览确认（交互模式必须执行）

- **交互模式（默认）**：先向用户输出按 Agent 分组的 Markdown「旧名 → 新名」对照表，**必须等用户确认后再写入**。
- **定时无人值守模式**（仅当用户明确配置了定时自动规整任务时）：可跳过人工确认直接执行 `--apply`，但仍必须遵守下方的「进程锁安全守则」——遇到正在运行且使用 SQLite 锁的桌面端时跳过并写入日志报告，绝不强行写库。

### 第 5 步：安全备份、写入与回查校验

先干跑预览（可选），再正式写入：

```bash
# 干跑校验
python "<skill_dir>/scripts/organizer.py" apply --plan "<tmp_dir>/rename_plan.json"

# 正式写入（自动备份 + 回读验证）
python "<skill_dir>/scripts/organizer.py" apply --plan "<tmp_dir>/rename_plan.json" --apply
```

---

## 三、跨 Agent 写入安全守则

不同 Agent 的本地存储机制不同，`organizer.py` 已内置对应的安全策略（详见 [references/discovery-and-storage.md](./references/discovery-and-storage.md)）：

1. **Antigravity**：
   - 在 Antigravity 内运行时：自动走官方本地 `ConversationService` HTTP API，**热更新无需重启**，同时写入标题与标签。
   - 从其他 Agent（如 WorkBuddy/Codex）跨端整理时：自动检测 Antigravity 是否正在运行；未运行时备份并同步更新 `annotations/<id>.pbtxt` 与 `conversation_summaries.db`；若正在运行默认跳过并提示（除非用户确认后加 `--force`）。
2. **Codex**：
   - 仅处理 `archived = 0 AND thread_source = 'user'` 的真实用户对话，绝不修改内部 `subagent` / `guardian_review` 记录。
   - 写入前自动备份 `state_*.sqlite`（含 WAL/SHM）和 `session_index.jsonl`。
   - 若检测到 `codex` 桌面进程正在运行，**默认拒绝写库**以防 WAL 锁冲突或被桌面端内存缓存覆盖，提示用户先退出 Codex 再执行。
3. **WorkBuddy**：
   - 仅处理未删除的活跃会话（`deleted_at IS NULL`），同时更新 `workbuddy.db` 中 `sessions` 表的 `custom_title` 与 `title`。
   - 写入前自动备份 `workbuddy.db`（含 WAL/SHM）；若检测到 `WorkBuddy` 正在运行（且当前并非安全热更新接口），默认提示先退出再写入。
4. **Claude Code**：
   - 采用非破坏性追加方式：向 `<session-id>.jsonl` 末尾追加官方格式的 `{"type":"custom-title","customTitle":"...","sessionId":"..."}` 记录，并同步更新同目录的 `sessions-index.json`（如存在）。

---

## 四、给单个/当前对话起规范名

若用户只要求规范化当前对话：
- 在 Antigravity 内可直接取环境变量 `ANTIGRAVITY_CONVERSATION_ID`；
- 在其他 Agent 中可通过 `list --agents <self>` 取最新修改（`updatedAt` 最大）的会话 ID 确认后，用单条 `rename_plan.json` 执行 `apply --apply`。
