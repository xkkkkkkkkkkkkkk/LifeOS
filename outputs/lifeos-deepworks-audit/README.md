# LifeOS × DeepWorks 运行时合规审查

> **归档说明（2026-11-23）**：本文是 2026-11-16 的审查快照。默认 engine、MCP 审批工具等问题已在 LifeOS `0.3.1` 修复；原文保留用于对照，不代表当前实现。

**滴普杯黑客松 · 核心链路核查**  
审查日期：2026-11-16 · 审查方式：只读运行态探测 + 静态配置核对 · 未修改业务代码

> **一句话结论：能力已经具备，默认链路不合规。**  
> 不是 DeepWorks 不能跑 LifeOS，而是用户默认那句话，走的是 LifeOS 进程内的独立 Agent；DeepWorks 主 Agent 只在显式 `engine=deepworks` 时被调用。  
> 同时，知识库（`preset=starter`）与 LifeOS 领域 Skill/Command（0 个）尚未接入。赛题要求的“知识库 + Skill/工作流编排 + Agent 在 DeepWorks 内”，目前是“零件齐全，但默认没有装成整机”。

---

## 0. 先看结论

| 评审最可能问的问题 | 实测答案 |
| --- | --- |
| Agent 到底跑在哪？ | 默认跑在 LifeOS 的 FastAPI 进程里（`agent_local`）；只有请求显式带 `engine=deepworks` 时才进 DeepWorks 的 opencode 会话。 |
| 页面写的 “Main Agent” 是真的吗？ | 文案是真的，默认执行不是。页面写“消息会交给 Main Agent”，但默认请求不传 engine，实际由 `agent_local` 回答；且 UI 不显示这个本地 Agent 的标识。 |
| 知识库接入了吗？ | 没有。工作区 `preset=starter`，知识库插件要求 `preset=knowledge`，当前直接拒绝：“当前项目目录没有绑 DeepWorks 知识工作区”。 |
| Skill / 工作流编排在哪？ | 没有 LifeOS 领域 Skill；13 个 Skill 全是通用/UI 类；`.opencode/command` 不存在，command 数为 0。 |
| 高风险写入安全吗？ | 服务层会生成提案，`lifeos` Agent 的提示词也要求等用户批准；但 MCP 同时暴露了 `lifeos_proposal_approve` / `reject`，模型可以自己调用，审批边界不完整。 |
| 现在能演示吗？ | 能，两条链路都实测跑通；但演示叙事和赛题要求不一致，评委只要追问“这是 DeepWorks 在编排吗”，默认路径就答不上来。 |

**最小修复方向（四项 P0）**：默认 engine 改 `deepworks`；`default_agent` 改 `lifeos`；MCP 移除 approve/reject；`context_retrieve` 提案摘要化。  
按这四项改完，现有能力不变，叙事可以从“LifeOS 自带 Agent”切换成“DeepWorks 托管 Agent”。

---

## 1. 审查范围与方法

### 1.1 范围

- **代码与配置**：`lifeos/`、`web/`、`.opencode/`、`opencode.jsonc`、`docs/`。
- **运行态**：DeepWorks Server、opencode、LifeOS API、MCP、Agent 列表、Skill/Command 数量、知识库插件状态。
- **真实对话**：同一句只读问题，分别在默认路径和 `engine=deepworks` 路径跑一次，保留工具轨迹与回复。
- **不改代码、不重构、不写业务数据**；本轮只审查并给出最小调整方案。

### 1.2 方法

| 方法 | 具体做法 | 产物 |
| --- | --- | --- |
| 静态核对 | 逐行读取关键配置与调用链，记录文件、行号、行为 | 本报告第 3–8 节 |
| 运行态探测 | 读取 `/api/agent/status`、DeepWorks workspace/agent/MCP 状态、端口监听 | `evidence/runtime.json` |
| 真实轨迹 | 同一问题两条链路各跑一次，抓取 session、工具名、状态、回复 | 第 9.5 节、`evidence/runtime.json` |
| 可视化 | 当前/目标架构图、首页与对话页截图、证据仪表盘 | `diagrams/`、`screenshots/`、`evidence.html` |

### 1.3 边界与限制

- **R1–R16 不是官方评分编号**，而是把赛题要求拆成可验证项的审查基线；如果你有官方评分表，可以逐条映射。
- 未截取 DeepWorks 桌面应用本体（规则禁止导航 app target）；DeepWorks 侧证据来自运行态 API、配置和会话轨迹，LifeOS 侧证据来自真实页面截图。
- DeepWorks 自有聊天实际使用哪个 Agent，按 `default_agent` 配置与运行态 agent 列表推断，未在桌面 UI 实测；LifeOS bridge 路径已实测，且显式传 `agent: "lifeos"`。
- 运行态端口、token 会随重启变化；报告只记录当时的值，不给 token 明文。生产接线应使用动态发现，而不是写死。
- 同一句话的两条回复不同，不是数据错误；是工具选择、状态过滤、截断策略不同。第 9.5 节拆开讲。

---

## 2. 三条硬结论

### 结论一：默认对话没有进 DeepWorks

`web/app.js:1443-1449` 的请求体只有 `text`、`session_id`、`pet_context`，**不传 engine**：

```js
const res = await api("/api/chat", {
  method: "POST",
  body: {
    text: outgoing,
    session_id: state.sessionId,
    pet_context: state.chatPetContext || undefined,
  },
});
```

`lifeos/api.py:513` 的默认值是 `"local"`：

```python
# 512 默认走网页端独立 Agent；需要复刻 DeepWorks 的 Agent 时传 engine=deepworks
engine = str(payload.get("engine") or os.environ.get("LIFEOS_CHAT_ENGINE") or "local").lower()
if engine == "deepworks":
    result = await asyncio.to_thread(agent_bridge.chat, ...)
try:
    result = await asyncio.to_thread(agent_local.chat, ...)
```

所以默认路径是 `agent_local.chat`，模型推理和工具循环都在 FastAPI 进程内，不经过 DeepWorks。

### 结论二：DeepWorks 路径是通的，但它不是默认

显式传 `engine=deepworks` 时，链路是：

`/api/chat` → `agent_bridge.chat` → DeepWorks Server `:54371` → workspace `ws_dd8c6914e705` → opencode `:56609` → `lifeos` Agent → stdio MCP → `services` → SQLite。

实测返回 `engine: "main-agent"`，工具调用 3 个，全部 `completed`。  
**能力存在，默认没接上。**

### 结论三：知识库与领域工作流缺位

- `.opencode/deepworks.json:6`：`preset: "starter"`。
- 知识库插件要求 `preset === "knowledge"`；当前报错“当前项目目录没有绑 DeepWorks 知识工作区”。
- `.opencode/skills` 共 13 个，全部是通用/UI 类；LifeOS 领域 Skill 为 0。
- `.opencode/command` 不存在，command 数为 0；没有可演示的 Skill/Command 工作流。

---

## 3. 两条真实调用链

### 3.1 当前实际架构

![当前架构](diagrams/current-architecture.svg)

> 图 1：当前默认链路。网页 → FastAPI → `agent_local` → 外部模型网关 → 进程内 `TOOL_MAP` → `services` → SQLite。DeepWorks 已加载、MCP 已连接，但默认空闲。

### 3.2 默认路径（用户不传 engine）

| 步骤 | 位置 | 实际行为 |
| --- | --- | --- |
| 1 | `web/app.js:1443-1449` | `POST /api/chat`，body 不含 `engine` |
| 2 | `lifeos/api.py:513` | `engine = "local"` |
| 3 | `lifeos/agent_local.py:161-...` | 直接请求 `https://tokenhub.deepexios.cn/gateway/api/v1` |
| 4 | `agent_local.py:37-40` | 最多 8 轮工具循环；工具结果截断 12,000 字符；请求超时 120 秒 |
| 5 | `agent_local.py` 工具分发 | 直接调用 `mcp_server.TOOL_MAP`，**不经过 stdio MCP** |
| 6 | `lifeos/services.py` | 业务规则、SQLite 读写 |
| 7 | `agent_local.py:393` | 返回 `engine: "local-agent"` |
| 8 | `web/app.js:1372-1373` | 只有 `engine === "local"` 才显示“本地规则引擎”；`local-agent` 不显示 |

**结果**：用户看到的是“Main Agent”文案，实际是本地 Agent；UI 没有引擎标识，无法区分两条路径。

### 3.3 DeepWorks 路径（显式 `engine=deepworks`）

| 步骤 | 位置 | 实际行为 |
| --- | --- | --- |
| 1 | `POST /api/chat` | body 带 `"engine": "deepworks"` |
| 2 | `lifeos/api.py:514-519` | 进入 `agent_bridge.chat` |
| 3 | `agent_bridge.py:20-24` | Server 默认 `:51872`（已失效）；可用 env 覆盖；`AGENT_NAME = "lifeos"` |
| 4 | `agent_bridge.py:109-119` | 在 workspace 内创建/复用 opencode session |
| 5 | `agent_bridge.py:191-192` | `prompt_async`，显式传 `agent: "lifeos"` |
| 6 | opencode `:56609` | `lifeos` Agent 运行，权限 `edit/bash/webfetch/question deny`、`lifeos* allow` |
| 7 | `lifeos/mcp_server.py` | stdio JSON-RPC，51 个工具 |
| 8 | `lifeos/services.py` | 业务规则、SQLite 读写 |
| 9 | `agent_bridge.py:229-235` | 返回 `engine: "main-agent"` + 工具轨迹 |

**结果**：这是赛题期望的链路；但它需要显式传 engine，且 bridge 的默认端口 51872 已失效，必须注入 54371 与 token。

### 3.4 关键差异

| 维度 | 默认路径 | DeepWorks 路径 |
| --- | --- | --- |
| 模型推理 | FastAPI 进程内 | DeepWorks opencode 会话 |
| Agent | `agent_local`（独立 Agent） | `lifeos`（受限领域 Agent） |
| 工具传输 | 进程内 `TOOL_MAP` | stdio MCP |
| 工具数量 | 同一份 51 个工具 | 同一份 51 个工具 |
| 上下文截断 | 12,000 字符 | 平台 73,014 字节 |
| 返回 engine | `local-agent` | `main-agent` |
| UI 标识 | 不显示（值不匹配） | 只显示工具 chip，不显示 engine 徽标 |
| 知识库 | 无 | 无（preset 阻断） |
| 领域 Skill/Command | 无 | 无 |

---

## 4. Main Agent 到底在哪？

“Main Agent” 在本项目里不是一个可执行实体名，而是对“DeepWorks 内 opencode 会话”的称呼。实际有三个入口，必须分开看：

| 入口 | 实际 Agent | 运行位置 | 权限 | 默认？ |
| --- | --- | --- | --- | --- |
| DeepWorks 自有聊天 | `deepworks`（`default_agent`） | DeepWorks opencode | `*: allow`，含 bash/edit | 是（DeepWorks UI） |
| LifeOS 网页 + `engine=deepworks` | `lifeos`（`agent_bridge.AGENT_NAME`） | DeepWorks opencode | `edit/bash/webfetch/question deny`；`lifeos* allow` | 否（需显式传） |
| LifeOS 网页默认 | `agent_local` | LifeOS FastAPI 进程 | 仅 `TOOL_MAP`，无文件/shell | 是（网页默认） |

> 说明：DeepWorks 自有聊天未在桌面 UI 实测（规则限制），该行依据 `opencode.jsonc:3` 的 `default_agent` 与运行态 agent 列表推断；LifeOS bridge 路径已实测。

### 4.1 两个容易混淆的点

1. **`default_agent=deepworks` 影响的是 DeepWorks 自有聊天**，不是 LifeOS bridge。  
   `agent_bridge.py:192` 在发消息时显式传 `agent: "lifeos"`，所以 bridge 路径用的始终是受限的 `lifeos` Agent。  
   但评委如果直接打开 DeepWorks 聊天，拿到的是通用 `deepworks` Agent（全权限），这仍然是 P0 风险。

2. **“Main Agent 在 DeepWorks 里”只在 `engine=deepworks` 时成立**。  
   默认网页对话由 `agent_local` 完成，模型推理不在 DeepWorks；说“Main Agent 在回答”是不准确的。

### 4.2 一句话定位

> **合规路径下，Main Agent = DeepWorks 托管的 `lifeos` 领域 Agent；默认路径下，Main Agent 只是一个 UI 文案，实际执行者是 `agent_local`。**

---

## 5. 意图、规划、工具选择归谁？

| 能力 | 默认路径（agent_local） | DeepWorks 路径（lifeos） | 应该归属 |
| --- | --- | --- | --- |
| 意图理解 | 模型读 `lifeos.md` 人设 + 对话历史 | 模型读同一份人设 + 对话历史 | DeepWorks Agent |
| 规划 | 模型在 8 轮工具循环里即兴规划 | 模型在 opencode 会话里即兴规划 | DeepWorks Agent + Skill |
| 工具选择 | 模型 function calling，进程内执行 | 模型 function calling，经 MCP 执行 | DeepWorks Agent |
| 工具执行 | `TOOL_MAP` 直接调用 | stdio MCP | MCP |
| 业务规则 | `services.py` | `services.py` | `services.py`（保持） |
| 审批 | 工具返回提案；MCP 还暴露 approve | 工具返回提案；MCP 还暴露 approve | HTTP UI 唯一入口 |
| 持久化 | SQLite | SQLite | SQLite（保持） |
| 知识检索 | 无 | 无 | 知识库 MCP |
| 多步工作流 | 无固定编排，靠模型即兴 | 无固定编排，靠模型即兴 | Skill/Command |

**判断**：意图、规划、工具选择目前都是“模型驱动”的，这一点本身没问题；问题在于默认路径的模型不在 DeepWorks 里，且没有领域 Skill 把常用流程固化下来。

---

## 6. 分层职责矩阵

| 层 | 当前职责 | 问题 | 目标职责 |
| --- | --- | --- | --- |
| Web UI | 渲染、发消息、展示工具 chip | 不传 engine；engine 徽标判断值不匹配；文案称 Main Agent | 明确显示当前引擎；允许切换/回退；默认 DeepWorks |
| FastAPI | HTTP 路由、静态托管、chat 入口 | 默认 engine=local；`/api/agent/status` 与 UI 文案不一致 | 只做协议与路由；默认转发 DeepWorks；本地仅显式 fallback |
| agent_bridge | Web ↔ opencode 会话 | 默认端口 51872 已失效；需手动注入 token | 动态发现端口/token；健康检查；失败可见 |
| agent_local | 独立 Agent、模型调用、工具循环 | 被当成默认主路径；提示词明示“不依赖 DeepWorks” | 保留为离线/降级路径；默认不启用；UI 标注 |
| opencode / DeepWorks | Agent 运行时、会话、工具编排 | 默认 Agent 是通用 `deepworks`；知识库 preset 不对 | 默认 `lifeos`；独立 knowledge 工作区；Skill/Command |
| MCP | 51 个 LifeOS 工具 | 暴露 approve/reject；`initialize.instructions` 引导模型调用 | 49 个工具；审批只走 HTTP；instructions 改为“让用户点确认卡” |
| services | 业务唯一入口、提案、审计 | `context_retrieve` 返回完整提案 payload，67 KB | 摘要化；分页；`detail=summary/full` |
| SQLite | 31 张表、FTS5、审计 | 本身没问题 | 保持；补 trace 持久化 |

---

## 7. DeepWorks 与本地 Agent 能力清单

| 能力 | DeepWorks 托管（lifeos） | 本地 Agent（agent_local） | 差距/风险 |
| --- | --- | --- | --- |
| 模型推理 | opencode provider（`dth/DeepSeek-V4.1-Flash`） | 直连 tokenhub 网关，同一模型 | 默认绕过平台 |
| 工具传输 | stdio MCP，51 工具 | 进程内 `TOOL_MAP`，同一份 51 工具 | 默认不是 MCP |
| Agent 权限 | `edit/bash/webfetch/question deny` | 无文件/shell 工具 | 本地路径权限小，但不在平台内 |
| 知识库 | 被 `preset=starter` 阻断 | 无 | 两边都没有 |
| 领域 Skill | 0 | 0 | 没有固化流程 |
| Command | 0 | 0 | 没有一键工作流 |
| Subagent | 8 个已加载（build/plan/explore/general 等） | 无 | 未用于 LifeOS |
| 提案/审批 | 工具有 approve/reject（不安全） | 只返回提案，无 approve 工具 | 两边边界不一致 |
| 工具轨迹 | opencode tool parts，可抓取 | `chat_messages.meta` 只存工具名/状态 | 本地轨迹弱 |
| 上下文 | 73,014 字节处截断 | 12,000 字符截断 | 双重截断，答案不一致 |
| 端口/token | 运行态可发现（port-state/tokens） | 不适用 | bridge 默认 51872 已失效 |
| UI 可见性 | 只显示工具 chip | 不显示 engine（值不匹配） | 用户无法判断走哪条 |

---

## 8. 合规矩阵 R1–R16

> **说明**：R1–R16 是本报告把赛题要求拆成的可验证项，不是官方评分编号。  
> 判定符号：✅ 符合（有范围限定）· ◐ 部分符合 · ❌ 不符合。

| 编号 | 核查项 | 关键证据 | 判定 | 最小动作 |
| --- | --- | --- | --- | --- |
| R1 | 用户对话的模型推理发生在 DeepWorks 托管会话内 | `api.py:513` 默认 local；`agent_local.py:161` 直连网关；`agent_bridge.py:191-192` 才进 opencode | ◐ 仅显式 `engine=deepworks` | 默认改 deepworks |
| R2 | 网页对话默认路径进入 DeepWorks | `app.js:1443-1449` 不传 engine；`api.py:513` 默认 local | ❌ | 改默认值 + e2e 断言 |
| R3 | DeepWorks 内运行的是受限领域 Agent | `opencode.jsonc:3` 默认 `deepworks`；`agent_bridge.py:24,192` 用 `lifeos`；`lifeos.md:5-10` 权限正确 | ◐ 两个入口不一致 | `default_agent=lifeos` |
| R4 | Agent 工具调用经 MCP 到达 LifeOS | DeepWorks `/mcp` connected、51 工具；本地 `TOOL_MAP` 进程内执行 | ◐ 仅 DeepWorks 路径 | 默认 deepworks；保留 MCP |
| R5 | 工作区绑定 DeepWorks 知识工作区 | `.opencode/deepworks.json:6` `preset=starter`；knowledge 插件要求 `knowledge` | ❌ | 独立 knowledge 工作区 |
| R6 | 有可用的知识检索工具 | 知识库插件拒绝非 knowledge workspace；当前无可用 knowledge 工具 | ❌ | 接入 knowledge MCP |
| R7 | 有 LifeOS 领域 Skill | `.opencode/skills` 13 个，全部通用/UI；领域 0 | ❌ | 补 3 个领域 Skill |
| R8 | 有可演示的 Skill/Command 工作流 | `.opencode/command` 不存在；command 0 | ❌ | 补 3 个 command + 1 条 e2e |
| R9 | Main Agent 负责意图理解与规划 | 默认 `agent_local` 在进程内做意图/规划；DeepWorks 路径才由 `lifeos` 做 | ❌ 默认路径 | 默认 deepworks；规则下沉到 Skill |
| R10 | 工具选择由 Agent 决策，而非前端硬编码 | 两条路径都是模型 function calling；本地在进程内执行 | ◐ 决策是模型，执行不在平台 | 保留模型决策；默认走平台 |
| R11 | 多步任务可跨工具编排 | DeepWorks 轨迹 3 个工具；本地 3 个工具；无固定工作流 | ◐ 即兴编排，无资产 | Skill/Command 固化 |
| R12 | 副作用可追溯（工具轨迹、审计） | `chat_messages.meta` 只存工具名/状态；无参数/输出；audit 有提案记录 | ◐ 可追溯但不完整 | 持久化 trace 摘要 |
| R13 | 高风险写入只生成提案 | `lifeos.md:47-59`；`services` 提案链路；`agent_local` 提示词 | ✅ 服务层；受 R14 影响 | 保持；端到端收紧 |
| R14 | 审批只能由 UI/HTTP 触发 | `mcp_server.py:663-675` 暴露 approve/reject；`855-860` 引导模型调用；51 工具 | ❌ | 从 MCP 移除；只留 HTTP |
| R15 | Agent 无文件编辑、shell、网络权限 | `lifeos.md:5-10` deny；但默认 `deepworks` 全权限 | ✅ `lifeos`；受 R3 影响 | 默认切 `lifeos` |
| R16 | 运行态可复现；UI 显示真实 engine；文档一致 | `agent_bridge.py:20` 写死 51872；`app.js:1372` 判断值不匹配；`ARCHITECTURE.md:46`、`FEATURES.md:196` 失真 | ◐ | 动态发现；UI 徽标；改文档 |

**统计**：✅ 2 项（均有范围限定）· ◐ 7 项 · ❌ 7 项。  
**解读**：不是“没有能力”，而是“默认接线 + 平台资产”没有对齐赛题。P0 四项改完，R1/R2/R3/R4/R9/R14 会直接转为 ✅ 或 ◐→✅。

---

## 9. 运行态与硬证据

### 9.1 运行态快照

实测时间：2026-11-16 21:27（Asia/Shanghai）。

| 对象 | 实测值 | 含义 |
| --- | --- | --- |
| DeepWorks | `0.14.0`；Server `:54371`；opencode `:56609`；内置浏览器 `:9228` | 平台在跑 |
| LifeOS | `:8848`；pid `50800`；Python `3.14.7` | Web/API 在跑 |
| Workspace | `ws_dd8c6914e705`；`D:\LifeOS`；`preset=starter` | 知识库不可用 |
| Agent 列表 | `deepworks`(primary, allow all)、`lifeos`(primary, deny edit/bash/webfetch/question)、`build`、`plan`、`explore`、`general`、`compaction`、`summary` | 正确的 Agent 存在，但不是默认 |
| MCP | `lifeos` · stdio · connected · 51 工具 | 含 approve/reject |
| Skills | 13 个；领域 0 | 全是通用/UI 类 |
| Commands | 0；`.opencode/command` 不存在 | 无工作流资产 |
| Context | 67,431 字节；pending proposals 44,309 字节 | 提案 payload 占 65.7% |
| 待审提案 | `prop_2d07f6d9c7`；16 门课 / 196 个日程；payload 38,560 字节；`expires_at=2026-11-17T21:25:32` | 上下文膨胀主因 |

### 9.2 三条硬证据

#### 证据 A：默认 engine 是 local

`lifeos/api.py:512-523`：

```python
# 默认走网页端独立 Agent；需要复刻 DeepWorks 的 Agent 时传 engine=deepworks
engine = str(payload.get("engine") or os.environ.get("LIFEOS_CHAT_ENGINE") or "local").lower()
if engine == "deepworks":
    result = await asyncio.to_thread(agent_bridge.chat, ...)
try:
    result = await asyncio.to_thread(agent_local.chat, ...)
```

前端 `web/app.js:1443-1449` 不传 engine。两者叠加，默认必进 `agent_local`。

#### 证据 B：`agent_local` 明确说“不依赖 DeepWorks”

`lifeos/agent_local.py:150-156`：

```python
return (text.strip() + "\n\n"
        "## 运行环境\n"
        "你现在运行在 LifeOS 网页端，是独立 Agent，不依赖 DeepWorks。\n"
        "- 只能通过 lifeos_* 工具读写数据；不要声称自己改过文件、跑过命令。\n"
        ...
```

这不是“规则降级”，而是一个完整的独立 Agent：它有自己的系统提示、模型调用、8 轮工具循环和 12,000 字符截断。

#### 证据 C：`default_agent` 不是 `lifeos`

`opencode.jsonc:3`：

```jsonc
"default_agent": "deepworks",
```

运行态 agent 列表显示 `deepworks` 为 `allow all`（含 bash/edit）；`lifeos` 才是受限 Agent。  
注意：bridge 路径在 `agent_bridge.py:192` 显式传 `agent: "lifeos"`，所以两者影响的是不同入口，不能混为一谈（见第 4 节）。

### 9.3 上下文 67 KB / 73 KB 截断

`lifeos/services.py:1556-1585` 的 `context_retrieve()` 直接返回完整提案：

```python
"pending_proposals": proposal_list("pending"),
```

`proposal_list()` 在 `services.py:1000-1014` 会把 `payload` 反序列化后整条返回，没有摘要化。  
当前待审课表提案的 payload 是 38,560 字节，导致：

| 指标 | 数值 | 说明 |
| --- | --- | --- |
| `/api/context` 总字节 | 67,431 | 一次上下文读取 |
| pending proposals 字节 | 44,309 | 占总量的 65.7% |
| 单条课表提案 payload | 38,560 | 16 门课 / 196 个日程 |
| DeepWorks 工具输出 | 73,014 字节 | 平台侧被截断 |
| 本地工具结果上限 | 12,000 字符 | `agent_local.py:39` |

> 口径说明：67,431 是 `/api/context` 响应体的字节数；73,014 是 DeepWorks 侧工具输出的观测值，包含协议封装，且请求范围可能不同，两者不是同一测量对象。结论是两侧都发生截断，且 Agent 看到的切片不同。

**后果**：

1. DeepWorks Agent 拿到的上下文被平台截断，可能看不到完整任务/提案。
2. 本地 Agent 只看到前 12,000 字符，和 DeepWorks 看到的不是同一份上下文。
3. 同一句话在两条路径上答案不同，评审会怀疑数据不一致；实际是截断和工具选择不同。
4. 每次对话都携带 44 KB 的提案 payload，token 成本和延迟都被浪费。

### 9.4 UI 不可见：默认 Agent 没有标识

`web/app.js:1368-1373`：

```js
function chatMessage(m) {
  ...
  const engine = m.engine === "local"
    ? `<span class="trace-chip">本地规则引擎${m.degraded ? "（Agent 暂不可用）" : ""}</span>` : "";
```

实际返回值：

- `agent_local.available()` → `engine: "local-agent"`（`agent_local.py:132`）
- `agent_local.chat()` → `engine: "local-agent"`（`agent_local.py:393`）
- `agent_bridge.chat()` → `engine: "main-agent"`（`agent_bridge.py:232`）
- `agent_bridge.local_reply()` → `engine: "local"`（`agent_bridge.py:264, 283`）

所以只有**降级规则引擎**会显示徽标；默认的完整本地 Agent 反而不显示。页面文案 `app.js:1400` 写“消息会交给 Main Agent”，设置页 `app.js:3127` 写“Main Agent 已连接”，都会让人误以为默认走 DeepWorks。

### 9.5 同一句话，两条链路

问题：**“今天还有什么安排？只回答，不要新建任何任务。”**

| 维度 | 默认路径 | DeepWorks 路径 |
| --- | --- | --- |
| 请求 | 不传 engine | `{"engine": "deepworks"}` |
| 返回 engine | `local-agent` | `main-agent` |
| Session | `cs_d966b4144b` | `ses_e1b766050ffeMdI6oPyBfK19P7` |
| 工具 | `context_retrieve`、`event_list`、`task_list`，全部 completed | `lifeos_lifeos_context_retrieve`、`event_list`、`task_list`，全部 completed |
| 回复 | “今天（11/16）的安排只有两项，而且都已完成：早上 8:00 的英语口语跟读 10 分钟、中午 12:30 的力量训练 45 分钟；今天没有日程，也没有其他待办。现在 21:27，今天已经收尾了。明天 8:00 有英语口语，14:00 要跑通端到端演示脚本，19:00 是微积分作业（周三截止）。” | “今天（11月16日，周一）日历和任务里都没有安排，是一个干净的晚上。如果你想到什么要记的，跟我说一声我再落库；现在不新建任何东西。” |
| 差异原因 | `context_retrieve` 前 12,000 字符包含已完成任务；回复基于完整语义 | `task_list` 传了 `status=open`，已完成任务被过滤；`event_list` 当天为 0；`context_retrieve` 73,014 字节被截断 |

**关键判断**：不是数据库不一致，而是：

1. **工具选择不同**：DeepWorks 调了 `task_list(status=open)`，只看未完成；本地路径通过 `context_retrieve` 看到了已完成任务。
2. **状态过滤不同**：`open` 过滤掉 `done`，回答“没有安排”在“未完成”语义下是对的，但用户问的是“今天还有什么安排”，已完成也应该提一句。
3. **截断不同**：DeepWorks 73,014 字节、本地 12,000 字符，看到的上下文不是同一份。
4. **Agent 不同**：一个在 DeepWorks，一个在 FastAPI 进程内，工具命名还被 opencode 双重前缀（`lifeos_lifeos_*`）。

这四条叠加，导致同一句话两个答案。评审如果同时看到两次演示，会直接质疑“到底哪个是真的”。

---

## 10. 风险与最小调整

### 10.1 风险分级

| 级别 | 问题 | 证据 | 影响 | 最小动作 |
| --- | --- | --- | --- | --- |
| P0 | 默认对话不进 DeepWorks | `api.py:513`；`app.js:1443-1449` | 赛题核心叙事不成立 | 默认 engine 改 `deepworks` |
| P0 | 默认 Agent 权限过大 | `opencode.jsonc:3`；运行态 `deepworks` = allow all | DeepWorks 自有聊天可 bash/edit | `default_agent=lifeos` |
| P0 | MCP 暴露审批工具 | `mcp_server.py:663-675, 855-860`；51 工具含 approve/reject | 模型可绕过用户审批 | 从 MCP 移除，只留 HTTP |
| P0 | 上下文 67 KB / 73 KB 截断 | `services.py:1556-1585`（1575 行） | Agent 看不到完整信息，答案不稳定 | 提案摘要化 + 分页 |
| P1 | 知识库 / Skill 工作流缺位 | `preset=starter`；13 个通用/UI Skill；0 command | 赛题“知识库 + 编排”不成立 | 独立 knowledge 工作区；3 Skill + 3 command |
| P1 | 桥接端口失效 + UI 不可见 | `agent_bridge.py:20` 默认 51872；`app.js:1372` 值不匹配 | 演示环境稍变就静默降级；用户不知道走哪条 | 动态发现端口/token；UI 显示真实 engine |
| P2 | 文档与实现不符 | `ARCHITECTURE.md:46`；`FEATURES.md:196` | 误导评审与维护 | 改成“独立 Agent 默认路径”，同步端口/工具数 |

### 10.2 建议顺序（先讲清，再补资产）

**第 1 步：把默认路径切到 DeepWorks（P0，最小改动）**

- 方案 A（不改代码）：启动时设 `LIFEOS_CHAT_ENGINE=deepworks`。
- 方案 B（推荐）：把 `api.py:513` 的默认值改为 `"deepworks"`，本地路径仅在显式 `engine=local` 或 DeepWorks 不可用时启用。
- 给 `api.py:514-519` 的 DeepWorks 分支加 `try/except`：桥接失败时显式降级到 `agent_local`，在响应里标记 `degraded=true` 与原因，并在 UI 显示；不要静默降级。
- 同时修 `agent_bridge.py:20` 的默认端口：从 `%APPDATA%\com.deepexi.deepworks\deepworks-port-state.json` 读取 `workspacePorts["d:/lifeos"]`，token 从 `deepworks-server-tokens.json` 读取；env 仍可覆盖。
- 验证：`POST /api/chat` 不传 engine，返回 `engine: "main-agent"`；UI 工具轨迹来自 DeepWorks session。

**第 2 步：收紧 Agent 与审批（P0）**

- `opencode.jsonc:3` 改 `"default_agent": "lifeos"`；保留 `deepworks` 仅用于构建/通用任务。
- `mcp_server.py` 移除 `lifeos_proposal_approve` / `lifeos_proposal_reject`（51 → 49），同步移除 `TOOL_MAP` 条目。
- 改 `initialize.instructions`：不要再让模型调用 approve，改成“高风险变更返回提案，请用户在界面上点确认卡”。
- 改 `.opencode/agents/lifeos.md:52-59`：用户说“同意”后，也由 UI 审批，不由模型调用工具。
- 验证：`tools/list` 无 approve/reject、数量 49；高风险写入后提案保持 `pending`，直到 HTTP approve。

**第 3 步：上下文摘要化（P0）**

- `context_retrieve()` 的 `pending_proposals` 改成摘要：`id`、`kind`、`title`、`status`、`expires_at`、`payload_bytes`、`item_count`，不返回完整 `payload`。
- 增加 `detail=summary|full` 参数；默认 `summary`；完整详情按需 `proposal_get`。
- 对 `tasks`、`events`、`memories` 加默认条数与分页；避免一次返回 196 个日程。
- 验证：`/api/context` < 20 KB；Agent 仍能回答“今天有什么安排”和“有哪些待审提案”。

**第 4 步：补平台资产（P1）**

- 建立独立 `knowledge` 工作区（`preset=knowledge`），索引 `docs/`、领域笔记、历史周报；不要直接改当前 coding workspace 的 preset，避免影响 MCP/session。
- 补 3 个 LifeOS Skill：
  1. `lifeos-intake`：意图分类、澄清、低风险写入路由；
  2. `lifeos-weekly-review`：读目标/任务/健康，生成周报与调整提案；
  3. `lifeos-timetable`：OCR → 解析 → 回显 → 导入提案。
- 补 3 个 command：`/today`、`/week`、`/import-timetable`（或 `/review`）。
- 验证：在 DeepWorks 里用 command 跑通一条“检索 → 提案 → 用户确认 → 写入”的端到端流程。

**第 5 步：可观测与文档（P1/P2）**

- UI 统一 engine 徽标：`deepworks` / `local-agent` / `local-rule`，默认路径必须可见。
- `chat_messages.meta` 增加工具参数摘要、结果字节数、trace id；不要存完整 payload。
- 更新 `docs/ARCHITECTURE.md:46`、`docs/FEATURES.md:196`：`agent_local` 是“独立 Agent 默认路径/离线降级”，不是“规则降级”。
- 更新 phase0 报告的端口（51872 → 动态发现）。
- 加一条 e2e：不传 engine，断言 `engine=main-agent`、`mcp tool` 轨迹存在、无 approve 工具。

### 10.3 不建议做的事

- **不要删除 `agent_local`**：它是离线/降级路径，保留有价值；但必须改成显式 fallback，并在 UI 标注。
- **不要直接把 `preset` 从 `starter` 改成 `knowledge`**：可能影响当前 workspace 的 MCP/session；先建独立 knowledge 工作区验证。
- **不要只改 UI 文案**：把“Main Agent”改成“本地 Agent”能减少误解，但不解决赛题合规；默认链路必须切。
- **不要用 73 KB / 12 KB 的截断结果做评测**：先摘要化，再谈 Agent 能力。

---

## 11. 目标架构

![目标架构](diagrams/target-architecture.svg)

> 图 2：目标架构。DeepWorks 负责 Agent 运行时与编排；`lifeos` Agent + Skill/Command 负责意图、规划、工具选择；MCP 只暴露 49 个业务工具；审批只走 HTTP UI；知识库独立工作区；端口/token 动态发现。

目标链路：

1. 用户在 LifeOS 网页说话（默认 `engine=deepworks`）。
2. `agent_bridge` 动态发现 DeepWorks 端口/token，创建/复用 opencode session。
3. `lifeos` Agent 读取人设与 Skill，先 `context_retrieve`（摘要），必要时查知识库。
4. Agent 选择工具，经 MCP 调用 `services`；高风险写入返回提案。
5. 用户在 UI 点“同意/先不要”；只有 HTTP 审批能执行提案。
6. Agent 把结果、工具轨迹、提案状态返回 UI；UI 显示真实 engine 徽标。
7. 离线/DeepWorks 不可用时，才显式降级到 `agent_local`，并明确标注“本地 Agent”。

---

## 12. 最终判断

### 12.1 对赛题的三条硬要求

| 要求 | 当前状态 | 判断 |
| --- | --- | --- |
| Agent 必须运行在 DeepWorks 内 | 显式 `engine=deepworks` 时满足；默认不满足 | **默认不合规** |
| 接入知识库 | `preset=starter`，知识工具被拒绝 | **不合规** |
| Skill / 工作流编排 | 13 个通用/UI Skill；0 个领域 Skill；0 command | **不合规** |

### 12.2 但这不是“从零开始”

已经具备的底座：

- `lifeos` Agent 的权限边界是正确的（edit/bash/webfetch/question deny）。
- MCP stdio 已连接，51 个工具覆盖目标/任务/日程/健康/宠物/提案。
- `services.py` 是业务唯一入口，SQLite 31 张表，提案/审计链路完整。
- 两条链路都实测跑通，DeepWorks 路径能返回 `main-agent` 与工具轨迹。
- 当前/目标架构图、运行态证据、真实截图都已落盘。

**问题在接线，不在能力。**  
把默认 engine、default_agent、MCP 审批、上下文摘要这四个 P0 改完，再把 knowledge 工作区和 3 个领域 Skill/Command 补上，就能把叙事从“LifeOS 自己带了一个 Agent”改成“DeepWorks 托管 LifeOS 的领域 Agent”。

### 12.3 一句话给评审

> LifeOS 的业务能力已经跑通；当前默认对话仍由 LifeOS 进程内的独立 Agent 完成，DeepWorks 主 Agent 需要显式切换。知识库与领域 Skill/Command 尚未接入。按本报告 P0 四项调整后，默认链路即可回到 DeepWorks，并保留现有 MCP、SQLite、提案审批能力。

---

## 13. 证据索引

### 13.1 交付物

| 文件 | 内容 |
| --- | --- |
| `README.md` | 本报告 |
| `evidence.html` | 证据仪表盘（结论、双链路、硬证据、运行态、风险、截图） |
| `evidence/runtime.json` | 脱敏运行态与轨迹数据（无 token） |
| `diagrams/current-architecture.svg` | 当前实际架构 |
| `diagrams/target-architecture.svg` | 目标架构 |
| `screenshots/01-home.png` | 首页：独立 Agent 已连接、待审课表提案 |
| `screenshots/02-chat-live-trace.png` | 对话页：Main Agent 文案 + 工具 chip |
| `screenshots/03-runtime-evidence.png` | 证据页全页截图 |

### 13.2 关键源码位置

| 主题 | 文件:行 |
| --- | --- |
| 默认 engine | `lifeos/api.py:512-523` |
| 默认 Agent 系统提示 | `lifeos/agent_local.py:150-156` |
| 本地工具截断/轮数 | `lifeos/agent_local.py:37-40` |
| bridge 默认端口/Agent | `lifeos/agent_bridge.py:20-24` |
| bridge 显式 agent | `lifeos/agent_bridge.py:191-192` |
| bridge 返回 engine | `lifeos/agent_bridge.py:229-235` |
| 降级返回 engine | `lifeos/agent_bridge.py:256-289` |
| 前端请求不传 engine | `web/app.js:1443-1449` |
| 前端 engine 徽标 | `web/app.js:1372-1373` |
| Main Agent 文案 | `web/app.js:1400`、`3127` |
| 默认 Agent 配置 | `opencode.jsonc:3` |
| 受限 Agent 权限 | `.opencode/agents/lifeos.md:5-10` |
| 审批规则 | `.opencode/agents/lifeos.md:52-59` |
| MCP 工具表 | `lifeos/mcp_server.py:545-824` |
| MCP approve/reject | `lifeos/mcp_server.py:663-675` |
| MCP initialize 指令 | `lifeos/mcp_server.py:855-860` |
| 上下文完整提案 | `lifeos/services.py:1556-1585`（1575 行） |
| 提案列表反序列化 | `lifeos/services.py:1000-1014` |
| 知识库 preset | `.opencode/deepworks.json:6` |
| 文档失真 | `docs/ARCHITECTURE.md:46`、`docs/FEATURES.md:196` |

### 13.3 复现命令（脱敏）

```powershell
# 1. 默认路径：不传 engine
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8848/api/chat `
  -ContentType application/json `
  -Body '{"text":"今天还有什么安排？只回答，不要新建任何任务。"}'

# 2. DeepWorks 路径：显式 engine
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8848/api/chat `
  -ContentType application/json `
  -Body '{"text":"今天还有什么安排？只回答，不要新建任何任务。","engine":"deepworks"}'

# 3. Agent 状态
Invoke-RestMethod http://127.0.0.1:8848/api/agent/status
```

> DeepWorks Server 需要 `Authorization: Bearer <token>`，token 从 `deepworks-server-tokens.json` 读取；报告中不输出明文。opencode `:56609` 需要 workspace Basic Auth，Bearer 会 401。

---

## 附录 A：13 个 Skill（全部通用/UI 类）

`baseline-ui`、`component-canvas`、`create-canvas`、`create-design-md`、`fixing-accessibility`、`fixing-metadata`、`fixing-motion-performance`、`frontend-design`、`impeccable`、`improve-ui`、`skill-creator`、`ui-skills-root`、`ui-ux-pro-max`。

**LifeOS 领域 Skill：0。**

## 附录 B：51 个工具中的审批工具

- `lifeos_proposal_list`
- `lifeos_proposal_approve` ← 应从 MCP 移除
- `lifeos_proposal_reject` ← 应从 MCP 移除

移除后应为 **49** 个工具。  
注意：`mcp_server.py:855-860` 的 `initialize.instructions` 目前明确引导模型调用 `lifeos_proposal_approve`；移除工具后必须同步改文案，否则模型会调用不存在的工具。

## 附录 C：工具命名差异

DeepWorks 路径的工具名会被 opencode 双重前缀：

- 本地：`lifeos_context_retrieve`
- DeepWorks 轨迹：`lifeos_lifeos_context_retrieve`

这不是功能 bug，但会让评审误以为有两个工具。UI 已经用 `.replace("lifeos_", "")` 去掉一层（`web/app.js:1371`）；报告和演示时建议统一展示为短名。
