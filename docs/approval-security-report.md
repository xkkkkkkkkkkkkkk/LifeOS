# 用户审批权限保护报告

> 任务 03 · 2026-11-23 · 范围仅限提案审批权限；未改动 Agent 默认路由、DeepWorks 连接与知识库。

## 1. 目标与结论

**目标**：把「Agent 生成提案」和「用户批准执行」彻底分开。Agent 只能读上下文、生成待审批提案；只有用户在当前 LifeOS 页面里明确点击，才能执行或拒绝提案。

**结论**：

- MCP 工具面从 **51 → 49**，`lifeos_proposal_approve` / `lifeos_proposal_reject` 已移除；Agent 无法再通过 MCP 代用户审批。
- HTTP 审批接口从「知道 `proposal_id` 就能 POST」改为「**HttpOnly 签名 Cookie + 同源来源校验 + CSRF 头 + 显式 confirm**」四道门；裸 HTTP 调用返回 **403**。
- 同一提案只允许审批一次：`applied` / `rejected` / `expired` 再审批统一返回 **400**；过期状态独立事务落库，不会被错误回滚。
- 成功、拒绝与未授权尝试都会写 `execution_logs`，可在「审计」里追溯。
- 前端批准/拒绝保留原交互，增加确认文案与自动 CSRF 会话；真实浏览器点击验证通过。

## 2. 威胁模型与边界

| 角色 | 能力 | 本任务的处理 |
| --- | --- | --- |
| DeepWorks / 本地 Agent | 通过 MCP 调工具，能创建提案、读提案 | 移除审批工具；提示词改为让用户到页面确认 |
| 普通 HTTP 调用（curl/脚本） | 知道 URL 与 `proposal_id` | 缺少浏览器同源头、Cookie、CSRF 或 `confirm` 时 403 |
| 当前浏览器中的用户 | 能点击页面、能拿到本页 CSRF token | 允许审批；每个提案一次 |
| 本机拥有完整 shell 的进程 | 可伪造 `Origin` / `Sec-Fetch-*`、读取工作区文件 | **不在本任务边界内**；单机单用户场景无法用纯 Web 手段区分「用户」和「同权限本地进程」 |

> 说明：审批凭证是「本机页面会话」，不是多用户账号体系。若未来做多端/远程访问，需要再加用户登录、设备绑定或二次确认（PIN/系统生物识别）。

## 3. 设计

### 3.1 审批链路

```
Agent / MCP ──生成──> proposals(status=pending)
                              │
用户浏览器 ──GET /api/approval/session──> HttpOnly 签名 Cookie + csrf
                              │
用户点击「提交所选 / 同意并执行」──> 前端 confirm 文案
                              │
POST /api/proposals/{id}/approve
  Headers: Origin/Referer 同源, Sec-Fetch-Site: same-origin,
           Sec-Fetch-Mode: cors, X-LifeOS-CSRF: <csrf>
  Cookie: lifeos_approval=<nonce>.<HMAC>
  Body:   { confirm: true, intent: "approve", selection?, edits? }
                              │
后端四道门 ──> services.proposal_approve
                              │
              状态/有效期/版本/硬约束 ──> 事务执行 ──> execution_logs
```

### 3.2 四道门

1. **浏览器同源请求**：`Sec-Fetch-Site: same-origin` 且 `Sec-Fetch-Mode: cors|same-origin`。普通脚本默认没有这些头。
2. **来源校验**：`Origin`（或 `Referer`）的 `netloc` 必须等于当前 `Host`，且 hostname 属于 `127.0.0.1` / `localhost` / `::1`。
3. **用户会话**：`GET /api/approval/session` 下发 `lifeos_approval` Cookie，值为 `nonce.HMAC-SHA256(nonce)`；Cookie 为 `HttpOnly`、`SameSite=Strict`、1 小时有效。
4. **防伪造与明确确认**：请求头 `X-LifeOS-CSRF` 必须等于 Cookie 里的 nonce；Body 必须 `confirm === true` 且 `intent` 与接口一致（`approve` / `reject`）。

任一项失败：写一条 `execution_logs(status=failed, summary="审批请求被拒绝：…")`，返回 **403**，提案状态不变。

### 3.3 一次性与过期

`services._proposal_action_guard()` 在任何执行前统一检查：

- `applied` → `提案已执行，不能重复审批`
- `rejected` → `提案已拒绝，不能重复审批`
- `expired` → `提案已过期，不能重复审批`
- 其它非 `pending` → `提案状态为 …，不能审批`
- `pending` 但 `expires_at <= now` → 在**独立事务**里标记 `expired`，再抛出错误（避免主事务回滚把过期状态吃掉）

`proposal_approve()` 不再返回 `replayed: true`；重复批准直接报错。`proposal_reject()` 对已拒绝/已过期也不再静默返回旧记录。

## 4. 代码改动

| 文件 | 改动 |
| --- | --- |
| `lifeos/mcp_server.py` | 删除 `tool_proposal_approve` / `tool_proposal_reject` 及 `_tool(...)` 注册；`_proposal_reply.next` 与 `initialize.instructions` 改为「用户到页面确认，Agent 没有审批工具」 |
| `lifeos/api.py` | 新增审批凭证区（约 55–145 行）：签名 Cookie、`/api/approval/session`、同源/CSRF/confirm 校验、拒绝审计；approve/reject 路由加 `Request` 校验（约 556–580 行） |
| `lifeos/services.py` | 新增 `_proposal_action_guard()`（1038）、`audit_denied()`（1676）；`proposal_approve` / `proposal_reject` 改为一次性状态机 |
| `web/app.js` | `api()` 支持自定义 headers 与 `credentials: same-origin`；新增 `approvalHeaders()`（291）；approve/reject 处理加确认文案与 CSRF（3338 / 3382）；卡片底部说明「Agent 不能代你审批」 |
| `web/index.html` | `app.js?v=20261123a`，避免旧缓存继续发无授权请求 |
| `scripts/e2e_approval_security.py` | 新增后端 E2E（独立临时库 + 8856 端口） |
| `scripts/e2e_approval_ui.py` | 新增真实浏览器 E2E（headless Chrome + CDP，8857 端口） |
| `scripts/e2e_phase1.py` / `e2e_timetable.py` | 适配「重复审批被拒绝」的新语义；旧脚本不再调用已移除的 MCP 审批工具 |
| `docs/*` | 同步 49 工具、一次性审批口径；新增本报告与 CHANGELOG |

## 5. E2E 测试结果

### 5.1 后端：`python scripts/e2e_approval_security.py`

使用独立 `.deepworks/tmp/task03-e2e-*` 数据库与 `127.0.0.1:8856`，不触碰真实数据。

```
PASS 用户浏览器可获得审批会话 | status=200
PASS 1. Agent 创建测试提案 | prop_…
PASS 2. MCP 不再暴露审批工具 | tools=49
PASS 3. 用户批准 | status=200
PASS 4. 用户拒绝 | status=200
PASS 5. 重复审批被拒绝 | reject=400 approve=400
PASS 6. HTTP 绕过审批被拒绝 | naked=403 origin=403 confirm=403
PASS 7. 过期提案不能执行 | first=400 second=400
PASS 8. 前端审批交互已接入授权 | js=154443 bytes
PASS 审计记录覆盖成功与拒绝 | statuses=['failed', 'success'] denied=7

10 passed, 0 failed
```

8 项核心场景与任务要求一一对应；额外 2 项验证审批会话与审计。

### 5.2 浏览器：`python scripts/e2e_approval_ui.py`

真实 headless Chrome 加载测试服务器，滚动到提案卡片，覆盖 `window.confirm` 后点击前端按钮：

```
PASS 前端页面无 JS 异常
PASS 待审批提案已渲染 | buttons=2
PASS 点击批准按钮
PASS UI 批准后提案已执行 | applied
PASS 点击拒绝按钮
PASS UI 拒绝后提案状态正确

6 passed, 0 failed
```

截图：

- `outputs/lifeos-approval-security/ui-pending-proposal.png`：待确认提案、勾选项、提交按钮与「Agent 不能代你审批」说明。
- `outputs/lifeos-approval-security/ui-approval-success.png`：批准后目标/计划/任务落库，Toast 显示执行摘要。

### 5.3 回归

- `scripts/e2e_phase1.py`：全部通过（重复批准断言已改为「被拒绝且不重复建目标」）。
- `scripts/e2e_timetable.py`：13/13 通过（重复批准被拒绝，102 条事件不翻倍）。

## 6. 手工复验

```powershell
$env:PYTHONUTF8="1"; $env:PYTHONIOENCODING="utf-8"
python scripts/e2e_approval_security.py
python scripts/e2e_approval_ui.py
```

真实服务上可这样确认裸调用被拒：

```powershell
# 期望 403，而不是执行提案
Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8848/api/proposals/<proposal_id>/approve `
  -ContentType application/json `
  -Body '{"confirm":true,"intent":"approve"}'
```

## 7. 残余风险与后续建议

1. **本地同权限进程**：能伪造 `Origin`/`Sec-Fetch-*` 并读取工作区文件的进程，理论上可以自己走完会话流程。MCP Agent 没有 HTTP/bash 工具，当前边界内不可达；若要防本机恶意进程，需要系统级确认（PIN、WebAuthn、OS 弹窗）。
2. **CORS 仍为 `*`**：本任务未改全局 CORS，读接口仍允许跨源读取；审批写接口靠 Cookie/CSRF/同源头保护。建议后续把 CORS 收紧到本机来源。
3. **`POST /api/proposals/{id}/modify` 未纳入本次审批凭证**：它只改 pending 提案内容，不执行；当前前端未使用。若后续开放「审批前改提案」，建议同样加用户会话与审计。
4. **XSS**：CSRF token 存在前端内存里；若页面被注入脚本，审批保护会失效。当前应用无用户 HTML 注入面，仍需保持 `esc()` 转义。
5. **无速率限制**：本地单用户场景暂不需要；远程化前应加审批尝试限流与告警。
6. **多 worker**：Cookie 签名密钥默认在进程启动时随机生成；当前 `launch.py` 单 worker 没问题。若以后用多 worker，必须显式设置同一个 `LIFEOS_APPROVAL_SECRET`，否则不同 worker 签发的 Cookie 无法互认。

## 8. 回滚

- 代码回滚：revert 本任务 commit 即可；无数据库 schema 变更。
- 若临时恢复旧行为：重新注册 MCP 审批工具、移除 API 四道门、恢复 `replayed: true` 分支；不建议在生产/演示环境这样做。
- Cookie 名称与密钥：删除 `lifeos_approval` Cookie 或轮换 `LIFEOS_APPROVAL_SECRET` 会使现有审批会话立即失效。

## 9. 版本

- LifeOS `0.3.0`（`lifeos/api.py` FastAPI version）。
- 本任务不改变 `SCHEMA_VERSION`（仍为 7）。
