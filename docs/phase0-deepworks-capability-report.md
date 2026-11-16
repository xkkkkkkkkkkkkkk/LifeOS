# LifeOS Phase 0：DeepWorks 平台能力调查与架构确认

> 版本：v1.0（Phase 0 交付物）
> 调查时间：2026-11-05
> 调查对象：DeepWorks 1.2.8（引擎 opencode 1.18.18，DeepWorks Server 0.14.0）
> 工作区：`D:\LifeOS`（workspace id `ws_dd8c6914e705`，preset `starter`）
> 结论性质：本文所有"已验证"项均来自本机实测；未实测项一律标注"未验证"。

---

## A. 需求理解

### A.1 核心目标

LifeOS 不是聊天机器人，也不是待办/日历工具的皮肤。它是一个**持续维护真实生活状态**的个人智能体：

1. 用自然语言接收目标、约束与变化；
2. 把这些内容落成结构化事实（目标 / 计划 / 任务 / 日程 / 记忆 / 关系）；
3. 在变化发生时，定位受影响对象并生成可解释的调整提案；
4. 只在用户授权后写入；
5. 把用户的接受 / 拒绝 / 纠正沉淀为分级记忆，并在新会话中复用。

核心闭环：**Understand → Remember → Reason → Plan → Approve → Act → Monitor → Learn**。

### A.2 MVP 边界

**做**：长期目标 → 阶段计划 → 每日任务 → 冲突事件 → 调整提案 → 审批执行 → 反馈记忆 → 跨会话复用。含内置日历、建议中心、记忆与偏好页、活动与审计页。

**不做（本阶段）**：多用户/团队、真实健康设备接入、数字宠物、生活日志、外部日历 Adapter、移动原生端、微服务/消息队列/图数据库、独立多 Agent 集群。

### A.3 对六项既定决策的理解与落地约束

| 决策 | 我的理解 | 落地方式（本阶段） |
|---|---|---|
| 1. 半自主 Agent | Agent 可自由读、算、提议；写重要数据必须审批 | 工具层拆成 read / propose / low-risk-write 三类；`approve` 只存在于用户侧 HTTP 通道，MCP 不暴露 |
| 2. 混合长期记忆 | 数据库是事实源；向量只是检索手段；本体是关系层 | SQLite 为 Source of Truth；FTS5 为检索；`relations` 表充当本体；embedding 列预留但不阻塞 |
| 3. 首场景为长期目标与动态计划 | 一个闭环打通胜过十个功能 | Phase 1–3 全部围绕英语口语场景，不接第二个场景 |
| 4. 事件驱动 + 每日检查 | 变化即刻算，日常兜底扫 | 写操作同步触发冲突计算；每日检查用 DeepWorks Automation 或启动补偿 |
| 5. 分级记忆权限 | 一次拒绝 ≠ 永久偏好 | `feedback.scope` 显式区分 one_off / long_term / fact_correction / permission；长期偏好必须经候选 → 确认 |
| 6. 内置日历优先 | 先自己闭环，Adapter 后置 | `events` 表 + 冲突检测为自研；Google Calendar 仅作为可选扩展动作 |

---

## B. DeepWorks 能力矩阵

### B.1 判据说明

- **已验证支持**：本机实测通过，附证据。
- **已验证不支持**：本机实测确认不可用（含缺失依赖）。
- **部分支持**：能力存在但受作用域/预设限制，或仅完成配置层验证。
- **未验证**：有迹象但未做端到端实测，不写入设计前提。

### B.2 矩阵

| # | 能力 | 状态 | 验证依据（实测） | 限制 | 对应 LifeOS 功能 |
|---|---|---|---|---|---|
| 1 | Agent 创建与运行 | 已验证支持 | 本会话运行于 `opencode 1.18.18`；`GET :59106` 受保护；子代理 `task` 可用（explore/general） | 单机单用户；会话与工作区绑定 | 主 Agent、Planning Specialist |
| 2 | 模型配置与调用 | 已验证支持 | 全局 `opencode.jsonc` 两个 provider：`dth`（14 个模型，128k/32k）、`tjusz`（5 个模型）；实测 `GET /v1/models` 返回 5 个；`POST /v1/chat/completions` 返回 200 | 模型输出质量不稳定（见风险 R3）；`dth` 密钥由插件注入，未在本次直连验证 | 意图理解、计划生成、解释文案 |
| 3 | Skills | 已验证支持 | `D:\LifeOS\.opencode\skills\skill-creator\SKILL.md` 被加载；`GET /workspace/:id/skills` 返回注册表（scope=project）；`skill` 工具可用 | 技能是提示词与流程资产，不提供事务/权限 | 计划生成技能、冲突解释技能、演示脚本技能 |
| 4 | Workflows / 命令 | 部分支持 | 配置 schema 含 `commands`、`agents`；`agent` 定义文件（`.opencode/agents/*.md`）可声明 mode/permission/tools | 无图形化工作流编排器；"Workflow"需用 skill + tool 组合表达 | 目标创建流、调整流、每日检查流 |
| 5 | Knowledge Base | 部分支持（当前工作区不可用） | 全局装 `deepworks-knowledge-mcp.js`；引擎工具列表含 `knowledge_*`（status / import / wiki_compile / ontology_catalog / search / object / links / neighbors / stats）；插件源码强制校验目标工作区 `preset === "knowledge"` | LifeOS 是 `starter` 预设；工具调用会抛"当前工作目录没有绑定 DeepWorks 知识工作区"；本体工具**只读**；写入须走 extension 的 ontology 发布管线（面向 wiki 抽取，非实时业务状态） | 不作为任务状态存储；可选：放方法论/知识型素材 |
| 6 | Tool Calling（内置） | 已验证支持 | 本会话可调用 bash/read/write/edit/glob/grep/task/webfetch/todowrite/skill 等 | bash 可直接改文件，绕过业务层（见风险 R5） | 调试、构建、测试 |
| 7 | Tool Calling（MCP / 自建工具） | 已验证支持（连接层） | 在隔离目录起同版本引擎，配置自建 Python stdio MCP，`GET /mcp` 返回 `{"lifeos-probe":{"status":"connected"}}`；`tools/list` / `tools/call` 在本机直测通过 | 主工作区加载需重启引擎；`/experimental/tool/ids` 不列 MCP 工具，故"工具注入会话"待一次真实调用确认 | **LifeOS 确定性工具层（核心）** |
| 8 | 结构化输出 | 部分支持 | OpenAI-compatible 接口接受 `response_format={"type":"json_object"}` 并返回 200 | `dsv4f-native` 实测返回内容异常（非合法 JSON）；不能把模型端 JSON 当约束 | 用 MCP 工具入参 JSON Schema + 服务端 Pydantic 校验兜底 |
| 9 | 数据持久化 | 已验证支持 | Python 3.14.7 + `sqlite3 3.50.4`；FTS5 建表/查询实测通过；工作区文件持久化；引擎自带 `opencode.db`（会话存储） | 无托管数据库；需自行备份；WAL 文件需一并处理 | 全部业务状态、记忆、提案、审计 |
| 10 | 向量检索 | 已验证不支持（当前） | `tjusz` 暴露 `bge-m3`、`bge-reranker-v2-m3`；`POST /v1/embeddings` 返回 **503 `model 'bge-m3' is not ready`**；本机 Ollama `:11434` 在跑但 `{"models":[]}` | 无法作为 MVP 依赖；可后续重试或换 provider | 记忆检索降级为 FTS5 + 结构化过滤 + 关系扩展 |
| 11 | 外部数据库连接 | 已验证不支持 | 无 5432/3306/6379/9200 监听；无 Docker；无 sqlite3 CLI | 不能假设 PostgreSQL / pgvector 可用 | 统一 SQLite |
| 12 | 定时任务 | 部分支持 | asar 内 `automation-scheduler.mjs`：支持 `cron`（5 段）/`daily`/`weekly`/`monthly`/`once`；持久化 `automation-tasks.json`；`lastScheduleCheckAt` 补偿"应用未运行"的错过任务；run 状态含 `waiting-approval` | 仅 Electron IPC（`automation:read/write/delete/...`），**无 HTTP 路由、无 Agent 工具**；Agent 不能自建定时任务 | 每日检查由用户侧 Automation 或应用启动补偿实现 |
| 13 | Web App / API 集成 | 已验证支持 | DeepWorks Server `:51872`，`/health` 200（v0.14.0）；`/workspaces` 200；`/workspace/:id/sessions` 200；`/workspace/:id/skills` 200；`/workspace/:id/audit` 200；`POST .../sessions/:sid/messages` 路由存在（OPTIONS 204）；CORS 预检允许 `*` 且放行 `Authorization`；SSE 路由 `/events/stream` 会保持连接 | 需 Bearer token（`DEEPWORKS_SERVER_TOKEN`，仅服务端环境可用）；请求/响应体未实测；内部 API 非公开契约 | LifeOS Web UI 与 Agent 会话打通 |
| 14 | 用户权限 | 部分支持 | Agent 定义支持 `permission` 字段（本会话 `question: allow`）；DeepWorks 有工具级权限面板；`/audit` 有 actor/scope 记录 | 业务级"提案审批"不是平台原语，必须自建 | 双层：平台工具权限 + 业务提案审批 |
| 15 | 日志与调试 | 已验证支持 | `...\xdg\data\opencode\log\opencode.log`（2.8 MB）；`tool-output/` 保存长输出；`/workspace/:id/audit` 返回结构化审计；本机 4317 端口（OTLP）在监听 | 日志为引擎级，不等于业务审计 | 排障 + 演示可解释性 |
| 16 | 前端构建链 | 已验证不支持（当前） | `node` / `npm` 不在 PATH；无 `node.exe` 于常见安装目录；`docker` 缺失 | 候选 Next.js + Tailwind + shadcn/ui 无法直接构建 | 前端改为原生 ES Modules + 手写 CSS，由 Python 托管 |

### B.3 关键结论

1. **"DeepWorks 内 Agent + 自建 MCP 工具 + 自建 SQLite"是当前唯一同时满足"核心 Agent 留在平台"和"真实持久化"的组合。**
2. **Knowledge 不是 LifeOS 的数据库**：它面向文档/wiki 编译，本体只读，且需要独立 `knowledge` 预设工作区。不能用它存任务状态。
3. **向量检索当前不可用**，必须设计成可降级、可替换的检索层，而不是架构前提。
4. **没有 Node 就等于没有候选前端栈**，必须换方案或先装 Node。

---

## C. 技术架构

### C.1 总体形态

```
┌──────────────────────────────────────────────────────────────┐
│                      DeepWorks（平台内，核心 Agent）           │
│  Main Agent  ──  intent / workflow / tool orchestration       │
│      │                                                       │
│      ├─ Planning Specialist（subagent 或 planning skill）      │
│      ├─ Skills（计划生成、冲突解释、演示脚本）                  │
│      └─ Tool Calling ── MCP(stdio) ─────────────┐             │
└──────────────────────────────────────────────────┼────────────┘
                                                   │ JSON Schema 工具契约
┌──────────────────────────────────────────────────▼────────────┐
│                   LifeOS Core（Python，外部辅助）              │
│  domain(goals/plans/tasks/events/memory/proposal/feedback)    │
│  conflict engine（确定性规则）                                  │
│  proposal state machine（版本/幂等/有效期）                     │
│  SQLite（唯一事实源，WAL + FTS5）                              │
│  FastAPI：/api/*（UI）+ /api/agent/proxy（转发 DeepWorks）      │
└───────────────┬──────────────────────────────┬────────────────┘
                │ HTTP/JSON（同源）              │ HTTP + Bearer（仅后端持有）
┌───────────────▼──────────────┐   ┌───────────▼────────────────┐
│  LifeOS Web UI（原生 ES）     │   │ DeepWorks Server :51872     │
│  Dashboard/Goals/Chat/Memory │   │ /workspace/:id/sessions/... │
│  Calendar/Activity           │   │ /events/stream (SSE)        │
└──────────────────────────────┘   └────────────────────────────┘
```

### C.2 能力归属

| 能力 | 归属 | 理由 |
|---|---|---|
| 意图理解、计划推理、解释生成 | DeepWorks Agent | 比赛要求核心 Agent 在平台内 |
| 工具编排、上下文组装 | DeepWorks Agent | 平台原生 tool calling |
| 业务状态读写 | LifeOS Core | 需要事务、版本、幂等 |
| 冲突判定 | LifeOS Core（确定性） | 硬约束不交给 LLM |
| 审批决策 | LifeOS Core + UI（用户身份） | Agent 不得自批 |
| 记忆检索 | LifeOS Core（FTS5 + 规则） | 向量不可用，需可降级 |
| 会话与消息 | DeepWorks | 平台原生 |
| 每日检查 | DeepWorks Automation / 启动补偿 | 无 Agent 级调度器 |
| 审计 | 双层：平台 `/audit` + 业务 `execution_logs` | 平台审计不含业务语义 |

### C.3 Agent 如何调用工具

- 传输：**MCP stdio**（本地子进程，Python）。
- 注册：工作区 `opencode.jsonc` 增加 `mcp.lifeos`（`type: "local"`，`command: ["python", ".../mcp_server.py"]`，`cwd` 指向项目，`timeout: 10000`）。
- 契约：每个工具用 JSON Schema 声明入参与必填项；服务端再用 Pydantic 二次校验。
- 工具分层（权限即接口）：

| 层 | 工具 | 副作用 | 审批 |
|---|---|---|---|
| Read | `lifeos_context_brief`、`lifeos_goal_list/get`、`lifeos_task_list`、`lifeos_calendar_query`、`lifeos_memory_search`、`lifeos_relation_neighbors`、`lifeos_conflicts_detect`、`lifeos_proposal_get`、`lifeos_audit_recent` | 无 | 不需要 |
| Propose | `lifeos_proposal_create`（kind: goal_create / plan_create / plan_adjust / task_update / event_create / memory_confirm_candidate） | 只写 `proposals`（pending） | 后续必须用户批准 |
| Low-risk write | `lifeos_task_progress`（todo→doing→done，带 `expected_version`） | 改任务状态 | 允许自动，但受限字段白名单 |
| 禁止 | `approve` / `reject` / 直接改计划 / 删除记忆 | — | **不暴露给 Agent** |

### C.4 数据如何持久化

- 单文件 SQLite：`data/lifeos.db`，`PRAGMA journal_mode=WAL`、`foreign_keys=ON`、`busy_timeout=5000`。
- 迁移：`lifeos/migrations/00X_*.sql`，`PRAGMA user_version` 记录版本。
- 备份：启动时 `VACUUM INTO data/backups/lifeos-YYYYMMDD-HHmm.db`（保留 7 份）。
- 事务边界：一次审批的所有写入（proposal 状态 + 业务表 + 执行日志）在单事务内完成。

### C.5 记忆如何检索

四级混合，按当前能力实现，向量位留空：

1. **结构化过滤**：`status='confirmed'`、`type`、`sensitivity`、时间窗口、`goal_id` 关联。
2. **全文检索**：SQLite FTS5（`memory_fts`），BM25 排序。
3. **关系扩展**：从命中的 memory 出发，沿 `relations` 走 1 跳（如 `preference --supports--> plan`）。
4. **规则重排**：`score = 0.45*fts + 0.25*confidence + 0.20*recency + 0.10*type_weight`；候选记忆降权并显式标注"待确认"。
5. **可选增强**：`memories.embedding BLOB` + `embedding_model` 列预留；bge-m3 恢复后写入，检索时与 FTS 结果做 RRF 融合。

### C.6 Web App 如何与 Agent 通信

**原则：浏览器不持有任何 DeepWorks 令牌。**

1. 用户在 Web UI 发消息 → `POST /api/agent/chat`（同源，无跨域）。
2. LifeOS Core 用服务端环境变量 `DEEPWORKS_SERVER_TOKEN` 调用：
   - `POST {DEEPWORKS_SERVER_URL}/workspace/{ws}/sessions/{sid}/messages`
   - 会话 ID 存在 `conversations.deepworks_session_id`，首次自动创建。
3. 返回：Phase 1 用**非流式**响应（拿到 agent 最终消息）；Phase 4 再接 `GET /workspace/:id/events/stream`（SSE）做打字机效果。
4. 降级：若内部 API 变更导致 4xx，前端仍可用"只读数据 + 提案按钮"演示，Agent 交互回退到 DeepWorks 原生聊天窗（见风险 R6）。

### C.7 部署形态

- 单机、单用户、本地回环：`127.0.0.1:8787`（Core + UI），`127.0.0.1:51872`（DeepWorks Server）。
- 一键启动：`python -m lifeos.launch` → 迁移、备份、起 FastAPI、探测 DeepWorks 健康、打印 URL。
- 不引入 Docker / 反向代理 / 云服务。

---

## D. 核心数据模型

### D.1 实体与关系

```
User 1─n Goal 1─n Plan 1─n Task
                 │           │
                 │           └─n Event（通过 task_events 关联受影响关系）
                 └─n Proposal（target_type/target_id + expected_version）
Memory n─n Goal/Plan/Task（经 Relation）
Proposal 1─n Feedback
Proposal 1─n ExecutionLog
Conversation 1─n Message
UserPreference/Permission 独立于业务状态
```

### D.2 SQLite DDL（Phase 1 落地版）

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE users (
  id            TEXT PRIMARY KEY,
  display_name  TEXT NOT NULL,
  timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE goals (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  title         TEXT NOT NULL,
  description   TEXT,
  category      TEXT,
  start_date    TEXT NOT NULL,            -- YYYY-MM-DD
  target_date   TEXT,
  status        TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active','paused','achieved','archived')),
  progress_pct  INTEGER NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
  version       INTEGER NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_goals_status ON goals(user_id, status);

CREATE TABLE plans (
  id            TEXT PRIMARY KEY,
  goal_id       TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
  version       INTEGER NOT NULL,
  status        TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','active','superseded','rejected')),
  strategy      TEXT NOT NULL,
  start_date    TEXT NOT NULL,
  end_date      TEXT NOT NULL,
  superseded_by TEXT REFERENCES plans(id),
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  approved_at   TEXT,
  UNIQUE (goal_id, version)
);
CREATE UNIQUE INDEX idx_plans_active ON plans(goal_id) WHERE status = 'active';

CREATE TABLE tasks (
  id                TEXT PRIMARY KEY,
  plan_id           TEXT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  goal_id           TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
  title             TEXT NOT NULL,
  description       TEXT,
  scheduled_date    TEXT NOT NULL,        -- YYYY-MM-DD
  start_time        TEXT,                 -- HH:MM
  duration_min      INTEGER NOT NULL CHECK (duration_min > 0),
  min_duration_min  INTEGER NOT NULL DEFAULT 1 CHECK (min_duration_min > 0),
  is_minimum_kept   INTEGER NOT NULL DEFAULT 0 CHECK (is_minimum_kept IN (0,1)),
  priority          INTEGER NOT NULL DEFAULT 2 CHECK (priority BETWEEN 1 AND 5),
  status            TEXT NOT NULL DEFAULT 'todo'
                    CHECK (status IN ('todo','doing','done','skipped','cancelled')),
  version           INTEGER NOT NULL DEFAULT 1,
  idempotency_key   TEXT NOT NULL UNIQUE,
  created_at        TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at        TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_tasks_day ON tasks(scheduled_date, status);
CREATE INDEX idx_tasks_plan ON tasks(plan_id);

CREATE TABLE events (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  title         TEXT NOT NULL,
  kind          TEXT NOT NULL DEFAULT 'personal'
                CHECK (kind IN ('exam','meeting','personal','health','other')),
  start_at      TEXT NOT NULL,            -- ISO8601
  end_at        TEXT NOT NULL,
  all_day       INTEGER NOT NULL DEFAULT 0 CHECK (all_day IN (0,1)),
  impact_level  TEXT NOT NULL DEFAULT 'medium'
                CHECK (impact_level IN ('low','medium','high')),
  source        TEXT NOT NULL DEFAULT 'internal',
  external_id   TEXT,
  version       INTEGER NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
  CHECK (end_at > start_at)
);
CREATE INDEX idx_events_range ON events(start_at, end_at);

CREATE TABLE memories (
  id              TEXT PRIMARY KEY,
  user_id         TEXT NOT NULL REFERENCES users(id),
  type            TEXT NOT NULL
                  CHECK (type IN ('profile','semantic','episodic','procedural','task')),
  key             TEXT NOT NULL,
  content         TEXT NOT NULL,
  normalized      TEXT,                   -- JSON 结构化事实
  source_type     TEXT NOT NULL
                  CHECK (source_type IN ('user_explicit','agent_inferred','user_correction','system')),
  source_ref      TEXT,                   -- message_id / proposal_id / event_id
  confidence      REAL NOT NULL DEFAULT 0.5 CHECK (confidence BETWEEN 0 AND 1),
  status          TEXT NOT NULL DEFAULT 'candidate'
                  CHECK (status IN ('candidate','confirmed','rejected','superseded')),
  sensitivity     TEXT NOT NULL DEFAULT 'normal'
                  CHECK (sensitivity IN ('normal','sensitive')),
  valid_from      TEXT NOT NULL DEFAULT (datetime('now')),
  valid_to        TEXT,
  supersedes_id   TEXT REFERENCES memories(id),
  embedding       BLOB,
  embedding_model TEXT,
  created_at      TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_memories_lookup ON memories(user_id, type, status);

CREATE VIRTUAL TABLE memory_fts USING fts5(
  content, key,
  content='memories', content_rowid='rowid', tokenize='unicode61'
);

CREATE TABLE relations (
  id          TEXT PRIMARY KEY,
  from_type   TEXT NOT NULL,
  from_id     TEXT NOT NULL,
  to_type     TEXT NOT NULL,
  to_id       TEXT NOT NULL,
  rel_type    TEXT NOT NULL
              CHECK (rel_type IN ('belongs_to','depends_on','supports','conflicts_with','related_to')),
  weight      REAL NOT NULL DEFAULT 1.0,
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (from_type, from_id, to_type, to_id, rel_type)
);
CREATE INDEX idx_rel_from ON relations(from_type, from_id, rel_type);
CREATE INDEX idx_rel_to   ON relations(to_type, to_id, rel_type);

CREATE TABLE proposals (
  id                TEXT PRIMARY KEY,
  user_id           TEXT NOT NULL REFERENCES users(id),
  kind              TEXT NOT NULL
                    CHECK (kind IN ('goal_create','plan_create','plan_adjust',
                                    'task_update','event_create','memory_confirm')),
  target_type       TEXT NOT NULL,
  target_id         TEXT,
  expected_version  INTEGER,
  payload           TEXT NOT NULL,        -- JSON
  rationale         TEXT NOT NULL,        -- JSON: trigger / memory_ids / event_ids / assumptions
  diff              TEXT,                 -- JSON: before / after
  status            TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','approved','rejected','expired','applied','failed')),
  idempotency_key   TEXT NOT NULL UNIQUE,
  parent_proposal_id TEXT REFERENCES proposals(id),
  created_at        TEXT NOT NULL DEFAULT (datetime('now')),
  expires_at        TEXT NOT NULL,
  decided_at        TEXT,
  applied_at        TEXT,
  error             TEXT
);
CREATE INDEX idx_proposals_open ON proposals(user_id, status, expires_at);

CREATE TABLE feedback (
  id            TEXT PRIMARY KEY,
  proposal_id   TEXT REFERENCES proposals(id),
  user_id       TEXT NOT NULL REFERENCES users(id),
  action        TEXT NOT NULL
                CHECK (action IN ('accept','reject','modify','explain','correct')),
  reason_code   TEXT,
  free_text     TEXT,
  scope         TEXT NOT NULL DEFAULT 'one_off'
                CHECK (scope IN ('one_off','long_term','fact_correction','permission')),
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE execution_logs (
  id              TEXT PRIMARY KEY,
  proposal_id     TEXT REFERENCES proposals(id),
  tool_name       TEXT NOT NULL,
  args_hash       TEXT NOT NULL,
  idempotency_key TEXT UNIQUE,
  status          TEXT NOT NULL CHECK (status IN ('started','success','failed','skipped')),
  summary         TEXT,
  before_state    TEXT,
  after_state     TEXT,
  error           TEXT,
  actor           TEXT NOT NULL DEFAULT 'user',
  started_at      TEXT NOT NULL DEFAULT (datetime('now')),
  finished_at     TEXT
);

CREATE TABLE preferences (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  key           TEXT NOT NULL,
  value         TEXT NOT NULL,            -- JSON
  scope         TEXT NOT NULL DEFAULT 'global',
  status        TEXT NOT NULL DEFAULT 'confirmed'
                CHECK (status IN ('candidate','confirmed','revoked')),
  confidence    REAL NOT NULL DEFAULT 1.0,
  source_memory_id TEXT REFERENCES memories(id),
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (user_id, key, scope)
);

CREATE TABLE permissions (
  id          TEXT PRIMARY KEY,
  user_id     TEXT NOT NULL REFERENCES users(id),
  scope       TEXT NOT NULL,              -- tool name 或业务动作
  level       TEXT NOT NULL CHECK (level IN ('auto','ask','deny')),
  config      TEXT,
  updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (user_id, scope)
);

CREATE TABLE conversations (
  id                    TEXT PRIMARY KEY,
  user_id               TEXT NOT NULL REFERENCES users(id),
  deepworks_session_id  TEXT NOT NULL,
  channel               TEXT NOT NULL DEFAULT 'web',
  started_at            TEXT NOT NULL DEFAULT (datetime('now')),
  last_active_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE messages (
  id                    TEXT PRIMARY KEY,
  conversation_id       TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role                  TEXT NOT NULL CHECK (role IN ('user','assistant','system')),
  content               TEXT NOT NULL,
  tool_calls            TEXT,
  deepworks_message_id  TEXT,
  created_at            TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE suggestions (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  dedupe_key    TEXT NOT NULL UNIQUE,      -- hash(kind + target + change_signature)
  kind          TEXT NOT NULL,
  proposal_id   TEXT REFERENCES proposals(id),
  status        TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open','shown','dismissed','resolved','snoozed')),
  shown_count   INTEGER NOT NULL DEFAULT 0,
  last_shown_at TEXT,
  cooldown_until TEXT,
  created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
```

### D.3 约束与不变量

1. `goals.version` / `plans.version` / `tasks.version` / `events.version`：任何更新 `UPDATE ... WHERE id=? AND version=?`，影响行数为 0 即判定版本冲突。
2. `tasks.idempotency_key`：`hash(plan_id + scheduled_date + title + slot)`，重跑计划不重复建任务。
3. 同一 goal 只能有一个 `active` plan（部分唯一索引）。
4. `memories.supersedes_id` 形成链；纠正时旧记忆置 `superseded` 并写 `valid_to`，同时重建 FTS 行。
5. `proposals.status='applied'` 后不可再次执行；`idempotency_key` 全局唯一。
6. `suggestions.dedupe_key` 全局唯一，保证"没有实质变化不重复提醒"。

---

## E. 核心工作流

### E.1 目标创建与计划生成

```
用户消息
  → Agent: lifeos_memory_search(query, types=[profile,semantic,procedural], status=confirmed)
  → Agent: lifeos_calendar_query(未来 30 天) + lifeos_task_list(未来 30 天)
  → Planning: 生成 plan JSON（阶段 + 每日任务 + 最低量 + 依赖）
  → Agent: lifeos_proposal_create(kind=plan_create, payload=..., rationale={...})
  → UI: 展示目标摘要 / 计划表 / 使用到的记忆 / 与现有日程的冲突 / 有效期
  → 用户 Accept → POST /api/proposals/{id}/approve
      ├─ 校验：pending、未过期、用户有权、goal 不存在重复
      ├─ 事务：insert goal + plan(v1, active) + tasks + relations + execution_log
      └─ proposal → applied
  → Agent: lifeos_goal_get(goal_id) 读回，向用户确认"已落库，共 N 个任务，首日任务…"
```

**反硬编码要求**：计划内容必须来自 `memory_search` 与 `calendar_query` 的真实返回；提案里保存 `rationale.memory_ids`，UI 可点开原始记忆。

### E.2 冲突检测（确定性优先）

触发：`events` 新增/修改、任务改期、目标截止日变化、用户说"做不完"。

规则引擎（Python，纯函数）：

| 规则 | 判定 | 严重度 |
|---|---|---|
| R1 时间重叠 | `event.[start,end)` 与 `task.(date,time,duration)` 相交 | high |
| R2 日容量超限 | 当日任务总时长 > `preferences.available_minutes_per_day` | medium |
| R3 硬约束冲突 | 调整后某任务 `duration < min_duration_min` 或该目标当日任务数为 0 | high（阻断） |
| R4 截止日风险 | 剩余任务量 / 剩余天数 > 可用容量 | medium |
| R5 依赖违反 | `depends_on` 前置任务晚于后继 | high |

输出：`AffectedSet { event_id, goals[], plans[], tasks[], reasons[] }`。

### E.3 调整提案生成

```
AffectedSet
  → Agent: lifeos_relation_neighbors(plan) 取上下文
  → Agent: lifeos_memory_search("考试周 练习 最低")
  → Planning: 生成候选方案 A/B（如：A 暂停；B 降为 5 分钟）
  → Agent: lifeos_proposal_create(kind=plan_adjust, target_id=plan_id,
             expected_version=plan.version,
             payload={changes:[{task_id, action:'reschedule', to:{...}}]},
             diff={before, after}, rationale={trigger:'exam_week', memory_ids:[...]})
  → UI: 差异表（原 20 分钟 × 7 天 → 5 分钟 × 7 天）、理由、影响、[接受][拒绝][修改]
```

**注意**：如果用户已有"考试周也要练 5 分钟"的已确认偏好，规划器应在生成候选方案时就过滤掉"完全取消"，而不是等用户拒绝。这正是跨会话记忆的价值点。

### E.4 审批与执行（Harness）

`POST /api/proposals/{id}/approve` 严格按序：

1. **授权**：会话用户 == proposal.user_id；该动作未被 `permissions` 设为 deny。
2. **状态**：`status='pending'` 且 `now < expires_at`。
3. **版本**：`target.version == proposal.expected_version`（不匹配 → 409 + 差异）。
4. **硬约束重算**：对 `payload` 应用后的状态重跑 E.2 规则；出现 R3/R5 → 422，提案保持 pending。
5. **幂等**：`proposals.idempotency_key` 已 applied → 直接返回上次结果（200，`replayed: true`）。
6. **事务执行**：写入 + `execution_logs` + `suggestions` 置 resolved。
7. **验证**：事务后读回关键字段，写入 `execution_logs.after_state`。
8. **失败**：回滚，`status='failed'`，`error` 可读，UI 显示"未执行"。

拒绝：只写 `feedback(scope=one_off)` + `proposals.status='rejected'`，并给 `suggestions` 设冷却期（默认 7 天）。**不生成任何长期偏好。**

### E.5 反馈学习

```
用户拒绝 + 理由"考试周也想每天练 5 分钟"
  → feedback: action=reject, scope=one_off, free_text=...
  → Agent 判断是否含"长期/以后/每次"等稳定表述
      ├─ 否 → 只记 one_off，冷却期内不再提"完全取消"
      └─ 是 → lifeos_proposal_create(kind=memory_confirm,
                payload={type:'procedural', key:'exam_week_min_practice',
                         content:'考试周每天至少保留 5 分钟口语练习', sensitivity:'normal'})
  → UI Memory 页显示"候选记忆（来源：本次对话）" → 用户确认
  → memories.status='confirmed' + relations(preference→goal/plan supports) + FTS 重建
```

新会话：`memory_search` 只把 `confirmed` 作为强依据；`candidate` 以"可能相关"显示并标注置信度，不得直接改变计划。

用户纠正：`source_type='user_correction'`，新记忆 `supersedes_id=旧id`，旧记忆 `status='superseded'`、`valid_to=now`，FTS 同步更新。

### E.6 主动建议与防打扰

- **事件驱动**：写操作提交后，同请求内触发冲突引擎 → 若有提案则写 `suggestions`（open）。
- **每日检查**：
  - 首选 DeepWorks Automation（用户侧创建，如每天 08:30）；
  - 兜底：应用启动时若 `meta.last_daily_check` 早于今日，则补跑一次（对应平台调度器的 missed-run 思路）。
- **防打扰**：
  - `dedupe_key = sha1(kind|target_id|change_signature)`；
  - 同一 key 在 `cooldown_until` 前不再出现；
  - 用户关闭某类建议 → `permissions(scope='suggestion.<kind>', level='deny')`；
  - 无实质变化（签名相同）不生成新 suggestion。

---

## F. 技术风险

| ID | 风险 | 影响 | 证据 | 缓解 |
|---|---|---|---|---|
| R1 | **无 Node/npm**，候选前端栈不可用 | 高 | PATH 无 node；无 node.exe | 原生 ES Modules + 手写 CSS；或先装 Node（需你确认） |
| R2 | **无 PostgreSQL/pgvector/Docker** | 中 | 无 5432/3306/6379；无 docker | SQLite + FTS5（已验证） |
| R3 | **模型 JSON 输出不稳定** | 高 | `dsv4f-native` json_object 返回乱码 | 工具 Schema + Pydantic 校验 + 失败重试/纠正；关键结构不接受自由文本 |
| R4 | **嵌入服务不可用** | 中 | bge-m3 返回 503 not ready | FTS5 降级；embedding 列预留；不阻塞答辩 |
| R5 | **Agent 可用 bash 绕过业务层写库** | 高（可信度） | bash 工具默认可用 | 规则约束 + `execution_logs` 对账 + 可选把 bash 设为 ask；演示时展示"提案-审批-日志"链路 |
| R6 | **DeepWorks 内部 API 非公开契约** | 中 | 仅实测 200/204，未测消息体 | 薄适配层 + 版本探测 + 降级到"只读 UI + 原生聊天窗" |
| R7 | **MCP 工具注入未在真实会话验证** | 中 | 隔离实例 `/mcp` connected；tool ids 不列 MCP | Phase 1 第一件事用真实调用验证；失败则降级为 Core HTTP 工具（bash/curl） |
| R8 | **Knowledge 不是业务库** | 中 | 插件强制 `preset==='knowledge'`；本体只读 | 不用于任务状态；如需知识素材另建知识工作区 |
| R9 | **无 Agent 级调度器** | 中 | Automation 仅 IPC | Automation UI + 启动补偿 + 幂等 |
| R10 | **单机进程依赖多**（Core/UI/引擎/端口） | 中 | 51872/59106/8787 | 一键启动脚本 + 健康检查 + 启动失败可读提示 |
| R11 | **数据丢失** | 中 | 单文件 SQLite | 每日 `VACUUM INTO` 备份 + 导出 JSON |
| R12 | **截止日期未知**，排期无法对齐 | 高 | 未提供 | 先按 5 个工作日排；你给日期后重排 |
| R13 | **演示环境网络**（模型网关内网） | 中 | tjusz 为 10.200.201.11 内网 | 演示前预热 + 录屏兜底 |
| R14 | **隐私**：记忆与日程高度个人化 | 中 | 本地库 | 全部本地存储；不向外部发送；敏感记忆需显式确认 |

---

## G. 单人开发计划

> 截止日期未提供。以下按 **5 个工作日（D1–D5）** 排，标注可压缩点。

| 日 | 目标 | 交付物 | 验收 |
|---|---|---|---|
| D1 | Core 骨架 + 数据层 + 读工具 | `lifeos/` 包、迁移、种子、`lifeos_context_brief`/`goal_list`/`memory_search` | 重启进程后数据仍在；FTS 能命中种子记忆 |
| D2 | 写路径 + Harness | `proposal_create/get`、`approve/reject` API、版本检查、幂等、`execution_logs` | 重复 approve 只生效一次；版本过期返回 409 |
| D3 | 冲突引擎 + 调整流 | R1–R5、`conflicts_detect`、`plan_adjust` 提案、diff 输出 | 新增考试事件后能定位受影响任务并生成差异 |
| D4 | Web UI + Agent 打通 | Dashboard / Goals / Chat / Memory / Activity / Calendar | 浏览器里完成"建目标→批准→改期→看日志" |
| D5 | 反馈学习 + 每日检查 + 全链路测试 | 候选记忆、确认/纠正、去重冷却、启动补偿、E2E 脚本 | 新会话能引用已确认偏好；五项测试全绿 |

**可推迟（按优先级从低到高砍）**：数字宠物 → 生活日志 → 健康自评 → 外部日历 Adapter → 向量检索 → 多方案对比 UI → SSE 流式 → 移动端精细适配 → 多用户。

**不可压缩的三件事**：提案审批链路、版本/幂等、跨会话记忆。它们是评分点。

---

## H. Phase 1 实施清单

### H.1 任务与依赖

| ID | 任务 | 依赖 | 产出 |
|---|---|---|---|
| P1-1 | 初始化 `lifeos/` 包与 SQLite 迁移（D.2 DDL） | 无 | `data/lifeos.db` 可重建 |
| P1-2 | 种子数据：1 用户 + 3 条已确认偏好（含"考试周最低 5 分钟"）+ 2 个事件 | P1-1 | 可重复 `seed.py` |
| P1-3 | MCP server：read 层 6 个工具 | P1-1 | stdio 直测通过 |
| P1-4 | 在工作区注册 MCP + 重启引擎 + 真实调用一次 | P1-3、**你的确认** | Agent 能列出并调用 `lifeos_*` |
| P1-5 | 提案与审批：`proposal_create` + `approve/reject` + 版本/幂等/日志 | P1-1 | 单测 + 手工验证 |
| P1-6 | 计划落库：goal + plan(v1) + 每日任务（幂等键） | P1-5 | 重跑不重复 |
| P1-7 | 读回验证接口 `context_brief` | P1-6 | Agent 能准确复述 N 个任务 |
| P1-8 | 最小 Web UI 三页（Dashboard/Goals/Chat） | P1-5 | 浏览器可操作 |
| P1-9 | 端到端脚本 `scripts/e2e_phase1.py` | P1-1~P1-8 | 一条命令跑完并断言 |

### H.2 验收标准（可测）

1. **持久化**：`pytest` 或脚本重启进程后，`GET /api/goals` 返回同一 `goal_id` 与任务数。
2. **真实检索**：提案 `rationale.memory_ids` 非空，且能反查到具体记忆内容。
3. **审批门禁**：对 `pending` 提案直接调用业务写接口（绕过 approve）返回 403；Agent 工具列表无 `approve`。
4. **幂等**：同一 `Idempotency-Key` 连续 approve 两次，任务表行数不变，第二次返回 `replayed: true`。
5. **版本冲突**：先改任务再 approve 旧提案，返回 409 且不写入。
6. **不做假**：断网/停掉模型后，页面数据仍可读（证明不是前端写死）。
7. **可解释**：UI 每条提案都能展开"触发原因 / 相关目标 / 使用记忆 / 计划差异"。

### H.3 需要你确认的事项

1. **比赛截止日期**（用于重排 G 段）。
2. 是否允许修改 `D:\LifeOS\opencode.jsonc` 注册 MCP，并**重启一次引擎**（会短暂中断当前会话）。
3. 前端是否接受**原生 ES Modules + 手写 CSS**（不装 Node）；若坚持 Next.js，需要先安装 Node 并延长排期。
4. 记忆与日程是否允许全部落在本地 SQLite（默认是），演示时是否需要脱敏。

---

## 附：本次调查使用的关键实测命令

| 目的 | 命令/接口 | 结果 |
|---|---|---|
| 引擎健康 | `GET http://127.0.0.1:51872/health` | `ok=true, 0.14.0 / opencode 1.18.18` |
| 工作区列表 | `GET /workspaces` | 返回 `preset`、`opencode.baseUrl`（凭证不入库） |
| 会话列表 | `GET /workspace/:id/sessions` | 200 |
| 技能注册表 | `GET /workspace/:id/skills` | 200，`scope=project` |
| 审计 | `GET /workspace/:id/audit?limit=5` | 200，含 actor/scope |
| CORS | `OPTIONS /workspace/:id/sessions` + Origin | 204，`allow-origin: *`，放行 Authorization |
| MCP | 隔离引擎 `GET /mcp` | `{"lifeos-probe":{"status":"connected"}}` |
| FTS5 | `CREATE VIRTUAL TABLE ... fts5` | 通过 |
| 嵌入 | `POST /v1/embeddings` model=bge-m3 | 503 not ready |
| 工具链 | `node -v` / `docker --version` | 不存在 |
| Python | `python --version` / `sqlite3.sqlite_version` | 3.14.7 / 3.50.4 |
| PyPI | `pip download fastapi --no-deps` | 成功（0.162.0） |
