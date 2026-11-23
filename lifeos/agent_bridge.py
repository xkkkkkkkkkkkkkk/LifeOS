"""Main Agent 桥接层。

UI 的对话不直接调模型，而是转给 DeepWorks 里的 opencode 会话（Main Agent），
由 Agent 通过 LifeOS MCP 工具读写数据库。这样"聊天 → 工具 → 落库"是同一条链路。

任何一步失败都会降级到本地规则引擎（intake），保证演示不会白屏。
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SERVER_URL = os.environ.get("DEEPWORKS_SERVER_URL", "http://127.0.0.1:51872").rstrip("/")
SERVER_TOKEN = os.environ.get("DEEPWORKS_SERVER_TOKEN", "")
WORKSPACE_ID = os.environ.get("LIFEOS_WORKSPACE_ID", "ws_dd8c6914e705")
WORKSPACE_DIR = os.environ.get("LIFEOS_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AGENT_NAME = os.environ.get("LIFEOS_AGENT", "lifeos")
AGENT_PROVIDER = os.environ.get("LIFEOS_AGENT_PROVIDER", "dth")
AGENT_MODEL = os.environ.get("LIFEOS_AGENT_MODEL", "DeepSeek-V4.1-Flash")

_session_cache: dict[str, str] = {}


class AgentUnavailable(RuntimeError):
    pass


def _http(url: str, method: str = "GET", body: dict | None = None,
          headers: dict | None = None, timeout: float = 30) -> Any:
    data = None
    hdrs = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    request = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise AgentUnavailable(f"HTTP {exc.code} {url} :: {detail}") from exc
    except urllib.error.URLError as exc:
        raise AgentUnavailable(f"无法连接 {url}：{exc.reason}") from exc
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _unwrap(payload: Any) -> Any:
    if isinstance(payload, dict) and "data" in payload and len(payload) <= 3:
        return payload["data"]
    return payload


def _auth_header(username: str | None, password: str | None) -> dict:
    if username:
        token = base64.b64encode(f"{username}:{password or ''}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}"}
    if SERVER_TOKEN:
        return {"Authorization": f"Bearer {SERVER_TOKEN}"}
    return {}


def workspace_info() -> dict:
    headers = {"Authorization": f"Bearer {SERVER_TOKEN}"} if SERVER_TOKEN else None
    payload = _unwrap(_http(f"{SERVER_URL}/workspaces", headers=headers))
    items = payload if isinstance(payload, list) else (payload or {}).get("workspaces") or []
    target = None
    for item in items:
        if item.get("id") == WORKSPACE_ID:
            target = item
            break
    if target is None and items:
        target = items[0]
    if not target:
        raise AgentUnavailable("没有找到可用的 workspace")
    opencode = target.get("opencode") or {}
    base = (opencode.get("baseUrl") or opencode.get("baseURL") or opencode.get("url")
            or target.get("opencodeBaseUrl"))
    if not base:
        raise AgentUnavailable("workspace 未返回 opencode 地址")
    return {
        "id": target.get("id"),
        "base": base.rstrip("/"),
        "username": opencode.get("username") or opencode.get("user") or os.environ.get("OPENCODE_SERVER_USERNAME"),
        "password": opencode.get("password") or os.environ.get("OPENCODE_SERVER_PASSWORD"),
        "directory": target.get("path") or WORKSPACE_DIR,
        "title": target.get("title") or target.get("name"),
    }


def _opencode(path: str, info: dict, method: str = "GET", body: dict | None = None,
              timeout: float = 60) -> Any:
    query = urllib.parse.urlencode({"directory": info["directory"]})
    url = f"{info['base']}{path}{'&' if '?' in path else '?'}{query}"
    return _http(url, method, body, _auth_header(info.get("username"), info.get("password")), timeout)


def ensure_session(info: dict | None = None) -> tuple[str, dict]:
    info = info or workspace_info()
    cached = _session_cache.get(info["id"])
    if cached:
        return cached, info
    session = _opencode("/session", info, "POST", {"title": "LifeOS 主对话"})
    session_id = (session or {}).get("id")
    if not session_id:
        raise AgentUnavailable(f"创建会话失败：{session}")
    _session_cache[info["id"]] = session_id
    return session_id, info


def _message_text(message: dict) -> str:
    chunks = []
    for part in message.get("parts") or []:
        if part.get("type") == "text" and not part.get("synthetic") and part.get("text"):
            chunks.append(part["text"])
    return "\n".join(chunks).strip()


def _tool_traces(messages: list[dict]) -> list[dict]:
    traces = []
    for message in messages:
        for part in message.get("parts") or []:
            if part.get("type") != "tool":
                continue
            state = part.get("state") or {}
            traces.append({
                "tool": part.get("tool"),
                "status": state.get("status") or "unknown",
                "title": state.get("title") or "",
                "proposal_id": _proposal_id_from_state(state),
                "error": state.get("error") if isinstance(state.get("error"), str) else
                         (state.get("error") or {}).get("message") if isinstance(state.get("error"), dict) else None,
            })
    return traces


def _proposal_id_from_state(state: dict) -> str | None:
    """工具输出里若带 proposal_id，就把它捞出来给前端渲染确认卡。"""
    for key in ("output", "metadata"):
        value = state.get(key)
        if not value:
            continue
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        match = re.search(r'"proposal_id"\s*:\s*"([^"]+)"', text)
        if match:
            return match.group(1)
    return None


def history(session_id: str | None = None) -> dict:
    try:
        info = workspace_info()
        if session_id and not session_id.startswith("ses_"):
            session_id = None
        session_id = session_id or _session_cache.get(info["id"])
        if not session_id:
            return {"session_id": None, "messages": []}
        messages = _opencode(f"/session/{session_id}/message", info) or []
        out = []
        for message in messages:
            role = (message.get("info") or {}).get("role")
            text = _message_text(message)
            if not text:
                continue
            out.append({
                "role": role,
                "text": text,
                "created": (message.get("info") or {}).get("time", {}).get("created"),
                "engine": "main-agent" if role == "assistant" else None,
            })
        return {"session_id": session_id, "messages": out}
    except AgentUnavailable as exc:
        return {"session_id": session_id, "messages": [], "error": str(exc)}


def _agent_model() -> dict | None:
    if not AGENT_PROVIDER or not AGENT_MODEL:
        return None
    return {"providerID": AGENT_PROVIDER, "modelID": AGENT_MODEL}


def send_to_agent(text: str, session_id: str | None = None, timeout: float = 90) -> dict:
    info = workspace_info()
    # 浏览器可能还存着本地 Agent 的 cs_* 会话，不能把它当成 opencode 会话。
    sid = session_id if session_id and session_id.startswith("ses_") else None
    sid = sid or _session_cache.get(info["id"])
    if not sid:
        sid, info = ensure_session(info)

    baseline = len(_opencode(f"/session/{sid}/message", info) or [])
    body = {"parts": [{"type": "text", "text": text}], "agent": AGENT_NAME}
    model = _agent_model()
    if model:
        body["model"] = model
    _opencode(f"/session/{sid}/prompt_async", info, "POST", body, timeout=30)

    start = time.time()
    reply = ""
    messages: list[dict] = []
    while time.time() - start < timeout:
        time.sleep(1.5)
        messages = _opencode(f"/session/{sid}/message", info) or []
        fresh = messages[baseline:]
        if not fresh:
            continue
        fresh_assistant = [m for m in fresh if ((m.get("info") or {}).get("role") == "assistant")]
        if not fresh_assistant:
            continue

        texts = [_message_text(m) for m in fresh_assistant]
        texts = [t for t in texts if t]
        if texts:
            reply = "\n".join(texts)

        last = fresh_assistant[-1]
        info_last = last.get("info") or {}
        finish = info_last.get("finish")
        finished = bool((info_last.get("time") or {}).get("completed")) or finish in (
            "stop", "end_turn", "length", "tool-calls", "tool_calls", "max_tokens")
        running = any(
            (p.get("state") or {}).get("status") in ("pending", "running")
            for m in fresh_assistant for p in (m.get("parts") or []) if p.get("type") == "tool"
        )
        if finished and reply and not running:
            break
        # 模型只调了工具、没有文字时，等它把工具结果说完再收尾
        if finish == "stop" and not running and reply:
            break
    if not reply:
        raise AgentUnavailable("Agent 在超时时间内没有返回内容")
    traces = _tool_traces(messages[baseline:][-6:])
    return {
        "session_id": sid,
        "reply": reply,
        "engine": "main-agent",
        "tools": traces,
        "proposals": _collect_proposals(traces),
    }


def _collect_proposals(traces: list[dict]) -> list[dict]:
    """把本轮工具调用生成的待审批提案补成完整对象，供前端直接渲染细节。"""
    ids: list[str] = []
    for trace in traces:
        pid = trace.get("proposal_id")
        if pid and pid not in ids:
            ids.append(pid)
    if not ids:
        return []
    from . import services as svc
    out = []
    for pid in ids:
        item = svc.proposal_get(pid)
        if item:
            out.append(item)
    return out


def local_reply(text: str) -> dict:
    """降级：不经过模型，直接用规则引擎执行并回复。"""
    from . import intake as intake_mod
    from . import services as svc

    try:
        result = intake_mod.intake(text, channel="chat")
    except Exception as exc:  # noqa: BLE001
        return {"session_id": None, "engine": "local", "reply": f"我没能处理这条输入：{exc}",
                "tools": [], "error": str(exc)}
    ctx = svc.context_retrieve()
    today_tasks = [t for t in ctx["tasks"] if t["scheduled_date"] == ctx["today"]]
    is_query = any(r.get("kind") == "query" for r in (result.get("results") or []))
    tail = ""
    if today_tasks and not is_query:
        tail = f"\n今天还有 {len(today_tasks)} 个安排，最近的是「{today_tasks[0]['title']}」。"
    proposals = []
    for item in result.get("results") or []:
        proposal = item.get("proposal")
        if isinstance(proposal, dict) and proposal.get("id"):
            proposals.append(proposal)
        elif item.get("proposal_id"):
            fetched = svc.proposal_get(item["proposal_id"])
            if fetched:
                proposals.append(fetched)
    return {
        "session_id": None,
        "engine": "local",
        "reply": result["reply"] + tail,
        "tools": [{"tool": "lifeos_input_record", "status": "completed",
                   "title": result.get("status"), "error": None}],
        "intake": result,
        "proposals": proposals,
    }


_agent_cache: dict[str, tuple[float, bool]] = {}


def agent_available(info: dict | None = None) -> bool:
    """opencode 是否已加载 LIFEOS agent（配置改动需重启引擎才生效）。缓存 60s。"""
    try:
        info = info or workspace_info()
        key = info["base"]
        cached = _agent_cache.get(key)
        if cached and time.time() - cached[0] < 20:
            return cached[1]
        agents = _opencode("/agent", info) or []
        names = {a.get("name") for a in agents if isinstance(a, dict)}
        ok = AGENT_NAME in names
        _agent_cache[key] = (time.time(), ok)
        return ok
    except Exception:  # noqa: BLE001
        return False


def chat(text: str, session_id: str | None = None, prefer_agent: bool = True,
         context: str | None = None, allow_fallback: bool = True) -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("消息为空")
    if not prefer_agent:
        return local_reply(text)
    agent_text = text
    if context and str(context).strip():
        agent_text = (
            "【宠物浮层上下文】用户从数字伙伴浮层进入对话。"
            f"{str(context).strip()[:800]}\n\n{text}"
        )
    if not agent_available():
        if not allow_fallback:
            raise AgentUnavailable(f"agent「{AGENT_NAME}」尚未加载（引擎未重启）")
        result = local_reply(text)
        result["degraded"] = True
        result["degraded_reason"] = f"agent「{AGENT_NAME}」尚未加载（引擎未重启），已用本地规则引擎"
        return result
    try:
        return send_to_agent(agent_text, session_id)
    except AgentUnavailable as exc:
        # 引擎重启后旧会话可能失效（404）：清掉缓存，换一个新会话再试一次
        message = str(exc)
        stale = session_id and ("404" in message or "not found" in message.lower())
        if stale:
            _session_cache.clear()
            try:
                return send_to_agent(agent_text, None)
            except AgentUnavailable as retry_exc:
                exc = retry_exc
                message = str(retry_exc)
        if not allow_fallback:
            raise exc
        result = local_reply(text)
        result["degraded"] = True
        result["degraded_reason"] = f"Agent 暂时不可用（{message[:120]}），已用本地规则引擎"
        return result


if __name__ == "__main__":
    print(json.dumps(workspace_info(), ensure_ascii=False, indent=2))
    print(json.dumps(chat("你好，我现在有什么安排？"), ensure_ascii=False, indent=2)[:2000])
