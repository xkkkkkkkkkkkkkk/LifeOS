# Phase 3 交付报告：数字宠物

> 版本：0.3.0 · 数据库 schema v5 · 验收脚本 `scripts/e2e_phase3.py`（20/20 通过）

## 1. 交付范围

Phase 3 在原有 Phase 1（目标/任务/日程/记忆/提案）与 Phase 2（健康/精力）之上，新增一个**由真实生活数据驱动的数字宠物**。宠物不是独立玩具：它的状态读取健康记录与任务完成情况，成长来自真实完成事件，互动写入独立历史，主动关心受冷却、去重、安静时段和用户偏好约束。

本阶段实际完成：

- 宠物身份：名字、物种、四种性格（温柔/活泼/沉稳/傲娇）、颜色、创建时间、陪伴天数。
- 宠物状态：`happiness`、`energy`、`fatigue`、`affection`、`experience`、`growth_level`、`current_mood`、`last_interaction_at`。
- 状态历史：追加式快照，任意时刻可回看，不覆盖旧状态。
- 成长系统：Lv.1–Lv.6（及以上可继续扩展），经验只来自真实事件，同一事件幂等。
- 互动系统：摸摸、聊天、陪玩、投喂、一起休息、安慰，各有固定状态效果与性格化回复。
- 主动陪伴：基于低精力、睡眠不足、任务完成、久未互动生成关心建议，支持接受/拒绝/静音。
- 宠物记忆：第一次见面、被安慰、等级里程碑、提醒偏好等，和用户个人记忆分表存放。
- Web 页面：`#/pet`，没有宠物时展示创建表单，有宠物时展示状态、互动、成长、最近互动和相处设置。
- MCP：14 个 `lifeos_pet_*` 工具，接入 Main Agent 提示词。
- 迁移：schema v4 → v5，仅新增表，不改旧表；真实库 `data/lifeos.db` 已就地建表，未自动创建宠物。

## 2. 新增数据库结构

全部新表使用 `CREATE TABLE IF NOT EXISTS`，随 `init_db()` 自动创建：

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `pet_profiles` | 宠物身份 | `user_id` 外键；同一用户仅一个 `active` 宠物（部分唯一索引）；`(user_id, name)` 唯一 |
| `pet_states` | 状态快照（追加） | `pet_id` 外键；数值 0–100；最新 `recorded_at` 即当前状态 |
| `pet_growth_events` | 成长事件 | `UNIQUE(pet_id, source_key)`，从数据库层阻止重复给经验 |
| `pet_interactions` | 互动历史 | 类型/渠道 CHECK；记录状态增量、回复、获得经验 |
| `pet_preferences` | 相处偏好 | `(pet_id, key)` 唯一；支持静音到期时间 |
| `pet_behavior_events` | 提醒行为日志 | 记录展示/接受/拒绝/去重/冷却，用于防打扰 |
| `pet_memories` | 宠物记忆 | `(pet_id, key)` 唯一；kind 限定 bond/care/habit/milestone/preference |

设计说明：

- **状态不覆盖**：`pet_states` 只插入不更新，历史天然保留，也方便调试“为什么它今天这个情绪”。
- **经验防重**：`source_key` 由服务端生成，例如 `task:t_xxx`、`goal:g_xxx:50`、`interaction:pi_xxx`。
- **宠物记忆独立**：现有 `memories.type` 的 CHECK 不含宠物语义，因此新建 `pet_memories`，避免污染个人长期记忆。

## 3. 新增 MCP Tools（14 个）

| 工具 | 说明 |
| --- | --- |
| `lifeos_pet_create` | 创建宠物；已存在时幂等返回 |
| `lifeos_pet_get` | 身份 + 当前状态 + 成长 + 陪伴统计 |
| `lifeos_pet_update` | 改名/物种/性格/颜色；不能改状态或经验 |
| `lifeos_pet_state_get` | 当前状态与推导来源 |
| `lifeos_pet_state_update` | **只重算**，不接受任何数值字段 |
| `lifeos_pet_state_history` | 状态快照历史 |
| `lifeos_pet_gain_experience` | 按真实事件授予经验；服务端规则决定数值 |
| `lifeos_pet_growth_get` | 等级、经验、下一级进度、事件统计 |
| `lifeos_pet_growth_history` | 成长事件历史 |
| `lifeos_pet_interact` | 六种互动，返回宠物回复与状态增量 |
| `lifeos_pet_interaction_history` | 互动历史 |
| `lifeos_pet_context_retrieve` | 宠物 + 健康 + 任务 + 目标 + 记忆 + 关心建议 |
| `lifeos_pet_suggest_interaction` | 生成主动关心；遵守冷却/去重/安静时段/静音 |
| `lifeos_pet_record_feedback` | 接受 / 先不要 / 静音，并写入偏好与宠物记忆 |

工具层硬约束：

- `state_update` 的 schema 只有 `pet_id`、`reason`、`force`；即使调用方额外传 `happiness` 也会被忽略。
- `gain_experience` 即使收到 `xp`/`amount` 也不会采用，经验值来自 `XP_RULES`。
- `source_type` 限定 `task/goal/interaction/health/system`，服务端还会校验事件类型。

## 4. 状态更新规则

状态由四类真实数据推导，再做惯性混合，避免数值跳变：

```
目标心情 = 基础 64 + 精力分档(±) + 今日完成任务×4(≤12) + 今日互动×3(≤12)
           + 亲密度×0.1(≤6) + 6 小时内互动(+4)
目标疲劳 = 基础 38 + 低精力惩罚 + 睡眠缺口×8 + 高学习负荷 + 运动 + 陪玩 - 休息
目标精力 = 基础 60 + (精力分-60)×0.25 + (睡眠-7)×3.5 + 适度运动 - 陪玩
新状态   = 旧状态×0.55 + 目标状态×0.45
```

- 上下限：心情 35–96、精力 35–95、疲劳 5–85；亲密度只增不减。
- 情绪：`sleepy`（疲劳/睡眠不足）、`worried`（低精力且今天没有互动）、`proud`（今天完成任务）、`happy`（高心情 + 高亲密）、`missing`（超过 20 小时没互动）、`calm`。
- 触发时机：
  - 健康记录保存并评估后（仅今天）自动刷新；
  - 任务完成、目标阶段完成后刷新；
  - 用户/Agent 显式调用 `state_update`；
  - 互动直接在当前状态上加减，健康趋势由上面的刷新统一收敛。
- 休息不会扣经验，也不会被描述成“偷懒”；低精力时主动建议 rest 而不是 play。

## 5. 成长机制

| 事件 | 经验 | source_key |
| --- | --- | --- |
| 完成任务 | 12 | `task:{task_id}` |
| 目标阶段（25/50/75/100%） | 20 | `goal:{goal_id}:{milestone}` |
| 用户主动互动 | 2（每天最多 5 次给经验） | `interaction:{interaction_id}` |
| 照护事件 | 3 | 内部保留 |
| 系统里程碑 | 25 | 内部保留 |

等级阈值：0 / 100 / 250 / 450 / 700 / 1000；Lv.6 之后每 400 经验继续升级。等级称号：初识的小伙伴 → 熟悉的朋友 → 默契的伙伴 → 可靠的搭档 → 重要的家人 → 长久陪伴者。

- 同一 `source_key` 唯一，重复上报返回 `granted=false`。
- 等级提升会写入宠物记忆（`milestone`），可被 `pet_context_retrieve` 读到。
- `growth_get` 和 `context_retrieve` 会调用 `reconcile(7)`，补记从其他入口完成、但未经过钩子的任务/目标。

## 6. 与现有模块的集成

| 模块 | 集成点 |
| --- | --- |
| 健康 | `health.assess()` 在写入评估后调用 `pet.refresh_state(reason="health_update")`，只刷新今天 |
| 任务 | `services.task_complete()` 调用 `pet.sync_task_completion()`，失败不影响主流程 |
| 目标 | `services._recalc_goal_progress()` 调用 `pet.sync_goal_progress()`，每次只授予跨越的最高里程碑 |
| 上下文 | `services.context_retrieve()` 增加轻量 `pet` 快照；Agent 需要细节时再调 `lifeos_pet_context_retrieve` |
| Agent | `.opencode/agents/lifeos.md` 新增“数字宠物”章节：创建、互动、经验、防打扰、不得编造状态 |
| Web | 新增「宠物」导航与 `#/pet` 页面；`/api/overview` 返回宠物快照 |

API 新增：`GET/POST/PATCH /api/pet`、`GET /api/pet/state`、`POST /api/pet/state/refresh`、`GET /api/pet/state/history`、`POST /api/pet/interact`、`GET /api/pet/interactions`、`GET /api/pet/growth`、`GET /api/pet/growth/history`、`GET /api/pet/suggest`、`POST /api/pet/feedback`、`GET/PATCH /api/pet/preferences`、`GET /api/pet/memories`。

## 7. 防打扰与边界

- 冷却：默认 90 分钟；硬间隔不少于 45 分钟。
- 去重：`trigger_key = kind:YYYY-MM-DD`，同类提醒每天最多一次；“展示过/被拒绝”都算已出现。
- 安静时段：默认 23:00–07:00。
- 关闭：`proactive_enabled=false` 时完全停止主动建议；`allow_health_care`、`allow_task_celebrate` 可分类关闭。
- 拒绝：`dismissed` 静音 48 小时，`muted` 静音 7 天；写 `pet_behavior_events` 与宠物记忆。
- 不制造焦虑：不因未完成任务、休息、疲劳、生病扣经验；不用“它失望了”施压；傲娇型也不攻击用户。

## 8. 真实运行示例

### 8.1 验收脚本（独立 SQLite 文件）

```powershell
$env:PYTHONUTF8="1"; $env:PYTHONIOENCODING="utf-8"
python scripts/e2e_phase3.py
```

实际结果（2026-11-12）：

```
[PASS] 创建宠物并设置名字/性格 :: 小井 / 温柔型
[PASS] Health 保存并计算精力 :: 精力 28.3 / 比较疲惫
[PASS] Pet State 更新到低精力状态 :: 疲劳 53.7 / 情绪 困倦
[PASS] 休息降低疲劳且不扣经验 :: fatigue_delta=-8.0, xp=2
[PASS] 主动关心基于健康数据 :: 今天的精力只有 29 分。要不要一起休息十分钟？
[PASS] 完成任务与目标阶段获得经验 :: XP=34, tasks=1, goals=1
[PASS] 同一完成事件不重复给经验 :: granted=False
[PASS] 模型无法指定经验数值 :: xp=25
[PASS] 拒绝后 48 小时静默 :: muted_until=2026-11-14T17:39:42
[PASS] 新会话保留身份/状态/互动历史 :: {"name":"小井","level":1,"xp":59,"interactions":1}
Phase 3 验收：20/20 通过
```

### 8.2 页面动线

1. `python launch.py` → <http://127.0.0.1:8848>。
2. 打开「宠物」→ 输入名字、选性格 → 创建。
3. 在「健康」记录「睡了 5 小时 / 精力 2 分」→ 回到宠物，状态变为困倦、疲劳上升。
4. 点「一起休息」→ 宠物回复“那就一起歇一会儿”，疲劳下降，获得 2 经验。
5. 完成一个任务 → 成长页出现 +12 经验；目标到 25% 时再 +20。
6. 点「刷新状态」「先不用」→ 分别触发重算与 48 小时静默。
7. 刷新页面或新开会话 → 名字、等级、状态、互动历史仍在。

### 8.3 当前真实库

- `data/lifeos.db` 已迁移到 schema v5，7 张 `pet_*` 表已创建。
- 未自动创建宠物：首次打开「宠物」页会走创建流程，避免替用户决定名字和性格。
- 原有 4 个目标、19 个任务及健康数据未改动。

## 9. 未实现 / 已知限制

- 宠物是文本 + CSS 形象，**没有**立绘、动画、音效或美术资源。
- 主动陪伴只在 LifeOS 页面内展示，**没有**系统通知、手机推送、邮件或微信。
- 状态推导是确定性规则，不是机器学习；不建模疾病、体重、经期等敏感健康维度。
- 仅支持单用户单宠物；不支持领养多只、宠物之间互动或社交。
- 宠物记忆只记录关系与偏好，不复制用户完整个人记忆，也不做“人格模拟”。
- 回复模板按性格固定；Agent 可以转述，但不会让模型自由生成宠物数值或成长。
- 经验规则目前写死在 `XP_RULES`，尚未提供界面可配置项。
- 没有跨设备同步；数据仍只在本机 SQLite。

## 10. 验收对应表

| 要求 | 实现 | 验收 |
| --- | --- | --- |
| 宠物身份/名字/性格 | `pet_profiles` + 创建表单 | e2e 第 1 项 |
| 状态字段完整 | `pet_states` 8 个字段 | e2e 第 2–4 项 |
| 状态来自真实数据 | 健康/任务/互动上下文推导 | e2e 第 2–5 项 |
| 成长不可重复 | `UNIQUE(pet_id, source_key)` | e2e 第 8–9 项 |
| 成长历史 | `pet_growth_events` + 查询接口 | e2e 第 8 项 |
| 宠物记忆独立 | `pet_memories` | e2e 第 11 项 |
| 主动陪伴防打扰 | 冷却/去重/安静时段/静音 | e2e 第 6、10 项 |
| 14 个 MCP 工具 | `mcp_server.TOOLS` | 工具清单 51 个（含 14 个 pet） |
| 新会话保留 | 子进程重启读取 | e2e 第 12 项 |
| 不惩罚休息 | rest 只降疲劳、照常给经验 | e2e 第 5 项 |
