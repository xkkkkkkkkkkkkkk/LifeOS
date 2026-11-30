"""LifeOS Web API + 静态页面托管。

启动：python launch.py  （或 uvicorn lifeos.api:app --port 8848）
所有写操作都走 lifeos.services / lifeos.intake，和 Agent 走的是同一套规则。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import secrets
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__ as LIFEOS_VERSION
from . import agent_bridge
from . import agent_local
from . import health as health_mod
from . import intake as intake_mod
from . import ocr as ocr_mod
from . import pet as pet_mod
from . import services as svc
from . import timetable as timetable_mod
from .db import DB_PATH, backup, init_db, today_str

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
UPLOAD_DIR = Path(__file__).resolve().parent.parent / ".deepworks" / "tmp" / "uploads"
MAX_UPLOAD = 12 * 1024 * 1024
ALLOWED_SUFFIX = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".pdf"}
DEFAULT_CHAT_ENGINE = "deepworks"

app = FastAPI(title="LifeOS", version=LIFEOS_VERSION, docs_url="/api/docs")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


@app.on_event("startup")
def _startup() -> None:
    init_db()


@app.exception_handler(ValueError)
def _value_error(_request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


# ---------------------------------------------------------------- 用户审批凭证
# 审批不是普通写接口：Agent 可以生成提案，但只有本机页面里的用户能执行。
# 这里用「HttpOnly 签名 Cookie + 同源请求头 + 显式 confirm」三件套，
# 把审批从「知道 proposal_id 就能 POST」改成「必须由用户当前浏览器发起」。

APPROVAL_COOKIE = "lifeos_approval"
APPROVAL_HEADER = "X-LifeOS-CSRF"
APPROVAL_TTL_SECONDS = 3600
APPROVAL_SECRET = (
    os.environ.get("LIFEOS_APPROVAL_SECRET", "").encode("utf-8")
    or secrets.token_bytes(32)
)
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _approval_signature(nonce: str) -> str:
    return hmac.new(APPROVAL_SECRET, nonce.encode("utf-8"), hashlib.sha256).hexdigest()


def _approval_nonce(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    nonce, signature = token.rsplit(".", 1)
    if not hmac.compare_digest(signature, _approval_signature(nonce)):
        return None
    return nonce


def _is_browser_fetch(request: Request) -> bool:
    """浏览器同源 fetch 才有的请求头；普通 curl/Agent HTTP 调用没有。"""
    return (
        request.headers.get("sec-fetch-site") == "same-origin"
        and request.headers.get("sec-fetch-mode") in ("cors", "same-origin")
    )


def _is_same_origin(request: Request) -> bool:
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    if not origin:
        return False
    parsed = urlparse(origin)
    host = request.headers.get("host", "").lower()
    hostname = (parsed.hostname or "").lower()
    return bool(host) and parsed.netloc.lower() == host and hostname in _LOCAL_HOSTS


def _audit_denied(tool: str, proposal_id: str, reason: str) -> None:
    try:
        svc.audit_denied(tool, proposal_id, reason)
    except Exception:  # noqa: BLE001 - 审计失败不能掩盖原来的 403
        pass


def _deny_approval(proposal_id: str, action: str, reason: str) -> None:
    _audit_denied(f"lifeos_proposal_{action}", proposal_id, reason)
    raise HTTPException(status_code=403, detail="审批请求未通过用户授权校验，已拒绝")


def _require_user_approval(request: Request, proposal_id: str, action: str,
                           payload: Any) -> None:
    if action not in ("approve", "reject"):
        _deny_approval(proposal_id, action, "未知审批动作")
    if not _is_browser_fetch(request):
        _deny_approval(proposal_id, action, "不是浏览器同源请求")
    if not _is_same_origin(request):
        _deny_approval(proposal_id, action, "请求来源不是当前 LifeOS 页面")
    nonce = _approval_nonce(request.cookies.get(APPROVAL_COOKIE))
    csrf = request.headers.get(APPROVAL_HEADER) or ""
    if not nonce or not csrf or not hmac.compare_digest(nonce, csrf):
        _deny_approval(proposal_id, action, "审批会话缺失或 CSRF 校验失败")
    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        _deny_approval(proposal_id, action, "缺少明确的 confirm=true")
    if str(payload.get("intent") or "") != action:
        _deny_approval(proposal_id, action, "审批意图与接口不一致")


@app.get("/api/approval/session")
def approval_session(request: Request) -> JSONResponse:
    if not _is_browser_fetch(request):
        raise HTTPException(status_code=403, detail="审批会话只能由本机页面获取")
    nonce = secrets.token_urlsafe(32)
    token = f"{nonce}.{_approval_signature(nonce)}"
    response = JSONResponse({"ok": True, "csrf": nonce, "expires_in": APPROVAL_TTL_SECONDS})
    response.set_cookie(
        APPROVAL_COOKIE, token, max_age=APPROVAL_TTL_SECONDS, httponly=True,
        samesite="strict", path="/",
    )
    return response


def _range(date_from: str | None, date_to: str | None, days: int = 7) -> tuple[str, str]:
    start = date_from or today_str()
    end = date_to or (date.today() + timedelta(days=days)).isoformat()
    return start, end


# ---------------------------------------------------------------- 基础

@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "db": str(DB_PATH), "db_exists": DB_PATH.exists(),
            "today": today_str(), "version": app.version}


@app.get("/api/context")
def context(date_from: str | None = None, date_to: str | None = None) -> dict:
    start, end = _range(date_from, date_to)
    return svc.context_retrieve(start, end)


@app.get("/api/overview")
def overview() -> dict:
    ctx = svc.context_retrieve()
    goals = ctx["goals"]
    tasks = ctx["tasks"]
    done = sum(1 for t in tasks if t["status"] == "done")
    summary = health_mod.summary_get() or {}
    assessment = health_mod.assessment_get() or {}
    return {
        "today": ctx["today"],
        "stats": {
            "active_goals": len(goals),
            "today_tasks": sum(1 for t in tasks if t["scheduled_date"] == ctx["today"]),
            "today_done": sum(1 for t in tasks if t["scheduled_date"] == ctx["today"]
                               and t["status"] == "done"),
            "week_tasks": len(tasks),
            "week_done": done,
            "upcoming_events": len(ctx["events"]),
            "pending_proposals": len(ctx["pending_proposals"]),
            "suggestions": len(ctx["suggestions"]),
        },
        "goals": goals,
        "today_tasks": [t for t in tasks if t["scheduled_date"] == ctx["today"]],
        "next_events": ctx["events"][:4],
        "suggestions": ctx["suggestions"][:4],
        "conflicts": ctx["conflicts"],
        "pending_proposals": ctx["pending_proposals"][:5],
        "health": {
            "score": assessment.get("score"),
            "level": assessment.get("level"),
            "level_label": assessment.get("level_label"),
            "confidence": assessment.get("confidence"),
            "status": assessment.get("status"),
            "sleep_hours": summary.get("sleep_hours"),
            "energy_level": summary.get("energy_level"),
            "record_count": summary.get("record_count") or 0,
            "suggestions": (assessment.get("suggestions") or [])[:2],
        },
        "pet": ctx.get("pet") or svc.pet_snapshot(),
    }


# ---------------------------------------------------------------- 用户
# 单用户本地应用：没有账号密码，用户名只用来称呼用户。

@app.get("/api/user")
def user_get() -> dict:
    return {"ok": True, **svc.user_profile()}


@app.post("/api/user/register")
def user_register(payload: dict = Body(...)) -> dict:
    return {"ok": True, "user": svc.user_register(payload.get("name"))}


@app.patch("/api/user")
def user_update(payload: dict = Body(...)) -> dict:
    return {"ok": True, "user": svc.user_update_name(payload.get("name"))}


# ---------------------------------------------------------------- 目标

@app.get("/api/goals")
def goals(status: str | None = None, limit: int = 50) -> dict:
    return {"ok": True, "goals": svc.goal_list(status, limit)}


@app.post("/api/goals")
def goal_create(payload: dict = Body(...)) -> dict:
    if payload.get("with_plan", True):
        result = intake_mod.intake(payload.get("raw_text") or payload["title"],
                                   [{"kind": "goal", **payload}], channel="ui")
        return {"ok": True, **result}
    return {"ok": True, "goal": svc.goal_create_direct(payload)}


@app.get("/api/goals/{goal_id}")
def goal_get(goal_id: str) -> dict:
    goal = svc.goal_get(goal_id)
    if not goal:
        raise ValueError("目标不存在")
    return {"ok": True, "goal": goal}


@app.post("/api/goals/{goal_id}/adjust")
def goal_adjust(goal_id: str, payload: dict = Body(...)) -> dict:
    plan_payload = intake_mod.plan_adjust_payload(
        goal_id, int(payload["duration_min"]), payload.get("reason") or "临时调整节奏",
        payload.get("date_from"))
    goal = svc.goal_get(goal_id) or {}
    plan = goal.get("active_plan") or {}
    proposal = svc.create_proposal(
        kind="plan_adjust",
        title=f"调整计划节奏：{goal.get('title', '')}",
        target_type="plan", target_id=plan.get("id"),
        expected_version=plan.get("version"), payload=plan_payload,
        rationale={"trigger": payload.get("reason") or "临时调整节奏"},
        diff={"title": goal.get("title", ""),
              "before": {"strategy": plan.get("strategy")}, "after": plan_payload,
              "new_task_count": len(plan_payload["tasks"])},
    )
    return {"ok": True, "proposal": proposal}


# ---------------------------------------------------------------- 任务

@app.get("/api/tasks")
def tasks(date_from: str | None = None, date_to: str | None = None,
          status: str | None = None, goal_id: str | None = None,
          limit: int = Query(200, le=500)) -> dict:
    return {"ok": True, "tasks": svc.task_list(date_from, date_to, status, goal_id, limit)}


@app.post("/api/tasks")
def task_create(payload: dict = Body(...)) -> dict:
    return {"ok": True, "task": svc.task_create_direct(payload)}


@app.patch("/api/tasks/{task_id}")
def task_update(task_id: str, payload: dict = Body(...)) -> dict:
    fields = payload.get("fields") or payload
    result = svc.task_update(task_id, fields, {"trigger": payload.get("reason") or "用户调整任务"})
    if result.get("status") == "pending":
        return {"ok": True, "pending_approval": True, "proposal": result}
    return {"ok": True, "task": result}


@app.post("/api/tasks/{task_id}/complete")
def task_complete(task_id: str) -> dict:
    return {"ok": True, "task": svc.task_complete(task_id)}


# ---------------------------------------------------------------- 日程

@app.get("/api/events")
def events(date_from: str | None = None, date_to: str | None = None, limit: int = 200) -> dict:
    start, end = _range(date_from, date_to, 30)
    return {"ok": True, "events": svc.event_list(start, end, limit)}


@app.post("/api/events")
def event_create(payload: dict = Body(...)) -> dict:
    return {"ok": True, "event": svc.event_create_direct(payload)}


@app.patch("/api/events/{event_id}")
def event_update(event_id: str, payload: dict = Body(...)) -> dict:
    fields = payload.get("fields") or payload
    result = svc.event_update(event_id, fields, {"trigger": payload.get("reason") or "用户调整日程"})
    if result.get("status") == "pending":
        return {"ok": True, "pending_approval": True, "proposal": result}
    return {"ok": True, "event": result}


@app.post("/api/events/{event_id}/cancel")
def event_cancel(event_id: str, payload: dict = Body(default={})) -> dict:
    proposal = svc.event_cancel_proposal(event_id, {"trigger": payload.get("reason") or "用户取消日程"})
    return {"ok": True, "proposal": proposal}


# ---------------------------------------------------------------- 健康

@app.get("/api/health/today")
def health_today(day: str | None = None) -> dict:
    return {"ok": True, **health_mod.health_context(day)}


@app.get("/api/health/records")
def health_records(date_from: str | None = None, date_to: str | None = None,
                   record_type: str | None = None,
                   limit: int = Query(100, le=500)) -> dict:
    return {"ok": True, "records": health_mod.record_list(date_from, date_to, record_type, limit)}


@app.post("/api/health/records")
def health_record_create(payload: dict = Body(...)) -> dict:
    record = health_mod.record_create(payload, source=payload.get("source") or "user")
    return {"ok": True, "record": record,
            "assessment": health_mod.assess(record["record_date"])}


@app.patch("/api/health/records/{record_id}")
def health_record_update(record_id: str, payload: dict = Body(...)) -> dict:
    fields = payload.get("fields") or {k: v for k, v in payload.items() if k != "reason"}
    record = health_mod.record_update(record_id, fields, payload.get("reason") or "")
    return {"ok": True, "record": record,
            "assessment": health_mod.assess(record["record_date"])}


@app.delete("/api/health/records/{record_id}")
def health_record_delete(record_id: str) -> dict:
    record = health_mod.record_delete(record_id)
    return {"ok": True, "record": record,
            "assessment": health_mod.assess(record["record_date"])}


@app.post("/api/health/assess")
def health_assess(payload: dict = Body(default={})) -> dict:
    return {"ok": True,
            "assessment": health_mod.assess(payload.get("date"), note=payload.get("note"))}


@app.get("/api/health/history")
def health_history(date_from: str | None = None, date_to: str | None = None,
                   limit: int = 30) -> dict:
    return {"ok": True, "history": health_mod.assessment_history(date_from, date_to, limit)}


@app.get("/api/health/baseline")
def health_baseline(days: int = 14) -> dict:
    return {"ok": True, "baseline": health_mod.baseline(days)}


@app.post("/api/health/checkin")
def health_checkin(payload: dict = Body(...)) -> dict:
    text = (payload.get("text") or "").strip()
    if not text and payload.get("records"):
        day = payload.get("date") or today_str()
        saved = [health_mod.record_create({**rec, "record_date": rec.get("record_date") or day})
                 for rec in payload["records"]]
        return {"ok": True, "status": "created", "records": saved,
                "assessment": health_mod.assess(day)}
    if not text:
        raise ValueError("打卡内容不能为空")
    return {"ok": True, **intake_mod.intake(text, [{"kind": "health"}], channel="ui")}


@app.post("/api/health/planning")
def health_planning(payload: dict = Body(default={})) -> dict:
    result = health_mod.planning_suggest(
        payload.get("date"), apply=bool(payload.get("apply")), reason=payload.get("reason") or "")
    return {"ok": True, **result}


# ---------------------------------------------------------------- 数字宠物（Phase 3）

@app.get("/api/pet")
def pet_profile() -> dict:
    profile = pet_mod.get_pet()
    return {
        "ok": True,
        "created": bool(profile),
        "pet": profile,
        "personalities": [
            {"key": key, "label": value["label"], "desc": value["desc"]}
            for key, value in pet_mod.PERSONALITIES.items()
        ],
        "disclaimer": pet_mod.DISCLAIMER,
    }


@app.post("/api/pet")
def pet_create(payload: dict = Body(...)) -> dict:
    return {"ok": True, **pet_mod.create_pet(payload)}


@app.patch("/api/pet")
def pet_update(payload: dict = Body(...)) -> dict:
    fields = payload.get("fields") or {
        key: payload[key] for key in ("name", "species", "personality", "color") if key in payload
    }
    return {"ok": True, **pet_mod.update_pet(fields, payload.get("pet_id"),
                                             payload.get("reason"))}


@app.get("/api/pet/appearance")
def pet_appearance() -> dict:
    return {"ok": True, **pet_mod.appearance_get()}


@app.put("/api/pet/appearance")
@app.post("/api/pet/appearance")
def pet_appearance_update(payload: dict = Body(...)) -> dict:
    return {"ok": True, **pet_mod.appearance_update(
        payload, payload.get("pet_id"), payload.get("reason"))}


@app.get("/api/pet/state")
def pet_state() -> dict:
    return {"ok": True, **pet_mod.state_get()}


@app.post("/api/pet/state/refresh")
def pet_state_refresh(payload: dict = Body(default={})) -> dict:
    return {"ok": True, **pet_mod.refresh_state(
        payload.get("pet_id"), payload.get("reason") or "web_refresh",
        force=bool(payload.get("force")),
    )}


@app.get("/api/pet/state/history")
def pet_state_history(date_from: str | None = None, date_to: str | None = None,
                      limit: int = 30) -> dict:
    items = pet_mod.state_history(None, date_from, date_to, limit)
    return {"ok": True, "count": len(items), "history": items}


@app.post("/api/pet/interact")
def pet_interact(payload: dict = Body(...)) -> dict:
    return {"ok": True, **pet_mod.interact(
        payload.get("interaction_type") or "pet", payload.get("message"),
        payload.get("channel") or "web", payload.get("pet_id"),
    )}


@app.get("/api/pet/interactions")
def pet_interactions(limit: int = 20, interaction_type: str | None = None) -> dict:
    items = pet_mod.interaction_history(None, limit, interaction_type)
    return {"ok": True, "count": len(items), "history": items}


@app.get("/api/pet/growth")
def pet_growth() -> dict:
    pet_mod.reconcile(7)
    return {"ok": True, **pet_mod.growth_summary()}


@app.get("/api/pet/growth/history")
def pet_growth_history(date_from: str | None = None, date_to: str | None = None,
                       limit: int = 30) -> dict:
    items = pet_mod.growth_history(None, date_from, date_to, limit)
    return {"ok": True, "count": len(items), "history": items}


@app.get("/api/pet/suggest")
def pet_suggest(record: bool = False) -> dict:
    return {"ok": True, **pet_mod.suggest_interaction(None, None, record)}


@app.post("/api/pet/feedback")
def pet_feedback(payload: dict = Body(...)) -> dict:
    return {"ok": True, **pet_mod.record_feedback(
        payload.get("feedback") or "dismissed", payload.get("trigger_key"),
        payload.get("kind"), payload.get("detail"),
    )}


@app.get("/api/pet/preferences")
def pet_preferences() -> dict:
    return {"ok": True, **pet_mod.preferences()}


@app.patch("/api/pet/preferences")
def pet_preference_set(payload: dict = Body(...)) -> dict:
    return {"ok": True, **pet_mod.set_preference(payload.get("key"), payload.get("value"))}


@app.get("/api/pet/memories")
def pet_memories(limit: int = 30, kind: str | None = None) -> dict:
    items = pet_mod.memory_list(None, limit, kind)
    return {"ok": True, "count": len(items), "memories": items}


# ---------------------------------------------------------------- 记忆 / 建议 / 审计

@app.get("/api/memories")
def memories(status: str | None = None, type: str | None = None, limit: int = 100) -> dict:
    return {"ok": True, "memories": svc.memory_list(status, type, limit)}


@app.get("/api/memories/search")
def memory_search(q: str = "", limit: int = 8) -> dict:
    return {"ok": True, "memories": svc.memory_search(q, limit=limit)}


@app.post("/api/memories")
def memory_create(payload: dict = Body(...)) -> dict:
    return {"ok": True, "memory": svc.memory_create(payload)}


@app.post("/api/memories/{memory_id}/confirm")
def memory_confirm(memory_id: str) -> dict:
    return {"ok": True, "memory": svc.memory_confirm(memory_id)}


@app.post("/api/memories/{memory_id}/reject")
def memory_reject(memory_id: str) -> dict:
    return {"ok": True, **svc.memory_reject(memory_id)}


@app.get("/api/suggestions")
def suggestions(status: str = "open") -> dict:
    return {"ok": True, "suggestions": svc.suggestion_list(status)}


@app.post("/api/suggestions/{suggestion_id}/dismiss")
def suggestion_dismiss(suggestion_id: str, payload: dict = Body(default={})) -> dict:
    return {"ok": True, "suggestion": svc.suggestion_dismiss(suggestion_id, int(payload.get("days") or 7))}


@app.get("/api/logs")
def logs(limit: int = 30) -> dict:
    return {"ok": True, "logs": svc.audit_recent(limit)}


@app.get("/api/interactions")
def interactions(limit: int = 30) -> dict:
    return {"ok": True, "interactions": svc.interaction_list(limit)}


# ---------------------------------------------------------------- 提案

@app.get("/api/proposals")
def proposals(status: str | None = "pending") -> dict:
    return {"ok": True, "proposals": svc.proposal_list(status)}


@app.post("/api/proposals/{proposal_id}/approve")
def proposal_approve(proposal_id: str, request: Request,
                     payload: dict = Body(default={})) -> dict:
    _require_user_approval(request, proposal_id, "approve", payload)
    try:
        return {"ok": True, **svc.proposal_approve(
            proposal_id, payload.get("selection"), payload.get("edits"))}
    except ValueError as exc:
        _audit_denied("lifeos_proposal_approve", proposal_id, str(exc))
        raise


@app.post("/api/proposals/{proposal_id}/reject")
def proposal_reject(proposal_id: str, request: Request,
                    payload: dict = Body(default={})) -> dict:
    _require_user_approval(request, proposal_id, "reject", payload)
    try:
        return {"ok": True, "proposal": svc.proposal_reject(
            proposal_id, payload.get("reason_code") or "user_declined",
            payload.get("free_text") or "", payload.get("scope") or "one_off")}
    except ValueError as exc:
        _audit_denied("lifeos_proposal_reject", proposal_id, str(exc))
        raise


@app.post("/api/proposals/{proposal_id}/modify")
def proposal_modify(proposal_id: str, payload: dict = Body(...)) -> dict:
    return {"ok": True, "proposal": svc.proposal_modify(
        proposal_id, payload.get("payload") or {}, payload.get("note") or "")}


# ---------------------------------------------------------------- 输入 / 对话

@app.post("/api/intake")
def intake(payload: dict = Body(...)) -> dict:
    return {"ok": True, **intake_mod.intake(
        payload.get("text") or "", payload.get("items"),
        channel=payload.get("channel") or "ui", interaction_id=payload.get("interaction_id"))}


@app.post("/api/chat")
async def chat(payload: dict = Body(...)) -> dict:
    text = (payload.get("text") or "").strip()
    if not text:
        raise ValueError("消息不能为空")
    # 浮层「和它聊天」会带一份很短的宠物上下文；不传时行为完全不变。
    pet_ctx = payload.get("pet_context")
    context = ""
    if isinstance(pet_ctx, dict):
        parts = []
        if pet_ctx.get("name"):
            parts.append(f"宠物名字：{pet_ctx['name']}")
        if pet_ctx.get("mood"):
            parts.append(f"当前心情：{pet_ctx['mood']}")
        if pet_ctx.get("energy") is not None:
            parts.append(f"精力：{pet_ctx['energy']}")
        if pet_ctx.get("fatigue") is not None:
            parts.append(f"疲劳：{pet_ctx['fatigue']}")
        if pet_ctx.get("personality"):
            parts.append(f"性格：{pet_ctx['personality']}")
        if parts:
            context = "；".join(parts)[:800]
    elif isinstance(pet_ctx, str):
        context = pet_ctx.strip()[:800]
    # 默认进入 DeepWorks 托管的 lifeos Agent；显式 engine=local 才走本地独立 Agent。
    engine = str(
        payload.get("engine") or os.environ.get("LIFEOS_CHAT_ENGINE") or DEFAULT_CHAT_ENGINE
    ).lower()
    if engine == "deepworks":
        try:
            result = await asyncio.to_thread(
                agent_bridge.chat, text, payload.get("session_id"),
                bool(payload.get("prefer_agent", True)), context=context,
                allow_fallback=False,
            )
        except agent_bridge.AgentUnavailable as bridge_exc:
            # 保留本地 Agent 作为备用：DeepWorks 不可用时先切本地 Agent，
            # 本地 Agent 也不可用时才退回规则引擎。
            try:
                result = await asyncio.to_thread(
                    agent_local.chat, text, payload.get("session_id"), context=context,
                )
                result["degraded"] = True
                result["degraded_reason"] = (
                    f"DeepWorks Agent 不可用（{bridge_exc}），已切换到本地 Agent"
                )
            except agent_local.AgentUnavailable as local_exc:
                result = await asyncio.to_thread(agent_bridge.local_reply, text)
                result["degraded"] = True
                result["degraded_reason"] = (
                    f"DeepWorks Agent 不可用（{bridge_exc}）；"
                    f"本地 Agent 不可用（{local_exc}），已用本地规则模式"
                )
        return {"ok": True, **result}
    try:
        result = await asyncio.to_thread(
            agent_local.chat, text, payload.get("session_id"), context=context,
        )
    except agent_local.AgentUnavailable as exc:
        result = await asyncio.to_thread(agent_bridge.local_reply, text)
        result["degraded"] = True
        result["degraded_reason"] = f"独立 Agent 不可用（{exc}），已用本地规则引擎"
    return {"ok": True, **result}


def _store_upload(upload: UploadFile, data: bytes) -> Path:
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in ALLOWED_SUFFIX:
        raise ValueError("只支持 png / jpg / webp / bmp / gif / pdf")
    if len(data) > MAX_UPLOAD:
        raise ValueError("文件不能超过 12MB")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    path = UPLOAD_DIR / f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}{suffix}"
    path.write_bytes(data)
    return path


def _course_brief(course: dict) -> str:
    """把一门课压成一行文案；字段缺失时降级显示，绝不抛错。"""
    weekday = course.get("weekday_label")
    if not weekday:
        try:
            weekday = timetable_mod.WEEKDAY_LABEL[int(course.get("weekday") or 0)]
        except (KeyError, TypeError, ValueError):
            weekday = ""
    start = str(course.get("start_time") or "")
    end = str(course.get("end_time") or "")
    time_text = f"{start}-{end}" if (start or end) else ""
    when = " ".join(part for part in (weekday, time_text) if part)
    title = str(course.get("title") or "未命名课程")
    line = f"· {title}" if not when else f"· {when} {title}"
    if course.get("location"):
        line += f" @ {course['location']}"
    if course.get("dates"):
        line += f"（指定日期 {len(course['dates'])} 天）"
    return line


def _parse_timetable(path: Path, term_start: str | None, total_weeks: int) -> dict:
    data = ocr_mod.extract(str(path))
    parsed = timetable_mod.parse(data["blocks"], data["width"], data["height"])
    inferred = parsed.get("term") or {}
    weeks = int(total_weeks or 18)
    # 调用方没显式指定周数时，用图里最早/最晚日期推出来的周数
    if inferred.get("weeks") and weeks == 18:
        weeks = int(inferred["weeks"])
    weeks = max(1, min(30, weeks))
    start = term_start or inferred.get("start") or today_str()
    events = timetable_mod.expand(parsed["courses"], start, weeks) if parsed["courses"] else []
    return {
        "engine": data["engine"],
        "kind": data["kind"],
        "block_count": len(data["blocks"]),
        "elapsed": data["elapsed"],
        "text": data["text"][:6000],
        "mode": parsed["mode"],
        "courses": parsed["courses"],
        "warnings": parsed["warnings"],
        "term": {"start": start, "weeks": weeks,
                 "inferred": bool(inferred and not term_start)},
        "preview": events[:10],
        "total_events": len(events),
    }


@app.post("/api/ocr/parse")
async def ocr_parse(file: UploadFile = File(...), term_start: str | None = Form(None),
                    total_weeks: int = Form(18)) -> dict:
    """上传课表图片/PDF → OCR → 课表解析 → 日程预览（不写库）。"""
    raw = await file.read()
    if not raw:
        raise ValueError("文件为空")
    path = _store_upload(file, raw)
    result = await asyncio.to_thread(_parse_timetable, path, term_start or None, total_weeks)
    return {"ok": True, "file": path.name, **result}


@app.post("/api/timetable/import")
def timetable_import(payload: dict = Body(...)) -> dict:
    """确认课程后生成整学期日程提案（高风险，需用户批准）。"""
    result = svc.timetable_import(
        payload.get("courses") or [],
        payload.get("term_start"),
        int(payload.get("total_weeks") or 18),
        raw_text=payload.get("text"),
        source=payload.get("source") or "ui",
    )
    return {"ok": True, **result}


@app.post("/api/chat/image")
async def chat_image(file: UploadFile = File(...), text: str = Form(""),
                     term_start: str = Form(""), total_weeks: int = Form(18)) -> dict:
    """聊天里发图：识别课表 → 直接产出待审批的整学期日程提案。"""
    raw = await file.read()
    if not raw:
        raise ValueError("文件为空")
    path = _store_upload(file, raw)
    parsed = await asyncio.to_thread(_parse_timetable, path, term_start or None, total_weeks)
    if not parsed["courses"]:
        reply = ("图里的文字我读出来了，但没认出一张完整课表。你可以按"
                 "「周三 第3-4节 高等数学 教三301 1-16周」的格式发我，我照样能排。")
        return {"ok": True, "recognized": False, "reply": reply, "file": path.name,
                "text": parsed["text"], "warnings": parsed["warnings"]}
    result = await asyncio.to_thread(
        svc.timetable_import, parsed["courses"], parsed["term"]["start"],
        parsed["term"]["weeks"], parsed["text"][:2000], "chat_image",
    )
    # 到这里提案已经落库；回复文案只是展示层，拼装失败也不能把成功结果变成 500
    try:
        lines = [_course_brief(course) for course in result.get("courses") or []]
    except Exception:  # noqa: BLE001 - 文案不影响已经生成的提案
        lines = []
    if lines:
        reply = (f"我从课表里读出 {len(lines)} 条安排：\n" + "\n".join(lines)
                 + f"\n\n学期起始 {parsed['term']['start']}（按最早的上课日期反推），"
                 f"展开成 {result['total_events']} 个日程。"
                 "有错的地方直接告诉我哪一条，我改完再写进日历。")
    else:
        reply = (f"课表已经解析完成，展开成 {result['total_events']} 个日程，"
                 "导入提案已生成，确认后就会写进日历；有错的地方直接告诉我。")
    return {"ok": True, "recognized": True, "reply": reply, "file": path.name,
            "proposal": result["proposal"], "courses": result["courses"],
            "total_events": result["total_events"], "preview": result["preview"],
            "text": parsed["text"][:3000], "mode": parsed["mode"],
            "warnings": parsed["warnings"], "term": parsed["term"]}


@app.get("/api/chat/history")
async def chat_history(session_id: str | None = None) -> dict:
    data = await asyncio.to_thread(agent_local.history, session_id)
    if not data.get("messages") and session_id:
        # 兼容旧版 localStorage 里存的 DeepWorks 会话 id
        data = await asyncio.to_thread(agent_bridge.history, session_id)
    return {"ok": True, **data}


def _chat_engine() -> str:
    return str(os.environ.get("LIFEOS_CHAT_ENGINE") or DEFAULT_CHAT_ENGINE).lower()


def _local_agent_status() -> dict:
    info = agent_local.available()
    if info.get("available"):
        return {"ok": True, "engine": "local-agent", "label": "本地 Agent", **info}
    # 规则引擎始终可用，因此 available 表示“还能不能对话”，engine 表示实际走哪条链路。
    return {"ok": True, "engine": "local", "label": "本地规则模式", **info, "available": True}


@app.get("/api/agent/status")
async def agent_status() -> dict:
    if _chat_engine() != "deepworks":
        return _local_agent_status()
    try:
        info = await asyncio.to_thread(agent_bridge.workspace_info)
        if not await asyncio.to_thread(agent_bridge.agent_available, info):
            raise agent_bridge.AgentUnavailable(f"agent「{agent_bridge.AGENT_NAME}」尚未加载")
        return {"ok": True, "available": True, "engine": "main-agent",
                "label": "DeepWorks Agent", "base": info["base"], "workspace": info["id"]}
    except Exception as exc:  # noqa: BLE001
        local = agent_local.available()
        if local.get("available"):
            return {"ok": True, "engine": "local-agent", "label": "本地 Agent",
                    "degraded": True, "error": str(exc), **local}
        return {"ok": True, "engine": "local", "label": "本地规则模式",
                "degraded": True, "error": str(exc), **local, "available": True}


@app.post("/api/daily-check")
def daily_check() -> dict:
    return {"ok": True, **svc.daily_check()}


@app.post("/api/backup")
def do_backup() -> dict:
    path = backup("manual")
    return {"ok": True, "path": str(path) if path else None}


# ---------------------------------------------------------------- 桌面宠物

@app.get("/api/desktop-pet/status")
def desktop_pet_status() -> dict:
    from . import desktop_pet as dp

    return {"ok": True, **dp.status()}


@app.post("/api/desktop-pet/start")
def desktop_pet_start(payload: dict = Body(default={})) -> dict:
    from . import desktop_pet as dp

    result = dp.start_background(payload.get("port"))
    return {"ok": bool(result.get("ok")), **result}


@app.post("/api/desktop-pet/stop")
def desktop_pet_stop() -> dict:
    from . import desktop_pet as dp

    return {"ok": True, **dp.stop_background()}


@app.put("/api/desktop-pet/config")
@app.post("/api/desktop-pet/config")
def desktop_pet_config(payload: dict = Body(...)) -> dict:
    from . import desktop_pet as dp

    return {"ok": True, **dp.update_config(payload)}


# ---------------------------------------------------------------- 演示数据

@app.post("/api/demo/reset")
def demo_reset() -> dict:
    from . import seed
    return {"ok": True, **seed.reset(confirm=True)}


@app.post("/api/demo/seed")
def demo_seed(payload: dict = Body(default={})) -> dict:
    from . import seed
    return {"ok": True, **seed.seed(force=bool(payload.get("force")))}


# ---------------------------------------------------------------- 静态页面

@app.get("/")
def index() -> Any:
    target = WEB_DIR / "index.html"
    if not target.exists():
        return JSONResponse({"ok": False, "error": "web/index.html 不存在"}, status_code=404)
    # 不让浏览器缓存入口 HTML：否则升级后仍按旧的 /styles.css、/app.js 路径请求，页面白屏
    return FileResponse(target, headers={"Cache-Control": "no-store, must-revalidate"})


if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
