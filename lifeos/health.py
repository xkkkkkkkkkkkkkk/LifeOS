"""健康数据层（Phase 2）。

职责边界：
- 只存用户自报的健康数据，不做医学判断，不推断疾病。
- 原始记录（health_records）是事实源；日汇总（daily_health_summaries）和
  精力评估（energy_assessments）都是可重建的派生结果。
- 所有写操作走 SQLite 事务并写 execution_logs，和 Planner 用同一套审计。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date, timedelta
from typing import Any

from . import energy
from . import services as svc
from .db import (
    dumps, loads, new_id, now_iso, read, row_to_dict, rows_to_dicts, today_str, tx,
)

DEFAULT_USER = svc.DEFAULT_USER

RECORD_TYPES: dict[str, dict[str, Any]] = {
    "sleep": {"label": "睡眠", "unit": "小时", "numeric": True, "min": 0, "max": 24},
    "energy": {"label": "精力自评", "unit": "分", "numeric": True, "min": 1, "max": 5},
    "mood": {"label": "心情", "unit": None, "numeric": False},
    "exercise": {"label": "运动", "unit": "分钟", "numeric": True, "min": 0, "max": 1440},
    "diet": {"label": "饮食", "unit": None, "numeric": False},
    "symptom": {"label": "身体感受", "unit": None, "numeric": False},
    "water": {"label": "饮水", "unit": "毫升", "numeric": True, "min": 0, "max": 10000},
    "screen": {"label": "屏幕时间", "unit": "分钟", "numeric": True, "min": 0, "max": 1440},
    "study_load": {"label": "学习/工作负荷", "unit": "分钟", "numeric": True, "min": 0, "max": 1440},
}

TYPE_ALIASES = {
    "sleep_duration": "sleep", "sleep_hours": "sleep", "睡眠": "sleep", "睡眠时长": "sleep",
    "energy_level": "energy", "energy_score": "energy", "精力": "energy", "精力值": "energy",
    "emotion": "mood", "mood_level": "mood", "心情": "mood", "情绪": "mood",
    "exercise_min": "exercise", "workout": "exercise", "运动": "exercise", "锻炼": "exercise",
    "food": "diet", "饮食": "diet",
    "symptom": "symptom", "body": "symptom", "身体": "symptom", "不适": "symptom",
    "water_ml": "water", "饮水": "water", "喝水": "water",
    "screen_time": "screen", "screen_min": "screen", "屏幕": "screen", "屏幕时间": "screen",
    "study": "study_load", "workload": "study_load", "负荷": "study_load", "学习负荷": "study_load",
}

TEXT_TYPES = {"mood", "diet", "symptom"}
SOURCES = ("user", "agent", "demo", "device")
_TEXT_RECORD_KEYS = ("value_text", "text", "content", "description")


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


def _log(conn: sqlite3.Connection, tool: str, args: Any, status: str, summary: str,
         before: Any = None, after: Any = None) -> None:
    conn.execute(
        "INSERT INTO execution_logs(id, tool_name, args_hash, status, summary,"
        " before_state, after_state, actor, started_at, finished_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (new_id("log"), tool, _sha1(_canonical(args))[:16], status, summary,
         dumps(before) if before is not None else None,
         dumps(after) if after is not None else None,
         "user", now_iso(), now_iso()),
    )


def _date_only(value: Any, default: str | None = None) -> str:
    if not value:
        return default or today_str()
    text = str(value).strip().replace("/", "-")
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            pass
    return default or today_str()


def normalize_type(value: Any) -> str:
    key = str(value or "").strip().lower()
    key = TYPE_ALIASES.get(key, key)
    if key not in RECORD_TYPES:
        raise ValueError(f"不支持的记录类型：{value}")
    return key


def record_types() -> list[dict]:
    return [{"type": k, **v} for k, v in RECORD_TYPES.items()]


def _clean_number(record_type: str, value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{RECORD_TYPES[record_type]['label']}需要数值")
    spec = RECORD_TYPES[record_type]
    low, high = spec.get("min", 0), spec.get("max", 100000)
    if number < low or number > high:
        raise ValueError(f"{spec['label']}数值应在 {low}–{high} 之间")
    return number


def _quality_from_text(text: str | None) -> int | None:
    if not text:
        return None
    match = re.search(r"(?:quality|质量)\s*[=:：]?\s*([1-5])", str(text))
    return int(match.group(1)) if match else None


# ---------------------------------------------------------------- 原始记录

def record_get(record_id: str) -> dict | None:
    with read() as conn:
        return row_to_dict(conn.execute(
            "SELECT * FROM health_records WHERE id=?", (record_id,)
        ).fetchone())


def record_list(date_from: str | None = None, date_to: str | None = None,
                record_type: str | None = None, limit: int = 200) -> list[dict]:
    start = _date_only(date_from) if date_from else (date.today() - timedelta(days=30)).isoformat()
    end = _date_only(date_to) if date_to else today_str()
    sql = ("SELECT * FROM health_records WHERE user_id=? AND status='active'"
           " AND record_date>=? AND record_date<=?")
    params: list[Any] = [DEFAULT_USER, start, end]
    if record_type:
        sql += " AND record_type=?"
        params.append(normalize_type(record_type))
    sql += " ORDER BY record_date DESC, created_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    with read() as conn:
        return rows_to_dicts(conn.execute(sql, params))


def record_create(data: dict, source: str = "user",
                  source_interaction_id: str | None = None) -> dict:
    record_type = normalize_type(data.get("record_type") or data.get("type"))
    day = _date_only(data.get("record_date") or data.get("date"))
    spec = RECORD_TYPES[record_type]

    number = None
    if spec["numeric"]:
        number = _clean_number(record_type, data.get("value_num", data.get("value")))
    text = None
    for key in _TEXT_RECORD_KEYS:
        if data.get(key):
            text = str(data[key]).strip()
            break
    if data.get("quality") and record_type == "sleep":
        text = f"quality={int(data['quality'])}"
    if record_type in TEXT_TYPES and not text:
        raise ValueError(f"{spec['label']}需要一段描述")
    if spec["numeric"] and number is None:
        raise ValueError(f"{spec['label']}需要数值")

    note = (str(data.get("note")).strip() if data.get("note") else None) or None
    unit = data.get("unit") or spec["unit"]
    source = source if source in SOURCES else "user"
    idem = _sha1(_canonical({
        "user": DEFAULT_USER, "date": day, "type": record_type,
        "num": number, "text": text,
    }))[:32]

    with tx() as conn:
        _ensure_user(conn)
        existing = conn.execute(
            "SELECT * FROM health_records WHERE idempotency_key=?", (idem,)
        ).fetchone()
        if existing:
            record = dict(existing)
            record["replayed"] = True
            return record
        record_id = new_id("hr")
        conn.execute(
            "INSERT INTO health_records(id, user_id, record_date, record_type, value_num, value_text,"
            " unit, note, source, sensitivity, status, source_interaction_id, version,"
            " idempotency_key, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (record_id, DEFAULT_USER, day, record_type, number, text, unit, note, source,
             "normal" if record_type in ("exercise", "water") else "sensitive", "active",
             source_interaction_id, 1, idem, now_iso(), now_iso()),
        )
        _log(conn, "lifeos_health_record_create",
             {"type": record_type, "date": day, "value": number or text},
             "success", f"记录{spec['label']}：{number if number is not None else text}",
             after={"record_id": record_id})
    rebuild_summary(day)
    result = record_get(record_id) or {}
    result["replayed"] = False
    return result


RECORD_EDITABLE = {"record_date", "value_num", "value_text", "unit", "note", "status"}


def record_update(record_id: str, fields: dict, reason: str = "") -> dict:
    record = record_get(record_id)
    if not record:
        raise ValueError("健康记录不存在")
    allowed = {k: v for k, v in fields.items() if k in RECORD_EDITABLE}
    if not allowed:
        raise ValueError("没有可更新的字段")
    if "value_num" in allowed:
        allowed["value_num"] = _clean_number(record["record_type"], allowed["value_num"])
    if "record_date" in allowed:
        allowed["record_date"] = _date_only(allowed["record_date"], record["record_date"])
    if "status" in allowed and allowed["status"] not in ("active", "deleted"):
        raise ValueError("status 只能是 active 或 deleted")

    before = {k: record.get(k) for k in allowed}
    sets = ", ".join(f"{k}=?" for k in allowed)
    with tx() as conn:
        cur = conn.execute(
            f"UPDATE health_records SET {sets}, version=version+1, updated_at=?"
            " WHERE id=? AND version=?",
            (*allowed.values(), now_iso(), record_id, record["version"]),
        )
        if cur.rowcount == 0:
            raise ValueError("版本冲突：记录已被修改，请重新读取")
        _log(conn, "lifeos_health_record_update", {"record_id": record_id, "fields": allowed},
             "success", reason or f"更新健康记录：{RECORD_TYPES[record['record_type']]['label']}",
             before=before, after=allowed)
    rebuild_summary(record["record_date"])
    if allowed.get("record_date") and allowed["record_date"] != record["record_date"]:
        rebuild_summary(allowed["record_date"])
    return record_get(record_id) or {}


def record_delete(record_id: str, reason: str = "") -> dict:
    return record_update(record_id, {"status": "deleted"}, reason or "用户删除健康记录")


# ---------------------------------------------------------------- 日汇总

def summary_get(day: str | None = None) -> dict | None:
    day = _date_only(day)
    with read() as conn:
        row = conn.execute(
            "SELECT * FROM daily_health_summaries WHERE user_id=? AND summary_date=?",
            (DEFAULT_USER, day),
        ).fetchone()
    return row_to_dict(row)


def rebuild_summary(day: str | None = None) -> dict:
    """把当天原始记录聚合成一条日汇总（可重复执行，幂等）。"""
    day = _date_only(day)
    records = record_list(day, day, limit=200)
    sleep_hours = None
    qualities: list[int] = []
    energy_level = None
    mood = None
    exercise = water = screen = load = None

    for rec in records:
        rtype = rec["record_type"]
        num = rec["value_num"]
        if rtype == "sleep":
            if num is not None:
                sleep_hours = (sleep_hours or 0) + float(num)
            quality = _quality_from_text(rec.get("value_text")) or _quality_from_text(rec.get("note"))
            if quality:
                qualities.append(quality)
        elif rtype == "energy":
            if num is not None:
                energy_level = float(num)
        elif rtype == "mood":
            mood = rec.get("value_text") or mood
        elif rtype == "exercise":
            exercise = (exercise or 0) + float(num or 0)
        elif rtype == "water":
            water = (water or 0) + float(num or 0)
        elif rtype == "screen":
            screen = (screen or 0) + float(num or 0)
        elif rtype == "study_load":
            load = (load or 0) + float(num or 0)

    sleep_quality = round(sum(qualities) / len(qualities)) if qualities else None
    existing = summary_get(day)
    version = (existing["version"] + 1) if existing else 1
    with tx() as conn:
        _ensure_user(conn)
        conn.execute(
            "INSERT INTO daily_health_summaries(id, user_id, summary_date, sleep_hours, sleep_quality,"
            " energy_level, mood, exercise_min, water_ml, screen_min, study_load_min, note,"
            " record_count, source, version, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(user_id, summary_date) DO UPDATE SET"
            " sleep_hours=excluded.sleep_hours, sleep_quality=excluded.sleep_quality,"
            " energy_level=excluded.energy_level, mood=excluded.mood,"
            " exercise_min=excluded.exercise_min, water_ml=excluded.water_ml,"
            " screen_min=excluded.screen_min, study_load_min=excluded.study_load_min,"
            " note=excluded.note, record_count=excluded.record_count,"
            " version=daily_health_summaries.version+1, updated_at=excluded.updated_at",
            (existing["id"] if existing else new_id("dhs"), DEFAULT_USER, day, sleep_hours,
             sleep_quality, energy_level, mood, exercise, water, screen, load, None,
             len(records), "user", version, now_iso(), now_iso()),
        )
    return summary_get(day) or {}


def summary_for(day: str | None = None) -> dict:
    return rebuild_summary(day)


# ---------------------------------------------------------------- 精力评估

def _assessment_row(row: sqlite3.Row | dict | None) -> dict | None:
    data = row_to_dict(row) if isinstance(row, sqlite3.Row) else (dict(row) if row else None)
    if not data:
        return None
    for key in ("dimensions", "factors", "inputs", "suggestions"):
        data[key] = loads(data.get(key), {} if key in ("dimensions", "inputs") else [])
    data.setdefault(
        "status",
        "ok" if data.get("score") is not None and float(data.get("coverage") or 0) >= 0.35
        else "insufficient_data",
    )
    return data


def assess(day: str | None = None, persist: bool = True, note: str | None = None) -> dict:
    day = _date_only(day)
    summary = summary_for(day)
    days_ago = max(0, (date.today() - date.fromisoformat(day)).days)
    result = energy.assess({
        "date": day,
        "days_ago": days_ago,
        "record_count": summary.get("record_count") or 0,
        "sleep_hours": summary.get("sleep_hours"),
        "sleep_quality": summary.get("sleep_quality"),
        "energy_level": summary.get("energy_level"),
        "mood": summary.get("mood"),
        "exercise_min": summary.get("exercise_min"),
        "study_load_min": summary.get("study_load_min"),
        "screen_min": summary.get("screen_min"),
    })
    result["summary"] = summary
    if not persist:
        return result

    assessment_id = new_id("en")
    assessed_at = now_iso()
    with tx() as conn:
        _ensure_user(conn)
        conn.execute(
            "INSERT INTO energy_assessments(id, user_id, assessed_date, assessed_at, score, level,"
            " level_label, confidence, coverage, dimensions, factors, inputs, suggestions,"
            " rules_version, note, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (assessment_id, DEFAULT_USER, day, assessed_at, result["score"], result["level"],
             result["level_label"], result["confidence"], result["coverage"],
             dumps(result["dimensions"]), dumps(result["factors"]), dumps(result["inputs"]),
             dumps(result["suggestions"]), result["rules_version"], note, assessed_at),
        )
        _log(conn, "lifeos_energy_assess", {"date": day},
             "success" if result["status"] == "ok" else "skipped",
             f"精力评估 {day}：{result['score'] if result['score'] is not None else '数据不足'}"
             f"（{result['level_label']}）",
             after={"assessment_id": assessment_id, "score": result["score"]})
    result["id"] = assessment_id
    result["assessed_at"] = assessed_at
    # 宠物状态跟随今日健康变化；只刷新今天，历史补算不回溯宠物。
    if day == today_str():
        try:
            from . import pet as pet_mod
            pet_mod.refresh_state(reason="health_update")
        except Exception:
            pass
    return result


def assessment_get(day: str | None = None) -> dict | None:
    day = _date_only(day)
    with read() as conn:
        row = conn.execute(
            "SELECT * FROM energy_assessments WHERE user_id=? AND assessed_date=?"
            " ORDER BY assessed_at DESC LIMIT 1",
            (DEFAULT_USER, day),
        ).fetchone()
    return _assessment_row(row)


def assessment_history(date_from: str | None = None, date_to: str | None = None,
                       limit: int = 60) -> list[dict]:
    start = _date_only(date_from) if date_from else (date.today() - timedelta(days=29)).isoformat()
    end = _date_only(date_to) if date_to else today_str()
    sql = ("SELECT * FROM energy_assessments WHERE user_id=?"
           " AND assessed_date>=? AND assessed_date<=?")
    params: list[Any] = [DEFAULT_USER, start, end]
    sql += " ORDER BY assessed_date DESC, assessed_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 200)))
    with read() as conn:
        rows = conn.execute(sql, params).fetchall()
    # 每天只保留最后一次评估
    seen: set[str] = set()
    out: list[dict] = []
    for row in rows:
        data = _assessment_row(row) or {}
        if data["assessed_date"] in seen:
            continue
        seen.add(data["assessed_date"])
        out.append(data)
    return list(reversed(out))


def baseline(days: int = 14) -> dict:
    days = max(3, min(int(days or 14), 90))
    end = date.today()
    start = end - timedelta(days=days - 1)
    history = assessment_history(start.isoformat(), end.isoformat(), limit=days + 5)
    scores = [h["score"] for h in history if h.get("status") == "ok" and h.get("score") is not None]

    with read() as conn:
        sums = rows_to_dicts(conn.execute(
            "SELECT * FROM daily_health_summaries WHERE user_id=? AND summary_date>=?"
            " AND summary_date<=? ORDER BY summary_date",
            (DEFAULT_USER, start.isoformat(), end.isoformat()),
        ))
    sleeps = [s["sleep_hours"] for s in sums if s.get("sleep_hours") is not None]
    exercises = [s["exercise_min"] for s in sums if s.get("exercise_min") is not None]
    loads = [s["study_load_min"] for s in sums if s.get("study_load_min") is not None]
    sleep_debt = round(sum(max(0.0, 8 - float(h)) for h in sleeps), 1) if sleeps else 0.0

    def avg(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 1) if values else None

    trend, delta = "unknown", None
    if len(scores) >= 4:
        recent = scores[-3:]
        before = scores[-6:-3] if len(scores) >= 6 else scores[:-3]
        if before:
            delta = round(avg(recent) - avg(before), 1)
            trend = "up" if delta >= 3 else ("down" if delta <= -3 else "flat")

    return {
        "days": days,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days_with_data": len(scores),
        "avg_score": avg(scores),
        "latest_score": history[-1]["score"] if history else None,
        "best_score": max(scores) if scores else None,
        "worst_score": min(scores) if scores else None,
        "avg_sleep_hours": avg(sleeps),
        "sleep_debt_hours": sleep_debt,
        "avg_exercise_min": avg(exercises),
        "avg_study_load_min": avg(loads),
        "trend": trend,
        "trend_delta": delta,
        "note": "基线只用最近 %d 天你记录过的数据；没记录的日子不会当成正常值。" % days,
    }


# ---------------------------------------------------------------- 偏好

def preference_list(status: str = "confirmed") -> dict[str, str]:
    sql = "SELECT key, value FROM health_preferences WHERE user_id=?"
    params: list[Any] = [DEFAULT_USER]
    if status:
        sql += " AND status=?"
        params.append(status)
    with read() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {r["key"]: r["value"] for r in rows}


def preference_set(key: str, value: Any, status: str = "confirmed") -> dict:
    if status not in ("candidate", "confirmed", "revoked"):
        raise ValueError("status 无效")
    now = now_iso()
    with tx() as conn:
        _ensure_user(conn)
        conn.execute(
            "INSERT INTO health_preferences(id, user_id, key, value, status, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id, key) DO UPDATE SET"
            " value=excluded.value, status=excluded.status, updated_at=excluded.updated_at",
            (new_id("hp"), DEFAULT_USER, key, str(value), status, now, now),
        )
    return {"key": key, "value": str(value), "status": status}


# ---------------------------------------------------------------- 上下文 / 规划

def health_context(day: str | None = None) -> dict:
    day = _date_only(day)
    summary = summary_for(day)
    assessment = assessment_get(day)
    if not assessment:
        # 读取场景不落库：没有历史评估时只做内存计算，避免 GET 产生写操作
        assessment = assess(day, persist=False)
    records = record_list(day, day, limit=100)
    return {
        "date": day,
        "summary": summary,
        "assessment": assessment,
        "baseline": baseline(14),
        "records": records,
        "preferences": preference_list(),
        "data_note": "健康数据由用户自报，仅用于安排生活节奏，不作为医学依据。",
        "disclaimer": energy.DISCLAIMER,
    }


def _protected(task: dict, day: str) -> bool:
    """今天到期或高优先级（考试/会议准备）的任务不整体顺延，只能压缩。"""
    deadline = str(task.get("deadline_at") or "")[:10]
    if deadline and deadline <= day:
        return True
    return int(task.get("priority") or 2) == 1


def _tomorrow(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def planning_suggest(day: str | None = None, apply: bool = False,
                     reason: str = "") -> dict:
    """根据当日精力给出任务安排建议；apply=True 时只生成提案，不直接改计划。"""
    day = _date_only(day)
    assessment = assessment_get(day) or assess(day)
    score = assessment.get("score")
    tasks = svc.task_list(day, day, status="open", limit=200)
    events = svc.event_list(day, day, limit=50)

    result: dict[str, Any] = {
        "date": day,
        "status": assessment.get("status"),
        "score": score,
        "level": assessment.get("level"),
        "level_label": assessment.get("level_label"),
        "confidence": assessment.get("confidence"),
        "events": [{"title": e["title"], "start_at": e.get("start_at")} for e in events],
        "rule": "",
        "suggestions": assessment.get("suggestions") or [],
        "changes": [],
        "kept": [],
        "never_touch": "固定日程（考试、会议）不会被改动；这里只调整任务的时间和时长。",
        "proposal": None,
        "proposal_ready": False,
    }

    if score is None or assessment.get("status") != "ok" or not tasks:
        result["rule"] = "数据不足或今天没有待办任务，暂不调整。"
        result["kept"] = [{"task_id": t["id"], "title": t["title"]} for t in tasks]
        return result

    tomorrow = _tomorrow(day)
    defer_priority = 99
    shrink_ratio = 1.0
    if score >= 60:
        result["rule"] = "精力足够，按原计划推进。"
        result["kept"] = [{"task_id": t["id"], "title": t["title"]} for t in tasks]
        return result
    if score >= 40:
        defer_priority, shrink_ratio = 4, 0.6
        result["rule"] = "精力一般：低优先级任务顺延，长任务缩短到 60%。"
    elif score >= 20:
        defer_priority, shrink_ratio = 3, 0.5
        result["rule"] = "比较疲惫：只保留优先级 1–2 的任务，并压缩到 50%。"
    else:
        defer_priority, shrink_ratio = 2, 1.0
        result["rule"] = "需要休息：除今天到期和高优先级任务外全部顺延，保留的任务只做最小版本。"

    for task in tasks:
        priority = int(task.get("priority") or 2)
        duration = int(task.get("duration_min") or 30)
        min_duration = max(5, int(task.get("min_duration_min") or 5))
        protected = _protected(task, day)

        if not protected and priority >= defer_priority:
            result["changes"].append({
                "task_id": task["id"], "title": task["title"], "action": "defer",
                "scheduled_date": tomorrow, "before": {"scheduled_date": day},
                "reason": f"{day} 精力 {score}，顺延到明天",
            })
            continue

        if score < 20 and protected:
            new_duration = min_duration
        else:
            new_duration = max(min_duration, int(round(duration * shrink_ratio)))
        if new_duration < duration:
            result["changes"].append({
                "task_id": task["id"], "title": task["title"], "action": "shrink",
                "duration_min": new_duration,
                "before": {"duration_min": duration},
                "reason": f"{day} 精力 {score}，缩到 {new_duration} 分钟",
            })
        else:
            result["kept"].append({"task_id": task["id"], "title": task["title"]})

    result["proposal_ready"] = bool(result["changes"])
    if apply and result["changes"]:
        items = []
        for change in result["changes"]:
            item = {"task_id": change["task_id"]}
            if change["action"] == "defer":
                item["scheduled_date"] = change["scheduled_date"]
            else:
                item["duration_min"] = change["duration_min"]
            items.append(item)
        result["proposal"] = svc.task_batch_reschedule_proposal(items, {
            "trigger": "低精力日调整",
            "energy_date": day,
            "energy_score": score,
            "energy_level": assessment.get("level_label"),
            "rules_version": assessment.get("rules_version"),
            "reason": reason or f"今天精力 {score}（{assessment.get('level_label')}），先把节奏降下来",
        })
    return result
