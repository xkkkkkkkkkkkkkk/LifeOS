"""演示数据：围绕"大学生小井"的一周真实生活，日期全部相对今天生成。

seed()    幂等填充，已有数据时跳过
reset()   清空并重建（UI 的"重置演示"按钮 / scripts 使用）
"""
from __future__ import annotations

import os
import random
from datetime import date, datetime, time, timedelta

from . import services as svc
from .db import DB_PATH, init_db, new_id, today_str

DEMO_USER = "u_demo"


def _day(offset: int) -> str:
    return (date.today() + timedelta(days=offset)).isoformat()


def _at(offset: int, hhmm: str) -> str:
    return f"{_day(offset)}T{hhmm}:00"


def _purge() -> None:
    for path in (DB_PATH, DB_PATH.with_name(DB_PATH.name + "-wal"),
                 DB_PATH.with_name(DB_PATH.name + "-shm")):
        try:
            if path.exists():
                os.remove(path)
        except OSError:
            pass


def reset(confirm: bool = False) -> dict:
    if not confirm:
        raise ValueError("重置会清空全部本地数据，需要 confirm=True")
    _purge()
    init_db()
    return {"reset": True, **seed(force=True)}


def seed(force: bool = False) -> dict:
    init_db()
    existing = svc.goal_list(None, 5)
    if existing and not force:
        return {"seeded": False, "reason": "已有目标数据，跳过", "goals": len(existing)}

    random.seed(20261105)
    created = {"goals": [], "events": [], "memories": [], "proposals": []}

    # ---------------- 目标 1：英语口语（主场景，已坚持 6 天）
    spoken = svc.goal_create_direct({
        "title": "提升英语口语，三个月内能自如对话",
        "description": "用每天固定练习 + 每周一次英语角，三个月后能完成 15 分钟自由对话。",
        "category": "study",
        "start_date": _day(-6),
        "target_date": _day(84),
        "priority": 1,
        "success_criteria": "能不看稿完成 15 分钟话题表达，雅思口语模拟 6.5",
    })
    created["goals"].append(spoken["id"])
    with svc.tx() as conn:
        plan_id = new_id("p")
        conn.execute(
            "INSERT INTO plans(id, goal_id, version, status, strategy, start_date, end_date,"
            " created_at, approved_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (plan_id, spoken["id"], 1, "active", "每天 20 分钟口语练习，周六英语角实战",
             _day(-6), _day(84), svc.now_iso(), svc.now_iso()),
        )
    days = 30
    for offset in range(-6, days - 6):
        if offset == -3:
            continue  # 缺一天，用来演示"最小任务/中断恢复"
        status = "done" if offset < 0 else "todo"
        if offset == -1 and random.random() < 0.5:
            status = "todo"  # 留一个昨日未完成，触发逾期建议
        task = svc.task_create_direct({
            "title": "英语口语 20 分钟：跟读 + 复述",
            "description": "10 分钟影子跟读，10 分钟用自己的话复述今天的内容。",
            "category": "study",
            "scheduled_date": _day(offset),
            "start_time": "08:00",
            "duration_min": 20,
            "min_duration_min": 5,
            "priority": 1,
            "goal_id": spoken["id"],
        }, plan_id=plan_id)
        if status == "done" and task.get("id"):
            svc.task_complete(task["id"])

    # ---------------- 目标 2：力量训练（每周三次）
    fitness = svc.goal_create_direct({
        "title": "每周三次力量训练",
        "description": "周一/周三/周五午休后练 45 分钟，先养成习惯再加重量。",
        "category": "health",
        "start_date": _day(-9),
        "target_date": _day(81),
        "priority": 2,
        "success_criteria": "连续 8 周每周至少 3 次",
    })
    created["goals"].append(fitness["id"])
    with svc.tx() as conn:
        plan2 = new_id("p")
        conn.execute(
            "INSERT INTO plans(id, goal_id, version, status, strategy, start_date, end_date,"
            " created_at, approved_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (plan2, fitness["id"], 1, "active", "周一三五 45 分钟力量训练",
             _day(-9), _day(81), svc.now_iso(), svc.now_iso()),
        )
    for offset in range(-9, 21):
        day = date.today() + timedelta(days=offset)
        if day.weekday() not in (0, 2, 4):
            continue
        task = svc.task_create_direct({
            "title": "力量训练 45 分钟",
            "category": "health",
            "scheduled_date": day.isoformat(),
            "start_time": "12:30",
            "duration_min": 45,
            "priority": 2,
            "goal_id": fitness["id"],
        }, plan_id=plan2)
        if offset < 0 and task.get("id"):
            svc.task_complete(task["id"])

    # ---------------- 目标 3：毕业设计（截止日期敏感）
    thesis = svc.goal_create_direct({
        "title": "完成毕业设计初稿",
        "description": "12 月中旬前完成系统实现与论文初稿。",
        "category": "work",
        "start_date": _day(-20),
        "target_date": _day(40),
        "priority": 1,
        "success_criteria": "系统可演示 + 论文 1.2 万字初稿",
    })
    created["goals"].append(thesis["id"])
    for offset, title in ((2, "整理相关工作与引用"), (5, "完成数据层设计文档"),
                          (12, "跑通端到端演示脚本"), (14, "写第三章系统设计")):
        svc.task_create_direct({
            "title": title, "category": "work", "scheduled_date": _day(offset),
            "start_time": "14:00", "duration_min": 90, "priority": 1, "goal_id": thesis["id"],
        })

    # ---------------- 日程
    events = [
        {"title": "实验室组会", "kind": "meeting", "start_at": _at(1, "10:00"),
         "end_at": _at(1, "11:00"), "location": "实验楼 B302", "impact_level": "medium"},
        {"title": "英语角（旅行话题）", "kind": "social", "start_at": _at(3, "15:00"),
         "end_at": _at(3, "16:30"), "location": "图书馆咖啡厅", "impact_level": "low"},
        {"title": "期末考试：数据库系统", "kind": "exam", "start_at": _at(7, "09:00"),
         "end_at": _at(7, "11:00"), "location": "教学楼 A201", "impact_level": "high"},
        {"title": "期末考试：计算机网络", "kind": "exam", "start_at": _at(9, "14:00"),
         "end_at": _at(9, "16:00"), "location": "教学楼 A305", "impact_level": "high"},
        {"title": "朋友生日聚餐", "kind": "social", "start_at": _at(10, "19:00"),
         "end_at": _at(10, "21:30"), "location": "学校南门火锅店", "impact_level": "low"},
        {"title": "牙医复诊", "kind": "personal", "start_at": _at(4, "16:00"),
         "end_at": _at(4, "16:40"), "location": "校医院口腔科", "impact_level": "medium"},
    ]
    for event in events:
        created["events"].append(svc.event_create_direct(event)["id"])

    # ---------------- 记忆与偏好
    memories = [
        {"type": "profile", "key": "identity",
         "content": "计算机专业大四学生，正在准备毕业设计和雅思口语。", "status": "confirmed"},
        {"type": "procedural", "key": "energy_peak",
         "content": "早上 8 点精力最好，适合安排需要专注的口语和写作；晚上 10 点后效率明显下降。",
         "status": "confirmed"},
        {"type": "semantic", "key": "exam_period",
         "content": "第 7 天和第 9 天各有一门期末考试，考试周希望把日常练习降到最低 5 分钟。",
         "status": "confirmed"},
        {"type": "episodic", "key": "english_corner",
         "content": "上周英语角聊旅行话题，能连续说 3 分钟，但时态容易乱。",
         "status": "confirmed"},
        {"type": "procedural", "key": "workout",
         "content": "力量训练安排在午休后 12:30，练完直接去实验室，避免晚上和项目冲突。",
         "status": "confirmed"},
        {"type": "episodic", "key": "sleep",
         "content": "最近熬夜后第二天口语练习质量明显下降。", "status": "candidate",
         "sensitivity": "high"},
    ]
    for memory in memories:
        created["memories"].append(svc.memory_create(memory)["id"])

    svc.preference_upsert("preferred_study_time", "08:00", status="confirmed")
    svc.preference_upsert("no_tasks_after", "22:00", status="confirmed")
    svc.preference_upsert("min_daily_practice_min", 5, status="confirmed")

    # ---------------- 健康数据（只铺过去 6 天，今天留白给演示打卡）
    from . import health as health_mod

    demo_health = [
        (-6, 7.5, 4, "不错", 30, None),
        (-5, 6.0, 3, "一般", None, 300),
        (-4, 8.0, 5, "开心", 45, None),
        (-3, 5.5, 3, "累", None, 420),
        (-2, 7.0, 4, "不错", 30, None),
        (-1, 6.5, 3, "一般", None, 360),
    ]
    health_count = 0
    for offset, hours, energy, mood, exercise, load in demo_health:
        day = _day(offset)
        health_mod.record_create({"record_type": "sleep", "value_num": hours,
                                  "record_date": day}, source="demo")
        health_mod.record_create({"record_type": "energy", "value_num": energy,
                                  "record_date": day}, source="demo")
        health_mod.record_create({"record_type": "mood", "value_text": mood,
                                  "record_date": day}, source="demo")
        if exercise:
            health_mod.record_create({"record_type": "exercise", "value_num": exercise,
                                      "record_date": day}, source="demo")
        if load:
            health_mod.record_create({"record_type": "study_load", "value_num": load,
                                      "record_date": day}, source="demo")
        health_mod.assess(day)
        health_count += 1

    health_mod.preference_set("low_energy_threshold", 40)
    health_mod.preference_set("health_sensitivity", "sensitive")
    created["health_days"] = health_count

    # ---------------- 待审批提案（演示审批闭环）
    proposal = svc.create_proposal(
        kind="plan_adjust",
        title="考试周把口语练习降到 10 分钟",
        target_type="plan", target_id=None,
        payload={
            "goal_id": spoken["id"],
            "strategy": "考试周保护性降低负荷：每天 10 分钟，考前两天只做 5 分钟",
            "start_date": _day(5), "end_date": _day(12),
            "tasks": [
                {"title": "英语口语 10 分钟：只做跟读", "scheduled_date": _day(offset),
                 "start_time": "08:00", "duration_min": 10, "min_duration_min": 5, "priority": 1}
                for offset in range(5, 13)
            ],
        },
        rationale={"trigger": "检测到考试周冲突", "evidence": "第 7/9 天有两门考试"},
        diff={"before": {"strategy": "每天 20 分钟"},
              "after": {"strategy": "考试周每天 10 分钟"}, "new_task_count": 8},
    )
    created["proposals"].append(proposal["id"])

    # ---------------- 输入历史（让时间线不空）
    svc.record_interaction(
        "从明天开始，每天 20 分钟练英语口语，坚持一个月",
        "chat",
        [{"kind": "goal", "title": "提升英语口语"}],
        {"summary": "已创建目标与计划"}, "completed",
    )
    svc.record_interaction(
        "周三下午 4 点要去校医院看牙",
        "voice",
        [{"kind": "event", "title": "牙医复诊"}],
        {"summary": "已加入日程"}, "completed",
    )

    check = svc.daily_check()
    return {
        "seeded": True,
        "goals": len(created["goals"]),
        "events": len(created["events"]),
        "memories": len(created["memories"]),
        "health_days": created.get("health_days", 0),
        "pending_proposals": len(created["proposals"]),
        "suggestions": len(check.get("suggestions") or []),
        "today": today_str(),
    }


if __name__ == "__main__":
    print(reset(confirm=True))
