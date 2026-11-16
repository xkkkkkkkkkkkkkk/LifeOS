"""Phase 2 验收脚本：Life Health（独立临时数据库，不影响演示库）。

覆盖：
  H1 自然语言健康输入 → 结构化记录（不编造数值）
  H2 重复输入幂等，不重复计数
  H3 规则引擎评分：分数/等级/维度/置信度/免责声明
  H4 精力基线（14 天）
  H5 健康上下文（今日汇总 + 评估 + 基线 + 记录）
  H6 低精力规划：预览 → 提案 → 批准后任务变更，固定日程不动
  H7 删除记录后日汇总重算；无数据时明确 insufficient_data
  H8 daily_check 的低精力建议
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP_DB = Path(tempfile.gettempdir()) / "lifeos-e2e-phase2.db"
os.environ["LIFEOS_DB_PATH"] = str(TMP_DB)
for suffix in ("", "-wal", "-shm"):
    p = Path(str(TMP_DB) + suffix)
    if p.exists():
        p.unlink()

sys.path.insert(0, str(ROOT))

from lifeos import health, mcp_server, seed, services as svc  # noqa: E402

FAILS: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    print(("  PASS " if condition else "  FAIL ") + label +
          (f"  << {detail}" if detail and not condition else ""))
    if not condition:
        FAILS.append(label)


def call(tool: str, args: dict) -> dict:
    return mcp_server.TOOL_MAP[tool]["handler"](args)


TODAY = date.today().isoformat()
TOMORROW = (date.today() + timedelta(days=1)).isoformat()


def day(offset: int) -> str:
    return (date.today() + timedelta(days=offset)).isoformat()


print("=== 准备：演示数据 + 今天的任务 ===")
seed.seed(force=True)
svc.event_create_direct({"title": "实验室组会", "kind": "meeting",
                         "start_at": f"{TODAY}T10:00:00", "end_at": f"{TODAY}T11:00:00"})
paper = svc.task_create_direct({"title": "写论文第二节", "category": "work",
                                "scheduled_date": TODAY, "start_time": "14:00",
                                "duration_min": 90, "priority": 3})
exam = svc.task_create_direct({"title": "复习数据库系统", "category": "study",
                               "scheduled_date": TODAY, "start_time": "16:00",
                               "duration_min": 60, "priority": 2})
report = svc.task_create_direct({"title": "提交课程报告", "category": "work",
                                 "scheduled_date": TODAY, "start_time": "18:00",
                                 "duration_min": 60, "priority": 4, "deadline_at": TODAY})
events_before = [e["id"] for e in svc.event_list(TODAY, TODAY, limit=50)]
print(f"  tasks: {paper['id']} {exam['id']} {report['id']}")

print("=== H1 自然语言健康输入 ===")
result = call("lifeos_input_record", {
    "text": "昨晚只睡了五个小时，今天感觉很累，精力只有两分",
    "channel": "agent",
})
first = result["results"][0]
check("识别为 health 输入", first["kind"] == "health", first["kind"])
check("输入直接落库而非只做记忆", first["status"] == "created", first["status"])
records = health.record_list(TODAY, TODAY)
sleeps = [r for r in records if r["record_type"] == "sleep"]
energies = [r for r in records if r["record_type"] == "energy"]
moods = [r for r in records if r["record_type"] == "mood"]
check("睡眠记录 5 小时", sleeps and sleeps[0]["value_num"] == 5.0, str(sleeps[:1]))
check("精力自评 2 分", energies and energies[0]["value_num"] == 2.0, str(energies[:1]))
check("累了被记为心情", bool(moods) and "累" in (moods[0]["value_text"] or ""), str(moods[:1]))

print("=== H2 重复输入幂等 ===")
before_count = len(health.record_list(TODAY, TODAY))
call("lifeos_input_record", {"text": "昨晚只睡了 5 小时，精力 2 分，很累", "channel": "agent"})
after_count = len(health.record_list(TODAY, TODAY))
check("同一事实换句重述不重复计数", after_count == before_count, f"{before_count} -> {after_count}")
sleep_total = sum(r["value_num"] for r in health.record_list(TODAY, TODAY, "sleep"))
check("睡眠仍是 5 小时，不被求和成 10", sleep_total == 5.0, str(sleep_total))

print("=== H3 规则引擎评分 ===")
assessment = call("lifeos_energy_assess", {})
print("  score:", assessment["score"], assessment["level_label"],
      "confidence:", assessment["confidence"])
check("分数在 20–39 疲惫区间", 20 <= assessment["score"] < 40, str(assessment["score"]))
check("等级为比较疲惫", assessment["level_label"] == "比较疲惫", assessment["level_label"])
check("置信度可用", assessment["confidence"] >= 0.5, str(assessment["confidence"]))
check("只暴露有数据的维度", 3 <= len((health.assessment_get(TODAY) or {}).get("dimensions") or {}) <= 5,
      str((health.assessment_get(TODAY) or {}).get("dimensions")))
check("给出安排建议", bool(assessment["suggestions"]))
check("带免责声明", "医学" in (assessment.get("disclaimer") or ""))
check("规则版本可追溯", assessment["rules_version"] == "energy-rules-1.0")
again = call("lifeos_energy_assess", {})
check("同一天重复评估结果一致", again["score"] == assessment["score"],
      f'{again["score"]} vs {assessment["score"]}')

print("=== H4 精力基线 ===")
base = call("lifeos_energy_baseline", {"days": 14})
check("基线含 6 天演示 + 今天", base["days_with_data"] == 7, str(base["days_with_data"]))
check("有平均分", base["avg_score"] is not None, str(base["avg_score"]))
check("有平均睡眠", base["avg_sleep_hours"] is not None, str(base["avg_sleep_hours"]))

print("=== H5 健康上下文 ===")
ctx = call("lifeos_health_context_retrieve", {})
check("上下文含今日评估", ctx["assessment"]["score"] == assessment["score"])
check("上下文含日汇总睡眠", ctx["summary"]["sleep_hours"] == 5.0, str(ctx["summary"].get("sleep_hours")))
check("上下文含 14 天基线", ctx["baseline"]["days"] == 14)
check("上下文含原始记录", len(ctx["records"]) >= 3, str(len(ctx["records"])))
check("上下文带免责声明", bool(ctx["disclaimer"]))

print("=== H6 低精力规划 ===")
preview = call("lifeos_health_planning_suggest", {"apply": False})
check("规则说明指向疲惫", "疲惫" in preview["rule"], preview["rule"])
check("有调整建议", len(preview["changes"]) >= 2, str(len(preview["changes"])))
check("预览不写提案", "proposal_id" not in preview)
check("预览不改任务", svc.task_get(paper["id"])["scheduled_date"] == TODAY)

planned = call("lifeos_health_planning_suggest", {"apply": True, "reason": "今天很累"})
proposal = svc.proposal_get(planned["proposal_id"])
check("apply 生成提案", bool(planned.get("proposal_id")), str(planned)[:200])
check("提案为待审批", proposal["status"] == "pending", proposal["status"])
check("提案类型 task_batch_update", proposal["kind"] == "task_batch_update", proposal["kind"])
print("  提案:", proposal["title"], "变更", len(proposal["payload"]["changes"]))
check("批准前任务未变", svc.task_get(paper["id"])["scheduled_date"] == TODAY)

call("lifeos_proposal_approve", {"proposal_id": proposal["id"]})
check("论文任务顺延到明天", svc.task_get(paper["id"])["scheduled_date"] == TOMORROW)
check("论文任务没有被删除", svc.task_get(paper["id"])["status"] in ("todo", "doing"))
check("口语练习缩到 10 分钟",
      any(t["duration_min"] == 10 for t in svc.task_list(TODAY, TODAY, status="open")
          if t["title"].startswith("英语口语")))
check("今天到期的报告只压缩不顺延",
      svc.task_get(report["id"])["scheduled_date"] == TODAY
      and svc.task_get(report["id"])["duration_min"] == 30,
      str(svc.task_get(report["id"])))
events_after = [e["id"] for e in svc.event_list(TODAY, TODAY, limit=50)]
check("固定日程一条没动", events_after == events_before, f"{events_before} -> {events_after}")

print("=== H7 删除记录与数据不足 ===")
sleep_id = sleeps[0]["id"]
health.record_delete(sleep_id)
summary = health.summary_get(TODAY)
check("删记录后睡眠汇总清空", summary["sleep_hours"] is None, str(summary.get("sleep_hours")))
empty_day = day(20)
empty = health.assess(empty_day)
check("没有数据时明确 insufficient_data", empty["status"] == "insufficient_data", empty["status"])
check("数据不足也不编造分数", empty["score"] is None, str(empty["score"]))

print("=== H8 daily_check 低精力建议 ===")
check_ctx = svc.daily_check()
kinds = [s.get("kind") for s in (check_ctx.get("suggestions") or [])]
check("daily_check 带健康块", "health" in check_ctx)
check("低精力产生建议", "low_energy" in kinds, str(kinds))

print("=== 工具面 ===")
check("MCP 工具总数不少于 37（Phase 3 已扩展到 51）", len(mcp_server.TOOLS) >= 37,
      str(len(mcp_server.TOOLS)))
health_tools = [t["name"] for t in mcp_server.TOOLS if "health" in t["name"] or "energy" in t["name"]]
check("健康相关工具 9 个", len(health_tools) == 9, str(health_tools))

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: {FAILS}")
    sys.exit(1)
print("ALL CHECKS PASSED")
print(json.dumps({"db": str(TMP_DB), "score": assessment["score"],
                  "proposal": proposal["id"], "changes": len(planned["planning"]["changes"])},
                 ensure_ascii=False))



