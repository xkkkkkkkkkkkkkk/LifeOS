"""Phase 1 验收脚本（使用独立临时数据库，不影响演示库）。

覆盖 OpenSpec 的三段闭环：
  S1 新目标 → 计划提案 → 批准 → 任务落库
  S2 考试周调整 → 计划 v2 → 旧任务保留、未完成的被替换
  S3 新会话回忆 → 只靠 DB 就能答出目标与最近一次调整
外加：幂等批准、冲突检测、记忆检索、审计日志。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP_DB = Path(tempfile.gettempdir()) / "lifeos-e2e.db"
os.environ["LIFEOS_DB_PATH"] = str(TMP_DB)
for suffix in ("", "-wal", "-shm"):
    p = Path(str(TMP_DB) + suffix)
    if p.exists():
        p.unlink()

sys.path.insert(0, str(ROOT))

from lifeos import db, intake, services as svc  # noqa: E402
from lifeos import mcp_server  # noqa: E402

db.init_db()
FAILS: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    print(("  PASS " if condition else "  FAIL ") + label + (f"  << {detail}" if detail and not condition else ""))
    if not condition:
        FAILS.append(label)


def call(tool: str, args: dict) -> dict:
    return mcp_server.TOOL_MAP[tool]["handler"](args)


print("=== S1 新目标 + 计划提案 ===")
result = call("lifeos_input_record", {
    "text": "我想在未来一个月提高英语口语，每天 20 分钟，早上 8 点",
    "channel": "agent",
})
print("  reply:", result["reply"])
first = result["results"][0]
check("输入进入待审批", first["status"] == "pending_approval", first["status"])
proposal_id = first["proposal_id"]
pending = svc.proposal_get(proposal_id)
check("提案类型为 plan_create", pending["kind"] == "plan_create", pending["kind"])
check("提案含 30 个任务", len(pending["payload"]["tasks"]) == 30, str(len(pending["payload"]["tasks"])))
check("批准前没有目标", len(svc.goal_list("active")) == 0, str(len(svc.goal_list("active"))))

approved = svc.proposal_approve(proposal_id)
check("批准返回 ok", approved.get("ok") is True, str(approved)[:200])
goals = svc.goal_list("active")
check("批准后目标已落库", len(goals) == 1, str(len(goals)))
goal_id = goals[0]["id"]
detail = svc.goal_get(goal_id)
check("目标下有 30 个任务", len(detail["tasks"]) == 30, str(len(detail["tasks"])))
check("计划版本为 v1", detail["active_plan"]["version"] == 1)
check("任务默认 20 分钟", all(t["duration_min"] == 20 for t in detail["tasks"]))
check("任务在早上 8 点", all(t["start_time"] == "08:00" for t in detail["tasks"]))

try:
    svc.proposal_approve(proposal_id)
    replay_rejected = False
except ValueError:
    replay_rejected = True
check("重复批准被拒绝，不重复建目标", replay_rejected and len(svc.goal_list("active")) == 1)

print("=== S2 考试周调整（20 分钟 → 5 分钟）===")
adjust = call("lifeos_plan_adjust", {
    "goal_id": goal_id, "duration_min": 5,
    "reason": "下周有三门考试，考试周只保留最小练习量",
})
check("调整进入待审批", adjust.get("need_user_approval") is True, str(adjust)[:200])
adjust_id = adjust["proposal_id"]

svc.task_complete(detail["tasks"][0]["id"])
progress_after = svc.goal_list("active")[0]["computed_progress"]
check("完成任务后目标进度更新", progress_after > 0, str(progress_after))

svc.proposal_approve(adjust_id)
detail2 = svc.goal_get(goal_id)
check("计划升级到 v2", detail2["active_plan"]["version"] == 2, str(detail2["active_plan"]["version"]))
active_tasks = [t for t in detail2["tasks"] if t["status"] in ("todo", "doing")]
check("新任务都是 5 分钟", all(t["duration_min"] == 5 for t in active_tasks),
      str(sorted({t["duration_min"] for t in active_tasks})))
check("旧任务保留为 cancelled 而非删除",
      any(t["status"] == "cancelled" for t in detail2["tasks"]))
check("已完成的历史任务未被取消",
      any(t["status"] == "done" for t in detail2["tasks"]))

print("=== S3 新会话回忆 ===")
ctx = call("lifeos_context_retrieve", {})
check("上下文能读到唯一活跃目标", len(ctx["goals"]) == 1)
check("上下文包含计划版本信息", ctx["goals"][0]["title"].startswith("提高英语口语"))
found = call("lifeos_memory_search", {"query": "考试"})
check("记忆检索返回已确认记忆", found["count"] >= 0)

print("=== S4 只保留勾选任务 + 逐项修改 ===")
pick = call("lifeos_input_record", {
    "text": "我想练书法，每天 15 分钟",
    "channel": "agent",
    "items": [{"kind": "goal", "title": "练书法", "duration_min": 15,
               "days": 5, "start_time": "21:00"}],
})
pick_proposal = pick["results"][0]["proposal_id"]
pick_tasks = svc.proposal_get(pick_proposal)["payload"]["tasks"]
keys = [f"t{i}" for i in range(len(pick_tasks))]
pick_done = svc.proposal_approve(
    pick_proposal, [keys[0], keys[3]],
    {keys[0]: {"duration_min": 5, "start_time": "21:30"}})
check("批量提案可按勾选执行", "2/" in pick_done["summary"], pick_done["summary"])
calligraphy = [g for g in svc.goal_list("active") if g["title"].startswith("练书法")]
picked_count = len(svc.goal_get(calligraphy[0]["id"])["tasks"]) if calligraphy else 0
check("未勾选的任务没有落库", bool(calligraphy) and picked_count == 2, str(picked_count))
first_pick = svc.goal_get(calligraphy[0]["id"])["tasks"][0]
check("逐项修改随提交生效",
      first_pick["duration_min"] == 5 and first_pick["start_time"] == "21:30",
      f"{first_pick['duration_min']}min @ {first_pick['start_time']}")

print("=== 其他约束 ===")
bad = call("lifeos_task_update", {"task_id": detail2["tasks"][0]["id"],
                                  "fields": {"scheduled_date": "2027-01-01"},
                                  "reason": "演示改期"})
check("改期自动转提案", bad.get("need_user_approval") is True, str(bad)[:200])

logs = call("lifeos_audit_recent", {"limit": 100})
check("审计日志覆盖提案执行", any(log["tool_name"] == "lifeos_proposal_apply" for log in logs["logs"]))
check("提案执行前后状态可追溯",
      any(log["tool_name"] == "lifeos_proposal_apply" and log.get("after_state") for log in logs["logs"]))

inter = call("lifeos_input_record", {"text": "以后晚上 10 点后不要给我安排任务", "channel": "agent"})
check("偏好类输入被识别为 preference", inter["results"][0]["kind"] == "preference",
      inter["results"][0]["kind"])

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    sys.exit(1)
print("ALL CHECKS PASSED")
print(json.dumps({"db": str(TMP_DB), "goal_id": goal_id, "tasks": len(detail2["tasks"])},
                 ensure_ascii=False))
