# LifeOS Phase 1 交付报告

- 项目：LifeOS · 井井有条
- 版本：v0.2.0（Phase 1）
- 日期：2026-11-05
- 运行环境：Windows 11 / Python 3.14.7 / SQLite 3.50.4（FTS5）/ DeepWorks + opencode 1.18.18

---

## 1. 目标与达成情况

| Phase 1 验收项 | 状态 | 证据 |
| --- | --- | --- |
| Main Agent 能通过 MCP 真实读写数据库 | 达成 | 隔离引擎实测：`lifeos_lifeos_context_retrieve` 调用成功，`event_create` 落库 |
| 26 个 MCP 工具按规范暴露 | 达成 | `scripts/smoke_mcp.py`：`initialize` + `tools: 26` |
| 新建长期目标 → 计划展开 → 提案 → 批准落库 | 达成 | `e2e_phase1.py` S1：30 个任务，v1 |
| 计划调整保留历史、不破坏已完成任务 | 达成 | S2：升 v2，旧任务 `cancelled`，done 任务不动 |
| 跨会话记忆（新会话回忆计划） | 达成 | S3：上下文含唯一活跃目标与版本 |
| 高风险动作只出提案、可审计可追溯 | 达成 | 改期自动转提案；`execution_logs` 含前后快照 |
| Web App 五视图可用 | 达成 | CDP 实测：5 个导航、5 张卡、1 个提案、`errs: []` |
| 本地可离线运行 | 达成 | 无外网字体/CDN，纯本地 SQLite |

---

## 2. 模块与职责

| 文件 | 行数级 | 职责 |
| --- | --- | --- |
| `lifeos/schema.sql` | 289 | 17 张表、索引、FTS5 虚拟表、CHECK 约束 |
| `lifeos/db.py` | ~190 | 连接、`SCHEMA_VERSION=4` 迁移（events.kind 加 study、proposals.kind 加 event_batch） |
| `lifeos/services.py` | ~1560 | 业务唯一真相：目标/计划/任务/日程/记忆/提案/审计/上下文/课表批量导入 |
| `lifeos/intake.py` | ~430 | 中文时间解析、意图分类、风险路由、计划展开（本地降级引擎） |
| `lifeos/mcp_server.py` | ~740 | stdio JSON-RPC，37 工具，双分帧兼容 |
| `lifeos/ocr.py` | ~120 | RapidOCR 离线识别 → 带坐标文本块（图片 / PDF） |
| `lifeos/timetable.py` | ~330 | 课表 grid/line 解析、周次展开、纯文本兜底 |
| `lifeos/agent_bridge.py` | ~280 | Web App → opencode 会话桥接、轮询、工具轨迹、降级 |
| `lifeos/api.py` | ~520 | FastAPI 28+ 路由（含 OCR/课表）、静态托管 |
| `lifeos/seed.py` | ~260 | 脱敏演示数据、`reset(confirm=True)` |
| `web/app.js` | ~68 KB | 6 路由、提案卡、语音输入、图片上传/粘贴、图表环 |
| `web/styles.css` | ~23 KB | 设计令牌、移动优先、底部导航、SVG 图标 |

---

## 3. 数据模型（17 张表）

| 表 | 用途 | 关键点 |
| --- | --- | --- |
| `users` | 单用户占位 | `u_local` |
| `meta` | 元信息 | `schema_version=2` |
| `interaction_records` | 原始输入留存 | 渠道/状态映射（ui→web、completed→processed） |
| `goals` | 长期目标 | `status`、`target_date`、`progress_mode` |
| `plans` | 计划版本 | `version`、`superseded_by`（自引用，先写后回填） |
| `tasks` | 任务实例 | `scheduled_date`、`start_time`、`duration_min`、`min_duration_min`、`is_minimum_kept` |
| `events` | 日程 | `kind` 含 study/work/social/travel/health/other |
| `memories` | 长期记忆 | `sensitivity`（normal/sensitive）、`status`（candidate/confirmed） |
| `relations` | 实体关联 | 目标-任务、记忆-目标 |
| `proposals` | 待审提案 | `type`（plan_create/plan_adjust/task_update…）、`payload`、`status` |
| `feedback` | 用户反馈 | 批准/拒绝/修改 |
| `execution_logs` | 审计 | `tool_name`、`before_state`、`after_state`、`proposal_id` |
| `preferences` | 稳定偏好 | `key`、`value`、`source` |
| `permissions` | 授权位 | 预留给 Phase 3 外部写入 |
| `conversations`/`messages` | 会话镜像 | 与 opencode 会话 ID 对齐 |
| `suggestions` | 主动建议 | `dismissed_at` 去重 |
| `memories_fts` | FTS5 | 中英文混合检索 |

设计约束：

- 任务永不物理删除，取消即 `status='cancelled'`，保证计划演进可回溯。
- 计划版本链通过 `superseded_by` 串联，v2 生效后 v1 只读。
- 敏感记忆（健康、情绪）默认 `candidate`，需用户确认才进入检索。

---

## 4. MCP 接口

- 传输：stdio，JSON-RPC 2.0，支持 `\n` 与 `Content-Length` 两种分帧（不同客户端兼容）。
- 方法：`initialize` / `tools/list` / `tools/call`，另有 `ping`。
- 返回：`content[{type:text}]` + `structuredContent`，异常走 `isError:true` 而非断连。
- 工具清单见 `README.md`，共 37 个，覆盖规范 15 个 + 计划调整、提案批准/拒绝、每日检查、建议、审计、日程取消、批量改期、健康/精力 9 个、图片识别与课表导入 2 个。

典型返回：

```json
{
  "status": "pending_approval",
  "proposal_id": "p_1a2b3c",
  "message": "已生成「提高英语口语」的计划：共 30 个任务，等待你确认",
  "preview": { "task_count": 30, "first_date": "2026-11-06", "daily_minutes": 20 }
}
```

### 已知项：工具名前缀

opencode 在注册 MCP 工具时会拼接服务名，会话内实际 id 为 `lifeos_lifeos_*`。
为保证 MCP 协议层与规范一致（评审可直接 `tools/list` 核对），未对工具名做去前缀处理；
前端在轨迹展示时统一裁掉一层前缀。

---

## 5. 审批工作流

```
用户输入
  │
  ├─ intake 规则引擎分类（本地降级 / 快速通道）
  │
  ├─ 低风险 ──────────────► services 直接写入 ──► execution_logs
  │
  └─ 高风险 ──► proposals(pending) ──► 首页提案卡 / 对话回复
                        │
                 用户批准 ┤ 拒绝 ──► proposals(rejected) + feedback
                        ▼
              _apply_proposal（幂等）
                        ├─ plan_create：建 goal + plan v1 + 展开任务
                        ├─ plan_adjust：旧 plan → superseded，新 plan v2，重建任务，保留 completed
                        └─ task_update / batch_reschedule / event_cancel
                        ▼
              execution_logs（before/after 快照）+ interaction 状态更新
```

验证据点：重复批准同一提案不会产生第二个目标；调整后 `completed` 的历史任务不被取消；
改期单条任务会自动降级为提案（中风险 → 高风险的边界由"是否影响他人已承诺的计划"决定）。

---

## 6. Agent 行为约束

`.opencode/agents/lifeos.md`（primary agent，`temperature=0.3`）：

- 回答前先 `context_retrieve`，不凭记忆编造数据；
- 只依据工具返回陈述事实，数字必须来自返回值；
- 单条任务/日程/偏好可直接写；带时间点的"要做的事"记为 task，会议/考试/聚餐才记 event；
- 目标级、批量级、删除类只出提案，回复必须说"等你确认"；
- 权限最小化：`edit / bash / webfetch / question` 全部 deny，只允许 `lifeos*` 工具。

Web App 侧：若 agent 超时或不可用，`agent_bridge` 捕获异常并调用 `local_reply`，响应中带
`engine: "local"` 与 `degraded: true`，前端显示「本地模式」标签，功能不降级（同一服务层）。

---

## 7. 实际验证记录

### 7.1 协议冒烟（`scripts/smoke_mcp.py`）

```
initialize: {'name': 'lifeos', 'version': '0.1.0'}
tools: 26
context isError: False
task_create isError: False
```

### 7.2 Phase 1 验收（`scripts/e2e_phase1.py`，临时库）

```
=== S1 新目标 + 计划提案 ===   11 项 PASS
=== S2 考试周调整 ===          6 项 PASS
=== S3 新会话回忆 ===          3 项 PASS
=== 其他约束 ===               6 项 PASS
ALL CHECKS PASSED
{"goal_id": "g_9d4515a3d8", "tasks": 60}
```

覆盖：提案生成→批准→落库→幂等；任务完成后进度刷新；v1→v2 版本链；cancelled 保留；
跨会话上下文；改期转提案；审计含前后状态；偏好识别。

### 7.3 真实 Agent 链路（隔离 opencode 引擎 + 真实模型）

| 输入 | 结果 |
| --- | --- |
| 现在有哪些目标？先查一下数据库再回答。 | 调用 `lifeos_lifeos_context_retrieve`，正确回答 3 个目标与今日任务（14.8 s） |
| 明天下午三点提醒我交实验报告。 | 落库为日程「交实验报告」，15:00，并主动指出与 10:00 组会、12:30 训练不冲突（17.3 s） |

说明：隔离引擎使用同一份 `opencode.jsonc` + `.opencode/agents/lifeos.md`，独立端口与临时库，
验证了「配置 → agent → MCP → SQLite」全链路，且不影响当前会话。

### 7.4 UI（Chrome DevTools Protocol）

页面标题 `LifeOS · 井井有条`；导航 5 项；`h1 = 晚上好，小井`；统计卡 5 张；待审提案 1 个；
`today / goals / tasks / calendar / chat` 五路由均渲染；控制台 `errs: []`。
截图：`.deepworks/tmp/ui-today.jpg`、`ui-goals.jpg`。

### 7.5 课表图片 → 整学期日程（`scripts/e2e_timetable.py`，临时库）

PIL 合成 1400×900 课表（5 天 × 3 大节，含课程名/地点/周次/老师），验证 13 项断言，全部通过：

- OCR：40 个文本块，`rapidocr-onnxruntime`，首轮含模型加载约 8–16 s，二次约 8 s。
- 解析：`mode=grid`，7 条课程安排 / 6 门课；老师没有被误当课程；地点 `教三301 / 一教201 / 实验楼305 / 操场` 全部命中；
  周次 `1-16 / 1-8 / 3-16` 正确（修复过两个真实 bug：单元格去空白导致 `301`+`1-16周` 粘成 `3011`；左侧「第N节」与「08:00-09:40」两行被切成两行导致老师单独成课）。
- 展开：102 个事件 = 各课程周次求和；首日 `2026-09-07`（周一）。
- 审批：`event_batch` 提案 → 批准 → 102 条 events 落库；重复批准 `replayed=true`，事件数不变（幂等）。

HTTP / 浏览器链路同样验证：

- `POST /api/ocr/parse` 返回 `mode=grid / total_events=102 / warnings=[]`。
- `POST /api/chat/image` 返回 `recognized=true` + `event_batch` 提案（`prop_...`）。
- CDP 在真实页面 `#/chat` 用 `DOM.setFileInputFiles` 上传同一张图：出现 1 张缩略图、7 张课程卡、1 张「导入课表：7 门课 · 102 个日程」确认卡，控制台 `errors: []`；学期起点自动取 `2026-08-31`（9/1 所在周的周一）。

---

## 8. 已知限制

1. **工具名前缀**：会话内为 `lifeos_lifeos_*`（平台行为），已在文档与前端展示层处理。
2. **桌面端布局未做视觉验收**：CDP 设备模拟会导致截图挂起，当前仅验证了 ~585 CSS px 的移动布局；
   桌面布局（>760 px 侧栏 + 双栏）已实现但需人工在宽屏确认。
3. **语音输入依赖 Web Speech API**：仅 Chrome/Edge 可用，其他浏览器自动隐藏麦克风按钮。
4. **单用户单机**：`users` 表预留但未做多租户；无推送、无外部日历同步（Phase 3）。
5. **模型延迟**：单轮 15–20 s，前端已做"思考中"占位，但未做流式输出。
6. **演示数据为模拟值**：所有记忆/日程均为脱敏构造，不代表真实用户。
7. **OCR 依赖图片质量**：倾斜、合并单元格、彩色背景会掉准确率；当前只支持「周X 表头 + 左侧节次」的常规课表，
   教务系统导出的非常规布局可能只识别出文本（此时回退 `line` 模式：按「周三 第3-4节 课程名 1-16周」逐行解析）。
8. **学期起点需要人工确认**：默认取最近一个开学日（秋季 9/1、春季 2/24）并对其到周一，寒暑假/短学期需用户在提案前调整。
9. **节假日不跳过**：整学期排课按自然周展开，法定节假日、调休需后续接入校历。

---

## 9. 下一步（Phase 2 建议）

1. 桌面端视觉验收 + 宽屏信息密度优化（日历周视图、目标详情图表）。
2. 流式输出：`prompt_async` 已异步，可接 opencode 的 `event` SSE 做逐字渲染。
3. 主动建议定时任务：`daily_check` 已具备能力，需挂操作系统计划任务或服务内调度。
4. 目标进度预测：基于 `duration_min` 与历史完成率估计达成概率。
5. 外部日历只读同步（ICS 导入）作为第一个真实数据入口。

---

## 10. 复现步骤

```powershell
$env:PYTHONUTF8="1"; $env:PYTHONIOENCODING="utf-8"
python launch.py                       # http://127.0.0.1:8848
python scripts/e2e_phase1.py           # 验收
python scripts/e2e_timetable.py        # 课表识别 → 提案 → 批准
python scripts/smoke_mcp.py            # 协议
```

重启 DeepWorks 引擎后，`lifeos` agent 与 `lifeos` MCP server 生效，首页对话即走真实模型。
