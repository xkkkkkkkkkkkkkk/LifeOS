"""网页端独立 Agent：不经过 DeepWorks / opencode，自己跑模型并直接调用 LifeOS 工具层。

链路：
    web 聊天 → POST /api/chat → 本模块 → OpenAI 兼容模型
             → tool_calls → lifeos.mcp_server.TOOLS 的 handler（同进程）
             → 结果回填模型 → 文本回复 → 写入 chat_messages

和 Main Agent 的区别：
- 会话存在本地 `chat_sessions` / `chat_messages`，不创建 opencode session；
- 不依赖 DEEPWORKS_SERVER_URL / workspace，网页端可以单独部署；
- 工具与审批规则完全复用（高风险仍然只出 proposal）。

配置（环境变量，均可选）：
    LIFEOS_LLM_BASE_URL   默认 https://tokenhub.deepexios.cn/gateway/api/v1
    LIFEOS_LLM_API_KEY    默认取 CUSTOM_PROVIDER_TJUSZ_API_KEY / OPENAI_API_KEY
    LIFEOS_LLM_MODEL      默认 DeepSeek-V4.1-Flash
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import services as svc
from .db import new_id, now_iso, read, tx

DEFAULT_BASE_URL = "https://tokenhub.deepexios.cn/gateway/api/v1"
DEFAULT_MODEL = "DeepSeek-V4.1-Flash"
ROOT = Path(__file__).resolve().parent.parent
SYSTEM_PROMPT_PATH = ROOT / ".opencode" / "agents" / "lifeos.md"

MAX_TOOL_ROUNDS = 8
MAX_HISTORY_MESSAGES = 20
MAX_TOOL_RESULT_CHARS = 12000
REQUEST_TIMEOUT = 120


class AgentUnavailable(RuntimeError):
    pass


# ---------------------------------------------------------------- 配置

_AUTH_CACHE: dict[str, tuple[float, str]] = {}


def _auth_json_paths() -> list[Path]:
    """DeepWorks 把 opencode 的凭据放在自己的 xdg 目录里，这里只读不写。"""
    paths: list[Path] = []
    explicit = os.environ.get("LIFEOS_AUTH_JSON")
    if explicit:
        paths.append(Path(explicit))
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        paths.append(Path(xdg) / "opencode" / "auth.json")
    appdata = os.environ.get("APPDATA")
    if appdata:
        paths.append(Path(appdata) / "com.deepexi.deepworks" / "deepworks-engine-data"
                     / "xdg" / "data" / "opencode" / "auth.json")
    paths.append(Path.home() / ".local" / "share" / "opencode" / "auth.json")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        paths.append(Path(local) / "opencode" / "auth.json")
    return paths


def _key_from_auth_json() -> str:
    """复用 DeepWorks 已登录的 provider 凭据（默认 dth），不复制、不落盘、不打印。"""
    provider = os.environ.get("LIFEOS_LLM_PROVIDER") or "dth"
    for path in _auth_json_paths():
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        cached = _AUTH_CACHE.get(str(path))
        if cached and cached[0] == mtime:
            if cached[1]:
                return cached[1]
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        entry = data.get(provider) or {}
        key = str(entry.get("key") or "").strip()
        if not key:
            # provider 名字对不上时，退回第一个带 key 的条目
            key = next((str(v.get("key")).strip() for v in data.values()
                        if isinstance(v, dict) and v.get("key")), "")
        _AUTH_CACHE[str(path)] = (mtime, key)
        if key:
            return key
    return ""


def _api_key() -> str:
    """显式配置优先；否则直接用 DeepWorks 已登录 provider 的 key。"""
    explicit = (os.environ.get("LIFEOS_LLM_API_KEY") or "").strip()
    if explicit:
        return explicit
    key = _key_from_auth_json()
    if key:
        return key
    # 环境变量兜底：跳过 "123" 这类占位符
    for name in ("OPENAI_API_KEY", "CUSTOM_PROVIDER_TJUSZ_API_KEY"):
        value = (os.environ.get(name) or "").strip()
        if value and (value.startswith("sk-") or len(value) >= 32):
            return value
    return ""


def _base_url() -> str:
    base = (os.environ.get("LIFEOS_LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"


def _model() -> str:
    return os.environ.get("LIFEOS_LLM_MODEL") or DEFAULT_MODEL


def available() -> dict:
    key = _api_key()
    return {
        "available": bool(key),
        "engine": "local-agent",
        "model": _model(),
        "base": _base_url().rsplit("/chat/completions", 1)[0],
        "error": None if key else (
            "没有可用的模型密钥：请在 DeepWorks 里登录 provider，"
            "或设置 LIFEOS_LLM_API_KEY / LIFEOS_AUTH_JSON"),
    }


# ---------------------------------------------------------------- 系统提示

def system_prompt() -> str:
    """复用 DeepWorks 里的 agent 人设，保证两端口径一致。"""
    try:
        text = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
        text = re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.S)
    except OSError:
        text = "你是「井井」，LifeOS 的个人生活陪伴 Agent。"
    try:
        from . import services as svc
        user_name = svc.user_profile().get("name") or "小井"
    except Exception:  # noqa: BLE001 - 读不到资料时用中性称呼
        user_name = ""
    address = (
        f'- 用户希望被称呼为「{user_name}」；自然地用这个名字称呼，不要每句都叫。\n'
        if user_name else ""
    )
    return (text.strip() + "\n\n"
            "## 运行环境\n"
            "你现在运行在 LifeOS 网页端，是独立 Agent，不依赖 DeepWorks。\n"
            "- 只能通过 lifeos_* 工具读写数据；不要声称自己改过文件、跑过命令。\n"
            "- 每次回答前先调用 lifeos_context_retrieve；不确定的字段不要编。\n"
            f"{address}"
            "- 高风险操作会返回 pending_approval，这时只说明你拟了什么、等用户确认。\n"
            "- 用户纠正你时（识别错了、删掉刚才的），先确认再动数据。\n")


# ---------------------------------------------------------------- 模型调用

def _post_chat(payload: dict) -> dict:
    key = _api_key()
    if not key:
        raise AgentUnavailable(available()["error"] or "未配置模型密钥")
    request = urllib.request.Request(
        _base_url(),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise AgentUnavailable(f"模型接口 HTTP {exc.code}：{detail}") from exc
    except urllib.error.URLError as exc:
        raise AgentUnavailable(f"无法连接模型接口：{exc.reason}") from exc
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AgentUnavailable(f"模型返回非 JSON：{raw[:200]}") from exc
    choices = body.get("choices") or []
    if not choices:
        raise AgentUnavailable(f"模型没有返回 choices：{raw[:200]}")
    return choices[0].get("message") or {}


def _tool_specs() -> list[dict]:
    from . import mcp_server

    specs = []
    for tool in mcp_server.TOOLS:
        specs.append({
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool.get("description") or tool["name"],
                "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
            },
        })
    return specs


def _run_tool(name: str, raw_args: str) -> tuple[dict, dict]:
    """执行一个工具，返回 (结果, trace)。"""
    from . import mcp_server

    trace = {"tool": name, "status": "completed", "title": "", "error": None}
    tool = mcp_server.TOOL_MAP.get(name)
    if not tool:
        trace.update(status="error", error=f"未知工具：{name}")
        return {"error": f"未知工具：{name}"}, trace
    try:
        args = json.loads(raw_args) if raw_args and raw_args.strip() else {}
        if not isinstance(args, dict):
            raise ValueError("工具参数必须是 JSON 对象")
    except (json.JSONDecodeError, ValueError) as exc:
        trace.update(status="error", error=f"参数解析失败：{exc}")
        return {"error": f"参数解析失败：{exc}"}, trace
    try:
        result = tool["handler"](args)
        if not isinstance(result, (dict, list)):
            result = {"result": result}
        trace["title"] = str((result or {}).get("summary") or (result or {}).get("status") or "")[:80] \
            if isinstance(result, dict) else ""
        proposal_id = None
        if isinstance(result, dict):
            nested = result.get("proposal") if isinstance(result.get("proposal"), dict) else {}
            proposal_id = result.get("proposal_id") or nested.get("id")
        if proposal_id:
            trace["proposal_id"] = proposal_id
        return result, trace
    except Exception as exc:  # noqa: BLE001 - 工具异常回填给模型，让它解释
        trace.update(status="error", error=str(exc))
        return {"error": str(exc)}, trace


def _serialize(result: Any) -> str:
    try:
        text = json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = json.dumps({"result": str(result)}, ensure_ascii=False)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        text = text[:MAX_TOOL_RESULT_CHARS] + "…（结果过长已截断）"
    return text


# ---------------------------------------------------------------- 会话存储

def _session_exists(session_id: str) -> bool:
    with read() as conn:
        return conn.execute("SELECT 1 FROM chat_sessions WHERE id=?", (session_id,)).fetchone() is not None


def ensure_session(session_id: str | None, title: str | None = None) -> str:
    if session_id and _session_exists(session_id):
        return session_id
    sid = new_id("cs")
    now = now_iso()
    with tx() as conn:
        conn.execute("INSERT OR IGNORE INTO users(id, display_name, timezone, created_at)"
                     " VALUES(?,?,?,?)", (svc.DEFAULT_USER, "LifeOS", "Asia/Shanghai", now))
        conn.execute("INSERT INTO chat_sessions(id, user_id, title, engine, created_at, updated_at)"
                     " VALUES(?,?,?,?,?,?)",
                     (sid, svc.DEFAULT_USER, (title or "网页对话")[:40], "local", now, now))
    return sid


def _save_message(session_id: str, role: str, content: str, meta: dict | None = None) -> None:
    now = now_iso()
    with tx() as conn:
        conn.execute("INSERT INTO chat_messages(id, session_id, role, content, meta, created_at)"
                     " VALUES(?,?,?,?,?,?)",
                     (new_id("cm"), session_id, role, content,
                      json.dumps(meta, ensure_ascii=False) if meta else None, now))
        conn.execute("UPDATE chat_sessions SET updated_at=? WHERE id=?", (now, session_id))
        if role == "user":
            conn.execute("UPDATE chat_sessions SET title=?"
                         " WHERE id=? AND (title IS NULL OR title='' OR title='网页对话')",
                         (content.strip()[:30], session_id))


def _history_messages(session_id: str) -> list[dict]:
    with read() as conn:
        rows = conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id=? AND role IN ('user','assistant')"
            " ORDER BY created_at DESC LIMIT ?", (session_id, MAX_HISTORY_MESSAGES)).fetchall()
    return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]


def history(session_id: str | None = None) -> dict:
    if not session_id or not _session_exists(session_id):
        return {"session_id": session_id, "messages": []}
    with read() as conn:
        rows = conn.execute(
            "SELECT role, content, created_at FROM chat_messages"
            " WHERE session_id=? AND role IN ('user','assistant') ORDER BY created_at",
            (session_id,)).fetchall()
    return {"session_id": session_id,
            "messages": [{"role": r["role"], "text": r["content"], "created": r["created_at"],
                          "engine": "local-agent" if r["role"] == "assistant" else None}
                         for r in rows]}


# ---------------------------------------------------------------- 主循环

def chat(text: str, session_id: str | None = None, timeout: float = REQUEST_TIMEOUT,
         context: str | None = None) -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("消息为空")
    if not _api_key():
        raise AgentUnavailable(available()["error"] or "未配置模型密钥")

    sid = ensure_session(session_id, text)
    _save_message(sid, "user", text)

    messages: list[dict] = [{"role": "system", "content": system_prompt()}]
    if context and str(context).strip():
        messages.append({
            "role": "system",
            "content": (
                "用户从宠物浮层进入了对话。以下是这只数字伙伴的当前状态，"
                "请用它的名字和陪伴口吻回应，但不要编造没给出的数据：\n"
                f"{str(context).strip()[:800]}"
            ),
        })
    messages += _history_messages(sid)
    if not messages or messages[-1].get("content") != text:
        messages.append({"role": "user", "content": text})

    tools = _tool_specs()
    traces: list[dict] = []
    reply = ""
    deadline = time.time() + timeout

    for _ in range(MAX_TOOL_ROUNDS):
        if time.time() > deadline:
            break
        message = _post_chat({
            "model": _model(),
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.3,
            "max_tokens": 4096,
            "stream": False,
        })
        tool_calls = message.get("tool_calls") or []
        content = (message.get("content") or "").strip()
        if not tool_calls:
            reply = content
            break

        messages.append({
            "role": "assistant",
            "content": content,
            "tool_calls": tool_calls,
        })
        for call in tool_calls:
            function = call.get("function") or {}
            result, trace = _run_tool(function.get("name") or "", function.get("arguments") or "{}")
            trace["id"] = call.get("id")
            traces.append(trace)
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id"),
                "content": _serialize(result),
            })
    else:
        # 轮数用尽：再要一次纯文本总结，避免把工具 JSON 抛给用户
        message = _post_chat({"model": _model(), "messages": messages,
                              "temperature": 0.3, "max_tokens": 2048, "stream": False})
        reply = (message.get("content") or "").strip()

    if not reply:
        reply = ("我执行了操作，但没能生成文字回复。"
                 if traces else "我没能生成回复，换个说法再试一次？")

    _save_message(sid, "assistant", reply, {"tools": traces} if traces else None)
    proposals: list[dict] = []
    seen_ids: list[str] = []
    for trace in traces:
        pid = trace.get("proposal_id")
        if pid and pid not in seen_ids:
            seen_ids.append(pid)
    if seen_ids:
        from . import services as svc
        for pid in seen_ids:
            item = svc.proposal_get(pid)
            if item:
                proposals.append(item)
    return {"session_id": sid, "reply": reply, "engine": "local-agent", "tools": traces,
            "proposals": proposals}


if __name__ == "__main__":  # 手动试跑：python -m lifeos.agent_local "今天有什么安排"
    import sys

    print(json.dumps(chat(sys.argv[1] if len(sys.argv) > 1 else "你好"), ensure_ascii=False, indent=2))
