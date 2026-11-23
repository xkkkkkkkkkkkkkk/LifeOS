# LifeOS 架构说明

> 适用版本 `v0.1.0-baseline` / `SCHEMA_VERSION = 7`。目标读者：接手开发或做二次集成的人。

---

## 1. 设计原则

1. **单一事实源**：`data/lifeos.db` 是唯一真相。Web、MCP Agent、测试脚本都读写同一套服务层，不允许绕过。
2. **写前可审**：高风险操作先落 `proposals`，批准后在事务内执行；执行前后状态写 `execution_logs`。
3. **可解释优先于聪明**：精力分、宠物状态、任务进度都由确定性规则推导，模型只负责表达与归因。
4. **本地优先**：无账号、无云依赖、无 CDN、无遥测；离线也能完整启动。
5. **零构建前端**：原生 ES Modules + 手写 CSS，改完刷新即可，降低交付与演示风险。

---

## 2. 运行拓扑

```
Windows / Python 3.14.7
├── launch.py                    建库 → 按需 seed → uvicorn
│   └── lifeos.api:app           127.0.0.1:8848（默认）
│       ├── /api/*               68 条 HTTP 路由
│       └── /*                   web/ 静态文件（index.html + ES Modules）
├── lifeos/mcp_server.py         stdio JSON-RPC，49 个工具（由 opencode 拉起）
└── data/lifeos.db               SQLite（WAL）+ data/backups/
```

- 进程内没有后台调度器；"每日检查"与"主动关心"由请求触发（`POST /api/daily-check`、`GET /api/pet/suggest`）。
- 上传与 OCR 临时文件写 `.deepworks/tmp/uploads/`（已被 Git 忽略），不进入数据库。
- DeepWorks 侧只有一个主 Agent：`.opencode/agents/lifeos.md`，权限限定为 `lifeos*` 工具。

---

## 3. 模块职责

| 文件 | 职责 | 不应该做的事 |
| --- | --- | --- |
| `lifeos/schema.sql` | 31 张表、索引、CHECK 约束、FTS5 虚表 | 不放业务逻辑 |
| `lifeos/db.py` | 连接、事务上下文 `tx()/read()`、就地迁移、备份 | 不解析业务参数 |
| `lifeos/services.py` | 业务唯一入口：目标/计划/任务/日程/记忆/提案/审计/总览 | 不直接处理 HTTP 或 MCP 协议 |
| `lifeos/intake.py` | 自然语言 → 结构化条目 → 路由；纠正识别；时间解析 | 不直接改表，调用 services |
| `lifeos/mcp_server.py` | stdio JSON-RPC、工具 schema、参数校验、响应封装 | 不实现业务规则 |
| `lifeos/api.py` | FastAPI 路由、Pydantic 之外的轻量入参校验、静态托管 | 不写 SQL |
| `lifeos/agent_bridge.py` | Web 对话 ↔ opencode 会话、工具轨迹透传 | 不存业务数据 |
| `lifeos/agent_local.py` | 无 Agent 时的本地规则回复（降级） | 不假装调用过工具 |
| `lifeos/health.py` | 健康记录 CRUD、日汇总、上下文、规划建议 | 不算精力分（交给 energy） |
| `lifeos/energy.py` | 纯函数规则引擎：维度分、加权、等级、置信度 | 不访问数据库 |
| `lifeos/pet.py` | 宠物身份/状态推导/成长/互动/主动关心/外观 | 不接受模型自报状态数值 |
| `lifeos/ocr.py` | RapidOCR 封装：图片与 PDF → 文本块 | 不解析课表结构 |
| `lifeos/timetable.py` | 课表 grid/line 解析、周次展开、去重 | 不写库，只产出候选事件 |
| `lifeos/seed.py` | 演示数据与重置 | 不在生产路径自动覆盖用户数据 |
| `web/app.js` | 8 个视图渲染、API 调用、路由、主题 | 不复制业务规则 |
| `web/pet-cat.js` / `pet-shape.js` | Canvas/SVG 宠物渲染与动作 | 不计算状态 |

依赖方向严格单向：`api` / `mcp_server` → `services` / `intake` / `health` / `pet` → `db`。`energy` 与 `timetable` 是无 I/O 的纯逻辑模块，便于单测。

---

## 4. 请求流

### 4.1 Web 写操作

```
用户点击
  → app.js fetch('/api/...')
  → api.py 解析参数
  → services.py 校验 + 冲突检测 + 版本检查
      ├── 低/中风险：tx() 内写表 + execution_logs
      └── 高风险：写 proposals(status=pending)，返回 need_user_approval
  → JSON 响应 { ok, status, data }
  → app.js 局部重渲染
```

### 4.2 Agent（MCP）写操作

```
lifeos agent 决定调用工具
  → opencode 通过 stdio 发 tools/call
  → mcp_server.py 校验 schema → 调 services
  → 返回 content + structuredContent
  → Agent 只根据返回值表述；pending_approval 时不得声称已完成
```

两条路径共用服务层，因此同一句话从 Web 或 Agent 进来，落库结果一致。

### 4.3 课表导入

```
图片/PDF
  → ocr.py（RapidOCR，PDF 前 3 页）
  → timetable.py 解析 grid/line → courses[]
  → 前端/Agent 回显，用户确认
  → timetable.expand(term_start, total_weeks) → 候选事件
  → services 生成 event_batch 提案
  → 用户批准 → 事务内按 (title, start_at) 去重写入 events
```

---

## 5. 数据模型

31 张业务表，按职责分 7 组；另有 1 张 FTS5 虚表 `memory_fts`。

### 5.1 基础与输入（3）

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `users` | id, display_name, timezone | 当前单用户，保留多用户结构 |
| `meta` | key, value | `schema_version` 等元信息 |
| `interaction_records` | raw_text, items, result, status, dedupe_key | 原始输入与解析结果分离；`needs_clarification` 在此留痕 |

### 5.2 业务主干（4）

| 表 | 关键字段 | 约束 |
| --- | --- | --- |
| `goals` | title, category, start/target_date, priority, success_criteria, status, progress_pct, version | 进度由任务回写 |
| `plans` | goal_id, version, status, strategy, start/end_date, superseded_by | 每目标最多一条 `active`（部分唯一索引） |
| `tasks` | plan_id, goal_id, scheduled_date, start_time, duration_min, min_duration_min, deadline_at, status, version, idempotency_key | `idempotency_key` 全局唯一，防重复展开 |
| `events` | kind, start_at, end_at, location, impact_level, source, version | `CHECK (end_at > start_at)` |

### 5.3 记忆与关系（2 + FTS）

| 表 | 说明 |
| --- | --- |
| `memories` | 5 种类型、4 种来源、4 种状态；`confidence`、`sensitivity`、`valid_from/to`、`supersedes_id` 支持版本化 |
| `memory_fts` | FTS5（unicode61），索引 key + content；由 services 同步维护 |
| `relations` | 通用图边：`belongs_to / depends_on / supports / conflicts_with / related_to` |

### 5.4 治理与审计（6）

| 表 | 说明 |
| --- | --- |
| `proposals` | 12 种 kind；`payload`、`rationale`、`diff`、`expected_version`、`expires_at`、`idempotency_key` |
| `feedback` | 对提案的 accept/reject/modify/explain/correct + 作用域 |
| `execution_logs` | 工具名、参数哈希、前后状态、状态机、actor |
| `preferences` | 用户偏好，带候选/确认/撤销状态 |
| `permissions` | 工具/范围级别的 auto/ask/deny |
| `suggestions` | 主动建议：去重键、展示次数、冷却时间 |

### 5.5 会话（4）

`conversations` / `messages` 对接 DeepWorks 会话；`chat_sessions` / `chat_messages` 是网页端独立会话（`engine=local` 时走降级 Agent）。两套并存，互不覆盖。

### 5.6 健康（4）

| 表 | 说明 |
| --- | --- |
| `health_records` | 9 种记录类型；软删除 `status=active/deleted`；默认 `sensitivity=sensitive` |
| `daily_health_summaries` | 每人每天一条，聚合睡眠/精力/心情/运动/饮水/屏幕/学习负荷 |
| `energy_assessments` | 每次评估一条：score、level、confidence、coverage、dimensions、factors、rules_version |
| `health_preferences` | 健康相关的个人偏好 |

### 5.7 宠物（8）

`pet_profiles`（单用户仅一条 active）、`pet_states`（**追加快照**，最新一条即当前状态）、`pet_growth_events`（`UNIQUE(pet_id, source_key)` 保证同一事件只给一次经验）、`pet_interactions`、`pet_preferences`、`pet_behavior_events`（提醒展示/接受/拒绝/冷却/去重）、`pet_memories`（bond/care/habit/milestone/preference）、`pet_appearances`（外观与状态分开存，刷新状态不会覆盖用户选择）。

---

## 6. 风险分级与提案事务

```
请求 → classify_risk(tool, args)
  ├── low    → 直接执行
  ├── medium → 直接执行 + 审计
  └── high   → 创建 proposal
                 ├── pending（默认，带 expires_at）
                 ├── approve → BEGIN IMMEDIATE
                 │     ├── 校验 status=pending 与 expected_version
                 │     ├── 执行 payload
                 │     ├── 写 execution_logs(before_state, after_state)
                 │     └── proposal.status = applied
                 ├── reject → feedback + status=rejected
                 └── expired → 定时/请求时惰性标记
```

幂等性有三层：

1. `proposals.idempotency_key` 唯一，重复创建返回同一条。
2. `tasks.idempotency_key` 唯一，计划重复展开不会产生重复任务。
3. 批准时先检查 `status`；只有 `pending` 且未过期才能执行，已 `applied` / `rejected` / `expired` 重复审批返回 400（课表 102 条事件不会翻倍）。

---

## 7. 精力规则引擎

`energy.py` 是无 I/O 的纯函数模块：

```
sleep_score   = 分段线性插值(小时) + (质量-3)*7
subjective    = 插值(1..5 → 8..94)
load_score    = 100 - 学习时长扣分 - 屏幕时长扣分（下限 5）
mood_score    = 中英文情绪词表
activity      = 运动分钟映射（缺失则该维度不参与）
score         = Σ(维度分 × 权重) / Σ(参与维度权重)
confidence    = f(覆盖维度数, 数据新鲜度)
```

权重：睡眠 0.42、主观 0.26、负荷 0.14、心情 0.10、活动 0.08（总和 1.0）。缺维度时重归一化，不补零，因此"没记录"不会被当成"状态差"。

评估结果连同 `dimensions`、`factors`、`inputs`、`rules_version` 一起落库，保证任何一天的分数都能复算与解释。规则版本变更时必须递增 `RULES_VERSION`，历史记录保留旧版本号。

---

## 8. 宠物状态推导

```
健康记录 ─┐
任务完成 ─┼→ derive_state() → pet_states 追加一条快照
互动历史 ─┘        │
                   ├→ current_mood（calm/happy/sleepy/worried/proud/missing）
                   └→ context（各输入的贡献，供前端解释）
```

- 状态只写快照，不更新旧行，历史天然可追溯（`pet_state_history`）。
- 互动按固定增量表调整 happiness/energy/fatigue/affection（例如 `play` +4/-4/+5/+2，`rest` +1.5/+5/-8/+1）。
- 经验由 `XP_RULES` 决定：任务 12、目标里程碑 20、互动 2（每日上限 5 次）、关怀 3、系统里程碑 25；MCP 工具不暴露 `xp` 参数，数值只能由服务端规则表给出。
- 主动关心在返回前依次检查：总开关 → 健康关怀开关 → 安静时段 → 冷却 → 去重 → 静默状态。每次决策写 `pet_behavior_events`。

---

## 9. 课表解析与展开

`timetable.py` 两条解析路径：

- **grid**：识别星期表头与节次列，按单元格内文本块的 y 坐标聚合"课程名 / 地点 / 周次 / 教师"。
- **line**：逐行正则匹配"周几 + 第 x-y 节 或 时间 + 课程名 + 地点 + 周次"。

展开规则：

```
第 1 周周一 = term_start（工具返回 term.start，优先于"今天所在周"）
第 n 周日期 = term_start + 7*(n-1) + weekday
过滤：weeks_start ≤ n ≤ weeks_end；parity=odd 只取奇数周，even 只取偶数周
产出：{title, kind:'study', start_at, end_at, location}
```

去重键为 `title + start_at`；同一份课表多次导入会去重，重复审批同一提案会被拒绝，因此不会翻倍。

---

## 10. 前端架构

```
web/
├── index.html       语义骨架、主题初始值、8 个视图容器、宠物浮层
├── styles.css       tokens（:root / [data-theme] / [data-palette]）、布局、组件、响应式
├── app.js           路由表、API client、8 个 view renderer、状态与事件绑定
├── pet-cat.js       猫形象 Canvas 渲染与动作帧
├── pet-shape.js     5 种轮廓生成（基于 appearance_seed，确定性）
└── assets/pets/     10 种猫的本地素材（141 个文件，3.3 MB）
```

- 路由是 hash 路由，8 个主视图；`chat` / `pet` 作为次级入口保留。
- 状态不引入框架：每个 view 自己拉数据并渲染，切换视图时重建容器。
- 主题与配色只写 `localStorage`；`prefers-reduced-motion` 下禁用位移。
- 宠物浮层与 `#/pet` 共用同一份状态接口，避免两处数值不一致。

---

## 11. 迁移与兼容

`init_db()` 每次启动执行：

1. `schema.sql`（全部 `IF NOT EXISTS`）→ 新库直接建全量结构。
2. `_migrate()` → 对旧库做增量修补：
   - `events.kind` CHECK 扩展（补 social/work/travel/study）
   - `proposals.kind` CHECK 扩展（补 event_batch）
   - 健康表缺列补齐（`ALTER TABLE ADD COLUMN`）
   - `pet_appearances.cat_type` 补齐
3. 写入 `meta.schema_version = 7`。

需要重建表时使用"改名 → 建新表 → 复制交集列 → 删旧表 → 重建索引"的模式，并在事务内临时关闭外键。新增迁移必须：递增 `SCHEMA_VERSION`、保留旧数据、在 `docs/CHANGELOG.md` 记录。

---

## 12. 扩展点与技术债

**推荐扩展点**

- 新业务能力：在 `services.py` 加函数 → 在 `mcp_server.py` 与 `api.py` 各包一层 → 补 e2e 断言。
- 新规则：`energy.py` / `timetable.py` 保持纯函数，便于直接单测。
- 新页面：`web/app.js` 的 `NAV` 表 + 一个 renderer；样式复用 tokens。

**已知技术债**

1. `api.py` 里 FastAPI `version="0.3.0"` 与仓库 tag 不一致，待统一为构建时注入。
2. 服务层部分函数较长（`services.py` 1,596 行），目标/提案/审计可继续拆分。
3. 迁移是命令式补丁，缺少版本化 migration 文件与回滚。
4. `agent_bridge.py` 依赖本机 opencode 版本，接口变化需同步。
5. 没有后台调度，主动关心与过期提案依赖请求触发。
