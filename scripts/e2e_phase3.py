"""Phase 3 真实 SQLite 端到端验收：数字宠物。

运行：
    python scripts/e2e_phase3.py

使用独立临时数据库，不会污染 data/lifeos.db。
覆盖：创建宠物 → 健康记录/精力 → 状态更新 → 互动 → 主动关心 →
目标阶段完成 → 成长经验/历史 → 重启后身份与状态保留 → 幂等与防刷。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / ".deepworks" / "tmp" / "e2e_phase3.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
if DB_PATH.exists():
    DB_PATH.unlink()
os.environ["LIFEOS_DB_PATH"] = str(DB_PATH)
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
sys.path.insert(0, str(ROOT))

from lifeos import db, pet, services  # noqa: E402
from lifeos import mcp_server as mcp  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(condition), detail))
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" :: {detail}" if detail else ""))
    if not condition:
        raise AssertionError(name)


def main() -> None:
    db.init_db()
    check("数据库使用独立临时文件", Path(db.DB_PATH) == DB_PATH, str(db.DB_PATH))

    # 1. 创建宠物
    created = mcp.tool_pet_create({"name": "小井", "personality": "温柔型"})
    check("创建宠物并设置名字/性格", created["created"] is True
          and created["pet"]["name"] == "小井"
          and created["pet"]["personality"] == "gentle",
          f"{created['pet']['name']} / {created['pet']['personality_label']}")
    pet_id = created["pet"]["id"]
    check("初始状态与成长等级", created["pet"]["state"]["growth_level"] == 1
          and created["pet"]["state"]["experience"] == 0)
    # 验收不受运行时刻影响：关闭安静时段（start == end 视为不启用）。
    pet.set_preference("quiet_start", "00:00", pet_id)
    pet.set_preference("quiet_end", "00:00", pet_id)

    # 2. 用户报告睡眠不足、精力低
    sleep = mcp.tool_health_record_create({
        "record_type": "sleep", "value_num": 5.0, "quality": 2, "note": "昨晚没睡好",
    })
    energy = mcp.tool_health_record_create({
        "record_type": "energy", "value_num": 2, "note": "有点累",
    })
    mcp.tool_health_record_create({"record_type": "mood", "value_text": "疲惫"})
    score = (energy.get("assessment") or {}).get("score")
    check("Health 保存并计算精力", score is not None and float(score) < 60,
          f"精力 {score} / {energy['assessment'].get('level_label')}")

    # 3. Pet State 跟随健康更新（Health assess 钩子已刷新）
    state = mcp.tool_pet_state_get({})
    check("Pet State 更新到低精力状态",
          state["state"]["fatigue"] > 30
          and state["state"]["current_mood"] in ("sleepy", "worried"),
          f"疲劳 {state['state']['fatigue']} / 情绪 {state['state']['mood_label']}")
    check("状态记录了推导来源",
          state["derived_from"].get("health_score") is not None
          and state["derived_from"].get("sleep_hours") == 5.0,
          json.dumps(state["derived_from"], ensure_ascii=False))

    # 4. 状态更新只重算，不接收模型数值
    forced = mcp.tool_pet_state_update({
        "reason": "测试：模型试图改数值", "happiness": 1, "energy": 1, "fatigue": 100,
    })
    check("state_update 不接受数值字段", forced["state"]["happiness"] > 10
          and forced["state"]["fatigue"] < 100,
          f"happiness={forced['state']['happiness']}, fatigue={forced['state']['fatigue']}")

    # 5. 打开宠物交互（用户说累 → 一起休息）
    rest = mcp.tool_pet_interact({"interaction_type": "rest", "message": "今天有点累"})
    check("互动返回宠物回复", bool(rest["interaction"]["reply"]),
          rest["interaction"]["reply"][:60])
    check("休息降低疲劳且不扣经验",
          rest["interaction"]["fatigue_delta"] < 0 and rest["interaction"]["xp_granted"] == 2,
          f"fatigue_delta={rest['interaction']['fatigue_delta']}, xp={rest['interaction']['xp_granted']}")

    # 6. 宠物基于健康数据主动关心
    suggestion = mcp.tool_pet_suggest_interaction({"record": True})
    check("主动关心基于健康数据", suggestion["status"] == "suggested"
          and suggestion["kind"] in ("care_rest", "care_sleep")
          and ("精力" in suggestion["message"] or "睡了" in suggestion["message"]),
          suggestion.get("message", suggestion.get("status", "")))
    replay = mcp.tool_pet_suggest_interaction({"record": True})
    check("同类关心当天去重", replay["status"] == "deduped", replay.get("status", ""))

    # 7. 完成英语学习目标的一个阶段
    goal = services.goal_create_direct({
        "title": "提升英语口语，三个月内能自如对话",
        "description": "每天 15 分钟跟读",
        "category": "学习",
        "target_date": db.today_str(),
    })
    task = services.task_create_direct({
        "title": "跟读英语 15 分钟",
        "goal_id": goal["id"],
        "scheduled_date": db.today_str(),
        "duration_min": 15,
    })
    completed = mcp.tool_task_complete({"task_id": task["id"]})
    refreshed_goal = services.goal_get(goal["id"])
    check("Planner 记录任务完成并回写目标", completed["status"] == "done"
          and refreshed_goal["progress_pct"] == 100,
          f"goal progress={refreshed_goal['progress_pct']}%")

    # 8. Growth 获得经验（互动 2 + 任务 12 + 目标里程碑 20）
    growth = mcp.tool_pet_growth_get({})
    check("完成任务与目标阶段获得经验", growth["experience"] == 34
          and growth["tasks_completed"] == 1
          and growth["goal_milestones"] == 1,
          f"XP={growth['experience']}, tasks={growth['tasks_completed']}, goals={growth['goal_milestones']}")
    events = mcp.tool_pet_growth_history({})
    check("成长记录可按时间查询", events["count"] >= 3, f"{events['count']} 条")

    # 9. 防刷：重复授予同一事件不生效；模型传入的 xp 被忽略
    dup = mcp.tool_pet_gain_experience({
        "source_type": "task", "source_id": task["id"], "event_type": "task_completed",
        "title": "重复上报",
    })
    check("同一完成事件不重复给经验", dup["granted"] is False and dup["xp"] == 0,
          f"granted={dup['granted']}")
    biased = mcp.tool_pet_gain_experience({
        "source_type": "system", "source_id": "bias-test", "event_type": "milestone",
        "xp": 9999, "title": "模型试图加很多经验",
    })
    check("模型无法指定经验数值", biased.get("xp") == 25, f"xp={biased.get('xp')}")

    # 10. 拒绝主动关心后静默
    feedback = mcp.tool_pet_record_feedback({
        "feedback": "dismissed", "kind": "care_rest", "trigger_key": suggestion["trigger_key"],
    })
    muted = mcp.tool_pet_suggest_interaction({"record": True, "trigger": "care_rest"})
    check("拒绝后 48 小时静默", feedback["muted_until"] is not None
          and muted["status"] in ("muted", "deduped"),
          f"muted_until={feedback['muted_until']}, next={muted['status']}")

    # 11. 上下文检索包含身份/状态/成长/记忆
    ctx = pet.context_retrieve()
    check("宠物上下文可用于 Agent 回答", ctx["status"] == "ok"
          and ctx["pet"]["name"] == "小井"
          and ctx["growth"]["experience"] >= 59
          and len(ctx["pet_memories"]) >= 1,
          f"XP={ctx['growth']['experience']}, memories={len(ctx['pet_memories'])}")

    # 12. 新会话/新进程保留身份、状态、互动历史
    code = (
        "import json; from lifeos import pet;"
        "p=pet.get_pet();"
        "print(json.dumps({'name':p['name'],'level':p['growth']['level'],"
        "'xp':p['growth']['experience'],'interactions':p['relationship']['interactions_total'],"
        "'mood':p['state']['current_mood']}, ensure_ascii=False))"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["LIFEOS_DB_PATH"] = str(DB_PATH)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, encoding="utf-8", env=env, cwd=str(ROOT))
    check("重启进程后能读到宠物", proc.returncode == 0, (proc.stderr or "")[:160])
    restored = json.loads(proc.stdout.strip().splitlines()[-1])
    check("新会话保留身份/状态/互动历史",
          restored["name"] == "小井" and restored["interactions"] >= 1
          and restored["xp"] >= 59,
          json.dumps(restored, ensure_ascii=False))

    # 13. 提案展示上下文：前端卡片需要标题与前后值才能说清"会写入什么"
    goal = services.goal_create_direct({
        "title": "提案展示校验", "start_date": "2026-11-16", "target_date": "2026-12-16",
    })
    task = services.task_create_direct({
        "title": "口语练习", "scheduled_date": "2026-11-17", "duration_min": 20,
        "goal_id": goal["id"],
    })
    task_prop = services.task_update(task["id"], {"scheduled_date": "2026-11-18"},
                                     {"trigger": "往后挪一天"})
    check("任务改期提案带标题与所属目标",
          task_prop["diff"].get("title") == "口语练习"
          and task_prop["diff"].get("goal_title") == "提案展示校验",
          json.dumps(task_prop["diff"], ensure_ascii=False)[:140])

    event = services.event_create_direct({
        "title": "看牙", "start_at": "2026-11-19T15:00:00",
        "end_at": "2026-11-19T16:00:00", "location": "口腔医院",
    })
    cancel = services.event_cancel_proposal(event["id"], {"trigger": "临时有事"})
    check("取消日程提案带原时间与地点",
          bool(cancel["diff"]["before"].get("end_at"))
          and cancel["diff"]["before"].get("location") == "口腔医院",
          json.dumps(cancel["diff"]["before"], ensure_ascii=False)[:140])

    upd = services.goal_update_proposal(goal["id"], {"target_date": "2026-12-31"},
                                       {"trigger": "延长一个月"})
    check("目标修改提案带目标标题", upd["diff"].get("title") == "提案展示校验")

    failed = [name for name, ok, _ in RESULTS if not ok]
    print("\n" + "=" * 64)
    print(f"Phase 3 验收：{len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    print(f"临时数据库：{DB_PATH}")
    print("=" * 64)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
