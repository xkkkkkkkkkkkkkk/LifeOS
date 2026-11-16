"""LifeOS MCP Server（stdio JSON-RPC）。

让 Main Agent 通过标准 MCP 工具读写 SQLite，而不是靠模型记忆。
启动：python -m lifeos.mcp_server
协议：换行分隔 JSON-RPC（兼容 Content-Length 头），stdout 只输出协议消息。
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from datetime import date, timedelta
from typing import Any, Callable

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lifeos import intake as intake_mod  # noqa: E402
from lifeos import services as svc  # noqa: E402
from lifeos.db import init_db, now_iso, today_str  # noqa: E402

SERVER_NAME = "lifeos"
SERVER_VERSION = "0.3.0"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05", "2024-10-07")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------- 参数工具

def _req(args: dict, key: str) -> Any:
    value = args.get(key)
    if value in (None, ""):
        raise ValueError(f"缺少必填参数：{key}")
    return value


def _date_range(args: dict, default_days: int = 7) -> tuple[str, str]:
    start = args.get("date_from") or today_str()
    end = args.get("date_to") or (date.today() + timedelta(days=default_days)).isoformat()
    return start, end


def _proposal_reply(proposal: dict, summary: str) -> dict:
    return {
        "status": "pending_approval",
        "need_user_approval": True,
        "proposal_id": proposal.get("id"),
        "title": proposal.get("title"),
        "summary": summary,
        "diff": proposal.get("diff"),
        "next": "请把提案交给用户确认；用户批准后再调用 lifeos_proposal_approve。",
    }


# ---------------------------------------------------------------- 工具实现

def tool_context_retrieve(args: dict) -> dict:
    start, end = _date_range(args, 7)
    return svc.context_retrieve(start, end)


def tool_goal_create(args: dict) -> dict:
    goal = {
        "title": _req(args, "title"),
        "description": args.get("description"),
        "category": args.get("category"),
        "start_date": args.get("start_date"),
        "target_date": args.get("target_date"),
        "priority": args.get("priority"),
        "success_criteria": args.get("success_criteria"),
    }
    if args.get("with_plan", True):
        item = {
            "kind": "goal",
            **goal,
            "days": int(args.get("days") or 30),
            "duration_min": int(args.get("duration_min") or 20),
            "start_time": args.get("start_time"),
            "recurrence": args.get("recurrence") or {"type": "daily"},
            "task_title": args.get("task_title"),
            "with_plan": True,
        }
        result = intake_mod.intake(args.get("raw_text") or goal["title"], [item], channel="agent")
        payload = result["results"][0] if result.get("results") else result
        if payload.get("proposal"):
            return _proposal_reply(payload["proposal"], payload["summary"])
        return payload
    return {"status": "created", "goal": svc.goal_create_direct(goal)}


def tool_goal_list(args: dict) -> dict:
    items = svc.goal_list(args.get("status"), int(args.get("limit") or 50))
    return {"count": len(items), "goals": items}


def tool_goal_get(args: dict) -> dict:
    goal = svc.goal_get(_req(args, "goal_id"))
    if not goal:
        raise ValueError("目标不存在")
    return goal


def tool_goal_update(args: dict) -> dict:
    proposal = svc.goal_update_proposal(
        _req(args, "goal_id"), args.get("fields") or {},
        {"trigger": args.get("reason") or "用户要求调整目标"},
    )
    return _proposal_reply(proposal, f"已生成修改目标提案：{proposal['title']}")


def tool_plan_adjust(args: dict) -> dict:
    payload = intake_mod.plan_adjust_payload(
        _req(args, "goal_id"), int(_req(args, "duration_min")),
        args.get("reason") or "临时调整节奏", args.get("date_from"),
    )
    goal = svc.goal_get(payload["goal_id"]) or {}
    plan = goal.get("active_plan") or {}
    proposal = svc.create_proposal(
        kind="plan_adjust",
        title=f"调整计划节奏：{goal.get('title', '')}",
        target_type="plan",
        target_id=plan.get("id"),
        expected_version=plan.get("version"),
        payload=payload,
        rationale={"trigger": args.get("reason") or "临时调整节奏"},
        diff={"before": {"strategy": plan.get("strategy")}, "after": payload,
              "old_tasks_cancelled": "从今天起的未完成任务", "new_task_count": len(payload["tasks"])},
    )
    return _proposal_reply(proposal, f"计划将改为每天 {payload['tasks'][0]['duration_min']} 分钟，"
                                     f"共 {len(payload['tasks'])} 个任务")


def tool_task_create(args: dict) -> dict:
    data = {
        "title": _req(args, "title"),
        "description": args.get("description"),
        "category": args.get("category"),
        "scheduled_date": args.get("scheduled_date") or args.get("date"),
        "start_time": args.get("start_time"),
        "duration_min": int(args.get("duration_min") or 30),
        "priority": args.get("priority"),
        "goal_id": args.get("goal_id"),
        "deadline_at": args.get("deadline_at"),
    }
    if data["start_time"] and "T" in str(data["start_time"]):
        data["start_time"] = str(data["start_time"]).split("T", 1)[1][:5]
    return {"status": "created", "task": svc.task_create_direct(data)}


def tool_task_list(args: dict) -> dict:
    items = svc.task_list(args.get("date_from"), args.get("date_to"), args.get("status"),
                          args.get("goal_id"), int(args.get("limit") or 200))
    return {"count": len(items), "tasks": items}


def tool_task_get(args: dict) -> dict:
    task = svc.task_get(_req(args, "task_id"))
    if not task:
        raise ValueError("任务不存在")
    return task


def tool_task_update(args: dict) -> dict:
    result = svc.task_update(_req(args, "task_id"), args.get("fields") or {},
                             {"trigger": args.get("reason") or "用户要求调整任务"})
    if result.get("status") == "pending":
        return _proposal_reply(result, f"已生成任务调整提案：{result['title']}")
    return {"status": "updated", "task": result}


def tool_task_complete(args: dict) -> dict:
    task = svc.task_complete(_req(args, "task_id"))
    return {"status": "done", "task": task}


def tool_task_batch_reschedule(args: dict) -> dict:
    proposal = svc.task_batch_reschedule_proposal(
        args.get("items") or [], {"trigger": args.get("reason") or "批量调整任务时间"})
    return _proposal_reply(proposal, proposal["title"])


def tool_event_create(args: dict) -> dict:
    start = _req(args, "start_time")
    end = args.get("end_time")
    if not end:
        minutes = int(args.get("duration_min") or 60)
        from datetime import datetime
        base = datetime.fromisoformat(svc._iso(start, "09:00"))  # noqa: SLF001
        end = (base + timedelta(minutes=minutes)).isoformat()
    data = {
        "title": _req(args, "title"),
        "kind": args.get("kind") or "personal",
        "start_at": start,
        "end_at": end,
        "location": args.get("location"),
        "impact_level": args.get("impact_level") or "medium",
    }
    event = svc.event_create_direct(data)
    return {"status": "created", "event": event}


def tool_event_list(args: dict) -> dict:
    start, end = _date_range(args, 30)
    items = svc.event_list(start, end, int(args.get("limit") or 200))
    return {"count": len(items), "events": items}


def tool_event_update(args: dict) -> dict:
    result = svc.event_update(_req(args, "event_id"), args.get("fields") or {},
                              {"trigger": args.get("reason") or "用户要求调整日程"})
    if result.get("status") == "pending":
        return _proposal_reply(result, f"已生成日程调整提案：{result['title']}")
    return {"status": "updated", "event": result}


def tool_event_cancel(args: dict) -> dict:
    proposal = svc.event_cancel_proposal(_req(args, "event_id"),
                                         {"trigger": args.get("reason") or "用户取消日程"})
    return _proposal_reply(proposal, f"已生成取消日程提案：{proposal['title']}")


def tool_ocr_extract(args: dict) -> dict:
    from lifeos import ocr as ocr_mod
    from lifeos import timetable

    path = str(_req(args, "path"))
    if not os.path.isabs(path):
        path = os.path.join(ROOT, path)
    if not os.path.exists(path):
        raise ValueError(f"文件不存在：{path}")
    data = ocr_mod.extract(path)
    parsed = timetable.parse(data["blocks"], data["width"], data["height"])
    return {
        "status": "ok",
        "engine": data["engine"],
        "block_count": len(data["blocks"]),
        "text": data["text"][:4000],
        "mode": parsed["mode"],
        "courses": parsed["courses"],
        "term": parsed.get("term") or {},
        "warnings": parsed["warnings"],
        "next": ("先把课程逐条回显给用户核对（课程名/星期/时间/地点），确认无误后再调用 "
                 "lifeos_timetable_import 生成整学期日程提案。"),
    }


def tool_timetable_import(args: dict) -> dict:
    from lifeos import timetable

    courses = args.get("courses") or []
    raw_text = str(args.get("text") or args.get("raw_text") or "")
    if not courses and raw_text:
        courses = timetable.parse_text(raw_text)
    result = svc.timetable_import(
        courses,
        term_start=args.get("term_start"),
        total_weeks=int(args.get("total_weeks") or 18),
        raw_text=raw_text,
    )
    term = result["term"]
    courses = result["courses"]
    dates_only = sum(1 for c in courses if c.get("dates"))
    tail = f"（其中 {dates_only} 条按图上的具体日期排）" if dates_only else ""
    return _proposal_reply(
        result["proposal"],
        f"已解析 {len(courses)} 条安排，从 {term['start']} 起按 {term['weeks']} 周展开为 "
        f"{result['total_events']} 个日程{tail}，等待你确认",
    )


def tool_memory_search(args: dict) -> dict:
    items = svc.memory_search(args.get("query") or "", args.get("types"),
                             None if args.get("include_all") else "confirmed",
                             int(args.get("limit") or 8))
    return {"count": len(items), "memories": items}


def tool_memory_create(args: dict) -> dict:
    memory = svc.memory_create({
        "type": args.get("type") or "semantic",
        "key": args.get("key") or "note",
        "content": _req(args, "content"),
        "source_type": args.get("source_type") or "user_explicit",
        "status": args.get("status"),
        "confidence": args.get("confidence"),
        "sensitivity": args.get("sensitivity"),
        "normalized": args.get("normalized"),
        "supersedes_id": args.get("supersedes_id"),
        "relations": args.get("relations"),
    })
    return {"status": memory.get("status", "confirmed"), "memory": memory}


def tool_memory_list(args: dict) -> dict:
    items = svc.memory_list(args.get("status"), args.get("type"), int(args.get("limit") or 100))
    return {"count": len(items), "memories": items}


def tool_input_record(args: dict) -> dict:
    return intake_mod.intake(
        args.get("text") or "",
        args.get("items"),
        channel=args.get("channel") or "agent",
        interaction_id=args.get("interaction_id"),
    )


def tool_proposal_list(args: dict) -> dict:
    items = svc.proposal_list(args.get("status") or "pending", int(args.get("limit") or 50))
    return {"count": len(items), "proposals": items}


def tool_proposal_approve(args: dict) -> dict:
    return svc.proposal_approve(_req(args, "proposal_id"))


def tool_proposal_reject(args: dict) -> dict:
    return svc.proposal_reject(_req(args, "proposal_id"), args.get("reason_code") or "user_declined",
                               args.get("free_text") or "", args.get("scope") or "one_off")


def tool_daily_check(args: dict) -> dict:
    return svc.daily_check()


def tool_suggestion_list(args: dict) -> dict:
    items = svc.suggestion_list(args.get("status") or "open")
    return {"count": len(items), "suggestions": items}


def tool_audit_recent(args: dict) -> dict:
    items = svc.audit_recent(int(args.get("limit") or 30))
    return {"count": len(items), "logs": items}


# ---------------------------------------------------------------- 健康（Phase 2）

def _health() -> Any:
    from lifeos import health as health_mod
    return health_mod


def _assessment_brief(assessment: dict) -> dict:
    keys = ("date", "status", "score", "level", "level_label", "confidence", "coverage",
            "factors", "suggestions", "rules_version", "disclaimer")
    brief = {k: assessment.get(k) for k in keys if k in assessment}
    brief["summary"] = assessment.get("summary")
    return brief


def tool_health_record_create(args: dict) -> dict:
    health = _health()
    payload = {
        "record_type": _req(args, "record_type"),
        "value_num": args.get("value_num"),
        "value_text": args.get("value_text"),
        "unit": args.get("unit"),
        "note": args.get("note"),
        "record_date": args.get("record_date"),
    }
    if args.get("quality"):
        payload["quality"] = args["quality"]
    record = health.record_create(payload, source="agent")
    assessment = health.assess(record["record_date"])
    return {
        "status": "recorded",
        "record": record,
        "assessment": _assessment_brief(assessment),
        "next": "如果今天精力偏低，可调用 lifeos_health_planning_suggest 生成调整提案。",
    }


def tool_health_record_list(args: dict) -> dict:
    health = _health()
    start = args.get("date_from") or (date.today() - timedelta(days=6)).isoformat()
    end = args.get("date_to") or today_str()
    items = health.record_list(start, end, args.get("record_type"), int(args.get("limit") or 100))
    return {"count": len(items), "date_from": start, "date_to": end, "records": items}


def tool_health_record_get(args: dict) -> dict:
    record = _health().record_get(_req(args, "record_id"))
    if not record:
        raise ValueError("健康记录不存在")
    return {"record": record}


def tool_health_record_update(args: dict) -> dict:
    health = _health()
    fields = args.get("fields") or {}
    record = health.record_update(_req(args, "record_id"), fields, args.get("reason") or "")
    assessment = health.assess(record["record_date"])
    return {"status": "updated", "record": record, "assessment": _assessment_brief(assessment)}


def tool_energy_assess(args: dict) -> dict:
    return _assessment_brief(_health().assess(args.get("date"), note=args.get("note")))


def tool_energy_history(args: dict) -> dict:
    health = _health()
    start = args.get("date_from") or (date.today() - timedelta(days=13)).isoformat()
    end = args.get("date_to") or today_str()
    items = health.assessment_history(start, end, int(args.get("limit") or 30))
    rows = [{"date": i["assessed_date"], "score": i["score"], "level": i["level"],
             "level_label": i["level_label"], "confidence": i["confidence"],
             "status": i.get("status") or "ok"} for i in items]
    return {"count": len(rows), "date_from": start, "date_to": end, "history": rows}


def tool_energy_baseline(args: dict) -> dict:
    return _health().baseline(int(args.get("days") or 14))


def tool_health_context_retrieve(args: dict) -> dict:
    return _health().health_context(args.get("date"))


def tool_health_planning_suggest(args: dict) -> dict:
    health = _health()
    result = health.planning_suggest(
        args.get("date"), apply=bool(args.get("apply")), reason=args.get("reason") or "")
    proposal = result.pop("proposal", None)
    if not proposal:
        return result
    reply = _proposal_reply(
        proposal,
        f"今天精力 {result['score']}（{result['level_label']}），"
        f"建议调整 {len(result['changes'])} 个任务的时间/时长，等待你确认",
    )
    return {**reply, "planning": result}


# ---------------------------------------------------------------- 宠物（Phase 3）

def _pet() -> Any:
    from lifeos import pet as pet_mod
    return pet_mod


def tool_pet_create(args: dict) -> dict:
    return _pet().create_pet({
        "name": args.get("name"),
        "personality": args.get("personality"),
        "species": args.get("species"),
        "color": args.get("color"),
    })


def tool_pet_get(args: dict) -> dict:
    profile = _pet().get_pet(args.get("pet_id"))
    if not profile:
        raise ValueError("还没有创建宠物；先和用户确认名字和性格。")
    return {"pet": profile}


def tool_pet_update(args: dict) -> dict:
    fields = args.get("fields") or {
        key: args[key] for key in ("name", "species", "personality", "color") if key in args
    }
    return _pet().update_pet(fields, args.get("pet_id"), args.get("reason"))


def tool_pet_state_get(args: dict) -> dict:
    return _pet().state_get(args.get("pet_id"))


def tool_pet_state_update(args: dict) -> dict:
    """只按真实数据重算。数值由规则决定，模型不能传 happiness 等字段。"""
    return _pet().refresh_state(
        args.get("pet_id"),
        reason=args.get("reason") or "agent_request",
        force=bool(args.get("force")),
    )


def tool_pet_state_history(args: dict) -> dict:
    items = _pet().state_history(args.get("pet_id"), args.get("date_from"),
                                args.get("date_to"), int(args.get("limit") or 30))
    return {"count": len(items), "history": items}


def tool_pet_gain_experience(args: dict) -> dict:
    """经验值由服务端规则表决定；即使调用方传 amount 也不会采用。"""
    return _pet().gain_experience(
        args.get("pet_id"),
        source_type=args.get("source_type") or "system",
        source_id=args.get("source_id"),
        event_type=args.get("event_type"),
        title=args.get("title"),
        detail=args.get("detail"),
        source_key=args.get("source_key"),
    )


def tool_pet_growth_get(args: dict) -> dict:
    pet = _pet()
    pet.reconcile(7)
    return pet.growth_summary(args.get("pet_id"))


def tool_pet_growth_history(args: dict) -> dict:
    items = _pet().growth_history(args.get("pet_id"), args.get("date_from"),
                                  args.get("date_to"), int(args.get("limit") or 30))
    return {"count": len(items), "history": items}


def tool_pet_interact(args: dict) -> dict:
    return _pet().interact(
        args.get("interaction_type") or "pet",
        args.get("message"),
        args.get("channel") or "agent",
        args.get("pet_id"),
    )


def tool_pet_interaction_history(args: dict) -> dict:
    items = _pet().interaction_history(args.get("pet_id"), int(args.get("limit") or 20),
                                      args.get("interaction_type"))
    return {"count": len(items), "history": items}


def tool_pet_context_retrieve(args: dict) -> dict:
    return _pet().context_retrieve(args.get("pet_id"))


def tool_pet_suggest_interaction(args: dict) -> dict:
    record = args.get("record")
    return _pet().suggest_interaction(args.get("pet_id"), args.get("trigger"),
                                      True if record is None else bool(record))


def tool_pet_record_feedback(args: dict) -> dict:
    return _pet().record_feedback(
        args.get("feedback") or "dismissed",
        args.get("trigger_key"), args.get("kind"), args.get("detail"), args.get("pet_id"),
    )


# ---------------------------------------------------------------- 工具注册表

def _tool(name: str, description: str, properties: dict, required: list[str],
          handler: Callable[[dict], Any]) -> dict:
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": properties, "required": required},
        "handler": handler,
    }


_STR = {"type": "string"}
_INT = {"type": "integer"}
_BOOL = {"type": "boolean"}

TOOLS = [
    _tool("lifeos_context_retrieve",
          "读取用户当前上下文：活跃目标、近期任务、日程、已确认记忆、待审批提案、冲突与建议。"
          "回答任何关于用户生活的问题前，先调用它。",
          {"date_from": _STR, "date_to": _STR}, [], tool_context_retrieve),

    _tool("lifeos_goal_create",
          "创建长期目标。默认同时生成每日/每周计划任务，并以提案形式等待用户确认；"
          "只有在用户明确说“直接建”时才把 with_plan 设为 false 直接落库。",
          {"title": _STR, "description": _STR, "category": _STR, "start_date": _STR,
           "target_date": _STR, "priority": _INT, "success_criteria": _STR,
           "with_plan": _BOOL, "days": _INT, "duration_min": _INT, "start_time": _STR,
           "task_title": _STR, "recurrence": {"type": "object"}, "raw_text": _STR},
          ["title"], tool_goal_create),

    _tool("lifeos_goal_list", "列出目标及完成进度。",
          {"status": _STR, "limit": _INT}, [], tool_goal_list),

    _tool("lifeos_goal_get", "读取单个目标（含生效计划与全部任务）。",
          {"goal_id": _STR}, ["goal_id"], tool_goal_get),

    _tool("lifeos_goal_update",
          "修改长期目标。属于高风险操作，只生成待审批提案，不要声称已修改。",
          {"goal_id": _STR, "fields": {"type": "object"}, "reason": _STR},
          ["goal_id", "fields"], tool_goal_update),

    _tool("lifeos_plan_adjust",
          "调整现有目标的计划节奏（如考试周把每天 20 分钟降为 5 分钟）。"
          "会提交待审批提案，批准后旧计划被 superseded，历史任务保留。",
          {"goal_id": _STR, "duration_min": _INT, "reason": _STR, "date_from": _STR},
          ["goal_id", "duration_min"], tool_plan_adjust),

    _tool("lifeos_task_create", "创建一个任务（低风险，直接写入）。",
          {"title": _STR, "description": _STR, "category": _STR, "scheduled_date": _STR,
           "start_time": _STR, "duration_min": _INT, "priority": _INT, "goal_id": _STR,
           "deadline_at": _STR},
          ["title"], tool_task_create),

    _tool("lifeos_task_list",
          "按日期范围/状态/目标查询任务。status 支持 todo/doing/done/cancelled/open。",
          {"date_from": _STR, "date_to": _STR, "status": _STR, "goal_id": _STR, "limit": _INT},
          [], tool_task_list),

    _tool("lifeos_task_get", "读取单个任务详情。", {"task_id": _STR}, ["task_id"], tool_task_get),

    _tool("lifeos_task_update",
          "更新任务。改期/改截止会自动降级为待审批提案；只改标题等安全字段则直接生效。",
          {"task_id": _STR, "fields": {"type": "object"}, "reason": _STR},
          ["task_id", "fields"], tool_task_update),

    _tool("lifeos_task_complete", "把任务标记为完成，并回写目标进度。",
          {"task_id": _STR}, ["task_id"], tool_task_complete),

    _tool("lifeos_task_batch_reschedule",
          "批量调整任务时间（高风险，仅生成提案）。items: [{task_id, scheduled_date, start_time?, duration_min?}]",
          {"items": {"type": "array", "items": {"type": "object"}}, "reason": _STR},
          ["items"], tool_task_batch_reschedule),

    _tool("lifeos_event_create", "创建日程/会议（低风险，直接写入）。",
          {"title": _STR, "start_time": _STR, "end_time": _STR, "duration_min": _INT,
           "location": _STR, "kind": _STR, "impact_level": _STR},
          ["title", "start_time"], tool_event_create),

    _tool("lifeos_event_list", "按日期范围查询日程。",
          {"date_from": _STR, "date_to": _STR, "limit": _INT}, [], tool_event_list),

    _tool("lifeos_event_update",
          "修改日程。改时间会生成待审批提案。",
          {"event_id": _STR, "fields": {"type": "object"}, "reason": _STR},
          ["event_id", "fields"], tool_event_update),

    _tool("lifeos_event_cancel", "取消日程（高风险，仅生成提案）。",
          {"event_id": _STR, "reason": _STR}, ["event_id"], tool_event_cancel),

    _tool("lifeos_memory_search",
          "检索长期记忆（FTS5 + 关键词 + 置信度/新近度打分）。回答偏好/历史问题前先调用。",
          {"query": _STR, "types": {"type": "array", "items": {"type": "string"}},
           "limit": _INT, "include_all": _BOOL},
          ["query"], tool_memory_search),

    _tool("lifeos_memory_create",
          "写入一条长期记忆。type: semantic|episodic|procedural|profile|task。"
          "涉及健康/情绪等敏感内容用 status=candidate 并让用户确认。",
          {"type": _STR, "key": _STR, "content": _STR, "source_type": _STR, "status": _STR,
           "confidence": {"type": "number"}, "sensitivity": _STR,
           "normalized": {"type": "object"}, "supersedes_id": _STR,
           "relations": {"type": "array", "items": {"type": "object"}}},
          ["content"], tool_memory_create),

    _tool("lifeos_memory_list", "列出记忆（可按 status/type 过滤）。",
          {"status": _STR, "type": _STR, "limit": _INT}, [], tool_memory_list),

    _tool("lifeos_input_record",
          "统一记录用户输入并路由执行。items 支持 goal/task/event/preference/health/journal，"
          "以及 correction（用户在纠正/撤回，绝不落库）和 note（只记下不建安排）。"
          "不传 items 时做兜底规则解析。"
          "返回 interaction_id 与每条的处置结果；status=needs_clarification 时先把问题问回去。",
          {"text": _STR, "items": {"type": "array", "items": {"type": "object"}},
           "channel": _STR, "interaction_id": _STR},
          [], tool_input_record),

    _tool("lifeos_proposal_list", "查看待审批提案。", {"status": _STR, "limit": _INT},
          [], tool_proposal_list),

    _tool("lifeos_proposal_approve",
          "【仅当用户明确同意后调用】执行提案：事务内校验版本与硬约束，幂等。",
          {"proposal_id": _STR}, ["proposal_id"], tool_proposal_approve),

    _tool("lifeos_proposal_reject", "拒绝提案并记录反馈。",
          {"proposal_id": _STR, "reason_code": _STR, "free_text": _STR, "scope": _STR},
          ["proposal_id"], tool_proposal_reject),

    _tool("lifeos_daily_check", "每日检查：过期提案、冲突、逾期任务、停滞目标，并生成建议。",
          {}, [], tool_daily_check),

    _tool("lifeos_suggestion_list", "查看系统生成的主动建议。", {"status": _STR},
          [], tool_suggestion_list),

    _tool("lifeos_audit_recent", "查看最近的执行日志（含提案与前后状态）。", {"limit": _INT},
          [], tool_audit_recent),

    # ---- 健康 ----
    _tool("lifeos_health_record_create",
          "记录一条健康数据并立即更新当天精力评估。record_type: sleep(小时)|energy(1-5)|mood|"
          "exercise(分钟)|diet|symptom|water(毫升)|screen(分钟)|study_load(分钟)。"
          "用户主动说出睡眠、精力、心情、运动等具体数值时用它，不要自己编造数值。",
          {"record_type": _STR, "value_num": {"type": "number"}, "value_text": _STR,
           "unit": _STR, "note": _STR, "record_date": _STR, "quality": _INT},
          ["record_type"], tool_health_record_create),

    _tool("lifeos_health_record_list",
          "查询健康原始记录（默认最近 7 天）。回答「我最近睡得怎么样」前先看这里。",
          {"date_from": _STR, "date_to": _STR, "record_type": _STR, "limit": _INT},
          [], tool_health_record_list),

    _tool("lifeos_health_record_get", "读取单条健康记录。", {"record_id": _STR},
          ["record_id"], tool_health_record_get),

    _tool("lifeos_health_record_update",
          "修改或删除（status=deleted）用户自己的健康记录；低风险，直接生效并记审计。",
          {"record_id": _STR, "fields": {"type": "object"}, "reason": _STR},
          ["record_id", "fields"], tool_health_record_update),

    _tool("lifeos_energy_assess",
          "按规则引擎计算某天精力分数（0-100，含维度、影响因素、置信度）。"
          "只作为生活节奏参考，不得描述为医学结论。",
          {"date": _STR, "note": _STR}, [], tool_energy_assess),

    _tool("lifeos_energy_history", "查看精力评估历史（默认最近 14 天，每天取最后一次）。",
          {"date_from": _STR, "date_to": _STR, "limit": _INT}, [], tool_energy_history),

    _tool("lifeos_energy_baseline",
          "查看个人精力基线：平均分、平均睡眠、睡眠负债、趋势。没有记录的日子不会被当作正常值。",
          {"days": _INT}, [], tool_energy_baseline),

    _tool("lifeos_health_context_retrieve",
          "读取今日健康上下文：日汇总、最新精力评估、14 天基线、记录与偏好。"
          "回答精力/睡眠/健康相关问题时先调用它。",
          {"date": _STR}, [], tool_health_context_retrieve),

    _tool("lifeos_health_planning_suggest",
          "根据今天精力给出任务调整建议；apply=true 时只生成待审批提案（顺延/缩短任务），"
          "固定日程不会被改动，必须等用户批准后才执行。",
          {"date": _STR, "apply": _BOOL, "reason": _STR},
          [], tool_health_planning_suggest),

    # ---- 数字宠物 ----
    _tool("lifeos_pet_create",
          "创建用户的数字宠物（低风险，直接写入）。先问用户想叫什么名字、选哪种性格："
          "gentle 温柔 / lively 活泼 / calm 沉稳 / tsundere 傲娇。已存在时幂等返回当前宠物。",
          {"name": _STR, "personality": _STR, "species": _STR, "color": _STR},
          ["name"], tool_pet_create),

    _tool("lifeos_pet_get",
          "读取宠物身份、当前状态、成长等级与陪伴统计。新会话先调用它确认宠物还在。",
          {"pet_id": _STR}, [], tool_pet_get),

    _tool("lifeos_pet_update",
          "修改宠物名字/物种/性格/颜色（低风险，直接写入）。不能修改状态或经验。",
          {"pet_id": _STR, "fields": {"type": "object"}, "reason": _STR},
          ["fields"], tool_pet_update),

    _tool("lifeos_pet_state_get",
          "读取宠物当前状态（happiness/energy/fatigue/affection/experience/growth_level/mood）"
          "以及状态由哪些健康与任务数据推导而来。",
          {"pet_id": _STR}, [], tool_pet_state_get),

    _tool("lifeos_pet_state_update",
          "按最新健康、任务、互动数据重算宠物状态。只接受 reason，不接受任何数值；"
          "模型不得凭空修改 happiness/energy 等字段。",
          {"pet_id": _STR, "reason": _STR, "force": _BOOL},
          [], tool_pet_state_update),

    _tool("lifeos_pet_state_history",
          "查看宠物状态历史（追加快照，默认最近 30 天）。",
          {"pet_id": _STR, "date_from": _STR, "date_to": _STR, "limit": _INT},
          [], tool_pet_state_history),

    _tool("lifeos_pet_gain_experience",
          "为真实完成的事件授予经验。经验值由服务端规则表决定（任务 12 / 目标里程碑 20 / 互动 2），"
          "同一 source_key 只给一次；模型不能指定或编造经验数值。",
          {"pet_id": _STR, "source_type": _STR, "source_id": _STR, "event_type": _STR,
           "title": _STR, "detail": _STR, "source_key": _STR},
          ["source_type", "source_id"], tool_pet_gain_experience),

    _tool("lifeos_pet_growth_get",
          "查看成长等级、经验、距下一级进度、各类事件统计；会补记其他入口已完成的任务/目标。",
          {"pet_id": _STR}, [], tool_pet_growth_get),

    _tool("lifeos_pet_growth_history",
          "查看成长历史（经验来源、等级变化、发生时间）。",
          {"pet_id": _STR, "date_from": _STR, "date_to": _STR, "limit": _INT},
          [], tool_pet_growth_history),

    _tool("lifeos_pet_interact",
          "用户主动和宠物互动后调用。interaction_type: pet 摸摸 / talk 聊天 / play 陪玩 / "
          "feed 投喂 / rest 一起休息 / comfort 安慰。用户说累或精力低时不要建议陪玩，优先 rest。",
          {"pet_id": _STR, "interaction_type": _STR, "message": _STR, "channel": _STR},
          ["interaction_type"], tool_pet_interact),

    _tool("lifeos_pet_interaction_history",
          "查看互动历史（类型、回复、状态变化、经验）。",
          {"pet_id": _STR, "interaction_type": _STR, "limit": _INT},
          [], tool_pet_interaction_history),

    _tool("lifeos_pet_context_retrieve",
          "读取宠物完整上下文：身份、状态、成长、今日健康、任务、目标、宠物记忆与主动关心建议。"
          "回答宠物相关问题、或准备以宠物口吻关心用户前先调用。",
          {"pet_id": _STR}, [], tool_pet_context_retrieve),

    _tool("lifeos_pet_suggest_interaction",
          "生成一条主动关心建议（遵守安静时段、冷却、去重与用户关闭意愿）。"
          "record=true 表示这条提醒会真的展示给用户；只是预览时传 record=false。",
          {"pet_id": _STR, "trigger": _STR, "record": _BOOL},
          [], tool_pet_suggest_interaction),

    _tool("lifeos_pet_record_feedback",
          "记录用户对宠物主动关心的反馈：accepted 接受 / dismissed 先不要 / muted 这类都别提醒。"
          "拒绝后会静默 48 小时，muted 静默 7 天，并写入宠物记忆。",
          {"pet_id": _STR, "feedback": _STR, "trigger_key": _STR, "kind": _STR, "detail": _STR},
          ["feedback"], tool_pet_record_feedback),

    _tool("lifeos_ocr_extract",
          "对本地图片/PDF 做离线文字识别，并尝试解析课表。path 支持工作区相对路径或绝对路径；"
          "返回 OCR 原文、文本块数量、课程（星期/真实时间/地点/周次或具体日期）、term.start 与告警。"
          "拿到结果先按「周一 08:30-11:20 课程名 @ 地点」逐条回显给用户确认，再导入。",
          {"path": _STR}, ["path"], tool_ocr_extract),

    _tool("lifeos_timetable_import",
          "把课表导入为整学期日程。高风险：只生成待审批提案，批准后才写日历。"
          "可传 courses 数组（title/weekday/start_time/end_time/weeks_start/weeks_end/parity/location，"
          "有具体日期时传 dates=[YYYY-MM-DD] 和 priority，priority 大的覆盖同一天的同名课），"
          "也可传课表原文 text（每行含「周三 第3-4节 课程名 教三301 1-16周」）。"
          "term_start 为学期第一周周一；不传时按课程里的最早日期反推，没有日期才用今天所在周。",
          {"courses": {"type": "array", "items": {"type": "object"}},
           "text": _STR, "term_start": _STR, "total_weeks": _INT, "reason": _STR},
          [], tool_timetable_import),
]

TOOL_MAP = {tool["name"]: tool for tool in TOOLS}


# ---------------------------------------------------------------- JSON-RPC

def _result(msg_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str, data: Any = None) -> dict:
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": err}


def handle_message(message: dict) -> dict | None:
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}

    if msg_id is None and method and method.startswith("notifications/"):
        return None

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return _result(msg_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                "LifeOS 是用户的个人生活 Agent。回答前先调用 lifeos_context_retrieve 或 "
                "lifeos_memory_search；健康/精力/睡眠相关先调用 lifeos_health_context_retrieve。"
                "写入高风险变更只生成提案，等用户批准后再调用 "
                "lifeos_proposal_approve，且不要提前声称已完成。"
            ),
        })

    if method == "ping":
        return _result(msg_id, {})

    if method == "tools/list":
        return _result(msg_id, {"tools": [
            {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
            for t in TOOLS
        ]})

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        tool = TOOL_MAP.get(name)
        if not tool:
            return _error(msg_id, -32602, f"未知工具：{name}")
        try:
            payload = tool["handler"](arguments)
            text = json.dumps(payload, ensure_ascii=False, default=str)
            return _result(msg_id, {
                "content": [{"type": "text", "text": text}],
                "structuredContent": payload if isinstance(payload, dict) else {"result": payload},
                "isError": False,
            })
        except ValueError as exc:
            return _result(msg_id, {
                "content": [{"type": "text", "text": f"参数或状态错误：{exc}"}],
                "isError": True,
            })
        except Exception as exc:  # noqa: BLE001
            return _result(msg_id, {
                "content": [{"type": "text", "text": f"工具执行失败：{exc}"}],
                "isError": True,
                "structuredContent": {"error": str(exc),
                                      "trace": traceback.format_exc(limit=4)},
            })

    if method in ("resources/list",):
        return _result(msg_id, {"resources": []})
    if method in ("prompts/list",):
        return _result(msg_id, {"prompts": []})

    return _error(msg_id, -32601, f"不支持的方法：{method}")


def _write(payload: dict, stream) -> None:
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    stream.write(data + b"\n")
    stream.flush()


def _iter_messages(stream):
    while True:
        line = stream.readline()
        if not line:
            return
        line = line.strip()
        if not line:
            continue
        if line.lower().startswith(b"content-length:"):
            try:
                length = int(line.split(b":", 1)[1].strip())
            except (IndexError, ValueError):
                continue
            while True:
                header = stream.readline()
                if header in (b"\r\n", b"\n", b""):
                    break
            raw = stream.read(length)
            try:
                yield json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                continue
            continue
        try:
            yield json.loads(line.decode("utf-8"))
        except json.JSONDecodeError:
            continue


def main() -> None:
    init_db()
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    for message in _iter_messages(stdin):
        try:
            response = handle_message(message)
        except Exception as exc:  # noqa: BLE001
            response = _error(message.get("id"), -32603, f"服务端异常：{exc}")
        if response is not None:
            _write(response, stdout)


if __name__ == "__main__":
    main()
