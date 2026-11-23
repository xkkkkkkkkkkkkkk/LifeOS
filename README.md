# LifeOS

> 一个记得住你、也留得住时间的生活 Agent。
> 目标、任务、日程、健康、记忆和一只数字宠物，全部落在本地 SQLite 里。

**版本** `v0.1.0-baseline`（Git 基线，覆盖 Phase 0–4）· **数据 schema** v7 · **MCP 工具** 49 个 · **HTTP API** 69 条 · **测试断言** 124 条

---

## 它解决什么问题

普通待办 App 只存清单，聊天助手只存对话，两者都不记得"你为什么这样安排"。

LifeOS 把三件事放进同一套数据模型：

1. **说一句就能安排**——自然语言进来，先判断是记录、提问还是纠正，再决定写不写库；高风险改动只出提案。
2. **状态影响计划**——睡眠、精力、心情进入同一套规则引擎，精力低时给的是"减量/顺延"提案，而不是鸡汤。
3. **陪伴来自真实数据**——数字宠物的心情、成长、主动关心都由真实任务与健康记录推导，不能手动刷数值。

---

## 界面里有什么

| 页面 | 路由 | 内容 |
| --- | --- | --- |
| 今日 | `#/today` | 问候、精力条、下一步建议、今日任务、近期日程、目标进度、待确认提案 |
| 目标 | `#/goals` | 长期目标、计划版本、任务展开与完成率 |
| 任务 | `#/tasks` | 待办 / 进行中 / 已完成，支持直接改期与完成 |
| 日程 | `#/calendar` | 周视图，课程与会议同表；缺席冲突提示 |
| 健康 | `#/health` | 今日汇总、精力评分与维度、14 天基线、原始记录 |
| 记忆 | `#/memory` | 语义/情景/偏好记忆，检索与确认 |
| 对话 | `#/chat` | 和 Agent 对话、发课表截图、查看工具调用轨迹 |
| 宠物 | `#/pet` | 宠物状态、成长、互动历史、外观与主动关心 |

另有常驻右下角的宠物浮层，以及浅色 / 深色与 5 套配色（只存在浏览器，不写库）。

---

## 30 秒启动

前置：Python 3.12+（实测 3.14.7），并安装依赖：

```powershell
python -m pip install fastapi uvicorn python-multipart rapidocr-onnxruntime
python launch.py
```

打开 <http://127.0.0.1:8848>。首次启动会自动建库并写入一份可删除的演示数据（3 个目标、6 条日程、6 条记忆、1 个待审批提案）。

| 命令 | 作用 |
| --- | --- |
| `python launch.py` | 启动，默认 8848，已有数据则不重复 seed |
| `python launch.py --no-seed` | 空库启动 |
| `python launch.py --port 9000` | 换端口 |
| `python launch.py --reload` | 开发热重载 |
| `python scripts/reset_demo.py` | 清空并重建演示数据 |
| `python scripts/restart_web.py --port 8848` | 安全重启（日志写 `.deepworks/tmp/`） |

### 接入 Agent（可选）

DeepWorks / opencode 通过 MCP 读写同一份数据库：

```powershell
Copy-Item opencode.example.jsonc opencode.jsonc
# 按本机环境修改 command[0] 的 Python 路径与 cwd
```

`opencode.jsonc` 含本机绝对路径，已被 `.gitignore` 排除；仓库只保留可移植的示例。Agent 人设与权限见 `.opencode/agents/lifeos.md`。

> Windows 控制台若中文乱码，只是显示编码问题：

```powershell
$env:PYTHONUTF8="1"; $env:PYTHONIOENCODING="utf-8"
```

---

## 架构

```
┌────────────────────────────── DeepWorks / opencode ──────────────────────────────┐
│  Web App（web/，原生 ES Modules）          Main Agent（.opencode/agents/lifeos.md） │
│  today / goals / tasks / calendar          │ 只能调用 lifeos* 工具                │
│  health / memory / chat / pet              │                                      │
│        │ /api/*                            │ MCP stdio（49 tools）                │
│        ▼                                   ▼                                      │
│  FastAPI（lifeos/api.py，68 路由）   lifeos/mcp_server.py（JSON-RPC）              │
│        └──────────────┬────────────────────┘                                      │
│                       ▼                                                            │
│            lifeos/services.py（业务唯一入口）                                      │
│      goals / tasks / events / memories / proposals / audit                        │
│      ├── intake.py     自然语言归因与路由                                          │
│      ├── health.py    健康记录 + daily summary                                     │
│      ├── energy.py    精力规则引擎（0–100）                                        │
│      ├── pet.py       宠物状态推导 / 成长 / 主动关心                               │
│      ├── ocr.py       RapidOCR（图片 / PDF）                                       │
│      └── timetable.py 课表解析与整学期展开                                         │
│                       ▼                                                            │
│            SQLite  data/lifeos.db（31 张业务表 + FTS5 索引）                        │
└───────────────────────────────────────────────────────────────────────────────────┘
```

设计约束：

- **一个事实源**：所有写操作走 `services.py` / `intake.py`，Web 与 Agent 共用同一套校验、冲突检测和提案规则。
- **写前可审**：高风险操作（新建长期目标、批量改期、改计划节奏、取消重要日程、整学期导课）只生成 `proposals`，批准后才在事务内执行，并写 `execution_logs` 的 `before_state` / `after_state`。
- **状态可解释**：精力分、宠物状态都由规则从原始记录推导，不存"模型拍脑袋"的结论。
- **本地优先**：无外部服务、无 CDN、无遥测；只有 MCP 与 OCR 在本机跑。

---

## 目录

```
lifeos/        schema.sql  db.py  services.py  intake.py  mcp_server.py
               agent_bridge.py  agent_local.py  api.py  seed.py
               health.py  energy.py  pet.py  ocr.py  timetable.py
web/           index.html  styles.css  app.js  pet-cat.js  pet-shape.js  assets/pets/
scripts/       e2e_phase1.py  e2e_phase2.py  e2e_phase3.py  e2e_timetable.py
               smoke_mcp.py  reset_demo.py  restart_web.py  restart_engine.py
.opencode/     agents/lifeos.md  agents/deepworks.md
docs/          FEATURES  ARCHITECTURE  TESTING  DEVELOPMENT  CHANGELOG
               phase0–phase4 交付报告
outputs/       演示截图与中期报告（交付证据）
data/          lifeos.db（运行时生成，不入库）
```

代码规模（不含文档与依赖）：`lifeos/` 8,895 行 Python，`web/` 5,788 行 HTML/CSS/JS，`scripts/` 1,079 行。

---

## 文档

| 文档 | 内容 |
| --- | --- |
| [`docs/FEATURES.md`](docs/FEATURES.md) | 全部功能、入口、行为边界 |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | 分层、数据模型、请求流、规则引擎 |
| [`docs/TESTING.md`](docs/TESTING.md) | 测试矩阵、断言口径、手工冒烟清单 |
| [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) | 开发规范、提交约定、新增工具/迁移流程 |
| [`docs/CHANGELOG.md`](docs/CHANGELOG.md) | 版本历史与每次交付的变化 |
| `docs/phase*.md` | Phase 0–4 原始交付报告（保留历史口径） |

---

## 验收

```powershell
python scripts/e2e_phase1.py      # 25 PASS  目标/计划/任务/提案/记忆/权限
python scripts/e2e_phase2.py      # 44 PASS  健康记录/精力规则/基线/规划建议
python scripts/e2e_phase3.py      # 23 PASS  宠物状态/成长/互动/主动关心/提案展示上下文
python scripts/e2e_timetable.py   # 13 PASS  课表解析/展开/提案/重复审批保护
python scripts/e2e_approval_security.py  # 10 PASS 审批权限后端 E2E
python scripts/e2e_approval_ui.py        # 6 PASS 真实浏览器审批交互
python scripts/smoke_mcp.py       # MCP 握手 + 工具清单 + 调用
```

合计 **105 条断言**，全部通过。脚本使用临时数据库，不会污染 `data/lifeos.db`。

---

## 配置

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LIFEOS_PORT` | `8848` | `launch.py` 默认端口 |
| `LIFEOS_DATA_DIR` | `<repo>/data` | 数据目录 |
| `LIFEOS_DB_PATH` | `<data>/lifeos.db` | 数据库文件 |
| `LIFEOS_CHAT_ENGINE` | `deepworks` | 对话首选引擎；设为 `local` 可强制本地 |
| `LIFEOS_AGENT` | `lifeos` | DeepWorks 侧 Agent 名 |
| `LIFEOS_AGENT_PROVIDER` | `dth` | Agent 模型 provider |
| `LIFEOS_AGENT_MODEL` | `DeepSeek-V4.1-Flash` | Agent 模型；留空则不显式指定 |

不入库的本地内容：`data/*.db`、`uploads/`（用户上传原件）、`.deepworks/`（运行时日志与临时库，可达数百 MB）、`cache/`、`opencode.jsonc`、`node_modules/`。

---

## 当前状态与边界

- 已完成：Phase 1 闭环（目标/任务/日程/记忆/提案）、Phase 2 健康与精力、Phase 3 数字宠物、Phase 4 首页与全站 UI、课表 OCR 导入。
- 单用户、单机、无账号体系；不做云同步与多端冲突合并。
- 精力规则只用于生活节奏参考，不构成医学结论。
- 备份为本地文件复制（`POST /api/backup`），尚未做定时任务。
- 当前版本 `0.3.2`；FastAPI、MCP Server 与 `lifeos.__version__` 共用同一版本号，避免口径漂移。
- 对话允许多 Agent：DeepWorks Agent、本地 Agent、本地规则；每条回复上方标注实际响应方，降级时同时显示原因。

完整版本记录见 [`docs/CHANGELOG.md`](docs/CHANGELOG.md)。
