"""课表解析：把 OCR 文本块还原成「课程 × 星期 × 具体时间 × 地点」，再展开成具体日程。

两种模式：
- grid：识别到「星期一…星期日」表头 + 左侧节次/时间列 → 按单元格取文本（最准）
- line：每行自带「周X + 第N节 + 课程名」→ 逐行解析（截图/手写混排时兜底）

设计约定（都是踩过坑的）：
- 左侧行标签如果写的是真实时间（8:30-9:20），直接用，不要映射到硬编码作息表；
- 单元格内的文字块可能跨多行（8:30-11:20 连上三节课），按「行号连续」聚合成一个单元格；
- 表头可能少识别一列（如「周一」整块丢失），用列间距推断，不要把所有内容塞进第一列；
- 时间是图上写的为准；课程名取「非元信息行」，不要把地点/备注当课名；
- 图上给的是具体日期（10/9-11/30、10/20、11/3）就按日期排，不要默认整学期 1-18 周。
"""
from __future__ import annotations

import re
import statistics
import unicodedata
from datetime import date, timedelta

WEEKDAY_LABEL = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}
WEEKDAY_CHARS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7,
                 "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7}

# 常见作息：每节课 45 分钟，课间 10 分钟（仅在课表只写「第N节」、没写具体时间时兜底）
PERIOD_START = {
    1: "08:00", 2: "08:55", 3: "10:00", 4: "10:55", 5: "14:00",
    6: "14:55", 7: "16:00", 8: "16:55", 9: "19:00", 10: "19:55",
}

DEFAULT_SLOT_MIN = 50  # 只给了开始时间、又推不出结束时间时，按一节课估算
_DASH = r"[-~–—－]"


def _add_minutes(hhmm: str, minutes: int) -> str:
    hour, minute = (int(x) for x in hhmm.split(":"))
    total = hour * 60 + minute + minutes
    return f"{(total // 60) % 24:02d}:{total % 60:02d}"


def _minutes(hhmm: str) -> int:
    hour, minute = (int(x) for x in hhmm.split(":")[:2])
    return hour * 60 + minute


def _hm(hour: str | int, minute: str | int) -> str:
    return f"{int(hour):02d}:{int(minute):02d}"


def _period_range(start_period: int, end_period: int | None = None) -> tuple[str, str]:
    end_period = end_period or start_period
    start = PERIOD_START.get(start_period, "08:00")
    count = max(1, end_period - start_period + 1)
    duration = 45 * count + 10 * (count - 1)
    return start, _add_minutes(start, duration)


def _norm(text: str) -> str:
    """全角→半角、统一空白。便于正则只写一种写法。"""
    s = unicodedata.normalize("NFKC", text or "")
    return s.replace("\u3000", " ")


def _clean(text: str) -> str:
    return re.sub(r"\s+", "", _norm(text))


# ---------------------------------------------------------------- 正则表
_HEADER = re.compile(r"^(?:星期|周|礼拜)\s*([一二三四五六日天1-7])$")
_HEADER_BROKEN = re.compile(r"^(?:星期|周|礼拜)\s*[-~–—_]$")
_ROW_LABEL = re.compile(r"第?\s*(\d{1,2})\s*(?:[-~–—－至]\s*(\d{1,2}))?\s*节")
_TIME_RANGE = re.compile(rf"(\d{{1,2}})\s*:\s*(\d{{2}})\s*{_DASH}\s*(\d{{1,2}})\s*:\s*(\d{{2}})")
_TIME_OPEN = re.compile(rf"(\d{{1,2}})\s*:\s*(\d{{2}})\s*{_DASH}\s*(?!\d)")
_TIME_ANY = re.compile(r"(\d{1,2})\s*:\s*(\d{2})")
_MD_RANGE = re.compile(
    rf"(\d{{1,2}})\s*(?:/|月)\s*(\d{{1,2}})\s*日?\s*{_DASH}\s*(\d{{1,2}})\s*(?:/|月)\s*(\d{{1,2}})\s*日?")
_MD = re.compile(r"(\d{1,2})\s*(?:/|月)\s*(\d{1,2})\s*日?")
# 注意 lookbehind：图中「11/30 周—」会被去空白粘成「11/30周」，不能当成第 30 周
_WEEKS = re.compile(r"(?<![\d/月])(\d{1,2})\s*[-~–—至]\s*(\d{1,2})\s*周")
_SINGLE_WEEK = re.compile(r"(?<![\d/月])第?\s*(\d{1,2})\s*周")
_PARITY = re.compile(r"单周|双周|[（(]\s*[单双]\s*[)）]|单数周|双数周")
_ROOM = re.compile(
    r"(\d{1,2}[ \t]*[A-Za-z][ \t]*-[ \t]*\d{2,4}"             # 6B-515
    r"|\d{1,2}[ \t]*[A-Za-z]\d{2,4}"                           # 6B718
    r"|[A-Za-z][ \t]*-[ \t]*\d{2,4}"                           # A-301
    r"|(?:[一二三四五六七八九十\d]{1,2}[ \t]*)?教[ \t]*[一二三四五六七八九十\d]{0,3}[ \t]*-?[ \t]*\d{2,4}"
    r"|[\u4e00-\u9fa5]{0,6}(?:楼|馆|中心|教室|操场|体育场|报告厅|实验室)"
    r"(?:[ \t]*-?[ \t]*\d{2,4})?)")
_TEACHER = re.compile(r"([\u4e00-\u9fa5]{1,3})(?:老师|教授|讲师|助教)")
_NOTE = re.compile(r"以任课教师通知为准|以老师通知为准|另行通知|待定|TBD", re.I)
_WEEKDAY_ECHO = re.compile(r"^\s*(?:星期|周|礼拜)\s*[一二三四五六日天1-7—–\-_~]")
_PERIOD_WORD = re.compile(r"第?\d{1,2}\s*(?:[-~–—－]\s*\d{1,2})?\s*节")
_BAD_TITLE = re.compile(r"^(课程表|课表|时间表|节次|时间|星期|上午|下午|晚上|备注|学期|周次)$")
_PLACE_WORDS = {
    "stadium", "gym", "gymnasium", "lab", "laboratory", "library", "hall", "auditorium",
    "field", "court", "pool", "classroom", "room", "campus", "building", "playground",
    "操场", "体育馆", "体育场", "图书馆", "教室", "报告厅", "实验室", "教学楼", "食堂",
}

_META_PATTERNS = (_TIME_RANGE, _TIME_OPEN, _TIME_ANY, _MD_RANGE, _MD, _WEEKS, _SINGLE_WEEK,
                  _PARITY, _ROOM, _TEACHER, _PERIOD_WORD, _NOTE)


# ---------------------------------------------------------------- 小工具
def _median(values: list[float], default: float = 0.0) -> float:
    return statistics.median(values) if values else default


def _weeks_of(text: str) -> tuple[int, int, str | None]:
    weeks_start, weeks_end, parity = 1, 18, None
    found = _WEEKS.search(text)
    if found:
        weeks_start, weeks_end = int(found.group(1)), int(found.group(2))
    else:
        single = _SINGLE_WEEK.search(text)
        if single:
            weeks_start = weeks_end = int(single.group(1))
    if "单周" in text or "单数周" in text or re.search(r"[（(]\s*单\s*[)）]", text):
        parity = "odd"
    elif "双周" in text or "双数周" in text or re.search(r"[（(]\s*双\s*[)）]", text):
        parity = "even"
    return weeks_start, weeks_end, parity


def _md_items(text: str) -> tuple[list[tuple[tuple[int, int], tuple[int, int]]], list[tuple[int, int]]]:
    """拆出「日期区间」和「离散日期」，返回 (ranges, days)，单位是 (月, 日)。"""
    ranges = [((int(m.group(1)), int(m.group(2))), (int(m.group(3)), int(m.group(4))))
              for m in _MD_RANGE.finditer(text)]
    rest = _MD_RANGE.sub(" ", text)
    days = [(int(m.group(1)), int(m.group(2))) for m in _MD.finditer(rest)]
    return ranges, days


def _year_for(month: int, academic_year_start: int | None) -> int:
    if not academic_year_start:
        return date.today().year
    # 学年从 8/9 月开始：8-12 月属起始年，1-7 月属下一年
    return academic_year_start if month >= 8 else academic_year_start + 1


def _infer_academic_year(blocks: list[dict]) -> int | None:
    for block in blocks:
        text = _norm(block.get("text", ""))
        found = re.search(r"(20\d{2})\s*[/\-]\s*\d{2,4}", text)
        if found:
            return int(found.group(1))
    return None


def _dates_from(ranges, days, weekday: int, academic_year_start: int | None) -> list[str]:
    """把「10/9-11/30」「10/20、11/3」变成该列星期几的具体日期。"""
    out: list[date] = []
    for (month1, day1), (month2, day2) in ranges:
        try:
            cursor = date(_year_for(month1, academic_year_start), month1, day1)
            end = date(_year_for(month2, academic_year_start), month2, day2)
        except ValueError:
            continue
        if end < cursor:
            end = end.replace(year=end.year + 1)
        guard = 0
        while cursor <= end and guard < 400:
            if cursor.weekday() + 1 == weekday:
                out.append(cursor)
            cursor += timedelta(days=1)
            guard += 1
    for month, day in days:
        try:
            out.append(date(_year_for(month, academic_year_start), month, day))
        except ValueError:
            continue
    return sorted({d.isoformat() for d in out})


def _is_place_line(line: str) -> bool:
    tokens = [t for t in re.split(r"[\s/、,，()（）]+", line.strip()) if t]
    return bool(tokens) and any(t.lower() in _PLACE_WORDS for t in tokens) and all(
        t.lower() in _PLACE_WORDS or t.isdigit() for t in tokens)


def _find_location(text: str) -> str | None:
    found = _ROOM.search(text)
    if found:
        return re.sub(r"\s+", "", found.group(0))
    for line in text.splitlines():
        # 纯英文/中文场所名（Stadium、体育馆、Lab），别把「10/20、11/3」当成地点
        if _is_place_line(line):
            return line.strip(" /、,，")
    return None


def _strip_meta(line: str) -> str:
    """去掉一行里的时间/日期/地点/周次/备注，剩下的就是课名候选。"""
    residual = line
    for pattern in _META_PATTERNS:
        residual = pattern.sub(" ", residual)
    residual = _WEEKDAY_ECHO.sub(" ", residual)
    residual = re.sub(r"\b(通常|一般|正常|上课|地点|教室)\b", " ", residual)
    residual = re.sub(r"[|/、,，;；:：()（）\[\]【】·•]+", " ", residual)
    return re.sub(r"\s+", " ", residual).strip()


# ---------------------------------------------------------------- 单元格解析
def parse_cell(text: str) -> dict | None:
    """解析一个表格单元格（可能多行）。时间/地点/课名/日期都按图上原文，不猜。"""
    raw = (text or "").strip()
    if not raw:
        return None
    normalized = _norm(raw)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in normalized.splitlines()]
    lines = [ln for ln in lines if ln]

    weeks_start, weeks_end, parity = _weeks_of(normalized)

    default_time: tuple[str, str | None] | None = None
    segments: list[dict] = []       # 有具体日期的时间段（例外日期）
    pending_ranges: list = []
    pending_days: list = []
    leftover_ranges: list = []
    leftover_days: list = []
    leftovers: list[str] = []

    for line in lines:
        ranges, days = _md_items(line)
        has_date = bool(ranges or days)
        time_range = _TIME_RANGE.search(line)
        if time_range:
            times: tuple[str, str | None] = (_hm(time_range.group(1), time_range.group(2)),
                                             _hm(time_range.group(3), time_range.group(4)))
        else:
            open_time = _TIME_OPEN.search(line)
            if open_time:
                times = (_hm(open_time.group(1), open_time.group(2)), None)
            else:
                single = _TIME_ANY.search(line)
                times = (_hm(single.group(1), single.group(2)), None) if single else None

        looks_bare_time = bool(times) and not _strip_meta(line) and not has_date

        if has_date and times:
            segments.append({"ranges": ranges, "days": days,
                             "start": times[0], "end": times[1]})
            continue
        if has_date:
            pending_ranges.extend(ranges)
            pending_days.extend(days)
            continue
        if times:
            if looks_bare_time and segments and segments[-1]["end"] is None:
                # OCR 把「15:30-18:20」拆成了两行：15:30- / 18:20
                segments[-1]["end"] = times[0]
                continue
            if "通常" in line or "一般" in line or "正常" in line:
                # 「通常 9:30-11:20」是常规节奏；前面的日期约束留着做范围
                default_time = times
                leftover_ranges.extend(pending_ranges)
                leftover_days.extend(pending_days)
                pending_ranges, pending_days = [], []
                continue
            if pending_ranges or pending_days:
                segments.append({"ranges": pending_ranges, "days": pending_days,
                                 "start": times[0], "end": times[1]})
                pending_ranges, pending_days = [], []
                continue
            if default_time is None:
                default_time = times
            continue

    leftover_ranges.extend(pending_ranges)
    leftover_days.extend(pending_days)

    location = _find_location(normalized)
    teacher_match = _TEACHER.search(normalized)
    teacher = teacher_match.group(1) if teacher_match else None

    title_lines: list[str] = []
    for line in lines:
        if _NOTE.search(line) or _is_place_line(line):
            continue
        residual = _strip_meta(line)
        if not residual or _BAD_TITLE.match(residual):
            continue
        non_meta_len = len(re.sub(r"\s+", "", line))
        if non_meta_len and len(residual.replace(" ", "")) / non_meta_len >= 0.45:
            title_lines.append(line.strip(" /|,，、:："))
        else:
            leftovers.append(residual)

    title = ""
    for index, line in enumerate(title_lines):
        if index and title.endswith("-"):
            title += line
        elif title:
            title += " " + line
        else:
            title = line
    if not title and leftovers:
        title = max(leftovers, key=len)
    title = re.sub(r"\s+", " ", title).strip(" -/、,，.。:：")
    if not title:
        return None

    return {
        "title": title,
        "weeks_start": weeks_start,
        "weeks_end": weeks_end,
        "parity": parity,
        "location": location,
        "teacher": teacher,
        "default_time": default_time,
        "segments": segments,
        "ranges": leftover_ranges,
        "days": leftover_days,
        "raw": raw,
    }


# ---------------------------------------------------------------- 行/列识别
def _parse_row_label(text: str) -> dict | None:
    flat = _clean(text)
    periods = None
    label = _ROW_LABEL.search(flat)
    if label:
        start = int(label.group(1))
        end = int(label.group(2)) if label.group(2) else start
        periods = (start, min(end, start + 6))
    time_range = _TIME_RANGE.search(flat)
    times = None
    if time_range:
        times = (_hm(time_range.group(1), time_range.group(2)),
                 _hm(time_range.group(3), time_range.group(4)))
    else:
        open_time = _TIME_OPEN.search(flat)
        if open_time:
            times = (_hm(open_time.group(1), open_time.group(2)), None)
        else:
            single = _TIME_ANY.search(flat) if periods is None else None
            if single:
                times = (_hm(single.group(1), single.group(2)), None)
    if not periods and not times:
        return None
    if times and times[1] is None:
        times = (times[0], _add_minutes(times[0], DEFAULT_SLOT_MIN))
    if not times:
        times = _period_range(*periods)
    return {"periods": periods, "time": times}


def _is_meta_block(block: dict) -> bool:
    flat = _clean(block.get("text"))
    return bool(_HEADER.match(flat) or _HEADER_BROKEN.match(flat) or _parse_row_label(flat))


def _has_body(blocks: list[dict], left: float, right: float, label_right: float) -> bool:
    for block in blocks:
        center = (block["x0"] + block["x1"]) / 2
        if not (left <= center < right):
            continue
        if center < label_right or _is_meta_block(block):
            continue
        return True
    return False


def _detect_columns(blocks: list[dict], width: int, height: int, warnings: list[str],
                    label_right: float = 0.0) -> tuple[dict[int, tuple[float, float]], float, set[int]]:
    candidates: list[dict] = []
    for block in blocks:
        flat = _clean(block.get("text"))
        center_x = (block["x0"] + block["x1"]) / 2
        center_y = (block["y0"] + block["y1"]) / 2
        match = _HEADER.match(flat)
        if match:
            candidates.append({"weekday": WEEKDAY_CHARS[match.group(1)], "x": center_x, "y": center_y})
        elif _HEADER_BROKEN.match(flat):
            candidates.append({"weekday": None, "x": center_x, "y": center_y})
    if len(candidates) < 4:
        return {}, 0.0, set()

    top = min(item["y"] for item in candidates)
    candidates = [item for item in candidates if item["y"] - top <= max(25.0, height * 0.05)]
    if len(candidates) < 4:
        return {}, 0.0, set()
    candidates.sort(key=lambda item: item["x"])

    known = [item for item in candidates if item["weekday"]]
    if len(known) < 3:
        return {}, 0.0, set()
    gaps = [b["x"] - a["x"] for a, b in zip(known, known[1:]) if b["x"] - a["x"] > 10]
    if not gaps:
        return {}, 0.0, set()
    gap = _median(gaps, 300.0)

    # 表头被打成「周—」等乱码时，按左右已知列补
    for item in candidates:
        if item["weekday"]:
            continue
        prev = next((c for c in reversed(known) if c["x"] < item["x"]), None)
        nxt = next((c for c in known if c["x"] > item["x"]), None)
        guess = None
        if prev and nxt:
            guess = prev["weekday"] + 1 if nxt["weekday"] - prev["weekday"] == 2 else (
                prev["weekday"] + nxt["weekday"]) // 2
        elif prev:
            guess = prev["weekday"] + 1
        elif nxt:
            guess = nxt["weekday"] - 1
        if guess and 1 <= guess <= 7:
            item["weekday"] = guess

    seen: set[int] = set()
    unique: list[dict] = []
    for item in candidates:
        if item["weekday"] and item["weekday"] not in seen:
            seen.add(item["weekday"])
            unique.append(item)
    candidates = unique
    if len(candidates) < 4:
        return {}, 0.0, set()

    header_ids = {id(block) for block in blocks if _HEADER.match(_clean(block.get("text")))
                  or _HEADER_BROKEN.match(_clean(block.get("text")))}
    header_bottom = max(block["y1"] for block in blocks if id(block) in header_ids)

    # 缺列推断：整块表头丢失时，按等宽列向外补，且该位置确实有正文
    def add_side(side: int) -> None:
        nonlocal candidates
        while True:
            edge = min(candidates, key=lambda c: c["x"]) if side < 0 else max(candidates, key=lambda c: c["x"])
            target_day = edge["weekday"] + side
            if not 1 <= target_day <= 7:
                return
            x = edge["x"] + side * gap
            left, right = x - gap / 2, x + gap / 2
            if right < 0 or left > width:
                return
            if not _has_body(blocks, left, right, label_right):
                return
            candidates.append({"weekday": target_day, "x": x, "y": edge["y"]})
            warnings.append(f"表头缺「{WEEKDAY_LABEL[target_day]}」，已按列间距推断出该列")

    add_side(-1)
    add_side(1)

    candidates.sort(key=lambda c: c["x"])
    columns: dict[int, tuple[float, float]] = {}
    for index, item in enumerate(candidates):
        left = item["x"] - gap / 2 if index == 0 else (candidates[index - 1]["x"] + item["x"]) / 2
        right = (item["x"] + gap / 2 if index == len(candidates) - 1
                 else (item["x"] + candidates[index + 1]["x"]) / 2)
        columns[item["weekday"]] = (max(0.0, left), min(float(width), right))
    return columns, header_bottom, header_ids


def _detect_rows(blocks: list[dict], label_right: float, height: float) -> tuple[list[dict], set[int]]:
    labels: list[dict] = []
    for block in blocks:
        if (block["x0"] + block["x1"]) / 2 > label_right:
            continue
        parsed = _parse_row_label(block.get("text", ""))
        if not parsed:
            continue
        labels.append({"y": (block["y0"] + block["y1"]) / 2, "periods": parsed["periods"],
                       "time": parsed["time"], "text": _clean(block.get("text"))})
    if len(labels) < 3:
        return [], set()
    labels.sort(key=lambda item: item["y"])

    # 同一行常被打成两个标签（「第1-2节」+「08:00-09:40」），按 y 距离合并
    merge_gap = max(20.0, height * 0.035)
    merged: list[dict] = []
    for label in labels:
        if merged and abs(label["y"] - merged[-1]["y"]) < merge_gap:
            keep = merged[-1]
            keep["periods"] = keep["periods"] or label["periods"]
            keep["time"] = keep["time"] or label["time"]
            keep["text"] = keep["text"] + label["text"]
            keep["y"] = (keep["y"] + label["y"]) / 2
            continue
        merged.append(dict(label))
    labels = merged
    if len(labels) < 3:
        return [], set()

    ids: set[int] = set()
    for block in blocks:
        if (block["x0"] + block["x1"]) / 2 <= label_right and _parse_row_label(block.get("text", "")):
            ids.add(id(block))

    rows: list[dict] = []
    for index, label in enumerate(labels):
        top = 0.0 if index == 0 else (labels[index - 1]["y"] + label["y"]) / 2
        bottom = float(height) if index == len(labels) - 1 else (label["y"] + labels[index + 1]["y"]) / 2
        rows.append({"y0": top, "y1": bottom,
                     "start_time": label["time"][0], "end_time": label["time"][1],
                     "label": label["text"]})
    return rows, ids


# ---------------------------------------------------------------- 课程组装
def _courses_from_cell(parsed: dict, weekday: int, rows: list[dict], first: int, last: int,
                       academic_year_start: int | None, warnings: list[str]) -> list[dict]:
    row_start = rows[first]["start_time"]
    row_end = rows[last]["end_time"]
    default_start, default_end = row_start, row_end
    if parsed.get("default_time"):
        start, end = parsed["default_time"]
        default_start = start or row_start
        default_end = end or row_end
    if _minutes(default_end) <= _minutes(default_start):
        default_end = _add_minutes(default_start, DEFAULT_SLOT_MIN)
        warnings.append(f"「{parsed['title']}」结束时间缺失，按 {DEFAULT_SLOT_MIN} 分钟估算")

    base = {
        "title": parsed["title"],
        "weekday": weekday,
        "weekday_label": WEEKDAY_LABEL[weekday],
        "weeks_start": parsed["weeks_start"],
        "weeks_end": parsed["weeks_end"],
        "parity": parsed["parity"],
        "location": parsed.get("location"),
        "teacher": parsed.get("teacher"),
        "periods": rows[first]["label"] if first == last else f"{rows[first]['label']}~{rows[last]['label']}",
        "raw": parsed.get("raw"),
    }

    results: list[dict] = []
    span_dates = _dates_from(parsed.get("ranges") or [], [], weekday, academic_year_start)
    day_dates = _dates_from([], parsed.get("days") or [], weekday, academic_year_start)
    segments = parsed.get("segments") or []
    has_dates = bool(span_dates or day_dates or segments)

    # 1) 图上给了日期区间 → 只排这些日期，用默认时间
    if span_dates:
        results.append({**base, "dates": span_dates, "start_time": default_start,
                        "end_time": default_end, "priority": 0})
    elif day_dates and not segments:
        results.append({**base, "dates": day_dates, "start_time": default_start,
                        "end_time": default_end, "priority": 0})
    # 2) 完全没有日期约束 → 按周次排；有「通常」节奏且日期只在例外日期上 → 也保留整学期默认
    if not has_dates or (parsed.get("default_time") and not span_dates and not day_dates):
        results.append({**base, "start_time": default_start, "end_time": default_end})

    # 3) 例外日期（图上单独标了时间）→ 覆盖同一天的默认安排
    for segment in parsed.get("segments") or []:
        dates = _dates_from(segment.get("ranges") or [], segment.get("days") or [],
                            weekday, academic_year_start)
        if not dates:
            continue
        start = segment.get("start") or default_start
        end = segment.get("end") or default_end
        if _minutes(end) <= _minutes(start):
            end = _add_minutes(start, DEFAULT_SLOT_MIN)
        results.append({**base, "dates": dates, "start_time": start,
                        "end_time": end, "priority": 1})
    return results


def _block_flags(text: str) -> dict:
    flat = _clean(text)
    has_time = bool(_TIME_RANGE.search(flat) or _TIME_ANY.search(flat))
    has_date = bool(_MD_RANGE.search(flat) or _MD.search(flat))
    has_room = bool(_ROOM.search(flat))
    is_note = bool(_NOTE.search(flat))
    is_place = flat.lower() in _PLACE_WORDS or all(
        token.lower() in _PLACE_WORDS or token.isdigit()
        for token in re.split(r"[\s/、,，()（）]+", flat) if token)
    residual = _strip_meta(text)
    is_title = bool(residual) and not has_time and not has_date and not has_room and not is_note and not is_place
    return {"has_time": has_time, "has_date": has_date, "has_room": has_room,
            "is_title": is_title, "is_place": is_place}


def _group_cells(column_blocks: list[dict], rows: list[dict]) -> list[tuple[int, int, list[dict]]]:
    """把一列里的文字块聚成单元格。

    跨行课程（8:30-11:20 连上三节）要合并，同一列里紧挨着的两门课又要分开：
    - 行号连续 → 可能是同一个单元格；
    - 已经读到时间/地点，又冒出一行「课名样式」的文字 → 是新课程，另起一格。
    """
    items: list[tuple[int, dict]] = []
    for block in column_blocks:
        center = (block["y0"] + block["y1"]) / 2
        index = next((i for i, row in enumerate(rows) if row["y0"] <= center < row["y1"]), None)
        if index is None:
            index = min(range(len(rows)),
                        key=lambda i: abs((rows[i]["y0"] + rows[i]["y1"]) / 2 - center))
        items.append((index, block))
    items.sort(key=lambda item: (item[0], item[1]["y0"]))

    groups: list[dict] = []
    for row_index, block in items:
        flags = _block_flags(block.get("text", ""))
        if groups:
            current = groups[-1]
            adjacent = row_index <= current["max"] + 1
            starts_new = (flags["is_title"] and current["has_time"]
                          and (current["has_room"] or len(current["blocks"]) >= 4))
            if adjacent and not starts_new:
                current["blocks"].append(block)
                current["min"] = min(current["min"], row_index)
                current["max"] = max(current["max"], row_index)
                for key in ("has_time", "has_date", "has_room"):
                    current[key] = current[key] or flags[key]
                continue
        groups.append({"min": row_index, "max": row_index, "blocks": [block],
                       "has_time": flags["has_time"], "has_date": flags["has_date"],
                       "has_room": flags["has_room"]})
    return [(g["min"], g["max"], g["blocks"]) for g in groups]


def parse(blocks: list[dict], width: int, height: int) -> dict:
    warnings: list[str] = []
    courses: list[dict] = []
    blocks = [b for b in blocks if (b.get("text") or "").strip()]
    academic_year_start = _infer_academic_year(blocks)

    columns: dict[int, tuple[float, float]] = {}
    header_bottom = 0.0
    header_ids: set[int] = set()

    # 先粗估左侧标签列宽度，依赖列检测时做「是否有正文」的判断
    rough_label_right = width * 0.2
    for label_right in (rough_label_right, width * 0.26):
        columns, header_bottom, header_ids = _detect_columns(
            blocks, width, height, warnings, label_right)
        if columns:
            break

    label_right = min((left for left, _ in columns.values()), default=width * 0.25)
    rows, row_ids = _detect_rows(blocks, label_right, height) if columns else ([], set())

    if columns and rows:
        for weekday, (left, right) in sorted(columns.items()):
            column_blocks = []
            for block in blocks:
                if id(block) in header_ids or id(block) in row_ids:
                    continue
                center_x = (block["x0"] + block["x1"]) / 2
                center_y = (block["y0"] + block["y1"]) / 2
                if not (left <= center_x < right) or center_y <= header_bottom:
                    continue
                column_blocks.append(block)
            if not column_blocks:
                continue
            for first, last, cell_blocks in _group_cells(column_blocks, rows):
                cell_blocks = sorted(cell_blocks, key=lambda b: (b["y0"], b["x0"]))
                text = "\n".join(block["text"] for block in cell_blocks)
                parsed = parse_cell(text)
                if not parsed:
                    continue
                courses.extend(_courses_from_cell(parsed, weekday, rows, first, last,
                                                  academic_year_start, warnings))
        mode = "grid" if courses else "none"
        if not courses:
            warnings.append("表格线/列位置读到了，但单元格里没认出课程")
    else:
        seen: set[tuple] = set()
        for block in blocks:
            flat = _clean(block.get("text"))
            match = re.search(r"(?:星期|周|礼拜)\s*([一二三四五六日天])", _norm(block.get("text")))
            if not match:
                continue
            parsed = parse_cell(block.get("text", ""))
            row = _parse_row_label(block.get("text", ""))
            if not parsed or not row:
                continue
            weekday = WEEKDAY_CHARS[match.group(1)]
            start_time, end_time = row["time"]
            key = (parsed["title"], weekday, start_time)
            if key in seen:
                continue
            seen.add(key)
            parsed.update({
                "weekday": weekday,
                "weekday_label": WEEKDAY_LABEL[weekday],
                "start_time": start_time,
                "end_time": end_time,
                "periods": flat,
            })
            courses.append(parsed)
        mode = "line" if courses else "none"
        if not courses:
            warnings.append("没有识别出「星期 + 节次」，可能是表头缺失或图片过于倾斜")

    # 同一门课、同一星期、同一开始时间的重复块合并（OCR 偶发重复）
    merged: dict[tuple, dict] = {}
    for course in courses:
        key = (course["title"], course["weekday"], course["start_time"],
               tuple(course.get("dates") or ()))
        if key in merged:
            keep = merged[key]
            if not keep.get("dates") and not course.get("dates"):
                keep["weeks_start"] = min(keep["weeks_start"], course["weeks_start"])
                keep["weeks_end"] = max(keep["weeks_end"], course["weeks_end"])
            keep["priority"] = max(keep.get("priority", 0), course.get("priority", 0))
            continue
        merged[key] = course
    courses = sorted(merged.values(),
                     key=lambda c: (c["weekday"], c["start_time"], c["title"]))

    if courses and not any(c.get("dates") for c in courses) and all(
            c["weeks_start"] == 1 and c["weeks_end"] == 18 for c in courses):
        warnings.append("没有读到周次/日期信息，默认按第 1-18 周全排")
    if courses and not any(c.get("location") for c in courses):
        warnings.append("没有识别到上课地点")

    term = infer_term(courses)
    return {"courses": courses, "warnings": warnings, "mode": mode, "term": term,
            "grid": {"columns": {str(k): v for k, v in columns.items()}, "rows": rows}}


def infer_term(courses: list[dict]) -> dict:
    """有具体日期时，用最早日期反推学期第一周周一，避免按「今天」排到错误周次。"""
    dates = sorted(d for c in courses for d in (c.get("dates") or []))
    if not dates:
        return {}
    first = date.fromisoformat(dates[0])
    monday = first - timedelta(days=first.weekday())
    # 只标了 10 月以后的例外日期时，第 1 周通常早在 9 月初就开始了
    if first.month >= 10:
        sep1 = date(first.year, 9, 1)
        monday = min(monday, sep1 - timedelta(days=sep1.weekday()))
    last = date.fromisoformat(dates[-1])
    weeks = min(30, max(1, ((last - monday).days // 7) + 1))
    return {"start": monday.isoformat(), "weeks": max(weeks, 16), "inferred": True}


def parse_text(text: str) -> list[dict]:
    """纯文本课表：每行形如「周三 第3-4节 高等数学 教三301 1-16周」。"""
    courses: list[dict] = []
    seen: set[tuple] = set()
    for line in (text or "").splitlines():
        match = re.search(r"(?:星期|周|礼拜)\s*([一二三四五六日天])", _norm(line))
        if not match:
            continue
        parsed = parse_cell(line)
        row = _parse_row_label(line)
        if not parsed or not row:
            continue
        weekday = WEEKDAY_CHARS[match.group(1)]
        start_time, end_time = row["time"]
        key = (parsed["title"], weekday, start_time)
        if key in seen:
            continue
        seen.add(key)
        parsed.update({
            "weekday": weekday,
            "weekday_label": WEEKDAY_LABEL[weekday],
            "start_time": start_time,
            "end_time": end_time,
            "periods": f"第{row['periods'][0]}-{row['periods'][1]}节" if row["periods"] else _clean(line),
        })
        courses.append(parsed)
    return sorted(courses, key=lambda c: (c["weekday"], c["start_time"]))


def expand(courses: list[dict], term_start: str | None = None, total_weeks: int = 18) -> list[dict]:
    start = date.fromisoformat(term_start) if term_start else date.today()
    start = start - timedelta(days=start.weekday())  # 对齐到周一
    picked: dict[tuple, tuple[int, dict]] = {}

    def push(course: dict, day: date, week: int | None) -> None:
        event = {
            "title": course["title"],
            "kind": "study",
            "start_at": f"{day.isoformat()}T{course['start_time']}:00",
            "end_at": f"{day.isoformat()}T{course['end_time']}:00",
            "location": course.get("location"),
            "impact_level": "medium",
            "week": week,
            "teacher": course.get("teacher"),
        }
        key = (course["title"], day.isoformat())
        priority = int(course.get("priority") or 0)
        if key not in picked or priority >= picked[key][0]:
            picked[key] = (priority, event)

    for course in courses:
        dates = course.get("dates") or []
        if dates:
            for value in dates:
                day = date.fromisoformat(value)
                week = (day - start).days // 7 + 1 if day >= start else None
                push(course, day, week)
            continue
        first_week = max(1, int(course.get("weeks_start") or 1))
        last_week = min(int(course.get("weeks_end") or total_weeks), total_weeks)
        parity = course.get("parity")
        for week in range(first_week, last_week + 1):
            if parity == "odd" and week % 2 == 0:
                continue
            if parity == "even" and week % 2 == 1:
                continue
            day = start + timedelta(days=(week - 1) * 7 + (int(course["weekday"]) - 1))
            push(course, day, week)

    events = [event for _, event in picked.values()]
    events.sort(key=lambda event: event["start_at"])
    return events
