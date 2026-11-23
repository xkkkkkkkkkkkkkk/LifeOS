# 变更记录

本文件记录 LifeOS 的交付级变化。格式参考 Keep a Changelog，版本遵循语义化版本。

**版本号约定**

- **Git tag**（如 `v0.1.0-baseline`）标记可交付、可复现的仓库状态，从本次归档开始。
- **Phase 编号**（Phase 0–4）是归档前的内部迭代编号，保留在 `docs/phase*.md` 原始报告中。
- **schema 版本**（`SCHEMA_VERSION`）独立演进，当前为 7。

---

## [Unreleased]

（暂无）

## [0.3.2] — 2026-11-23

### 新增

- **用户称呼**：首次打开页面时填写「怎么称呼你」，之后可在设置页随时修改；首页问候、对话开场白与 Agent 回复都会使用该称呼，不再写死「小井」。数据复用 `users.display_name`，注册状态记在 `meta.user_registered`，老库无需迁移；新增 `GET /api/user`、`POST /api/user/register`、`PATCH /api/user`，`context_retrieve` 返回 `user.name` 供 DeepWorks Agent 与本地 Agent 共用。

### 修复

- **课表图片导入误报失败**：`POST /api/chat/image` 在提案已生成后组装回复文案时直接读取 `courses[].weekday_label`，而 `services.timetable_import` 清洗课程时丢弃了该字段，导致 `KeyError` 返回 500，聊天框显示「图片识别失败：请求失败（500）」但提案其实已经落库。现在服务层保留 `weekday_label`，回复文案改用缺字段即降级的 `_course_brief()`，并保证文案异常不会影响已生成提案的返回。
- **DeepWorks 模型显式化**：`agent_bridge` 发消息时携带 `model`（默认 `dth/DeepSeek-V4.1-Flash`），避免 `lifeos` Agent 继承不可用的 `deepseek-web-search` 后超时降级；`.opencode/agents/lifeos.md` 同步写入默认模型。
- **旧会话 ID 隔离**：网页可能残留本地 Agent 的 `cs_*` 会话；桥接层只接受 opencode 的 `ses*` 会话，遇到其他 ID 时新建会话，不再把 500 误判为 Agent 故障。
- **多 Agent 标识**：每条 Agent 回复上方显示实际响应方（DeepWorks Agent / 本地 Agent / 本地规则）；降级时显示「已降级」并在悬停提示与 toast 中给出原因。对话页说明同步改为多 Agent 语义。

### 验收

- 真实 DeepWorks 直连测试：`engine=main-agent`、无 `degraded`，回复「链路正常。」
- 模型调用返回 `providerID=dth`、`modelID=DeepSeek-V4.1-Flash`。
- 用户称呼：12 项接口/提示词用例在临时库全部通过；`/api/user`、`/api/context`、静态资源均返回 200。

## [0.3.1] — 2026-11-23

### 安全

- **审批权限收口**：移除 MCP `lifeos_proposal_approve` / `lifeos_proposal_reject`（工具数 51 → 49），Agent 只能生成提案，不能代替用户批准或拒绝；`initialize` 指令与提案返回文案同步改为「请用户到 LifeOS 页面确认」。
- **HTTP 审批授权**：`POST /api/proposals/{id}/approve|reject` 现在必须同时具备 HttpOnly 签名 Cookie（`GET /api/approval/session` 下发）、同源 `Origin`/`Referer`、`Sec-Fetch-Site: same-origin`、`X-LifeOS-CSRF` 与显式 `confirm: true` + `intent`；缺少任一项返回 403，直接 HTTP 调用不能绕过。
- **一次性审批**：已 `applied` / `rejected` / `expired` 的提案重复审批统一返回 400；过期状态在独立事务落库，避免被错误回滚；成功、拒绝与未授权尝试都会写入 `execution_logs`。
- **前端确认**：批准/拒绝前显示确认文案，请求自动获取 CSRF token；提案卡片底部明确「由你在此页面确认，Agent 不能代你审批」；静态资源缓存版本更新为 `20261123a`。
- **验收**：`scripts/e2e_approval_security.py` 10 PASS（8 项核心 E2E + 会话/审计），`scripts/e2e_approval_ui.py` 6 PASS；截图见 `outputs/lifeos-approval-security/`，报告见 `docs/approval-security-report.md`。

### 新增

- 对话中的提案确认卡升级：先展示"具体会写入什么"（目标与周期、计划策略、任务预览、字段级前后对比、课程清单），再让人决定同意或拒绝；详情弹窗补充建议依据、有效期、原始数据，并在处理后把卡片切成已批准/已拒绝状态。
- 批量提案卡片改为"一行一条"：勾选框、内容（时间·地点·时长）、"改"按钮在同一行，不再把只读课程清单和勾选清单上下各排一遍；"全选 / 已选 N/M / 反选"移到卡片左下角与提交按钮同排，勾选时只局部替换卡片，不再整页重绘。
- 批量提案支持"只保留勾选的子项 + 逐项修改后统一提交"：新建/调整计划（`plan_create` / `plan_adjust`）可按任务勾选，批量改期（`task_batch_update`）可按任务勾选，课表导入（`event_batch`）可按课程分组勾选；每一条都能单独改日期、开始时间、时长（日程可改起止与地点），保存后随勾选一起提交。后端 `lifeos_proposal_approve` 新增 `selection` / `edits` 参数，未传时保持全选语义，审计与 `diff.applied` 记录实际执行范围。
- 提案 `diff` 补充 `title` / `goal_title` 等展示上下文；本地 Agent 与 Main Agent 链路都会把本轮生成的提案随聊天响应返回，前端直接渲染确认卡。

### 工程

- 版本号统一为 `0.3.1`，由 `lifeos/__init__.py` 单一来源提供；FastAPI、MCP Server 与健康检查共用，发布 tag 为 `v0.3.1`。
- 归档 2026-11-16 的 DeepWorks 运行时合规审查快照，保留当时的问题与修复方向，便于对照。

### 计划中

- 把命令式迁移拆成版本化 migration 文件，支持回滚。
- 为过期提案与主动关心增加后台调度，而不是依赖请求触发。
- 备份增加定时任务与恢复演练脚本。

---

## [v0.1.0-baseline] — 2026-11-16

首个 Git 基线。把 Phase 0–4 的成果、课表导入、UI 打磨与交付文档一次性纳入版本管理，作为黑客松交付与后续开发的起点。

### 初始归档内容

**核心闭环**

- 目标 → 计划版本 → 任务展开 → 完成回写进度；计划调整保留历史任务。
- 任务与日程分离：到点做一件事进 tasks，占用时间段进 events。
- 记忆系统：5 种类型、4 种来源、FTS5 检索、候选确认与版本替换。
- 提案机制：12 种提案类型，高风险操作先审后执行，审计日志记录前后状态。

**输入与 Agent**

- `intake` 自然语言归因：goal / task / event / preference / health / journal / correction / note。
- 51 个 MCP 工具，stdio JSON-RPC，Web 与 Agent 共用服务层。
- 网页对话接入 opencode 会话，保留工具调用轨迹；不可用时降级为本地规则回复。

**健康与精力**

- 9 种健康记录、日汇总、精力规则引擎（5 维加权，规则版本 `energy-rules-1.0`）。
- 14 天基线（睡眠负债、趋势）与按精力生成的任务减量/顺延提案。

**数字宠物**

- 状态由健康、任务、互动推导，追加快照保留历史。
- 6 级成长（0/100/250/450/700/1000 EXP），经验只来自真实事件且幂等。
- 6 种互动、主动关心的安静时段 / 冷却 / 去重 / 静默四道闸。
- 10 种猫 × 5 种轮廓的本地外观，外观与状态分离存储。

**课表导入**

- RapidOCR 图片/PDF 识别，grid 与 line 两种课表解析。
- 周次、单双周、地点解析；整学期展开为 `study` 日程，走 `event_batch` 提案。
- 重复批准幂等（102 条事件不翻倍）。

**界面**

- 8 个视图：today / goals / tasks / calendar / health / memory / chat / pet。
- 浅色/深色 + 5 套配色，主题只存浏览器；右下角宠物浮层。
- 响应式（≤880px 底部 dock，≥1200px 右侧锚点），支持 reduced-motion。

**工程与交付**

- 4 个 e2e 脚本共 102 条断言全部通过；MCP 冒烟脚本。
- 安全重启脚本、备份接口、演示数据 seed/reset。
- 文档：README、FEATURES、ARCHITECTURE、TESTING、DEVELOPMENT、CHANGELOG。
- 交付证据：`outputs/lifeos-home/` 截图、`outputs/lifeos-midterm/` 中期报告 HTML/PDF。

### 已知问题

- `lifeos/api.py` 中 FastAPI `version="0.3.0"` 未随仓库版本更新。
- `opencode.jsonc` 含本机绝对路径，已忽略，仅保留 `opencode.example.jsonc`。
- 单用户单机，无云同步与多端冲突合并。

---

## 历史迭代（归档前，按 Phase 编号）

### Phase 4 — 2026-11-14（UI 收尾至 11-15）

- 首页重构：问候、精力条、下一步建议、今日任务、近期日程、目标进度、待确认提案。
- 全站视觉系统：tokens、5 套配色、深色模式、卡片/按钮/表单统一。
- 双栏布局与右侧锚点导航；窄屏底部 dock。
- 宠物页与浮层共用状态接口；`pet-cat.js` / `pet-shape.js` 本地渲染。

### Phase 3 — 2026-11-12

- 新增数字宠物：`pet_profiles` / `pet_states` / `pet_growth_events` / `pet_interactions` / `pet_preferences` / `pet_behavior_events` / `pet_memories` / `pet_appearances`。
- 状态推导、成长经验、互动、主动关心、宠物上下文与反馈。
- schema v5；验收 `e2e_phase3.py` 20/20。

### Phase 2 — 2026-11-09

- 健康记录（9 类）、日汇总、精力评估与 14 天基线。
- 精力规则引擎与规划建议（只出提案，不改固定日程）。
- schema v3；验收 `e2e_phase2.py` 44 项通过。

### Phase 1 — 2026-11-05 至 2026-11-09

- 目标/计划/任务/日程/记忆/提案/审计闭环。
- 26 个 MCP 工具（后续扩展到 51）；Web App 五视图。
- 课表 OCR 与整学期导入（schema v4，`events.kind` 增加 `study`）。
- 验收 `e2e_phase1.py` 25 项通过。

### Phase 0 — 2026-11-05

- DeepWorks 平台能力调查、架构确认与技术选型。
- 报告：`docs/phase0-deepworks-capability-report.md`。

---

## 维护规则

1. 每次交付（Phase 或版本）必须更新本文件，写清 Added / Changed / Fixed / Known Issues。
2. 影响数据库结构的变更必须同时递增 `SCHEMA_VERSION` 并补充迁移说明。
3. 验收断言数量变化要同步更新 `docs/TESTING.md` 与 README。
4. 高风险能力上线前，必须在 CHANGELOG 标注其提案类型与回滚方式。
