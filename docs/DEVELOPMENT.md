# 开发与记录规范

> 目的：让任何人（包括未来的自己）在两周后仍能复现环境、理解改动、找到决策依据。适用于 `v0.1.0-baseline` 之后的开发。

---

## 1. 本地环境

```powershell
python -m pip install fastapi uvicorn python-multipart rapidocr-onnxruntime
python launch.py                 # http://127.0.0.1:8848
python scripts/restart_web.py    # 改完后端后安全重启
```

- Python 3.12+（实测 3.14.7），Windows 11 为主要开发环境。
- 不使用虚拟环境时，确保 `python` 指向安装了上述依赖的解释器。
- 控制台中文乱码时设置 `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`。
- `opencode.jsonc` 是本机文件（含绝对路径），从 `opencode.example.jsonc` 复制后修改；不要提交。

---

## 2. 分支与提交

| 项 | 约定 |
| --- | --- |
| 主分支 | `main`，只接受通过验收的改动 |
| 分支名 | `feat/<short-name>`、`fix/<short-name>`、`docs/<short-name>` |
| 提交信息 | `<type>: <中文简述>`，type ∈ `feat / fix / docs / refactor / test / chore` |
| 单次提交 | 只做一件事；代码与对应测试、文档同提交 |
| 禁止 | 提交 `data/*.db`、`uploads/`、`.deepworks/`、`opencode.jsonc`、密钥 |

示例：

```
feat: 增加精力基线的睡眠负债统计
fix: 课表重复批准时事件翻倍
docs: 补充 Phase 4 首页结构说明
```

---

## 3. 版本与 tag

- 仓库版本用语义化版本：`vMAJOR.MINOR.PATCH`。
- 可交付状态打 annotated tag：

```powershell
git tag -a v0.2.0 -m "Phase 5：xxx"
git push origin main --tags
```

- `v0.1.0-baseline` 是首个基线，覆盖 Phase 0–4。
- Phase 编号继续用于内部迭代与报告文件名（`docs/phase5-*.md`），但不再作为版本号。
- 数据库 schema 版本独立，见 §5。

---

## 4. 代码约定

### 4.1 分层

```
api.py / mcp_server.py  →  services.py / intake.py / health.py / pet.py  →  db.py
                          energy.py / timetable.py（纯函数，无 I/O）
```

- **所有写操作必须经过 `services.py`**；`api.py` 与 `mcp_server.py` 不写 SQL、不复制校验逻辑。
- 纯规则（评分、展开、解析）放无 I/O 模块，方便直接测试。
- 跨表写入使用 `db.tx()`；只读使用 `db.read()`。

### 4.2 返回与错误

- 服务层返回 `dict`，成功带 `ok` / `status`，需要审批时带 `need_user_approval` 与 `proposal_id`。
- 参数错误抛 `ValueError`，API 层统一转 400；不要抛裸 `Exception`。
- 时间统一为本地时间 ISO 字符串（`YYYY-MM-DDTHH:MM:SS`），不带时区后缀；日期为 `YYYY-MM-DD`。

### 4.3 幂等

- 会重复触发的写操作必须带幂等键：`tasks.idempotency_key`、`proposals.idempotency_key`、课表 `title + start_at`。
- 批准接口先检查 `status`：只有 `pending` 且未过期才能执行；已 `applied` / `rejected` / `expired` 的提案重复审批返回 400，不得重复执行。

### 4.4 高风险操作

- 新增任何"批量、删除、跨多天、改计划"的能力，默认走提案，不允许直接写。
- 提案必须包含：`title`、`rationale`、`payload`、影响范围、`expected_version`（如有）。
- 模型不得自报数值（经验、精力、宠物状态）；数值只能由规则表或真实记录产生。

---

## 5. 数据库变更流程

1. 修改 `lifeos/schema.sql`（新表用 `IF NOT EXISTS`；改 CHECK 需要重建表）。
2. 递增 `lifeos/db.py` 的 `SCHEMA_VERSION`。
3. 在 `_migrate()` 增加迁移分支：
   - 加列：`ALTER TABLE ... ADD COLUMN`，检查 `PRAGMA table_info`。
   - 改约束：改名 → 建新表 → 复制交集列 → 删除旧表 → 重建索引；事务内临时 `PRAGMA foreign_keys=OFF`、`legacy_alter_table=ON`。
   - 迁移必须可重复执行（幂等），旧库启动即升级。
4. 先备份真实库：`POST /api/backup` 或复制 `data/lifeos.db`。
5. 跑全部 4 个 e2e；再用一份旧库副本启动，确认迁移成功。
6. 在 `CHANGELOG.md` 记录 schema 版本与迁移内容。

---

## 6. 新增 MCP 工具

1. 在 `services.py` 实现业务函数（含校验、幂等、审计）。
2. 在 `mcp_server.py` 写 `tool_xxx(args)` 包装：参数校验 → 调服务 → `_ok(...)`。
3. 在 `TOOLS` 注册：名称、描述、`inputSchema`、handler。
4. 在 `docs/FEATURES.md` 与 README 的工具表补充。
5. 跑 `smoke_mcp.py` 与相关 e2e，确认工具数与调用结构。
6. 若工具会改变数据，补一条 e2e 断言验证审计日志。

命名：`lifeos_<域>_<动作>`；描述写清"做什么、什么风险、返回什么状态"。

---

## 7. 新增 HTTP API

1. 服务层先有函数，路由只做参数解析与错误映射。
2. 路径沿用 `/api/<资源>`，批量/高风险操作在响应中返回 `need_user_approval`。
3. 更新的资源要检查前端 `web/app.js` 是否有对应调用；没有则同步补。
4. 在 `docs/FEATURES.md` 的对应章节记录入口。

---

## 8. 前端改动

- 无构建步骤：改 `web/*` 后刷新即可；新增文件用相对路径 ES Module 引入。
- 新视图：在 `app.js` 的 `NAV` 注册 → 写 `viewXxx()` → `index.html` 加容器 → `styles.css` 用 tokens。
- 颜色、圆角、阴影一律用 `:root` 变量；不要在组件里写死色值。
- 必须检查：深色模式、5 套配色、≤880px 窄屏、`prefers-reduced-motion`。
- 宠物渲染改动同步检查 `pet-cat.js` 与 `pet-shape.js`，外观生成器版本变化时递增 `APPEARANCE_GENERATOR_VERSION`。

---

## 9. 测试要求

| 改动 | 最低要求 |
| --- | --- |
| 业务规则 | 对应 e2e 脚本通过 |
| 服务层/入口层 | 4 个 e2e + `smoke_mcp.py` |
| 数据库结构 | 全部 e2e + 旧库升级手工验证 |
| 前端 | §6 手工冒烟清单相关项 |
| 新功能 | 至少 1 条正向断言 + 1 条边界断言 |

断言写"行为"而不是"实现"：验证"批准后任务顺延"而不是"SQL 被调用"。

---

## 10. 记录规范（每次交付必做）

1. **CHANGELOG**：新增 `docs/CHANGELOG.md` 条目，包含 Added / Changed / Fixed / Known Issues。
2. **交付报告**：复杂阶段写 `docs/phaseN-<topic>.md`，结构固定：目标与验收表 → 模块职责 → 数据模型变化 → 验收证据 → 已知限制 → 下一步。
3. **指标同步**：工具数、路由数、表数、断言数变化时，同步 README、FEATURES、TESTING。
4. **决策记录**：影响架构的选择（换存储、引入依赖、改权限模型）在报告里写"为什么"和"放弃了什么"。
5. **证据留存**：截图/报告放 `outputs/<topic>/`；过程脚本与日志放 `outputs/<topic>/_work/`（已被忽略）。
6. **Tag**：交付状态打 annotated tag，消息写清范围。

---

## 11. 产物与隐私

| 路径 | 是否入库 | 说明 |
| --- | --- | --- |
| `data/*.db` | 否 | 真实生活数据 |
| `uploads/` | 否 | 用户上传原件（课表截图、素材包） |
| `.deepworks/` | 否 | 运行时日志、临时库、调试截图 |
| `cache/` | 否 | 运行缓存 |
| `opencode.jsonc` | 否 | 本机路径 |
| `.opencode/skills/` | 否 | 第三方 UI 技能包，本机工具链 |
| `outputs/**/_work/` | 否 | 过程文件 |
| `outputs/<topic>/*.png`、`*.pdf`、`*.html` | 是 | 交付证据 |
| `docs/*.md` | 是 | 设计与交付文档 |

- 新增忽略规则前，先确认不会漏掉产品资源（例如 `web/assets/` 必须入库）。
- 永远不要把真实健康记录、上传原图、数据库文件复制进文档或 `outputs/`。
- 演示需要数据时用 `scripts/reset_demo.py` 生成，不使用真实库导出。

---

## 12. 发布检查清单

- [ ] 4 个 e2e + MCP 冒烟全部通过
- [ ] 手工 UI 冒烟（至少：今日、对话发图、提案批准、深色、窄屏）
- [ ] `data/lifeos.db` 已备份，迁移在旧库副本上验证
- [ ] CHANGELOG 与交付报告已更新
- [ ] README/TESTING 中的数字与实测一致
- [ ] `git status` 无数据库、上传文件、日志、本机配置
- [ ] 打 tag 并记录提交哈希

---

## 13. 交接提示

- 先读 `docs/ARCHITECTURE.md` 的模块职责与请求流，再看 `services.py` 的具体实现。
- 修改前跑一遍 e2e，确认基线是绿的。
- 不确定某条规则为什么这样定，先看 `docs/phase*.md` 的"已知限制"与决策段落，不要直接推翻。
- 任何"让模型直接改数值"的捷径都会破坏可解释性与审计，禁止。
