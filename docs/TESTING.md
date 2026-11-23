# 测试与验收

> 当前口径：6 个 e2e 脚本共 **124 条断言全部通过**（28 + 44 + 23 + 13 + 10 + 6）。除浏览器脚本外均使用独立临时数据库，不污染 `data/lifeos.db`。

---

## 1. 测试分层

| 层级 | 工具 | 覆盖 | 是否入库 |
| --- | --- | --- | --- |
| 服务层 e2e | `scripts/e2e_*.py` | 业务规则、事务、提案、一次性审批、MCP 工具注册 | 是 |
| 协议冒烟 | `scripts/smoke_mcp.py` | MCP 握手、工具清单、真实调用 | 是 |
| 手工 UI 冒烟 | 浏览器 | 8 个视图、对话发图、提案批准、主题与响应式 | 否（清单见 §6） |
| 旧库升级 | 手工 | `SCHEMA_VERSION` 迁移 | 否 |

脚本直接调用 `lifeos.services` / `lifeos.pet` / `lifeos.health` 等模块，**不经过 HTTP**；因此它们验证的是业务正确性，页面交互由手工冒烟补足。

---

## 2. 运行方式

```powershell
$env:PYTHONUTF8="1"; $env:PYTHONIOENCODING="utf-8"

python scripts/e2e_phase1.py      # 28 PASS
python scripts/e2e_phase2.py      # 44 PASS
python scripts/e2e_phase3.py      # 23 PASS
python scripts/e2e_timetable.py   # 13 PASS
python scripts/e2e_approval_security.py  # 10 PASS 审批权限后端 E2E
python scripts/e2e_approval_ui.py        # 6 PASS 真实浏览器审批交互
python scripts/smoke_mcp.py       # MCP 握手 + 工具清单 + 调用
```

退出码非 0 表示有断言失败；每个脚本会打印 `PASS/FAIL` 明细与使用的临时库路径。

数据隔离方式：

| 脚本 | 临时库 |
| --- | --- |
| `e2e_phase1.py` | `%TEMP%\lifeos-e2e.db` |
| `e2e_phase2.py` | `%TEMP%\lifeos-e2e-phase2.db` |
| `e2e_phase3.py` | `.deepworks/tmp/e2e_phase3.db`（已忽略） |
| `e2e_timetable.py` | 系统临时目录下的独立目录 |

需要指定其他位置时设置 `LIFEOS_DB_PATH` 与 `LIFEOS_DATA_DIR`。

---

## 3. 断言明细

### 3.1 `e2e_phase1.py` — 28 条

| 分组 | 验证点 |
| --- | --- |
| S1 目标闭环 | 建目标生成 `plan_create` 提案；批准前无目标；提案含 30 条任务；批准后 30 条任务、计划 v1、默认 20 分钟、08:00 开始；重复批准被拒绝且数据不变 |
| S2 计划调整 | 调整生成提案；批准后计划 v2、新任务 5 分钟；旧任务 `cancelled` 而非删除；已完成历史不被改写 |
| S3 跨会话记忆 | 新上下文只有唯一活跃目标；记忆能检索到计划版本信息 |
| S4 部分提交 | `selection` 只落库勾选的任务（5 条里保留 2 条）；`edits` 的时长/开始时间随提交生效；摘要写明"2/5 项" |
| 权限 | 高风险输入自动转提案；审计日志记录 `lifeos_proposal_apply`；前后状态可追溯 |
| 归因 | "我早上效率更高"被识别为 `preference` 而不是任务 |

### 3.2 `e2e_phase2.py` — 44 条

| 分组 | 验证点 |
| --- | --- |
| 记录 | 健康语句识别为 `health`；睡眠 5h、精力 2、心情原话均正确落库；同一事实重复输入不重复记录；日汇总睡眠合计正确 |
| 评分 | 5h 睡眠 + 精力 2 → 20–39 分、等级"比较疲劳"；置信度 ≥0.5；只暴露有数据的维度（3–5 个）；有建议与免责声明；规则版本可追溯；同日重复评估分数一致 |
| 基线 | 7 天有数据 → `days_with_data=7`；均分与平均睡眠非空；上下文包含评估、汇总、14 天基线、原始记录 |
| 规划建议 | 低精力预览含"疲劳"、至少 2 项调整、不写提案、不改任务；`apply=true` 生成 `task_batch_update` 提案；批准前任务不动，批准后顺延、未删除；固定日程数量不变 |
| 边界 | 删除记录后汇总为空；无数据时返回 `insufficient_data` 且不编分数；`daily_check` 包含 health 与 `low_energy` 建议 |
| 工具面 | MCP 工具数 ≥37，其中健康相关恰好 9 个 |

### 3.3 `e2e_phase3.py` — 23 条

| 分组 | 验证点 |
| --- | --- |
| 隔离 | 使用独立临时库 |
| 创建 | 创建宠物、名字/性格正确、初始 Lv.1 |
| 状态 | 健康记录拉低精力；宠物状态随之变为低精力；快照记录来源；`state_update` 不接受模型给的数值；疲劳时 `rest` 可用且不扣分 |
| 主动关心 | 低精力时给出建议、同键去重、拒绝后进入静默 |
| 成长 | 完成任务写入进度；任务 + 目标里程碑经验正确（34）；成长记录可按时间查询；同一事件重复授予被拒；模型自报 `xp` 被忽略（仍按规则 25） |
| 上下文 | 宠物上下文可被 Agent 使用；跨进程调用正常；新会话可读状态与互动历史 |
| 提案展示 | 任务改期提案 `diff` 带 `title`/`goal_title`；取消日程提案 `diff.before` 带 `end_at`/`location`；目标修改提案 `diff` 带 `title`（前端确认卡据此说清"会写入什么"） |

### 3.4 `e2e_timetable.py` — 13 条

| 分组 | 验证点 |
| --- | --- |
| OCR | 识别文本块 ≥20，返回引擎名 |
| 解析 | grid 模式；7 条课程安排 / 6 门课；教师名不混进课程名；三个地点正确；周次 3–16 正确 |
| 展开 | 事件数等于周次展开数；首条不早于学期起点 |
| 提案 | 生成 `event_batch` 且 `pending`；批准后事件数正确；摘要含"日程"；重复批准被拒绝（102 → 102） |

### 3.5 `e2e_approval_security.py` — 10 项

| 分组 | 验证点 |
| --- | --- |
| 提案创建 | Agent 通过 MCP 创建 `plan_create` 测试提案，状态 `pending` |
| 工具面 | `tools/list` 不再含 `lifeos_proposal_approve` / `lifeos_proposal_reject`；`initialize` 不再指导 Agent 调审批；调用已移除工具返回 JSON-RPC 错误，提案仍 `pending` |
| 用户批准 | 带 HttpOnly Cookie + 同源 Origin + `X-LifeOS-CSRF` + `confirm=true` 批准成功，状态 `applied` |
| 用户拒绝 | 同一套凭证拒绝成功，状态 `rejected` |
| 重复审批 | 重复拒绝、重复批准均 400，状态与数据不变 |
| HTTP 绕过 | 裸 POST、缺 Origin、缺 confirm 均 403，提案仍 `pending` |
| 过期 | `expires_at` 已过的提案批准返回 400，状态落 `expired`，再试仍 400 |
| 前端契约 | `app.js` 包含 `/api/approval/session`、`X-LifeOS-CSRF`、`intent: approve/reject` |
| 审计 | 成功与未授权尝试都写 `execution_logs`（`success` / `failed`） |

### 3.6 `e2e_approval_ui.py` — 6 项

| 分组 | 验证点 |
| --- | --- |
| 页面 | headless Chrome 加载测试服务，无 JS 异常 |
| 渲染 | 待审批提案卡片与批准/拒绝按钮存在 |
| 批准 | 真实点击批准按钮，确认框自动接受，提案变 `applied` |
| 拒绝 | 真实点击拒绝按钮，提案变 `rejected` |
| 证据 | 截图输出到 `outputs/lifeos-approval-security/` |

### 3.7 `smoke_mcp.py`

- 启动 `lifeos/mcp_server.py` 子进程，完成 `initialize`。
- `tools/list` 返回 49 个工具，名称无重复；不含 `lifeos_proposal_approve` / `lifeos_proposal_reject`。
- 发起一次真实 `tools/call`，校验 `content` + `structuredContent` 结构。

---

## 4. 断言口径说明

- README 与本文的 **124** 是"脚本打印的 PASS 行数"之和：28 + 44 + 23 + 13 + 10 + 6。
- Phase 1/2 报告中的历史数字（26 / 24 等）是当时版本的口径，归档后以实测为准；旧报告保留不改写。
- `e2e_phase2` 对工具数只断言 `>= 37`（Phase 2 时点数），Phase 3 扩展到 49 后仍成立；精确工具数由 `smoke_mcp.py` 保证。

---

## 5. 修改代码后的最小验证

| 改动 | 必跑 |
| --- | --- |
| `energy.py` / `health.py` | `e2e_phase2.py` |
| `pet.py` | `e2e_phase3.py` |
| `timetable.py` / `ocr.py` | `e2e_timetable.py` |
| `services.py` / `intake.py` / `schema.sql` | 全部 4 个 |
| `mcp_server.py` | `smoke_mcp.py` + 全部 4 个 + `e2e_approval_security.py` |
| `api.py` / 审批权限 | `e2e_approval_security.py` + `e2e_approval_ui.py` |
| `web/*` | 手工冒烟 §6 |

---

## 6. 手工 UI 冒烟清单

启动 `python launch.py`，浏览器打开 <http://127.0.0.1:8848>：

1. **今日**：问候语、精力条、下一步建议、今日任务、近期日程、目标进度、待确认提案均渲染；无控制台报错。
2. **目标**：新建/查看目标，进度与任务数一致；调整节奏后出现待审批提案。
3. **任务**：完成一条任务 → 进度回写；改期 → 出现提案（不是直接改）。
4. **日程**：周视图有课程与会议；取消重要日程 → 提案。
5. **健康**：记录睡眠/精力 → 精力分与维度刷新；基线只统计有记录的天。
6. **记忆**：搜索命中；候选记忆可确认/拒绝。
7. **对话**：发一条自然语言 → 有回复与工具轨迹；粘贴课表截图 → 先回显课程清单，再出现导入确认卡。
8. **宠物**：状态、成长、互动历史正常；低精力时建议"一起休息"；浮层与宠物页数值一致。
9. **主题**：切换深色与 5 套配色，刷新后保持；窄屏（≤880px）底部 dock 正常。
10. **提案**：批准前出现确认文案；批准后数据变化且审计日志有记录；重复点击/直接 HTTP 调用被拒绝；拒绝后不再提示。

---

## 7. 已知测试缺口

1. 前端自动化只覆盖审批链路（`e2e_approval_ui.py`）；其余 8 个视图仍靠手工冒烟。
2. 没有纯函数单测框架（pytest），精力/课表的边界用例依赖 e2e 间接覆盖。
3. 没有性能与并发测试；SQLite WAL 下单进程足够，多进程写入未验证。
4. 没有旧库升级的自动化测试，迁移目前靠手工验证。
5. OCR 只对合成课表与常见版式做过验证，真实照片样本不足。
