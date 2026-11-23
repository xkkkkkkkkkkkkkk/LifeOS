"""LifeOS 领域层：所有业务读写都经过这里，Agent 通过 MCP 调用，UI 通过 HTTP 调用。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from .db import (
    connect, dumps, get_meta, loads, new_id, now_iso, read, row_to_dict, rows_to_dicts,
    set_meta, today_str, tx,
)

DEFAULT_USER = "u_demo"
NAME_MAX_LEN = 24
REGISTERED_META_KEY = "user_registered"


# ---------------------------------------------------------------- 基础工具

def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _ensure_user(conn: sqlite3.Connection, user_id: str = DEFAULT_USER) -> str:
    row = conn.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        conn.execute(
            "INSERT INTO users(id, display_name, timezone, created_at) VALUES(?,?,?,?)",
            (user_id, "小井", "Asia/Shanghai", now_iso()),
        )
    return user_id


# ---------------------------------------------------------------- 用户资料
# 单用户本地应用，没有登录体系：用户名只用于称呼，不参与鉴权。
# 是否「注册过」用 meta 标记，而不是新增列，老库无需迁移。

def _clean_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ValueError("名字必须是文本")
    text = " ".join(name.split())
    if not text:
        raise ValueError("名字不能为空")
    if len(text) > NAME_MAX_LEN:
        raise ValueError(f"名字最多 {NAME_MAX_LEN} 个字符")
    if any(ord(ch) < 32 for ch in text):
        raise ValueError("名字里不能有控制字符")
    return text


def user_profile() -> dict:
    # 只读：上下文检索会频繁调用，不在这里抢写锁。
    with read() as conn:
        row = conn.execute(
            "SELECT id, display_name, timezone, created_at FROM users WHERE id=?",
            (DEFAULT_USER,),
        ).fetchone()
    profile = row_to_dict(row) or {}
    name = profile.get("display_name") or "小井"
    return {
        "id": profile.get("id") or DEFAULT_USER,
        "name": name,
        "display_name": name,
        "timezone": profile.get("timezone") or "Asia/Shanghai",
        "created_at": profile.get("created_at"),
        "registered": get_meta(REGISTERED_META_KEY) == "1",
    }


def user_register(name: Any) -> dict:
    """首次填写用户名：写入昵称并标记已注册。"""
    text = _clean_name(name)
    with tx() as conn:
        _ensure_user(conn)
        conn.execute("UPDATE users SET display_name=? WHERE id=?", (text, DEFAULT_USER))
    set_meta(REGISTERED_META_KEY, "1")
    return user_profile()


def user_update_name(name: Any) -> dict:
    # 设置页修改用户名；填过名字就视为已完成初次登记。
    text = _clean_name(name)
    with tx() as conn:
        _ensure_user(conn)
        conn.execute("UPDATE users SET display_name=? WHERE id=?", (text, DEFAULT_USER))
    set_meta(REGISTERED_META_KEY, "1")
    return user_profile()


def _fts_upsert(conn: sqlite3.Connection, memory_id: str, key: str, content: str) -> None:
    conn.execute("DELETE FROM memory_fts WHERE memory_id=?", (memory_id,))
    conn.execute(
        "INSERT INTO memory_fts(memory_id, key, content) VALUES(?,?,?)",
        (memory_id, key or "", content or ""),
    )


def _relation(conn: sqlite3.Connection, from_type: str, from_id: str, to_type: str,
              to_id: str, rel_type: str, weight: float = 1.0) -> None:
    if not from_id or not to_id:
        return
    conn.execute(
        "INSERT OR IGNORE INTO relations(id, from_type, from_id, to_type, to_id, rel_type, weight, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (new_id("rel"), from_type, from_id, to_type, to_id, rel_type, weight, now_iso()),
    )


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _iso(value: str | None, fallback_time: str = "09:00") -> str:
    dt = _parse_dt(value)
    if not dt:
        dt = datetime.fromisoformat(f"{today_str()}T{fallback_time}:00")
    if len(str(value or "").strip()) <= 10:
        hour, minute = fallback_time.split(":")
        dt = dt.replace(hour=int(hour), minute=int(minute), second=0)
    return dt.replace(microsecond=0).isoformat()


def _date_only(value: str | None, default: str | None = None) -> str | None:
    if not value:
        return default
    dt = _parse_dt(value)
    return dt.date().isoformat() if dt else default


def _clamp_priority(value: Any, default: int = 2) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(5, number))


def _sensitivity(value: Any) -> str:
    """模型可能传 high/medium/low，库里只存 normal|sensitive。"""
    text = str(value or "normal").strip().lower()
    return "sensitive" if text in ("high", "sensitive", "private", "secret") else "normal"


def _log(conn: sqlite3.Connection, tool: str, args: Any, status: str, summary: str,
         proposal_id: str | None = None, before: Any = None, after: Any = None,
         error: str | None = None, actor: str = "user", idem: str | None = None) -> str:
    log_id = new_id("log")
    conn.execute(
        "INSERT INTO execution_logs(id, proposal_id, tool_name, args_hash, idempotency_key, status,"
        " summary, before_state, after_state, error, actor, started_at, finished_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            log_id, proposal_id, tool, _sha1(_canonical(args))[:16], idem, status, summary,
            dumps(before) if before is not None else None,
            dumps(after) if after is not None else None,
            error, actor, now_iso(), now_iso(),
        ),
    )
    return log_id


# ---------------------------------------------------------------- 目标

def goal_list(status: str | None = None, limit: int = 50) -> list[dict]:
    sql = (
        "SELECT g.*, (SELECT COUNT(*) FROM tasks t WHERE t.goal_id=g.id "
        "AND t.status NOT IN ('cancelled')) AS task_count,"
        " (SELECT COUNT(*) FROM tasks t WHERE t.goal_id=g.id AND t.status='done') AS done_count"
        " FROM goals g"
    )
    params: list[Any] = []
    if status:
        sql += " WHERE g.status=?"
        params.append(status)
    sql += " ORDER BY g.created_at DESC LIMIT ?"
    params.append(limit)
    with read() as conn:
        items = rows_to_dicts(conn.execute(sql, params).fetchall())
    for item in items:
        total = item.get("task_count") or 0
        done = item.get("done_count") or 0
        item["computed_progress"] = round(done * 100 / total) if total else item.get("progress_pct", 0)
    return items


def goal_get(goal_id: str) -> dict | None:
    with read() as conn:
        goal = row_to_dict(conn.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone())
        if not goal:
            return None
        plan = row_to_dict(conn.execute(
            "SELECT * FROM plans WHERE goal_id=? AND status='active' ORDER BY version DESC LIMIT 1",
            (goal_id,),
        ).fetchone())
        tasks = rows_to_dicts(conn.execute(
            "SELECT * FROM tasks WHERE goal_id=? "
            "ORDER BY COALESCE(scheduled_date,'9999-12-31'), COALESCE(start_time,'23:59'), created_at LIMIT 500",
            (goal_id,),
        ).fetchall())
        active_tasks = [t for t in tasks if t["status"] != "cancelled"]
        total = len(active_tasks)
        done = sum(1 for t in active_tasks if t["status"] == "done")
        goal["progress_pct"] = round(done * 100 / total) if total else goal["progress_pct"]
        goal["active_plan"] = plan
        goal["tasks"] = tasks
        goal["task_count"] = total
        goal["done_count"] = done
        return goal


def goal_create_direct(data: dict, source_interaction_id: str | None = None) -> dict:
    goal_id = new_id("g")
    start_date = _date_only(data.get("start_date"), today_str()) or today_str()
    target_date = _date_only(data.get("target_date"))
    with tx() as conn:
        _ensure_user(conn)
        conn.execute(
            "INSERT INTO goals(id, user_id, title, description, category, start_date, target_date,"
            " priority, success_criteria, status, progress_pct, version, source_interaction_id,"
            " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                goal_id, DEFAULT_USER, data["title"], data.get("description"), data.get("category"),
                start_date, target_date, _clamp_priority(data.get("priority")),
                data.get("success_criteria"), "active", 0, 1, source_interaction_id, now_iso(), now_iso(),
            ),
        )
        _log(conn, "lifeos_goal_create", {"title": data["title"]}, "success",
             f"创建目标：{data['title']}", after={"goal_id": goal_id})
    return goal_get(goal_id) or {}


def goal_update_proposal(goal_id: str, fields: dict, rationale: dict) -> dict:
    goal = goal_get(goal_id)
    if not goal:
        raise ValueError("目标不存在")
    allowed = {k: v for k, v in fields.items() if k in
               {"title", "description", "target_date", "priority", "success_criteria", "status", "category"}}
    if not allowed:
        raise ValueError("没有可更新的字段")
    before = {k: goal.get(k) for k in allowed}
    return create_proposal(
        kind="goal_update",
        title=f"修改目标：{goal['title']}",
        target_type="goal",
        target_id=goal_id,
        expected_version=goal["version"],
        payload={"goal_id": goal_id, "fields": allowed},
        rationale=rationale,
        diff={"title": goal["title"], "before": before, "after": allowed},
    )


# ---------------------------------------------------------------- 任务

def task_list(date_from: str | None = None, date_to: str | None = None,
              status: str | None = None, goal_id: str | None = None,
              limit: int = 200) -> list[dict]:
    sql = ("SELECT t.*, g.title AS goal_title FROM tasks t "
           "LEFT JOIN goals g ON g.id=t.goal_id WHERE 1=1")
    params: list[Any] = []
    if date_from:
        sql += " AND t.scheduled_date>=?"
        params.append(date_from)
    if date_to:
        sql += " AND t.scheduled_date<=?"
        params.append(date_to)
    if status:
        if status == "open":
            sql += " AND t.status IN ('todo','doing')"
        else:
            sql += " AND t.status=?"
            params.append(status)
    if goal_id:
        sql += " AND t.goal_id=?"
        params.append(goal_id)
    sql += " ORDER BY COALESCE(t.scheduled_date,'9999-12-31'), COALESCE(t.start_time,'23:59'), t.priority LIMIT ?"
    params.append(limit)
    with read() as conn:
        return rows_to_dicts(conn.execute(sql, params).fetchall())


def task_get(task_id: str) -> dict | None:
    with read() as conn:
        return row_to_dict(conn.execute(
            "SELECT t.*, g.title AS goal_title FROM tasks t LEFT JOIN goals g ON g.id=t.goal_id WHERE t.id=?",
            (task_id,),
        ).fetchone())


def task_create_direct(data: dict, plan_id: str | None = None,
                       source_interaction_id: str | None = None) -> dict:
    title = str(data["title"]).strip()
    scheduled_date = _date_only(data.get("scheduled_date") or data.get("deadline"))
    start_time = (data.get("start_time") or "").strip() or None
    duration = int(data.get("duration_min") or data.get("estimated_duration") or 30)
    if duration <= 0:
        raise ValueError("duration_min 必须大于 0")
    min_duration = int(data.get("min_duration_min") or min(5, duration))
    goal_id = data.get("goal_id")
    idem = _sha1(_canonical({"plan": plan_id, "date": scheduled_date, "title": title, "start": start_time}))[:24]
    with tx() as conn:
        _ensure_user(conn)
        existing = conn.execute("SELECT * FROM tasks WHERE idempotency_key=?", (idem,)).fetchone()
        if existing:
            return dict(existing)
        task_id = new_id("t")
        conn.execute(
            "INSERT INTO tasks(id, plan_id, goal_id, title, description, category, scheduled_date,"
            " start_time, duration_min, min_duration_min, is_minimum_kept, deadline_at, priority, status,"
            " version, idempotency_key, source_interaction_id, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                task_id, plan_id, goal_id, title, data.get("description"), data.get("category"),
                scheduled_date, start_time, duration, max(1, min_duration), 0,
                _iso(data["deadline_at"]) if data.get("deadline_at") else None,
                _clamp_priority(data.get("priority")), data.get("status") or "todo", 1, idem,
                source_interaction_id, now_iso(), now_iso(),
            ),
        )
        if goal_id:
            _relation(conn, "task", task_id, "goal", goal_id, "belongs_to")
        _log(conn, "lifeos_task_create", {"title": title}, "success", f"创建任务：{title}",
             after={"task_id": task_id})
    return task_get(task_id) or {}


TASK_SAFE_FIELDS = {"title", "description", "start_time", "duration_min", "priority",
                    "min_duration_min", "category", "status", "scheduled_date", "deadline_at", "goal_id"}
TASK_IMPORTANT_FIELDS = {"scheduled_date", "deadline_at"}


def task_update(task_id: str, fields: dict, rationale: dict | None = None) -> dict:
    task = task_get(task_id)
    if not task:
        raise ValueError("任务不存在")
    allowed = {k: v for k, v in fields.items() if k in TASK_SAFE_FIELDS}
    if not allowed:
        raise ValueError("没有可更新的字段")
    if TASK_IMPORTANT_FIELDS & set(allowed):
        return create_proposal(
            kind="task_update",
            title=f"调整任务时间：{task['title']}",
            target_type="task",
            target_id=task_id,
            expected_version=task["version"],
            payload={"task_id": task_id, "fields": allowed},
            rationale=rationale or {"trigger": "用户要求调整任务时间"},
            diff={"title": task["title"], "goal_title": task.get("goal_title"),
                  "before": {k: task.get(k) for k in allowed}, "after": allowed},
        )
    return _apply_task_fields(task, allowed, rationale or {"trigger": "直接更新"})


def _apply_task_fields(task: dict, fields: dict, rationale: dict | None = None) -> dict:
    before = {k: task.get(k) for k in fields}
    sets = ", ".join(f"{k}=?" for k in fields)
    values = list(fields.values())
    with tx() as conn:
        cur = conn.execute(
            f"UPDATE tasks SET {sets}, version=version+1, updated_at=? WHERE id=? AND version=?",
            (*values, now_iso(), task["id"], task["version"]),
        )
        if cur.rowcount == 0:
            raise ValueError("版本冲突：任务已被修改，请重新读取")
        _log(conn, "lifeos_task_update", {"task_id": task["id"], "fields": fields}, "success",
             f"更新任务：{task['title']}", before=before, after=fields)
    return task_get(task["id"]) or {}


def task_complete(task_id: str) -> dict:
    task = task_get(task_id)
    if not task:
        raise ValueError("任务不存在")
    if task["status"] == "done":
        return task
    updated = _apply_task_fields(task, {"status": "done"}, {"trigger": "用户完成任务"})
    _recalc_goal_progress(task.get("goal_id"))
    try:
        from . import pet as pet_mod
        pet_mod.sync_task_completion(task_id)
    except Exception:
        pass
    return updated


def task_batch_reschedule_proposal(items: list[dict], rationale: dict) -> dict:
    """批量改期必须审批。items: [{task_id, scheduled_date, start_time?, duration_min?}]"""
    changes = []
    for item in items:
        task = task_get(item["task_id"])
        if not task:
            continue
        fields = {k: item[k] for k in ("scheduled_date", "start_time", "duration_min") if k in item}
        if fields:
            changes.append({"task_id": task["id"], "title": task["title"],
                            "goal_title": task.get("goal_title"),
                            "fields": fields,
                            "before": {k: task.get(k) for k in fields}})
    if not changes:
        raise ValueError("没有有效的改期项")
    return create_proposal(
        kind="task_batch_update",
        title=f"批量调整 {len(changes)} 个任务",
        target_type="task_batch",
        target_id=None,
        expected_version=None,
        payload={"changes": changes},
        rationale=rationale,
        diff={"changes": changes},
    )


# ---------------------------------------------------------------- 事件

def event_list(date_from: str | None = None, date_to: str | None = None, limit: int = 200) -> list[dict]:
    sql = "SELECT * FROM events WHERE 1=1"
    params: list[Any] = []
    if date_from:
        sql += " AND end_at>=?"
        params.append(f"{date_from}T00:00:00")
    if date_to:
        sql += " AND start_at<=?"
        params.append(f"{date_to}T23:59:59")
    sql += " ORDER BY start_at LIMIT ?"
    params.append(limit)
    with read() as conn:
        return rows_to_dicts(conn.execute(sql, params).fetchall())


def event_create_direct(data: dict, source_interaction_id: str | None = None) -> dict:
    start_at = _iso(data.get("start_time") or data.get("start_at"), "09:00")
    end_value = data.get("end_time") or data.get("end_at")
    if end_value:
        end_at = _iso(end_value, "10:00")
        if end_at <= start_at:
            end_dt = _parse_dt(start_at) + timedelta(hours=1)
            end_at = end_dt.replace(microsecond=0).isoformat()
    else:
        end_at = (_parse_dt(start_at) + timedelta(hours=1)).replace(microsecond=0).isoformat()
    title = str(data["title"]).strip()
    idem = _sha1(_canonical({"title": title, "start": start_at, "end": end_at}))[:24]
    with tx() as conn:
        _ensure_user(conn)
        existing = conn.execute(
            "SELECT * FROM events WHERE external_id=?", (f"idem:{idem}",)
        ).fetchone()
        if existing:
            return dict(existing)
        event_id = new_id("ev")
        conn.execute(
            "INSERT INTO events(id, user_id, title, kind, start_at, end_at, location, all_day,"
            " impact_level, source, external_id, version, source_interaction_id, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                event_id, DEFAULT_USER, title, data.get("kind") or "personal", start_at, end_at,
                data.get("location"), 1 if data.get("all_day") else 0,
                data.get("impact_level") or "medium", "internal", f"idem:{idem}", 1,
                source_interaction_id, now_iso(), now_iso(),
            ),
        )
        _log(conn, "lifeos_event_create", {"title": title}, "success", f"创建日程：{title}",
             after={"event_id": event_id})
    refresh_suggestions()
    with read() as conn:
        return row_to_dict(conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()) or {}


def event_update(event_id: str, fields: dict, rationale: dict | None = None) -> dict:
    event = event_get(event_id)
    if not event:
        raise ValueError("日程不存在")
    allowed = {k: v for k, v in fields.items() if k in
               {"title", "kind", "start_at", "start_time", "end_at", "end_time",
                "location", "impact_level", "all_day"}}
    if not allowed:
        raise ValueError("没有可更新的字段")
    normalized = _normalize_event_fields(allowed)
    time_changed = {"start_at", "end_at"} & set(normalized) or normalized.get("all_day") is not None
    if time_changed:
        return create_proposal(
            kind="event_update",
            title=f"修改日程时间：{event['title']}",
            target_type="event",
            target_id=event_id,
            expected_version=event["version"],
            payload={"event_id": event_id, "fields": normalized},
            rationale=rationale or {"trigger": "用户要求修改日程时间"},
            diff={"title": event["title"], "before": {k: event.get(k) for k in normalized},
                  "after": normalized},
        )
    return _apply_event_fields(event, normalized)


def _normalize_event_fields(fields: dict) -> dict:
    out = {}
    for key, value in fields.items():
        if key in ("start_time", "start_at"):
            out["start_at"] = _iso(value, "09:00")
        elif key in ("end_time", "end_at"):
            out["end_at"] = _iso(value, "10:00")
        elif key == "all_day":
            out["all_day"] = 1 if value else 0
        else:
            out[key] = value
    return out


def _apply_event_fields(event: dict, fields: dict) -> dict:
    before = {k: event.get(k) for k in fields}
    sets = ", ".join(f"{k}=?" for k in fields)
    with tx() as conn:
        cur = conn.execute(
            f"UPDATE events SET {sets}, version=version+1, updated_at=? WHERE id=? AND version=?",
            (*fields.values(), now_iso(), event["id"], event["version"]),
        )
        if cur.rowcount == 0:
            raise ValueError("版本冲突：日程已被修改")
        _log(conn, "lifeos_event_update", {"event_id": event["id"]}, "success",
             f"更新日程：{event['title']}", before=before, after=fields)
    refresh_suggestions()
    return event_get(event["id"]) or {}


def event_get(event_id: str) -> dict | None:
    with read() as conn:
        return row_to_dict(conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone())


def event_cancel_proposal(event_id: str, rationale: dict) -> dict:
    event = event_get(event_id)
    if not event:
        raise ValueError("日程不存在")
    return create_proposal(
        kind="event_cancel",
        title=f"取消日程：{event['title']}",
        target_type="event",
        target_id=event_id,
        expected_version=event["version"],
        payload={"event_id": event_id, "reason": rationale.get("trigger", "用户取消")},
        rationale=rationale,
        diff={"title": event["title"],
              "before": {"title": event["title"], "start_at": event["start_at"],
                         "end_at": event["end_at"], "location": event.get("location")},
              "after": None},
    )


# ---------------------------------------------------------------- 课表导入

def timetable_import(courses: list[dict], term_start: str | None = None,
                     total_weeks: int = 18, raw_text: str | None = None,
                     source: str = "ocr") -> dict:
    """课表课程 → 展开为整学期日程 → 生成待审批提案（不直接写库）。"""
    from . import timetable

    total_weeks = max(1, min(int(total_weeks or 18), 30))
    clean_courses = []
    for course in courses or []:
        try:
            weekday = int(course.get("weekday") or 0)
        except (TypeError, ValueError):
            continue
        if not (1 <= weekday <= 7) or not str(course.get("title") or "").strip():
            continue
        dates: list[str] = []
        for value in (course.get("dates") or [])[:400]:
            try:
                dates.append(date.fromisoformat(str(value)).isoformat())
            except (TypeError, ValueError):
                continue
        clean_courses.append({
            "title": str(course["title"]).strip()[:40],
            "weekday": weekday,
            # 清洗后仍保留中文星期，提案卡片和聊天回复都直接用它
            "weekday_label": timetable.WEEKDAY_LABEL.get(weekday, f"周{weekday}"),
            "start_time": course.get("start_time") or "08:00",
            "end_time": course.get("end_time") or "09:40",
            "weeks_start": int(course.get("weeks_start") or 1),
            "weeks_end": int(course.get("weeks_end") or total_weeks),
            "parity": course.get("parity"),
            "location": course.get("location"),
            "teacher": course.get("teacher"),
            "dates": dates or None,
            "priority": int(course.get("priority") or 0),
        })
    if not clean_courses:
        raise ValueError("没有解析出任何课程")

    # 课表里写的是具体日期时，用最早日期反推开学周，避免按「今天」排到错误周次
    inferred = timetable.infer_term(clean_courses)
    if not term_start:
        term_start = inferred.get("start") or today_str()
    if inferred.get("weeks"):
        total_weeks = min(30, max(total_weeks, int(inferred["weeks"])))
    term_start = term_start or today_str()

    events = timetable.expand(clean_courses, term_start, total_weeks)
    if not events:
        raise ValueError("课程周次展开为空，请检查起止周")
    if len(events) > 600:
        raise ValueError(f"课程展开后共 {len(events)} 个日程，超过单次导入上限 600，请缩小周次范围")

    payload = {
        "courses": clean_courses,
        "events": events,
        "term": {"start": term_start, "weeks": total_weeks},
        "source": source,
    }
    proposal = create_proposal(
        kind="event_batch",
        title=f"导入课表：{len(clean_courses)} 门课 · {len(events)} 个日程",
        target_type="calendar",
        payload=payload,
        rationale={"trigger": "课表图片导入", "raw_text": (raw_text or "")[:2000]},
        diff={
            "course_count": len(clean_courses),
            "event_count": len(events),
            "first": events[0]["start_at"],
            "last": events[-1]["start_at"],
        },
    )
    return {
        "proposal": proposal,
        "courses": clean_courses,
        "total_events": len(events),
        "preview": events[:10],
        "term": payload["term"],
    }


# ---------------------------------------------------------------- 记忆 / 偏好

def _memory_row(conn: sqlite3.Connection, memory_id: str) -> dict | None:
    return row_to_dict(conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone())


def memory_search(query: str = "", types: Iterable[str] | None = None,
                  status: str | None = "confirmed", limit: int = 8) -> list[dict]:
    types = list(types or [])
    with read() as conn:
        candidates: dict[str, dict] = {}
        if query.strip():
            try:
                sql = ("SELECT m.* FROM memory_fts f JOIN memories m ON m.id=f.memory_id "
                       "WHERE memory_fts MATCH ? ORDER BY rank LIMIT ?")
                for row in conn.execute(sql, (query, limit * 4)).fetchall():
                    candidates[row["id"]] = dict(row)
            except sqlite3.OperationalError:
                pass
            like = f"%{query.strip()}%"
            for row in conn.execute(
                "SELECT * FROM memories WHERE content LIKE ? OR key LIKE ? ORDER BY updated_at DESC LIMIT ?",
                (like, like, limit * 4),
            ).fetchall():
                candidates[row["id"]] = dict(row)
        else:
            for row in conn.execute(
                "SELECT * FROM memories ORDER BY updated_at DESC LIMIT ?", (limit * 4,)
            ).fetchall():
                candidates[row["id"]] = dict(row)

        items = []
        for item in candidates.values():
            if status and item["status"] != status:
                continue
            if types and item["type"] not in types:
                continue
            items.append(item)

        def score(item: dict) -> float:
            text = f"{item['key']} {item['content']}"
            hit = 0.45 if query and query.strip() in text else 0.0
            conf = float(item["confidence"]) * 0.25
            recency = 0.0
            dt = _parse_dt(item["updated_at"])
            if dt:
                days = max(0, (datetime.now() - dt).days)
                recency = 0.20 * max(0.0, 1 - days / 90)
            type_weight = {"procedural": 0.10, "profile": 0.09, "semantic": 0.08,
                           "episodic": 0.05, "task": 0.04}.get(item["type"], 0.05)
            state = 0.10 if item["status"] == "confirmed" else 0.0
            return hit + conf + recency + type_weight + state

        items.sort(key=score, reverse=True)
        result = items[:limit]
        for item in result:
            item["normalized"] = loads(item.get("normalized"), {})
            item["score"] = round(score(item), 3)
        return result


def memory_list(status: str | None = None, type_: str | None = None, limit: int = 100) -> list[dict]:
    sql = "SELECT * FROM memories WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND status=?"
        params.append(status)
    if type_:
        sql += " AND type=?"
        params.append(type_)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    with read() as conn:
        items = rows_to_dicts(conn.execute(sql, params).fetchall())
    for item in items:
        item["normalized"] = loads(item.get("normalized"), {})
    return items


def memory_create(data: dict, source_interaction_id: str | None = None) -> dict:
    source_type = data.get("source_type") or "user_explicit"
    status = data.get("status") or ("confirmed" if source_type in ("user_explicit", "user_correction") else "candidate")
    memory_id = new_id("mem")
    with tx() as conn:
        _ensure_user(conn)
        conn.execute(
            "INSERT INTO memories(id, user_id, type, key, content, normalized, source_type, source_ref,"
            " confidence, status, sensitivity, valid_from, supersedes_id, source_interaction_id,"
            " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                memory_id, DEFAULT_USER, data.get("type") or "semantic",
                data.get("key") or "note", data["content"],
                dumps(data.get("normalized") or {}), source_type, data.get("source_ref"),
                float(data.get("confidence") or (0.95 if status == "confirmed" else 0.6)),
                status, _sensitivity(data.get("sensitivity")), now_iso(),
                data.get("supersedes_id"), source_interaction_id, now_iso(), now_iso(),
            ),
        )
        _fts_upsert(conn, memory_id, data.get("key") or "", data["content"])
        if data.get("supersedes_id"):
            conn.execute(
                "UPDATE memories SET status='superseded', valid_to=?, updated_at=? WHERE id=?",
                (now_iso(), now_iso(), data["supersedes_id"]),
            )
        for relation in data.get("relations") or []:
            _relation(conn, "memory", memory_id, relation["to_type"], relation["to_id"],
                      relation.get("rel_type", "related_to"))
        _log(conn, "lifeos_memory_create", {"key": data.get("key")}, "success",
             f"写入记忆：{data['content'][:40]}")
    result = None
    with read() as conn:
        result = _memory_row(conn, memory_id)
    if result:
        result["normalized"] = loads(result.get("normalized"), {})
    return result or {}


def memory_confirm(memory_id: str) -> dict:
    with tx() as conn:
        row = _memory_row(conn, memory_id)
        if not row:
            raise ValueError("记忆不存在")
        conn.execute(
            "UPDATE memories SET status='confirmed', confidence=MAX(confidence, 0.9), updated_at=? WHERE id=?",
            (now_iso(), memory_id),
        )
        _log(conn, "lifeos_memory_confirm", {"memory_id": memory_id}, "success",
             f"确认记忆：{row['content'][:40]}")
    with read() as conn:
        result = _memory_row(conn, memory_id)
    if result:
        result["normalized"] = loads(result.get("normalized"), {})
    return result or {}


def memory_reject(memory_id: str) -> dict:
    with tx() as conn:
        row = _memory_row(conn, memory_id)
        if not row:
            raise ValueError("记忆不存在")
        conn.execute(
            "UPDATE memories SET status='rejected', updated_at=? WHERE id=?", (now_iso(), memory_id)
        )
        _log(conn, "lifeos_memory_reject", {"memory_id": memory_id}, "success",
             f"拒绝候选记忆：{row['content'][:40]}")
    return {"ok": True, "memory_id": memory_id}


def preference_list(status: str = "confirmed") -> list[dict]:
    with read() as conn:
        items = rows_to_dicts(conn.execute(
            "SELECT * FROM preferences WHERE status=? ORDER BY updated_at DESC", (status,)
        ).fetchall())
    for item in items:
        item["value"] = loads(item.get("value"), {})
    return items


def preference_upsert(key: str, value: Any, memory_id: str | None = None,
                      status: str = "confirmed", confidence: float = 1.0,
                      scope: str = "global") -> dict:
    with tx() as conn:
        _ensure_user(conn)
        row = conn.execute(
            "SELECT * FROM preferences WHERE user_id=? AND key=? AND scope=?",
            (DEFAULT_USER, key, scope),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE preferences SET value=?, status=?, confidence=?, source_memory_id=?, updated_at=?"
                " WHERE id=?",
                (dumps(value), status, confidence, memory_id or row["source_memory_id"], now_iso(), row["id"]),
            )
            pref_id = row["id"]
        else:
            pref_id = new_id("pref")
            conn.execute(
                "INSERT INTO preferences(id, user_id, key, value, scope, status, confidence,"
                " source_memory_id, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (pref_id, DEFAULT_USER, key, dumps(value), scope, status, confidence,
                 memory_id, now_iso(), now_iso()),
            )
    return {"ok": True, "preference_id": pref_id, "key": key, "value": value, "status": status}


def preference_get(key: str, default: Any = None) -> Any:
    with read() as conn:
        row = conn.execute(
            "SELECT value FROM preferences WHERE user_id=? AND key=? AND status='confirmed'",
            (DEFAULT_USER, key),
        ).fetchone()
    return loads(row["value"], default) if row else default


# ---------------------------------------------------------------- 冲突检测

def detect_conflicts(date_from: str | None = None, date_to: str | None = None,
                     goal_id: str | None = None) -> list[dict]:
    date_from = date_from or today_str()
    date_to = date_to or (date.today() + timedelta(days=14)).isoformat()
    issues: list[dict] = []
    with read() as conn:
        tasks = rows_to_dicts(conn.execute(
            "SELECT t.*, g.title AS goal_title FROM tasks t LEFT JOIN goals g ON g.id=t.goal_id "
            "WHERE t.status IN ('todo','doing') AND t.scheduled_date BETWEEN ? AND ? "
            + ("AND t.goal_id=? " if goal_id else "")
            + "ORDER BY t.scheduled_date",
            ((date_from, date_to, goal_id) if goal_id else (date_from, date_to)),
        ).fetchall())
        events = rows_to_dicts(conn.execute(
            "SELECT * FROM events WHERE end_at>=? AND start_at<=? ORDER BY start_at",
            (f"{date_from}T00:00:00", f"{date_to}T23:59:59"),
        ).fetchall())
        prefs = {row["key"]: loads(row["value"], {}) for row in conn.execute(
            "SELECT key, value FROM preferences WHERE status='confirmed'"
        ).fetchall()}

    # R1 时间重叠
    for task in tasks:
        if not task["start_time"] or not task["scheduled_date"]:
            continue
        start = datetime.fromisoformat(f"{task['scheduled_date']}T{task['start_time']}:00")
        end = start + timedelta(minutes=int(task["duration_min"]))
        for event in events:
            e_start = _parse_dt(event["start_at"])
            e_end = _parse_dt(event["end_at"])
            if not e_start or not e_end:
                continue
            if event["all_day"]:
                if e_start.date().isoformat() <= task["scheduled_date"] <= e_end.date().isoformat():
                    issues.append({
                        "code": "R1_OVERLAP", "severity": "high",
                        "message": f"任务「{task['title']}」与全天日程「{event['title']}」在同一天",
                        "task_ids": [task["id"]], "event_ids": [event["id"]],
                        "goal_id": task.get("goal_id"),
                    })
                continue
            if start < e_end and end > e_start:
                issues.append({
                    "code": "R1_OVERLAP", "severity": "high",
                    "message": f"任务「{task['title']}」({task['start_time']}, {task['duration_min']}分钟) "
                               f"与日程「{event['title']}」时间重叠",
                    "task_ids": [task["id"]], "event_ids": [event["id"]],
                    "goal_id": task.get("goal_id"),
                })

    # R2 日容量
    max_minutes = int((prefs.get("planning.max_daily_minutes") or {}).get("minutes", 240))
    by_day: dict[str, list[dict]] = {}
    for task in tasks:
        if task["scheduled_date"]:
            by_day.setdefault(task["scheduled_date"], []).append(task)
    for day, items in by_day.items():
        total = sum(int(t["duration_min"]) for t in items)
        if total > max_minutes:
            issues.append({
                "code": "R2_DAILY_LOAD", "severity": "medium",
                "message": f"{day} 任务总时长 {total} 分钟，超过设定上限 {max_minutes} 分钟",
                "task_ids": [t["id"] for t in items], "event_ids": [],
            })

    # R3 考试周最低练习量（长期偏好 → 硬约束）
    min_practice = prefs.get("study.exam_week_min_practice") or {}
    minutes = int(min_practice.get("minutes", 0) or 0)
    if minutes > 0 and min_practice.get("status", "confirmed") != "revoked":
        exam_days = sorted({
            _parse_dt(e["start_at"]).date().isoformat()
            for e in events if e["kind"] == "exam" and _parse_dt(e["start_at"])
        })
        if exam_days:
            keywords = min_practice.get("keywords") or ["英语", "口语"]
            for day in exam_days:
                same_goal = [t for t in tasks
                             if t["scheduled_date"] == day
                             and any(k in (t["title"] + (t.get("goal_title") or "")) for k in keywords)]
                kept = [t for t in same_goal if int(t["duration_min"]) >= minutes]
                if not kept:
                    issues.append({
                        "code": "R3_MIN_PRACTICE", "severity": "high",
                        "message": f"{day} 是考试日，未保留至少 {minutes} 分钟的"
                                   f"{'/'.join(keywords)}练习，与已确认偏好冲突",
                        "task_ids": [t["id"] for t in same_goal],
                        "event_ids": [e["id"] for e in events if e["kind"] == "exam"
                                      and _parse_dt(e["start_at"]).date().isoformat() == day],
                        "goal_id": same_goal[0].get("goal_id") if same_goal else goal_id,
                    })

    # R4 截止日风险
    for task in tasks:
        if task.get("deadline_at") and task["scheduled_date"]:
            if task["scheduled_date"] > task["deadline_at"][:10]:
                issues.append({
                    "code": "R4_DEADLINE", "severity": "medium",
                    "message": f"任务「{task['title']}」计划日期晚于截止日期",
                    "task_ids": [task["id"]], "event_ids": [], "goal_id": task.get("goal_id"),
                })

    # 去重
    seen, unique = set(), []
    for item in issues:
        key = (item["code"], tuple(sorted(item["task_ids"])), tuple(sorted(item["event_ids"])))
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


# ---------------------------------------------------------------- 建议中心

def _upsert_suggestion(conn: sqlite3.Connection, dedupe: str, kind: str, title: str,
                       detail: str, proposal_id: str | None = None) -> None:
    now = now_iso()
    row = conn.execute("SELECT * FROM suggestions WHERE dedupe_key=?", (dedupe,)).fetchone()
    if row:
        if row["cooldown_until"] and row["cooldown_until"] > now:
            return
        if row["status"] in ("resolved", "dismissed") and row["detail"] == detail:
            return
        conn.execute(
            "UPDATE suggestions SET kind=?, title=?, detail=?, proposal_id=?, status='open',"
            " shown_count=shown_count+1, last_shown_at=? WHERE id=?",
            (kind, title, detail, proposal_id, now, row["id"]),
        )
        return
    conn.execute(
        "INSERT INTO suggestions(id, user_id, dedupe_key, kind, title, detail, proposal_id,"
        " status, shown_count, last_shown_at, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (new_id("sug"), DEFAULT_USER, dedupe, kind, title, detail, proposal_id, "open", 1, now, now),
    )


def refresh_suggestions() -> list[dict]:
    issues = detect_conflicts()
    with tx() as conn:
        _ensure_user(conn)
        for issue in issues:
            dedupe = _sha1(f"{issue['code']}|{','.join(issue['task_ids'])}|{','.join(issue['event_ids'])}")[:24]
            _upsert_suggestion(conn, dedupe, issue["code"],
                               "计划冲突" if issue["code"].startswith("R1") else "需要注意",
                               issue["message"])
        # 待审批提案
        for row in conn.execute(
            "SELECT id, title FROM proposals WHERE status='pending' AND expires_at>?", (now_iso(),)
        ).fetchall():
            _upsert_suggestion(conn, _sha1(f"proposal|{row['id']}")[:24], "proposal",
                               "有待审批的提案", row["title"], row["id"])
    return suggestion_list()


def suggestion_list(status: str = "open") -> list[dict]:
    with read() as conn:
        return rows_to_dicts(conn.execute(
            "SELECT * FROM suggestions WHERE status=? ORDER BY created_at DESC LIMIT 50", (status,)
        ).fetchall())


def suggestion_dismiss(suggestion_id: str, days: int = 7) -> dict:
    until = (datetime.now() + timedelta(days=days)).replace(microsecond=0).isoformat()
    with tx() as conn:
        conn.execute(
            "UPDATE suggestions SET status='snoozed', cooldown_until=?, last_shown_at=? WHERE id=?",
            (until, now_iso(), suggestion_id),
        )
    return {"ok": True, "snoozed_until": until}


# ---------------------------------------------------------------- 提案

def _proposal_row(conn: sqlite3.Connection, proposal_id: str) -> dict | None:
    row = row_to_dict(conn.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone())
    if row:
        row["payload"] = loads(row["payload"], {})
        row["rationale"] = loads(row["rationale"], {})
        row["diff"] = loads(row["diff"], None)
    return row


def create_proposal(kind: str, title: str, target_type: str, payload: dict,
                    rationale: dict, target_id: str | None = None,
                    expected_version: int | None = None, diff: Any = None,
                    ttl_minutes: int = 24 * 60, dedupe_extra: str = "") -> dict:
    idem = _sha1(_canonical({"kind": kind, "target": target_id, "payload": payload}) + dedupe_extra)[:32]
    now = now_iso()
    expires = (datetime.now() + timedelta(minutes=ttl_minutes)).replace(microsecond=0).isoformat()
    with tx() as conn:
        _ensure_user(conn)
        existing = conn.execute("SELECT * FROM proposals WHERE idempotency_key=?", (idem,)).fetchone()
        if existing:
            result = _proposal_row(conn, existing["id"]) or {}
            result["replayed"] = True
            return result
        proposal_id = new_id("prop")
        conn.execute(
            "INSERT INTO proposals(id, user_id, kind, title, target_type, target_id, expected_version,"
            " payload, rationale, diff, status, idempotency_key, created_at, expires_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (proposal_id, DEFAULT_USER, kind, title, target_type, target_id, expected_version,
             dumps(payload), dumps(rationale), dumps(diff) if diff is not None else None,
             "pending", idem, now, expires),
        )
        _log(conn, "lifeos_proposal_create", {"kind": kind, "title": title}, "success",
             f"生成提案：{title}", proposal_id=proposal_id)
    result = proposal_get(proposal_id) or {}
    result["replayed"] = False
    return result


def proposal_get(proposal_id: str) -> dict | None:
    with read() as conn:
        return _proposal_row(conn, proposal_id)


def proposal_list(status: str | None = None, limit: int = 50) -> list[dict]:
    sql = "SELECT * FROM proposals"
    params: list[Any] = []
    if status:
        sql += " WHERE status=?"
        params.append(status)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with read() as conn:
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())
    for row in rows:
        row["payload"] = loads(row["payload"], {})
        row["rationale"] = loads(row["rationale"], {})
        row["diff"] = loads(row["diff"], None)
    return rows


def proposal_modify(proposal_id: str, payload: dict, note: str = "") -> dict:
    with tx() as conn:
        row = _proposal_row(conn, proposal_id)
        if not row:
            raise ValueError("提案不存在")
        if row["status"] != "pending":
            raise ValueError(f"提案状态为 {row['status']}，不能修改")
        conn.execute(
            "UPDATE proposals SET payload=?, diff=?, rationale=? WHERE id=?",
            (dumps(payload),
             dumps({"before": row.get("diff"), "after": payload, "modified": True}),
             dumps({**row["rationale"], "user_note": note}), proposal_id),
        )
        conn.execute(
            "INSERT INTO feedback(id, proposal_id, user_id, action, free_text, scope, created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (new_id("fb"), proposal_id, DEFAULT_USER, "modify", note, "one_off", now_iso()),
        )
    return proposal_get(proposal_id) or {}


def _proposal_action_guard(proposal_id: str) -> dict:
    """审批前置校验：只有 pending 且未过期的提案可以操作。

    过期状态需要在独立事务里落库；否则后续抛出 ValueError 会回滚状态，
    导致过期提案一直挂在 pending 列表里。
    """
    row = proposal_get(proposal_id)
    if not row:
        raise ValueError("提案不存在")
    status = row["status"]
    if status == "applied":
        raise ValueError("提案已执行，不能重复审批")
    if status == "rejected":
        raise ValueError("提案已拒绝，不能重复审批")
    if status == "expired":
        raise ValueError("提案已过期，不能重复审批")
    if status != "pending":
        raise ValueError(f"提案状态为 {status}，不能审批")
    if row.get("expires_at") and row["expires_at"] <= now_iso():
        with tx() as conn:
            conn.execute(
                "UPDATE proposals SET status='expired' WHERE id=? AND status='pending'",
                (proposal_id,),
            )
        raise ValueError("提案已过期，不能重复审批")
    return row


def proposal_reject(proposal_id: str, reason_code: str = "user_declined",
                    free_text: str = "", scope: str = "one_off") -> dict:
    if scope not in ("one_off", "long_term", "fact_correction", "permission"):
        scope = "one_off"
    _proposal_action_guard(proposal_id)
    with tx() as conn:
        row = _proposal_row(conn, proposal_id)
        if not row:
            raise ValueError("提案不存在")
        if row["status"] != "pending":
            raise ValueError(f"提案状态为 {row['status']}，不能审批")
        conn.execute(
            "UPDATE proposals SET status='rejected', decided_at=? WHERE id=?", (now_iso(), proposal_id)
        )
        conn.execute(
            "INSERT INTO feedback(id, proposal_id, user_id, action, reason_code, free_text, scope, created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (new_id("fb"), proposal_id, DEFAULT_USER, "reject", reason_code, free_text, scope, now_iso()),
        )
        conn.execute(
            "UPDATE suggestions SET status='resolved', cooldown_until=? WHERE proposal_id=?",
            ((datetime.now() + timedelta(days=7)).replace(microsecond=0).isoformat(), proposal_id),
        )
        _log(conn, "lifeos_proposal_reject", {"proposal_id": proposal_id}, "success",
             f"拒绝提案：{row['title']}", proposal_id=proposal_id)
    result = proposal_get(proposal_id) or {}
    result["feedback_scope"] = scope
    return result


PICK_EDIT_FIELDS = {
    "task": ("title", "scheduled_date", "start_time", "duration_min"),
    "event": ("title", "start_at", "end_at", "location"),
}


def proposal_pick_items(kind: str, payload: dict) -> tuple[list[dict] | None, str | None]:
    """批量提案的子项清单；key 由位置或 task_id 推导，前后端共用同一套。"""
    if kind in ("plan_create", "plan_adjust"):
        return ([{"key": f"t{i}", "item": item, "scope": "task"}
                 for i, item in enumerate(payload.get("tasks") or [])], "tasks")
    if kind == "task_batch_update":
        return ([{"key": str(item.get("task_id")), "item": item, "scope": "task"}
                 for item in payload.get("changes") or []], "changes")
    if kind == "event_batch":
        return ([{"key": f"e{i}", "item": item, "scope": "event"}
                 for i, item in enumerate(payload.get("events") or [])], "events")
    return None, None


def _pick_time(value: Any, label: str = "时间") -> str:
    text = str(value or "").strip()
    try:
        hour, minute = (int(part) for part in text.split(":"))
    except (TypeError, ValueError):
        raise ValueError(f"{label}需要 HH:MM 格式") from None
    if not 0 <= hour < 24 or not 0 <= minute < 60:
        raise ValueError(f"{label}不是有效时间")
    return f"{hour:02d}:{minute:02d}"


def _normalize_pick_edits(scope: str, edits: Any) -> dict[str, dict]:
    """校验逐项修改，只放行该类型允许的字段，避免借审批改到无关列。"""
    if not edits:
        return {}
    if not isinstance(edits, dict):
        raise ValueError("子项修改格式不正确")
    allowed = PICK_EDIT_FIELDS[scope]
    clean: dict[str, dict] = {}
    for key, raw in edits.items():
        if not isinstance(raw, dict):
            raise ValueError("子项修改格式不正确")
        fields: dict = {}
        for field, value in raw.items():
            if field not in allowed:
                raise ValueError(f"不能修改字段：{field}")
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            if field == "scheduled_date":
                day = _date_only(str(value))
                if not day:
                    raise ValueError("任务日期格式不正确")
                fields[field] = day
            elif field == "start_time":
                fields[field] = _pick_time(value, "开始时间")
            elif field == "duration_min":
                try:
                    minutes = int(value)
                except (TypeError, ValueError):
                    raise ValueError("时长必须是整数") from None
                if not 1 <= minutes <= 600:
                    raise ValueError("时长需要在 1-600 分钟之间")
                fields[field] = minutes
            elif field in ("start_at", "end_at"):
                if not _parse_dt(value):
                    raise ValueError("日程时间格式不正确")
                fields[field] = _iso(value)
            else:
                fields[field] = str(value).strip()
        if fields:
            clean[str(key)] = fields
    return clean


def select_proposal_payload(kind: str, payload: dict, selection: Any = None,
                            edits: Any = None) -> tuple[dict, list[str] | None, dict, int]:
    """按勾选裁剪 payload，并把逐项修改合并进去。selection=None 表示全选。"""
    items, field = proposal_pick_items(kind, payload)
    if items is None:
        if selection or edits:
            raise ValueError("该提案不支持部分执行")
        return dict(payload), None, {}, 0
    keys = [item["key"] for item in items]
    if selection is None:
        chosen = keys
    else:
        if not isinstance(selection, (list, tuple)):
            raise ValueError("selection 需要是数组")
        wanted = {str(key) for key in selection}
        chosen = [key for key in keys if key in wanted]
        if not chosen:
            raise ValueError("至少保留一项再提交")
    chosen_set = set(chosen)
    scope = items[0]["scope"] if items else "task"
    clean_edits = {key: value for key, value in _normalize_pick_edits(scope, edits).items()
                   if key in chosen_set}
    merged: list[dict] = []
    for entry in items:
        if entry["key"] not in chosen_set:
            continue
        item = dict(entry["item"])
        patch = clean_edits.get(entry["key"]) or {}
        if kind == "task_batch_update":
            item["fields"] = {**(entry["item"].get("fields") or {}), **patch}
        else:
            item.update(patch)
        merged.append(item)
    new_payload = dict(payload)
    new_payload[field] = merged
    return new_payload, chosen, clean_edits, len(keys)


def proposal_approve(proposal_id: str, selection: Any = None, edits: Any = None) -> dict:
    """审批执行：授权 → 状态 → 版本 → 硬约束 → 一次性 → 事务 → 验证 → 日志。

    selection / edits 用于批量提案的"只保留这几项 + 逐项修改后再提交"；
    不传 selection 时按全选执行，行为与旧版一致。
    """
    _proposal_action_guard(proposal_id)
    with tx() as conn:
        row = _proposal_row(conn, proposal_id)
        if not row:
            raise ValueError("提案不存在")
        if row["status"] != "pending":
            raise ValueError(f"提案状态为 {row['status']}，不能审批")
        if row["expires_at"] <= now_iso():
            raise ValueError("提案已过期，不能重复审批")

        payload, chosen, clean_edits, total = select_proposal_payload(
            row["kind"], row["payload"], selection, edits)
        effective = dict(row)
        effective["payload"] = payload
        summary = _apply_proposal(conn, effective)
        if chosen is not None and len(chosen) < total:
            summary = f"{summary}（按你的勾选执行 {len(chosen)}/{total} 项）"
        if chosen is not None:
            diff = dict(row["diff"]) if isinstance(row["diff"], dict) else {}
            diff["applied"] = {"selection": chosen, "edits": clean_edits, "total": total}
            conn.execute("UPDATE proposals SET diff=? WHERE id=?",
                         (json.dumps(diff, ensure_ascii=False), proposal_id))

        conn.execute(
            "UPDATE proposals SET status='applied', decided_at=?, applied_at=? WHERE id=?",
            (now_iso(), now_iso(), proposal_id),
        )
        conn.execute(
            "INSERT INTO feedback(id, proposal_id, user_id, action, scope, created_at)"
            " VALUES(?,?,?,?,?,?)",
            (new_id("fb"), proposal_id, DEFAULT_USER, "accept", "one_off", now_iso()),
        )
        conn.execute("UPDATE suggestions SET status='resolved' WHERE proposal_id=?", (proposal_id,))
        _log(conn, "lifeos_proposal_apply",
             {"proposal_id": proposal_id, "selection": chosen, "edits": clean_edits},
             "success", summary, proposal_id=proposal_id,
             after={"summary": summary, "selection": chosen, "edits": clean_edits})
    result = proposal_get(proposal_id) or {}
    return {"ok": True, "replayed": False, "proposal": result, "summary": summary,
            "selection": chosen, "edits": clean_edits}


def _apply_proposal(conn: sqlite3.Connection, proposal: dict) -> str:
    kind = proposal["kind"]
    payload = proposal["payload"]
    now = now_iso()

    if kind == "goal_create":
        goal = payload["goal"]
        goal_id = new_id("g")
        conn.execute(
            "INSERT INTO goals(id, user_id, title, description, category, start_date, target_date,"
            " priority, success_criteria, status, progress_pct, version, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (goal_id, DEFAULT_USER, goal["title"], goal.get("description"), goal.get("category"),
             _date_only(goal.get("start_date"), today_str()), _date_only(goal.get("target_date")),
             _clamp_priority(goal.get("priority")), goal.get("success_criteria"), "active", 0, 1, now, now),
        )
        return f"已创建目标：{goal['title']}"

    if kind == "plan_create":
        goal = payload["goal"]
        plan = payload.get("plan") or {}
        goal_id = new_id("g")
        plan_id = new_id("p")
        conn.execute(
            "INSERT INTO goals(id, user_id, title, description, category, start_date, target_date,"
            " priority, success_criteria, status, progress_pct, version, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (goal_id, DEFAULT_USER, goal["title"], goal.get("description"), goal.get("category"),
             _date_only(goal.get("start_date"), today_str()), _date_only(goal.get("target_date")),
             _clamp_priority(goal.get("priority")), goal.get("success_criteria"), "active", 0, 1, now, now),
        )
        conn.execute(
            "INSERT INTO plans(id, goal_id, version, status, strategy, start_date, end_date,"
            " created_at, approved_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (plan_id, goal_id, 1, "active", plan.get("strategy", "阶段计划"),
             _date_only(plan.get("start_date"), today_str()),
             _date_only(plan.get("end_date"), (date.today() + timedelta(days=29)).isoformat()),
             now, now),
        )
        count = 0
        for task in payload.get("tasks") or []:
            if _insert_task(conn, task, plan_id, goal_id):
                count += 1
        _log(conn, "goal+plan+tasks", {"goal_id": goal_id}, "success",
             f"创建目标与计划：{goal['title']}，{count} 个任务")
        return f"已创建目标「{goal['title']}」、计划 v1 与 {count} 个任务"

    if kind == "plan_adjust":
        goal_id = payload["goal_id"]
        goal_row = conn.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone()
        if not goal_row:
            raise ValueError("目标不存在")
        active = conn.execute(
            "SELECT * FROM plans WHERE goal_id=? AND status='active'", (goal_id,)
        ).fetchone()
        if not active:
            raise ValueError("目标没有生效中的计划")
        if proposal.get("expected_version") is not None and active["version"] != proposal["expected_version"]:
            raise ValueError(f"版本冲突：当前计划为 v{active['version']}，提案基于 v{proposal['expected_version']}")
        new_version = int(active["version"]) + 1
        new_plan_id = new_id("p")
        conn.execute(
            "UPDATE plans SET status='superseded', superseded_by=NULL WHERE id=?", (active["id"],)
        )
        conn.execute(
            "INSERT INTO plans(id, goal_id, version, status, strategy, start_date, end_date,"
            " created_at, approved_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (new_plan_id, goal_id, new_version, "active", payload.get("strategy", active["strategy"]),
             _date_only(payload.get("start_date"), today_str()),
             _date_only(payload.get("end_date"), active["end_date"]), now, now),
        )
        conn.execute(
            "UPDATE plans SET superseded_by=? WHERE id=?", (new_plan_id, active["id"])
        )
        # 旧计划未来任务取消，保留历史
        conn.execute(
            "UPDATE tasks SET status='cancelled', version=version+1, updated_at=?"
            " WHERE plan_id=? AND status IN ('todo','doing') AND COALESCE(scheduled_date,'9999')>=?",
            (now, active["id"], today_str()),
        )
        count = 0
        for task in payload.get("tasks") or []:
            if _insert_task(conn, task, new_plan_id, goal_id):
                count += 1
        _log(conn, "plan_adjust", {"goal_id": goal_id, "plan": new_plan_id}, "success",
             f"计划升级到 v{new_version}，生成 {count} 个任务")
        return f"计划已升级到 v{new_version}，共 {count} 个新任务"

    if kind == "task_update":
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (payload["task_id"],)).fetchone()
        if not task:
            raise ValueError("任务不存在")
        if proposal.get("expected_version") is not None and task["version"] != proposal["expected_version"]:
            raise ValueError("版本冲突：任务已被修改")
        fields = payload["fields"]
        _guard_duration(fields)
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(
            f"UPDATE tasks SET {sets}, version=version+1, updated_at=? WHERE id=?",
            (*fields.values(), now, payload["task_id"]),
        )
        return f"已调整任务「{task['title']}」"

    if kind == "task_batch_update":
        count = 0
        for change in payload.get("changes") or []:
            fields = change.get("fields") or {}
            if not fields:
                continue
            _guard_duration(fields)
            sets = ", ".join(f"{k}=?" for k in fields)
            conn.execute(
                f"UPDATE tasks SET {sets}, version=version+1, updated_at=? WHERE id=?",
                (*fields.values(), now, change["task_id"]),
            )
            count += 1
        return f"已批量调整 {count} 个任务"

    if kind == "goal_update":
        goal_id = payload["goal_id"]
        row = conn.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone()
        if not row:
            raise ValueError("目标不存在")
        if proposal.get("expected_version") is not None and row["version"] != proposal["expected_version"]:
            raise ValueError("版本冲突：目标已被修改")
        fields = payload["fields"]
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(
            f"UPDATE goals SET {sets}, version=version+1, updated_at=? WHERE id=?",
            (*fields.values(), now, goal_id),
        )
        return f"已更新目标「{row['title']}」"

    if kind == "event_create":
        data = payload["event"]
        start_at = _iso(data.get("start_time"), "09:00")
        end_at = _iso(data.get("end_time"), "10:00")
        if end_at <= start_at:
            end_at = (_parse_dt(start_at) + timedelta(hours=1)).replace(microsecond=0).isoformat()
        event_id = new_id("ev")
        conn.execute(
            "INSERT INTO events(id, user_id, title, kind, start_at, end_at, location, all_day,"
            " impact_level, source, version, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (event_id, DEFAULT_USER, data["title"], data.get("kind") or "personal", start_at, end_at,
             data.get("location"), 1 if data.get("all_day") else 0,
             data.get("impact_level") or "medium", "internal", 1, now, now),
        )
        return f"已创建日程「{data['title']}」"

    if kind == "event_batch":
        events = payload.get("events") or []
        inserted = 0
        for item in events:
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            start_at = _iso(item.get("start_at") or item.get("start_time"), "08:00")
            end_raw = item.get("end_at") or item.get("end_time")
            if end_raw:
                end_at = _iso(end_raw, "09:40")
            else:
                end_at = (_parse_dt(start_at) + timedelta(minutes=95)).replace(
                    microsecond=0).isoformat()
            exists = conn.execute(
                "SELECT id FROM events WHERE user_id=? AND title=? AND start_at=? AND kind!='other'",
                (DEFAULT_USER, title, start_at),
            ).fetchone()
            if exists:
                continue
            conn.execute(
                "INSERT INTO events(id, user_id, title, kind, start_at, end_at, location, all_day,"
                " impact_level, source, version, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (new_id("ev"), DEFAULT_USER, title, item.get("kind") or "study", start_at, end_at,
                 item.get("location"), 0, item.get("impact_level") or "medium",
                 "timetable_import", 1, now, now),
            )
            inserted += 1
        _log(conn, "lifeos_timetable_import", {"events": len(events)}, "success",
             f"按课表创建 {inserted} 个日程", proposal_id=proposal.get("id"))
        course_count = len(payload.get("courses") or [])
        return f"已按课表创建 {inserted} 个日程（{course_count} 门课）"

    if kind == "event_update":
        event_id = payload["event_id"]
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise ValueError("日程不存在")
        if proposal.get("expected_version") is not None and row["version"] != proposal["expected_version"]:
            raise ValueError("版本冲突：日程已被修改")
        fields = payload["fields"]
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(
            f"UPDATE events SET {sets}, version=version+1, updated_at=? WHERE id=?",
            (*fields.values(), now, event_id),
        )
        return f"已更新日程「{row['title']}」"

    if kind == "event_cancel":
        event_id = payload["event_id"]
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise ValueError("日程不存在")
        conn.execute(
            "UPDATE events SET kind='other', title=?, version=version+1, updated_at=? WHERE id=?",
            (f"[已取消] {row['title']}", now, event_id),
        )
        return f"已取消日程「{row['title']}」"

    if kind == "memory_confirm":
        data = payload["memory"]
        memory_id = new_id("mem")
        conn.execute(
            "INSERT INTO memories(id, user_id, type, key, content, normalized, source_type, source_ref,"
            " confidence, status, sensitivity, valid_from, supersedes_id, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (memory_id, DEFAULT_USER, data.get("type") or "procedural",
             data.get("key") or "preference", data["content"], dumps(data.get("normalized") or {}),
             data.get("source_type") or "user_explicit", data.get("source_ref"),
             float(data.get("confidence") or 0.95), "confirmed",
             _sensitivity(data.get("sensitivity")), now, data.get("supersedes_id"), now, now),
        )
        _fts_upsert(conn, memory_id, data.get("key") or "", data["content"])
        if data.get("preference"):
            pref = data["preference"]
            existing = conn.execute(
                "SELECT id FROM preferences WHERE user_id=? AND key=? AND scope='global'",
                (DEFAULT_USER, pref["key"]),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE preferences SET value=?, status='confirmed', confidence=?,"
                    " source_memory_id=?, updated_at=? WHERE id=?",
                    (dumps(pref.get("value") or {}), float(data.get("confidence") or 0.95),
                     memory_id, now, existing["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO preferences(id, user_id, key, value, scope, status, confidence,"
                    " source_memory_id, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (new_id("pref"), DEFAULT_USER, pref["key"], dumps(pref.get("value") or {}),
                     "global", "confirmed", float(data.get("confidence") or 0.95), memory_id, now, now),
                )
        return f"已确认长期偏好「{data['content'][:30]}」"

    raise ValueError(f"不支持的提案类型：{kind}")


def _guard_duration(fields: dict) -> None:
    if "duration_min" in fields:
        try:
            value = int(fields["duration_min"])
        except (TypeError, ValueError):
            raise ValueError("duration_min 必须是整数")
        if value <= 0:
            raise ValueError("duration_min 必须大于 0")
        fields["duration_min"] = value
    for key in ("priority",):
        if key in fields:
            fields[key] = _clamp_priority(fields[key])


def _insert_task(conn: sqlite3.Connection, task: dict, plan_id: str, goal_id: str) -> bool:
    title = str(task.get("title") or "").strip()
    if not title:
        return False
    scheduled = _date_only(task.get("scheduled_date") or task.get("date"))
    if not scheduled:
        return False
    start_time = (task.get("start_time") or "").strip() or None
    duration = int(task.get("duration_min") or task.get("estimated_duration") or 20)
    min_duration = int(task.get("min_duration_min") or min(5, duration))
    if duration <= 0:
        raise ValueError("任务时长必须大于 0")
    if min_duration > duration:
        min_duration = duration
    idem = _sha1(f"{plan_id}|{scheduled}|{title}|{start_time}")[:32]
    existing = conn.execute("SELECT id FROM tasks WHERE idempotency_key=?", (idem,)).fetchone()
    if existing:
        return False
    conn.execute(
        "INSERT INTO tasks(id, plan_id, goal_id, title, description, category, scheduled_date,"
        " start_time, duration_min, min_duration_min, is_minimum_kept, deadline_at, priority, status,"
        " version, idempotency_key, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (new_id("t"), plan_id, goal_id, title, task.get("description"), task.get("category"),
         scheduled, start_time, duration, max(1, min_duration),
         1 if duration == min_duration and min_duration > 0 else 0,
         _iso(task["deadline_at"]) if task.get("deadline_at") else None,
         _clamp_priority(task.get("priority")), "todo", 1, idem, now_iso(), now_iso()),
    )
    return True


def expire_proposals() -> int:
    with tx() as conn:
        cur = conn.execute(
            "UPDATE proposals SET status='expired' WHERE status='pending' AND expires_at<=?",
            (now_iso(),),
        )
        return cur.rowcount


# ---------------------------------------------------------------- 进度 / 上下文 / 审计

def _recalc_goal_progress(goal_id: str | None) -> None:
    if not goal_id:
        return
    with tx() as conn:
        rows = conn.execute(
            "SELECT status FROM tasks WHERE goal_id=? AND status!='cancelled'", (goal_id,)
        ).fetchall()
        total = len(rows)
        done = sum(1 for r in rows if r["status"] == "done")
        pct = round(done * 100 / total) if total else 0
        conn.execute(
            "UPDATE goals SET progress_pct=?, updated_at=? WHERE id=?", (pct, now_iso(), goal_id)
        )
    try:
        from . import pet as pet_mod
        pet_mod.sync_goal_progress(goal_id)
    except Exception:
        pass


def context_retrieve(date_from: str | None = None, date_to: str | None = None) -> dict:
    date_from = date_from or today_str()
    date_to = date_to or (date.today() + timedelta(days=7)).isoformat()
    goals = goal_list("active")
    for goal in goals:
        goal.pop("tasks", None)
    return {
        "now": now_iso(),
        "today": today_str(),
        "timezone": "Asia/Shanghai",
        "user": user_profile(),
        "range": {"from": date_from, "to": date_to},
        "goals": goals,
        "tasks": task_list(date_from, date_to),
        "overdue_tasks": [t for t in task_list(None, today_str(), "todo")
                          if t.get("scheduled_date") and t["scheduled_date"] < today_str()],
        "events": event_list(date_from, date_to),
        "preferences": preference_list(),
        "memories": memory_list("confirmed", limit=12),
        "candidate_memories": memory_list("candidate", limit=8),
        "pending_proposals": proposal_list("pending"),
        "suggestions": suggestion_list("open"),
        "conflicts": detect_conflicts(date_from, date_to),
        "health": health_snapshot(),
        "pet": pet_snapshot(),
        "stats": {
            "active_goals": len(goals),
            "open_tasks": len(task_list(date_from, date_to, "open")),
            "upcoming_events": len(event_list(date_from, date_to)),
        },
    }


def health_snapshot() -> dict:
    """今日健康摘要（只读，不触发评估写入）。"""
    from . import health as health_mod

    try:
        summary = health_mod.summary_get() or {}
        assessment = health_mod.assessment_get() or {}
    except Exception:  # 健康表尚未初始化时不影响主上下文
        return {"available": False}
    return {
        "available": bool(summary),
        "date": today_str(),
        "score": assessment.get("score"),
        "level": assessment.get("level"),
        "level_label": assessment.get("level_label"),
        "confidence": assessment.get("confidence"),
        "sleep_hours": summary.get("sleep_hours"),
        "energy_level": summary.get("energy_level"),
        "record_count": summary.get("record_count") or 0,
        "suggestions": (assessment.get("suggestions") or [])[:2],
    }


def pet_snapshot() -> dict:
    """今日宠物快照（只读）。没有宠物时明确返回 created=False。"""
    try:
        from . import pet as pet_mod

        profile = pet_mod.get_pet()
    except Exception:
        return {"available": False, "created": False}
    if not profile:
        return {"available": False, "created": False}
    state = profile.get("state") or {}
    return {
        "available": True,
        "created": True,
        "id": profile.get("id"),
        "name": profile.get("name"),
        "personality_label": profile.get("personality_label"),
        "mood": state.get("current_mood"),
        "mood_label": state.get("mood_label"),
        "happiness": state.get("happiness"),
        "energy": state.get("energy"),
        "fatigue": state.get("fatigue"),
        "growth_level": state.get("growth_level"),
        "experience": state.get("experience"),
    }


def audit_recent(limit: int = 30) -> list[dict]:
    with read() as conn:
        rows = rows_to_dicts(conn.execute(
            "SELECT l.*, p.title AS proposal_title, p.kind AS proposal_kind"
            " FROM execution_logs l LEFT JOIN proposals p ON p.id=l.proposal_id"
            " ORDER BY l.started_at DESC LIMIT ?", (limit,)
        ).fetchall())
    for row in rows:
        row["before_state"] = loads(row.get("before_state"), None)
        row["after_state"] = loads(row.get("after_state"), None)
    return rows


def audit_denied(tool: str, proposal_id: str, reason: str, actor: str = "ui") -> None:
    """记录被拒绝的审批尝试；独立事务，不能影响调用方原本的错误抛出。"""
    with tx() as conn:
        _log(conn, tool, {"proposal_id": proposal_id}, "failed",
             f"审批请求被拒绝：{reason}", proposal_id=proposal_id,
             error=reason, actor=actor)


def record_interaction(raw_text: str, channel: str, items: list[dict], result: Any,
                       status: str, dedupe_key: str | None = None,
                       interaction_id: str | None = None) -> str:
    channel = {"ui": "web", "chat": "web", "web": "web", "voice": "voice",
               "agent": "agent", "system": "system"}.get(str(channel or "").lower(), "web")
    status = {"completed": "processed", "pending_approval": "needs_approval",
              "pending_confirm": "needs_approval", "created": "processed",
              "received": "received", "processed": "processed",
              "needs_approval": "needs_approval", "needs_clarification": "needs_clarification",
              "failed": "failed"}.get(str(status or "").lower(), "received")
    now = now_iso()
    with tx() as conn:
        _ensure_user(conn)
        if interaction_id:
            conn.execute(
                "UPDATE interaction_records SET items=?, result=?, status=?, updated_at=? WHERE id=?",
                (dumps(items), dumps(result), status, now, interaction_id),
            )
            return interaction_id
        rid = new_id("int")
        conn.execute(
            "INSERT INTO interaction_records(id, user_id, channel, raw_text, normalized, items, result,"
            " status, dedupe_key, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (rid, DEFAULT_USER, channel, raw_text, None, dumps(items), dumps(result), status,
             dedupe_key, now, now),
        )
    return rid


def interaction_list(limit: int = 30) -> list[dict]:
    with read() as conn:
        rows = rows_to_dicts(conn.execute(
            "SELECT * FROM interaction_records ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall())
    for row in rows:
        row["items"] = loads(row.get("items"), [])
        row["result"] = loads(row.get("result"), None)
    return rows


def daily_check() -> dict:
    expire_proposals()
    issues = detect_conflicts()
    today = today_str()
    upcoming = task_list(None, (date.today() + timedelta(days=3)).isoformat(), "open")
    overdue = [t for t in task_list(None, today, "todo") if t.get("scheduled_date") and t["scheduled_date"] < today]
    stale_goals = []
    stale_before = (date.today() - timedelta(days=7)).isoformat()
    for goal in goal_list("active"):
        if goal.get("computed_progress", 0) == 0 and (goal.get("created_at") or "")[:10] <= stale_before:
            recent = [t for t in task_list(stale_before, today, None, goal["id"]) if t["status"] == "done"]
            if not recent:
                stale_goals.append(goal)
    health = health_snapshot()
    low_energy = health.get("score") is not None and float(health["score"]) < 40
    with tx() as conn:
        _ensure_user(conn)
        for task in upcoming[:5]:
            if task["scheduled_date"] == today:
                _upsert_suggestion(conn, _sha1(f"today|{task['id']}")[:24], "today",
                                   "今日待办", f"「{task['title']}」安排在 {task['scheduled_date']}")
        for task in overdue[:5]:
            _upsert_suggestion(conn, _sha1(f"overdue|{task['id']}|{today}")[:24], "overdue",
                               "已逾期任务", f"「{task['title']}」原计划 {task['scheduled_date']} 完成")
        for goal in stale_goals[:3]:
            _upsert_suggestion(conn, _sha1(f"stale|{goal['id']}|{today[:7]}")[:24], "goal_stale",
                               "目标进度停滞", f"「{goal['title']}」近 7 天没有完成记录")
        if low_energy:
            _upsert_suggestion(
                conn, _sha1(f"low_energy|{today}")[:24], "low_energy", "今天精力偏低",
                f"精力 {health['score']} 分（{health.get('level_label') or ''}），"
                "建议把高耗任务顺延或缩到最小版本")
    with tx() as conn:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('last_daily_check', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (now_iso(),)
        )
    suggestions = refresh_suggestions()
    return {"ok": True, "checked_at": now_iso(), "conflicts": len(issues),
            "overdue": len(overdue), "stale_goals": len(stale_goals),
            "health": {"score": health.get("score"), "level_label": health.get("level_label"),
                       "low_energy": low_energy},
            "suggestions": suggestions}
