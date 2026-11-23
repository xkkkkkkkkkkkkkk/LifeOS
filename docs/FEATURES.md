# LifeOS 功能清单

> 对应版本 `v0.1.0-baseline` / schema v7。每条功能都标注了入口（HTTP API 或 MCP 工具）和已知边界。

---

## 1. 输入归因：先把话分类，再决定写不写库

**入口**：`POST /api/intake`、MCP `lifeos_input_record`

把一句话归入 8 种类型，而不是默认"要建任务"：

| 类型 | 例子 | 处置 |
| --- | --- | --- |
| `goal` | "我想三个月把英语口语练起来" | 建目标 + 生成计划，高风险 → 提案 |
| `task` | "明天下午三点交报告" | 直接写任务 |
| `event` | "周五晚上七点和同学聚餐" | 直接写日程 |
| `preference` | "我早上状态更好" | 写偏好/记忆 |
| `health` | "昨晚睡了 6 小时" | 写健康记录并触发精力重算 |
| `journal` | "今天有点累，但 experiment 跑通了" | 记日记式记忆 |
| `correction` | "你识别错了""删掉刚才那条" | **不落库**，把澄清问题原样返回 |
| `note` | "记一下，下周可能下雨" | 只记下，不建安排 |

- 没有明确动作或时间的话（"我明天早上想吃麦当劳"）先当闲聊，用户补一句"帮我记一下"才落库。
- 返回 `needs_clarification` 时，Agent 必须把问题问回去，不能自行改数据或另建任务。
- 分类不依赖模型：`intake.py` 用规则 + 关键词 + 时间表达式解析，模型只负责把结果说人话。

---

## 2. 长期目标与计划版本

**入口**：`/api/goals`、`/api/goals/{id}/adjust`；MCP `goal_create` `goal_list` `goal_get` `goal_update` `plan_adjust`

- 目标字段：标题、类别、优先级、目标日期、成功标准、状态、进度。
- 建目标时生成 **计划（plans）**：每日/每周节奏、单次时长、总天数；再展开成具体任务。
- 调整节奏（如考试周把每天 20 分钟降为 5 分钟）会生成新计划版本，旧计划 `superseded`；**已完成任务保持 done，历史不重写**。
- 目标进度由任务完成数实时回写，不手工填百分比。
- 新建目标、改目标、改计划节奏都属于高风险 → 只出提案。

边界：暂不支持目标之间的依赖关系；单个目标只保留一条生效计划。

---

## 3. 任务

**入口**：`/api/tasks`、`PATCH /api/tasks/{id}`、`POST /api/tasks/{id}/complete`；MCP `task_create` `task_list` `task_get` `task_update` `task_complete` `task_batch_reschedule`

- 状态：`todo / doing / done / skipped / cancelled`；带 `scheduled_date`、`start_time`、`duration_min`、`min_duration_min`（最低可接受版本）、`deadline_at`、优先级、所属目标。
- 完成会：写 `completed_at` → 回写目标进度 → 给宠物加经验（`task:<id>`，幂等）。
- 单条改标题、描述直接生效；改日期/截止时间降级为提案（`task_reschedule`）。
- 批量改期只生成一条 `task_batch_update` 提案，批准时逐条校验版本。

边界：没有子任务和重复任务模板（每日计划由 plan 展开，不是 recurrence 规则）。

---

## 4. 日程

**入口**：`/api/events`、`PATCH /api/events/{id}`、`POST /api/events/{id}/cancel`；MCP `event_create` `event_list` `event_update` `event_cancel`

- 类型 `kind`：`exam / meeting / personal / health / social / work / travel / study / other`；课程统一记为 `study`。
- 记录开始、结束、地点、影响级别（`low / medium / high`）。
- 新建与改时间直接写入；**取消重要日程只出提案**。
- 与任务分开：占一个时间段的事进 events，到点要做的一件事进 tasks。
- 冲突检测：同一时间段重叠会提示，但不强制阻断。

---

## 5. 记忆

**入口**：`/api/memories`、`GET /api/memories/search`、`POST /api/memories/{id}/confirm|reject`；MCP `memory_search` `memory_create` `memory_list`

- 类型：`semantic`（事实）/ `episodic`（经历）/ `procedural`（习惯做法）/ `profile`（画像）/ `task`（任务相关）。
- 检索：SQLite **FTS5**（`memory_fts`）+ 关键词 + 置信度 + 新近度打分。
- 来源 `source_type`：`user_explicit / agent_inferred / user_correction / system`；推断类默认 `candidate`，用户确认后才 `confirmed`。
- 敏感内容（健康、情绪）以 `candidate` 写入，等用户确认。
- 支持 `supersedes_id` 做版本替换，不物理删除。

边界：不做向量检索；跨语言同义改写依赖关键词。

---

## 6. 提案与审计：高风险操作必须过闸

**入口**：`/api/proposals`、`POST /api/proposals/{id}/approve|reject|modify`；MCP `proposal_list` `proposal_approve` `proposal_reject`

三档风险：

| 档位 | 操作 | 行为 |
| --- | --- | --- |
| 低 | 建任务/日程/记忆/偏好、完成日常任务 | 直接写 |
| 中 | 改期、改截止、取消普通日程 | 直接写 + 审计 |
| 高 | 新建长期目标、改目标、批量改期、取消重要日程、删数据、整学期导课 | **只生成提案**，用户批准后执行 |

- 提案保存 `kind`、`payload`、`before_state`、影响范围、过期时间、版本号。
- 确认卡直接展示"具体会写入什么"：目标周期与策略、任务清单预览、字段级前后对比（现在 / 批准后）、课程逐条清单；不再只给同意/拒绝两个按钮。
- 对话里的每张提案卡可直接"同意并执行 / 先不要"，也可打开"查看完整详情"看建议依据、有效期与原始数据；处理后卡片变成已批准/已拒绝状态，避免重复点击。
- 批量提案（新建计划、计划调整、批量改期、课表导入）默认全选，但可以逐条取消勾选，只提交要保留的那几项；课表导入按课程分组勾选。每一行从左到右就是"勾选保留 / 具体内容（时间·地点·时长）/ 改"，点"改"可单独调整日期、开始时间、时长（日程为起止时间与地点），保存后随勾选一起提交，未勾选的内容不会落库；"全选 / 已选 N/M / 反选"放在卡片左下角。
- 批准在事务内执行：校验版本 → 按勾选结果裁剪 payload 并合并逐项修改 → 应用 → 写 `execution_logs`（含前后状态）；同一提案只执行一次，重复批准/拒绝返回 400。执行摘要会写明"按你的勾选执行 2/5 项"，`diff.applied` 保留实际执行范围，便于回溯。
- 拒绝会记录 `feedback` 与原因，供后续规则学习（当前只做统计，不做自动调参）。
- 所有 MCP/HTTP 写操作都会进 `execution_logs`，`GET /api/logs` 与 `lifeos_audit_recent` 可查。

---

## 7. 健康与精力

**入口**：`/api/health/*`、`/api/health/checkin`、`/api/health/planning`；MCP `health_record_*` `energy_*` `health_context_retrieve` `health_planning_suggest`

### 7.1 原始记录

`record_type`：`sleep`（小时）/ `energy`（1–5）/ `mood` / `exercise`（分钟）/ `diet` / `symptom` / `water`（毫升）/ `screen`（分钟）/ `study_load`（分钟）。支持同一天多条、修改与软删除。

### 7.2 精力评分（0–100）

规则版本 `energy-rules-1.0`，五个维度加权，缺失维度不补零而是重归一化并降低 `confidence`：

| 维度 | 权重 | 来源 |
| --- | --- | --- |
| 睡眠 | 0.42 | 时长分段锚点（7.5–8h 最高）+ 质量 ±14 |
| 主观精力 | 0.26 | 1–5 映射到 8–94 |
| 负荷 | 0.14 | 学习时长 + 屏幕时长扣分 |
| 心情 | 0.10 | 中英文情绪词表 |
| 活动 | 0.08 | 运动分钟数 |

等级：`energetic ≥80` / `good ≥60` / `fair ≥40` / `low ≥20` / `exhausted <20`。评估结果写 `energy_assessments`，包含维度分、影响因素、建议、免责声明。

### 7.3 基线与规划建议

- `energy_baseline`：平均分、平均睡眠、睡眠负债、趋势；**没有记录的日子不计入正常值**。
- `health_planning_suggest`：按今日精力给出任务减量/顺延建议；`apply=true` 也只生成提案，固定日程（会议/课程）不被改动。
- 定位：生活节奏参考，不做医学诊断、不预测疾病、不评价"应该睡多久"。

---

## 8. 数字宠物

**入口**：`/api/pet/*`；MCP `pet_*` 共 15 个工具

### 8.1 身份与外观

- 创建时只问两件事：名字、性格（`gentle` 温柔 / `lively` 活泼 / `calm` 沉稳 / `tsundere` 傲娇）。
- 外观：10 种猫（black/white/orange/calico/cow/tortoiseshell/tabby/blue/ragdoll/siamese）、5 种轮廓（random/circle/pebble/buddy/star）、身体色；外观生成器版本 `v2`，算法升级后前端自动重绘。
- 页面右下角常驻浮层，可开关；宠物形象为本地 SVG/Canvas，无外部资源。

### 8.2 状态推导

`happiness / energy / fatigue / affection / mood` 只由健康记录、任务完成、最近互动推导，写 `pet_states` 快照。

- 模型**不能**直接设置任何状态数值；`pet_state_update` 只接受 `reason`，服务端重算。
- 睡眠不足/任务积压会降低精力、提高疲劳；完成与互动提升亲密。
- 用户说累时只建议 `rest`，不推 `play`；休息不扣任何数值。

### 8.3 成长

| 事件 | 经验 |
| --- | --- |
| 完成任务 `task_completed` | 12 |
| 目标里程碑 `goal_milestone` | 20 |
| 互动 `interaction` | 2（每天最多 5 次计经验） |
| 健康关怀 `care` | 3 |
| 系统里程碑 `milestone` | 25 |

等级阈值 `0 / 100 / 250 / 450 / 700 / 1000`，共 6 级：初识的小伙伴 → 熟悉的朋友 → 默契的伙伴 → 可靠的搭档 → 重要的家人 → 长久陪伴者。同一 `source_key` 只给一次经验，模型不能自报数值。

### 8.4 互动与主动关心

- 互动类型：`pet` 摸摸 / `talk` 聊天 / `play` 陪玩 / `feed` 投喂 / `rest` 一起休息 / `comfort` 安慰，各类型对状态的影响不同。
- 主动关心受四道闸：安静时段（默认 23:00–07:00）、冷却（默认 90 分钟）、去重、用户偏好（`accepted / dismissed / muted`）。
- `dismissed` 静默 48 小时，`muted` 静默 7 天；拒绝后不得换说法绕过。
- 宠物记忆独立于用户记忆，不复制、不在无关话题提起。

---

## 9. 课表识别与导入

**入口**：`POST /api/ocr/parse`、`POST /api/chat/image`、`POST /api/timetable/import`；MCP `ocr_extract` `timetable_import`

1. **识别**：RapidOCR（PP-OCRv4，CPU）支持 png/jpg/webp/bmp/gif/pdf；PDF 取前 3 页栅格化。
2. **解析**（`timetable.py`）：
   - `grid` 模式：表头星期 + 左侧节次（"第1-2节 / 08:00-09:40"），同一单元格按 y 合并课程名/地点/周次/教师。
   - `line` 模式：每行一条"周三 第3-4节 课程名 教三301 1-16周"。
   - 周次支持 `1-16周`、`3-16周`、单双周；地点支持 `教三301` / `一楼201` / `实验楼305` / `操场`。
3. **回显确认**：必须先按「周一 08:30-11:20 课程名 @ 地点（1-16周）」逐条列出，问用户地点/时间是否正确。
4. **展开**：`term_start`（第一周周一）优先用工具返回的 `term.start`；按周次 + 单双周生成整学期 `kind=study` 日程。
5. **写入**：整学期导入是高风险 → `event_batch` 提案；批准时按 `title + start_at` 去重；同一提案重复批准会被拒绝，事件不会翻倍。

边界：手写体、合并单元格错位、非标准节次表可能解析失败；失败时返回 OCR 原文供人工核对。

---

## 10. 对话与 Agent

**入口**：`POST /api/chat`、`POST /api/chat/image`、`GET /api/chat/history`、`GET /api/agent/status`；MCP 全部 49 工具（审批工具已移除）

- `agent_bridge.py` 把 Web 对话接到 opencode 会话，保留工具调用轨迹并在页面上展示"它做了什么"。
- `agent_local.py` 是本地降级：没有可用 Agent 时用规则 + 模板回答，保证离线可用。
- Agent 人设 `.opencode/agents/lifeos.md`：只允许 `lifeos*` 工具，禁止编辑文件、执行 shell、访问网络。
- 回答要求：只依据工具返回值；没数据就说没有；提案未批准不得声称已完成。

---

## 11. 界面

- 8 个路由：`#/today` `#/goals` `#/tasks` `#/calendar` `#/health` `#/memory` `#/chat` `#/pet`。
- 技术栈：原生 ES Modules + 手写 CSS，无框架、无构建、无 CDN。
- 主题：浅色/深色 + 5 套配色（mist 雾蓝 / sage 鼠尾草 / rose 藕粉 / oat 燕麦 / lilac 丁香），存 `localStorage`，不写库。
- 响应式：≤880px 收成底部 dock；≥1200px 出现右侧锚点导航。
- 可访问性：`prefers-reduced-motion` 下关闭位移与动画；键盘可达的导航与按钮。

---

## 12. 系统能力

| 能力 | 入口 | 说明 |
| --- | --- | --- |
| 今日总览 | `GET /api/overview`、`GET /api/context` | 聚合用户称呼、目标、任务、日程、提案、精力，一次请求渲染首页 |
| 用户称呼 | `GET /api/user`、`POST /api/user/register`、`PATCH /api/user` | 首次启动填写、设置页可改；写入 `users.display_name`，Agent 用 `context.user.name` 称呼 |
| 每日检查 | `POST /api/daily-check`、`lifeos_daily_check` | 过期提案、冲突、逾期任务、停滞目标 → 建议 |
| 主动建议 | `GET /api/suggestions`、`lifeos_suggestion_list` | 带冷却与忽略状态 |
| 审计日志 | `GET /api/logs`、`lifeos_audit_recent` | 操作、前后状态、时间 |
| 备份 | `POST /api/backup` | 复制 SQLite 到 `data/backups/` |
| 演示数据 | `POST /api/demo/seed`、`POST /api/demo/reset`、`scripts/reset_demo.py` | 首次启动自动 seed，可一键重建 |
| 健康检查 | `GET /api/health` | 进程与数据库可用性 |

---

## 已知边界

1. 单用户单机，无账号、无云同步、无多端冲突合并。
2. 记忆检索是 FTS5 + 规则打分，不是向量检索。
3. 课表解析覆盖常见中英文课表，手写与复杂合并单元格仍需人工核对。
4. 精力规则是固定权重表，尚未按个人历史做校准。
5. 备份需手动触发，没有定时任务与异地副本。
6. Agent 对话依赖本机 opencode；不可用时自动降级为规则回复，能力有限。
