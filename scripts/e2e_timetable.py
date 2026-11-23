"""课表识别 → 整学期日程 的端到端验收（临时库，不碰 data/lifeos.db）。

    python scripts/e2e_timetable.py

流程：PIL 生成课表图 → RapidOCR 识别 → timetable 解析 → event_batch 提案
      → 批准落库 → 校验事件数 / 幂等 / 周次对齐。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="lifeos_tt_"))
os.environ["LIFEOS_DATA_DIR"] = str(TMP)
os.environ["LIFEOS_DB_PATH"] = str(TMP / "test.db")

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from lifeos import ocr, services as svc, timetable  # noqa: E402
from lifeos.db import init_db  # noqa: E402

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
]

TERM_START = "2026-09-07"
TOTAL_WEEKS = 16

ROWS = [
    ("第1-2节\n08:00-09:40", [
        None,
        ("大学英语\n一教201\n1-16周", "李老师"),
        None,
        ("线性代数\n教二105\n1-8周", "王老师"),
        None,
    ]),
    ("第3-4节\n10:00-11:40", [
        ("高等数学\n教三301\n1-16周", "张老师"),
        None,
        ("高等数学\n教三301\n1-16周", "张老师"),
        None,
        ("数据结构\n实验楼402\n1-16周", "陈老师"),
    ]),
    ("第5-6节\n14:00-15:40", [
        None,
        ("体育\n操场\n1-16周", "刘老师"),
        None,
        ("程序设计实验\n实验楼305\n3-16周", "陈老师"),
        None,
    ]),
]


def build_image(path: Path) -> None:
    font_path = next((f for f in FONT_CANDIDATES if Path(f).exists()), None)
    if not font_path:
        raise SystemExit("缺少中文字体（msyh.ttc / simhei.ttf），无法生成测试图")
    width, height = 1400, 900
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(font_path, 30)
    small = ImageFont.truetype(font_path, 24)

    headers = ["节次", "周一", "周二", "周三", "周四", "周五"]
    widths = [180, 240, 240, 240, 240, 260]
    x = 0
    for name, col_w in zip(headers, widths):
        draw.rectangle([x, 0, x + col_w, 90], outline="black", width=3)
        draw.text((x + 30, 25), name, fill="black", font=font)
        x += col_w

    y, row_h = 90, 270
    for label, cells in ROWS:
        draw.rectangle([0, y, 180, y + row_h], outline="black", width=3)
        draw.multiline_text((20, y + 80), label, fill="black", font=small, spacing=10)
        x = 180
        for index, cell in enumerate(cells):
            col_w = widths[index + 1]
            draw.rectangle([x, y, x + col_w, y + row_h], outline="black", width=3)
            if cell:
                draw.multiline_text((x + 12, y + 20), cell[0], fill="black", font=small, spacing=8)
                draw.text((x + 12, y + row_h - 42), cell[1], fill="#333333", font=small)
            x += col_w
        y += row_h
    img.save(path)


def main() -> int:
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))

    image_path = TMP / "timetable.png"
    build_image(image_path)
    print(f"测试图：{image_path}")

    data = ocr.extract(str(image_path))
    check("OCR 识别到文本块", len(data["blocks"]) >= 20, f"{len(data['blocks'])} 块")
    check("OCR 引擎可用", bool(data["engine"]), data["engine"])

    parsed = timetable.parse(data["blocks"], data["width"], data["height"])
    courses = parsed["courses"]
    titles = {c["title"] for c in courses}
    check("命中 grid 模式", parsed["mode"] == "grid", parsed["mode"])
    check("解析出 7 条课程安排（6 门课）", len(courses) == 7 and len(titles) == 6,
          f"{len(courses)} 条：{sorted(titles)}")
    check("没有把老师当成课程", not any(t.endswith("老师") for t in titles), str(sorted(titles)))
    check("地点解析正确", {"教三301", "一教201", "实验楼305"} <= {c["location"] for c in courses},
          str(sorted({str(c["location"]) for c in courses})))
    check("周次解析正确", any(c["weeks_start"] == 3 and c["weeks_end"] == 16 for c in courses),
          str([(c["title"], c["weeks_start"], c["weeks_end"]) for c in courses]))

    events = timetable.expand(courses, TERM_START, TOTAL_WEEKS)
    expected = sum(c["weeks_end"] - c["weeks_start"] + 1 for c in courses)
    check("展开事件数 = 周次求和", len(events) == expected, f"{len(events)} vs {expected}")
    check("学期首日对齐周一", events[0]["start_at"][:10] >= TERM_START, events[0]["start_at"])

    init_db()
    result = svc.timetable_import(courses, TERM_START, TOTAL_WEEKS, raw_text=data["text"])
    proposal = result["proposal"]
    check("生成 event_batch 提案", proposal["kind"] == "event_batch" and proposal["status"] == "pending",
          proposal["id"])

    approved = svc.proposal_approve(proposal["id"])
    created = len(svc.event_list("2026-09-01", "2027-03-01", 400))
    check("批准后事件落库", created == len(events), f"{created} vs {len(events)}")
    check("批准返回摘要", "日程" in approved.get("summary", ""), approved.get("summary", ""))

    try:
        svc.proposal_approve(proposal["id"])
        replay_rejected = False
    except ValueError:
        replay_rejected = True
    after = len(svc.event_list("2026-09-01", "2027-03-01", 400))
    check("重复批准被拒绝", replay_rejected and after == created, f"{after} vs {created}")

    failed = [name for name, ok, _ in checks if not ok]
    for name, ok, detail in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    print(f"\n{len(checks) - len(failed)}/{len(checks)} 通过" + ("" if not failed else f"，失败：{failed}"))
    print(f"临时库：{os.environ['LIFEOS_DB_PATH']}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
