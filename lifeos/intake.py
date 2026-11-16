"""统一输入理解层。

Agent 负责把自然语言拆成结构化 items（goal/task/event/preference/health/journal），
本模块负责：
1) 兜底解析（模型不可用或用户直接在 UI 快捷录入时）；
2) 风险分级路由：低风险直接写库，高风险生成 proposal 等用户批准；
3) 记录 interaction_records，保证"说过的话"可追溯。

设计原则：这里不猜。任何无法确定的字段都留空或走确认，不写脏数据。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from . import services as svc
from .db import days_between, today_str

ITEM_KINDS = ("goal", "task", "event", "preference", "health", "journal", "query",
              "correction", "note")

WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

CATEGORY_HINTS = [
    ("health", ("健身", "跑步", "睡眠", "运动", "体检", "饮食", "减脂", "瑜伽", "游泳")),
    ("study", ("学习", "考试", "复习", "英语", "口语", "背单词", "课程", "论文", "读书")),
    ("work", ("工作", "项目", "会议", "汇报", "客户", "面试", "实习", "需求")),
    ("social", ("聚会", "朋友", "家人", "生日", "约饭", "婚礼")),
    ("finance", ("预算", "记账", "存钱", "理财", "报销")),
    ("life", ("搬家", "打扫", "购物", "水电", "快递", "宠物")),
]

HIGH_SENSITIVITY_HINTS = ("抑郁", "焦虑", "失眠", "吃药", "病史", "医院的诊断", "经期", "体重")


# ---------------------------------------------------------------- 日期 / 时长解析

def _base_date(base: date | None = None) -> date:
    return base or date.today()


def parse_date_expr(text: str, base: date | None = None) -> dict:
    """解析中文日期表达，返回 {date, explicit, text}。解析不出来时 explicit=False。"""
    base = _base_date(base)
    raw = text or ""

    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", raw)
    if m:
        try:
            return {"date": date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat(),
                    "explicit": True, "text": m.group(0)}
        except ValueError:
            pass

    m = re.search(r"(?<!\d)(\d{1,2})[-/月](\d{1,2})[日号]?", raw)
    if m:
        try:
            candidate = date(base.year, int(m.group(1)), int(m.group(2)))
            if candidate < base - timedelta(days=1):
                candidate = date(base.year + 1, int(m.group(1)), int(m.group(2)))
            return {"date": candidate.isoformat(), "explicit": True, "text": m.group(0)}
        except ValueError:
            pass

    offsets = {"大后天": 3, "后天": 2, "明天": 1, "明日": 1, "今天": 0, "今日": 0, "今晚": 0, "明晚": 1}
    for word, offset in offsets.items():
        if word in raw:
            return {"date": (base + timedelta(days=offset)).isoformat(), "explicit": True, "text": word}

    m = re.search(r"(下{1,2}|这|本)?(?:周|星期|礼拜)([一二三四五六日天])", raw)
    if m:
        prefix = m.group(1) or ""
        target = WEEKDAY_MAP[m.group(2)]
        delta = (target - base.weekday()) % 7
        if prefix.startswith("下"):
            delta += 7
            if delta == 7 and target <= base.weekday():
                delta = 7 + ((target - base.weekday()) % 7)
        elif prefix in ("这", "本"):
            pass
        elif delta == 0:
            delta = 7
        return {"date": (base + timedelta(days=delta)).isoformat(), "explicit": True, "text": m.group(0)}

    if "下周" in raw or "下星期" in raw or "下礼拜" in raw:
        delta = 7 - base.weekday()
        return {"date": (base + timedelta(days=delta)).isoformat(), "explicit": True, "text": "下周"}

    if "月底" in raw:
        nxt = date(base.year + (base.month == 12), base.month % 12 + 1, 1)
        return {"date": (nxt - timedelta(days=1)).isoformat(), "explicit": True, "text": "月底"}
    if "周末" in raw:
        delta = (5 - base.weekday()) % 7 or 7
        return {"date": (base + timedelta(days=delta)).isoformat(), "explicit": True, "text": "周末"}

    return {"date": None, "explicit": False, "text": ""}


def parse_time_expr(text: str) -> str | None:
    """解析 HH:MM / 晚上八点 / 下午3点半。返回 "HH:MM"。"""
    raw = text or ""

    m = re.search(r"(\d{1,2})[:：](\d{2})", raw)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        return f"{hour:02d}:{minute:02d}"

    m = re.search(r"(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*(\d{1,2}|[一二三四五六七八九十]{1,2})\s*[点時时](半|\d{1,2}分?)?", raw)
    if not m:
        return None
    period = m.group(1) or ""
    raw_hour = m.group(2)
    if raw_hour.isdigit():
        hour = int(raw_hour)
    else:
        hour = "零一二三四五六七八九十".index(raw_hour) if raw_hour in "零一二三四五六七八九十" else None
        if hour is None:
            return None
    minute_text = m.group(3) or ""
    minute = 30 if minute_text == "半" else int(re.sub(r"\D", "", minute_text) or 0)
    if period in ("下午", "傍晚", "晚上") and hour < 12:
        hour += 12
    if period == "中午" and hour < 11:
        hour += 12
    if period == "凌晨" and hour == 12:
        hour = 0
    if not period:
        if hour <= 6:
            hour += 12
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def parse_duration_min(text: str) -> int | None:
    raw = text or ""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(分钟|分|小时|钟头|h|min)", raw, re.IGNORECASE)
    if m:
        value = float(m.group(1))
        unit = m.group(2).lower()
        return int(round(value * 60)) if unit in ("小时", "钟头", "h") else int(round(value))
    if "半小时" in raw:
        return 30
    if "一个半小时" in raw or "一小时半" in raw:
        return 90
    m = re.search(r"(两|二|三|四|五|六|七|八|九|十)\s*(个)?\s*(小时|钟头)", raw)
    if m:
        table = {"两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        return table[m.group(1)] * 60
    return None


# ---------------------------------------------------------------- 健康字段解析

_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
           "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "半": 0.5}

_HEALTH_NUM = r"(\d+(?:\.\d+)?|[零一二两三四五六七八九十半]{1,3})"


def _cn_number(value: str | None) -> float | None:
    """把「5 / 五 / 两 / 十二 / 半」转成数字；识别不了返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    if text in _CN_NUM:
        return float(_CN_NUM[text])
    if len(text) == 2 and text[0] == "十":
        return 10.0 + _CN_NUM.get(text[1], 0)
    if len(text) == 3 and text[1] == "十":
        head, tail = _CN_NUM.get(text[0]), _CN_NUM.get(text[2])
        if head is not None and tail is not None:
            return head * 10 + tail
    return None


def _minutes(value: float | None, unit: str) -> float | None:
    if value is None:
        return None
    return round(value * 60) if unit in ("小时", "钟头", "h") else round(value)


MOOD_HINTS = (
    ("很差", "很差"), ("不好", "低落"), ("低落", "低落"), ("焦虑", "焦虑"), ("紧张", "焦虑"),
    ("烦躁", "烦躁"), ("一般", "一般"), ("还行", "还行"), ("不错", "不错"), ("很好", "不错"),
    ("开心", "开心"), ("平静", "平静"), ("累", "tired"), ("疲惫", "tired"), ("乏", "tired"),
)


def parse_health_fields(text: str, base: date | None = None) -> dict:
    """从一句话里抽取可落库的健康记录（只抽明确说出来的数值）。"""
    raw = text or ""
    day = (base or date.today()).isoformat()
    records: list[dict] = []

    m = re.search(r"(?:只)?(?:睡了|睡眠时长|睡眠)\s*" + _HEALTH_NUM + r"\s*(?:个)?\s*(小时|钟头|h)", raw)
    if m:
        hours = _cn_number(m.group(1))
        if hours is not None and 0 < hours <= 24:
            quality = None
            qm = re.search(r"(?:睡眠)?质量\s*[=:：]?\s*([1-5一二三四五])", raw)
            if qm:
                quality = int(_cn_number(qm.group(1)) or 0) or None
            records.append({
                "record_type": "sleep", "value_num": hours, "quality": quality,
                "unit": "小时", "note": m.group(0),
            })

    m = re.search(r"精力\s*(?:只有|只有大概|大概|约|是)?\s*" + _HEALTH_NUM + r"\s*(?:分|/5|/10)?", raw)
    level = _cn_number(m.group(1)) if m else None
    if level is None and "精力" in raw:
        if re.search(r"精力\s*(?:很|特别|非常)?(?:差|不足|不行|耗尽)", raw):
            level = 1.0
        elif re.search(r"精力\s*(?:一般|还行|凑合)", raw):
            level = 3.0
        elif re.search(r"精力\s*(?:充沛|很好|不错|满格)", raw):
            level = 5.0
    if level is not None:
        if level > 5:  # 10 分制换算成 5 分制
            level = round(level / 2)
        if 1 <= level <= 5:
            records.append({
                "record_type": "energy", "value_num": float(level), "unit": "分",
                "note": m.group(0) if m else "精力自评",
            })

    mood = None
    mood_text = ""
    mm = re.search(r"(?:心情|情绪)\s*(?:有点|有些|比较|很|特别|不太)?\s*([^\s，。,.；;]{1,4})", raw)
    if mm:
        mood_text = mm.group(1)
        for word, mapped in MOOD_HINTS:
            if word in mood_text:
                mood = mapped
                break
    if mood is None:
        fm = re.search(r"(?:很|好|特别|非常|有点|太|感觉)累|疲惫|乏力", raw)
        if fm:
            mood = "tired"
            mood_text = fm.group(0)
    if mood and not mood_text:
        for word, mapped in MOOD_HINTS:
            if word in raw:
                mood_text = word
                break
    if mood:
        records.append({"record_type": "mood", "value_text": mood_text or mood, "note": None})

    m = re.search(r"(?:运动|跑步|跑了|健身|锻炼|游泳|骑车|瑜伽|散步|快走|走路)\s*(?:了)?\s*"
                  + _HEALTH_NUM + r"\s*(分钟|小时|钟头|h)", raw)
    if m:
        minutes = _minutes(_cn_number(m.group(1)), m.group(2))
        if minutes is not None and 0 <= minutes <= 1440:
            records.append({"record_type": "exercise", "value_num": minutes,
                            "unit": "分钟", "note": m.group(0)})

    m = re.search(r"(?:喝水|饮水|喝了)\s*" + _HEALTH_NUM + r"\s*(毫升|ml|杯)", raw, re.IGNORECASE)
    if m:
        amount = _cn_number(m.group(1))
        if amount is not None:
            unit = m.group(2).lower()
            ml = amount * 250 if unit == "杯" else amount
            if 0 < ml <= 10000:
                records.append({"record_type": "water", "value_num": ml,
                                "unit": "毫升", "note": m.group(0)})

    m = re.search(r"(?:屏幕|看电脑|对着电脑|刷手机|用电脑)\s*(?:时间)?\s*(?:有|是|大概|约)?\s*"
                  + _HEALTH_NUM + r"\s*(分钟|小时|钟头|h)", raw)
    if m:
        minutes = _minutes(_cn_number(m.group(1)), m.group(2))
        if minutes is not None and 0 <= minutes <= 1440:
            records.append({"record_type": "screen", "value_num": minutes,
                            "unit": "分钟", "note": m.group(0)})

    m = re.search(r"(?:学习|工作|加班|写论文|写代码)\s*(?:了)?\s*"
                  + _HEALTH_NUM + r"\s*(小时|钟头|h|分钟)", raw)
    if m:
        minutes = _minutes(_cn_number(m.group(1)), m.group(2))
        if minutes is not None and 0 <= minutes <= 1440:
            records.append({"record_type": "study_load", "value_num": minutes,
                            "unit": "分钟", "note": m.group(0)})

    return {"record_date": day, "records": records, "found": bool(records)}


def parse_recurrence(text: str) -> dict:
    """返回 {type: daily|weekdays|weekly|none, weekdays: [0..6], days: N}"""
    raw = text or ""
    if "工作日" in raw:
        return {"type": "weekdays", "weekdays": [0, 1, 2, 3, 4], "days": None}
    if re.search(r"每天|每日|天天|每一天", raw):
        days = None
        m = re.search(r"(\d{1,2})\s*天", raw)
        if m:
            days = int(m.group(1))
        for word, n in (("一周", 7), ("两周", 14), ("一个月", 30), ("一月", 30), ("半个月", 15), ("三个月", 90)):
            if word in raw:
                days = n
                break
        return {"type": "daily", "weekdays": None, "days": days}
    m = re.search(r"每(?:周|星期|礼拜)([一二三四五六日天])", raw)
    if m:
        return {"type": "weekly", "weekdays": [WEEKDAY_MAP[m.group(1)]], "days": None}
    return {"type": "none", "weekdays": None, "days": 1}


def guess_category(text: str) -> str:
    raw = text or ""
    for category, words in CATEGORY_HINTS:
        if any(word in raw for word in words):
            return category
    return "life"


_QUESTION_HINT = re.compile(
    r"(哪些|哪个|什么|多少|几个|几条|几件|多久|怎么样|如何|在哪里|什么时候|几点|还有吗|是不是|对不对|"
    r"进度|完成得|坚持得|我该|有必要|能不能|可不可以)")
_ACTION_HINT = re.compile(
    r"(提醒我|记一下|记录下来|记录一下|帮我安排|帮我排|帮我记|安排一下|计划一下|制定|创建|新建|"
    r"加一个|添加一个|以后.*(不要|别))")


def is_question(text: str) -> bool:
    """判断是不是"提问"（要回答），而不是"要我做事"（要落库）。"""
    raw = (text or "").strip()
    if not raw or _ACTION_HINT.search(raw):
        return False
    if raw.endswith(("?", "？")):
        return True
    return bool(_QUESTION_HINT.search(raw))


_CORRECTION_HINT = re.compile(
    r"(不对|错了|弄错|搞错|不准确|识别错|认错|看错|不是这个|不是我要|我说的是|应该是|"
    r"删掉刚才|删掉刚刚|删除刚才|删除刚刚|撤销|撤回|不用了|别记|别加|重新识别|再识别|重看)")


def is_correction(text: str) -> bool:
    """是不是在纠正我（含"你这个识别不准/删掉刚刚那个"），这类话绝不能当成新安排。"""
    raw = (text or "").strip()
    if not raw:
        return False
    if _CORRECTION_HINT.search(raw):
        return True
    # 「你把地点也识别成课程了」这种只在说我的错，不带任何新安排
    if re.search(r"你.{0,6}(识别|理解|记|看|读|听)", raw) and re.search(
            r"(错|不对|不准|不准确|有问题|离谱)", raw):
        return True
    if re.search(r"(刚才|刚刚|上一条|上一条消息)", raw) and re.search(
            r"(错|不对|不是|不准|删|取消|撤销)", raw):
        return True
    return False


def guess_kind(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return "task"
    if is_correction(raw):
        return "correction"
    if re.search(r"偏好|喜欢|不喜欢|习惯|口味|以后都|记住我|别再|以后.*(不要|别)|不要.{0,8}(安排|提醒)", raw):
        return "preference"
    if is_question(raw):
        return "query"
    # 「我明天早上要吃麦当劳！」这类自我感叹，不是让我建任务
    if (len(raw) <= 40 and re.search(r"(明天|今天|今晚|后天|下周)?(早上|中午|晚上|下午)?(我)?(要|想|打算)(吃|喝|去|买|玩)", raw)
            and not _ACTION_HINT.search(raw) and not re.search(r"提醒|记得|帮我|安排|记一下", raw)):
        return "note"
    if re.search(r"体检|身高|体重|血压|睡眠|心率|过敏|用药|病史|失眠|焦虑|精力|睡了|没睡|睡够|"
                 r"熬夜|很累|好累|特别累|疲惫|乏力|头痛|头疼|胃疼|不舒服|嗓子|感冒|发烧", raw):
        return "health"
    if re.search(r"日记|心情|感受|今天过得|记录一下今天", raw):
        return "journal"
    if re.search(r"目标|计划|想要|希望|打算|坚持|养成|提升|提高|改善|学会|戒掉|背单词|练口语|减脂", raw):
        return "goal"
    if re.search(r"会议|开会|面试|约会|聚会|生日|考试安排|出差|聚餐|上课|航班|火车|看医生|看牙|复诊|就诊|牙医|讲座|答辩|婚礼|演出|比赛|培训", raw):
        return "event"
    if re.search(r"提醒我|记得|要交|截止|提交|做完|完成", raw):
        return "task"
    return "task"


_LEAD_PREFIX = re.compile(
    r"^(帮我|请|麻烦|我想在|我想|我想要|我要|计划|安排|提醒我|记一下|记录一下)[,，\s]*")
_LEAD_SCOPE = re.compile(
    r"^(在)?(未来|接下来|最近)?(一|二|三|半|1|2|3)?\s*(个)?\s*(月|周|星期|天)内?[,，\s]*")
_LEAD_DATE = re.compile(
    r"^(今天|今日|明天|明日|后天|大后天|下周|这周|本周|周[一二三四五六日天]|星期[一二三四五六日天]|"
    r"礼拜[一二三四五六日天]|周末|月底|\d{1,2}月\d{1,2}[日号]?|\d{4}-\d{1,2}-\d{1,2})[,，\s]*")
_LEAD_TIME = re.compile(
    r"^(凌晨|早上|上午|中午|下午|傍晚|晚上|今晚|明晚)?\s*"
    r"(\d{1,2}|[一二三四五六七八九十]{1,2})\s*[点時时](半|\d{1,2}分?)?[,，\s]*")
_LEAD_VERB = re.compile(r"^(要去|去|要|得)\s*")
_TAIL_CYCLE = re.compile(
    r"(?:[,，]\s*)?(每天|每日|天天|工作日|每周[一二三四五六日天])?\s*"
    r"\d+(?:\.\d+)?\s*(分钟|分|小时|钟头)\s*.*$")
_TAIL_TIME = re.compile(r"(?:[,，]\s*)?(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*\d{1,2}\s*[点:：]\d{0,2}.*$")


def clean_title(raw: str) -> str:
    text = (raw or "").strip()
    for _ in range(3):
        before = text
        text = _LEAD_PREFIX.sub("", text)
        text = _LEAD_SCOPE.sub("", text)
        text = _LEAD_DATE.sub("", text)
        text = _LEAD_TIME.sub("", text)
        text = _LEAD_VERB.sub("", text)
        text = text.strip(" ，,。；;")
        if text == before:
            break
    text = _TAIL_TIME.sub("", text)
    text = _TAIL_CYCLE.sub("", text)
    text = re.sub(r"(?:[,，]\s*)?(坚持|持续)\s*\d+\s*(天|周|个月).*$", "", text)
    text = text.strip(" ，,。；;")
    return text or (raw or "").strip()


# ---------------------------------------------------------------- 计划生成

def expand_schedule(spec: dict, task_title: str, duration_min: int, start_time: str | None,
                    start_date: str, days: int, weekdays: list[int] | None = None) -> list[dict]:
    """按频率展开成任务列表。days 为总天数（含首日）。"""
    start = datetime.fromisoformat(start_date).date()
    end = start + timedelta(days=max(days, 1) - 1)
    if spec.get("type") == "weekly" and spec.get("weekdays"):
        target_weekdays = set(spec["weekdays"])
        out = []
        cursor = start
        while cursor <= end:
            if cursor.weekday() in target_weekdays:
                out.append(cursor)
            cursor += timedelta(days=1)
        if not out:
            out = [start]
    elif spec.get("type") == "weekdays":
        out = [datetime.fromisoformat(d).date()
               for d in days_between(start_date, end.isoformat())
               if datetime.fromisoformat(d).weekday() < 5]
        if not out:
            out = [start]
    elif spec.get("type") == "daily":
        out = [datetime.fromisoformat(d).date() for d in days_between(start_date, end.isoformat())]
    else:
        out = [start]

    tasks = []
    for day in out:
        tasks.append({
            "title": task_title,
            "description": None,
            "category": guess_category(task_title),
            "scheduled_date": day.isoformat(),
            "start_time": start_time,
            "duration_min": duration_min,
            "min_duration_min": max(5, min(duration_min, 5)),
            "priority": 2,
        })
    return tasks


def build_plan_payload(goal: dict, duration_min: int = 20, start_time: str | None = None,
                       days: int = 30, recurrence: dict | None = None,
                       task_title: str | None = None) -> dict:
    recurrence = recurrence or {"type": "daily"}
    start_date = goal.get("start_date") or today_str()
    target_date = goal.get("target_date") or (date.today() + timedelta(days=days - 1)).isoformat()
    total_days = max(1, len(days_between(start_date, target_date)))
    title = task_title or f"{goal['title']}练习"
    tasks = expand_schedule(recurrence, title, duration_min, start_time, start_date, total_days,
                            recurrence.get("weekdays"))
    return {
        "goal": goal,
        "plan": {
            "strategy": f"每天 {duration_min} 分钟，持续到 {target_date}",
            "start_date": start_date,
            "end_date": target_date,
        },
        "tasks": tasks,
    }


def plan_adjust_payload(goal_id: str, duration_min: int, reason: str,
                        date_from: str | None = None) -> dict:
    """考试周等场景：把剩余任务改成更小时长，生成需要审批的 plan_adjust 提案。"""
    goal = svc.goal_get(goal_id)
    if not goal:
        raise ValueError("目标不存在")
    plan = goal.get("active_plan") or {}
    if not plan:
        raise ValueError("目标没有生效中的计划")
    date_from = date_from or today_str()
    end_date = plan.get("end_date") or (date.today() + timedelta(days=29)).isoformat()
    if end_date < date_from:
        end_date = date_from

    existing = [t for t in goal.get("tasks", [])
                if t["status"] in ("todo", "doing") and (t.get("scheduled_date") or "") >= date_from]
    start_time = next((t["start_time"] for t in existing if t.get("start_time")), None)
    title = existing[0]["title"] if existing else f"{goal['title']}练习"
    tasks = expand_schedule({"type": "daily"}, title, duration_min, start_time, date_from,
                            max(1, len(days_between(date_from, end_date))))
    for task in tasks:
        task["min_duration_min"] = max(5, min(duration_min, 5))

    return {
        "goal_id": goal_id,
        "strategy": f"{reason}：改为每天 {duration_min} 分钟（{date_from} 起）",
        "start_date": date_from,
        "end_date": end_date,
        "tasks": tasks,
    }


# ---------------------------------------------------------------- 兜底解析

def quick_parse(text: str, base: date | None = None) -> dict:
    """从一句话里尽力抽出结构化 item（不写库）。"""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("输入为空")
    kind = guess_kind(raw)
    when = parse_date_expr(raw, base)
    at = parse_time_expr(raw)
    duration = parse_duration_min(raw)
    recurrence = parse_recurrence(raw)
    category = guess_category(raw)

    title = clean_title(raw)

    if kind == "query":
        return {"kind": "query", "title": raw, "content": raw}
    if kind in ("correction", "note"):
        return {"kind": kind, "title": raw[:40], "content": raw}

    if kind == "goal":
        days = recurrence.get("days") or 30
        start = when["date"] or today_str()
        target = (datetime.fromisoformat(start).date() + timedelta(days=days - 1)).isoformat()
        return {
            "kind": "goal",
            "title": title,
            "category": category,
            "start_date": start,
            "target_date": target,
            "duration_min": duration or 20,
            "start_time": at,
            "recurrence": recurrence,
            "success_criteria": None,
        }
    if kind == "event":
        return {
            "kind": "event",
            "title": title,
            "start_time": f"{when['date'] or today_str()}T{at or '09:00'}:00",
            "duration_min": duration or 60,
            "category": category,
        }
    if kind == "preference":
        return {"kind": "preference", "content": raw, "key": "preference", "title": title}
    if kind in ("health", "journal"):
        item = {"kind": kind, "content": raw, "title": title, "sensitivity": "high"}
        if kind == "health":
            parsed = parse_health_fields(raw, base)
            item["records"] = parsed["records"]
            item["record_date"] = parsed["record_date"]
        return item
    return {
        "kind": "task",
        "title": title,
        "category": category,
        "scheduled_date": when["date"] or today_str(),
        "start_time": at,
        "duration_min": duration or 30,
        "priority": 2,
    }


# ---------------------------------------------------------------- 路由

def _clean_goal(item: dict) -> dict:
    title = str(item.get("title") or "").strip()
    if not title:
        raise ValueError("目标缺少标题")
    goal = {
        "title": title,
        "description": item.get("description"),
        "category": item.get("category") or guess_category(title),
        "start_date": item.get("start_date") or today_str(),
        "target_date": item.get("target_date"),
        "priority": item.get("priority") or 2,
        "success_criteria": item.get("success_criteria"),
    }
    if not goal["target_date"]:
        days = int(item.get("days") or 30)
        goal["target_date"] = (datetime.fromisoformat(goal["start_date"]).date()
                               + timedelta(days=max(days, 1) - 1)).isoformat()
    return goal


def _fmt_task(task: dict) -> str:
    tm = (task.get("start_time") or "")[:5]
    return f"{tm} {task['title']}" if tm else str(task.get("title"))


def answer_question(text: str) -> dict:
    """回答"我有哪些目标/今天有什么任务/最近日程"这类提问，不写库。"""
    ctx = svc.context_retrieve()
    goals = [g for g in (ctx.get("goals") or []) if g.get("status") in ("active", "paused")]
    tasks = ctx.get("tasks") or []
    overdue = ctx.get("overdue_tasks") or []
    events = ctx.get("events") or []
    raw = text or ""

    ask_goal = bool(re.search(r"目标|计划|进度|坚持|达成|完成率", raw))
    ask_event = bool(re.search(r"日程|会议|考试|安排|时间表|日历|几点|什么时候", raw))
    ask_task = bool(re.search(r"任务|待办|要做|该做|今天|完成", raw))
    ask_health = bool(re.search(r"精力|睡眠|睡|累|疲惫|状态|健康|心情", raw))
    if ask_event and re.search(r"任务|待办", raw) is None and re.search(r"安排", raw):
        ask_task = False
    if ask_health and not re.search(r"任务|待办|安排", raw):
        ask_task = False
        ask_event = False
    if not (ask_goal or ask_event or ask_task or ask_health):
        ask_goal = ask_task = ask_event = True

    parts: list[str] = []
    if ask_goal:
        if goals:
            items = "、".join(
                f"「{g['title']}」（{int(g.get('computed_progress') or 0)}%）" for g in goals[:4])
            parts.append(f"现在有 {len(goals)} 个进行中的目标：{items}")
        else:
            parts.append("现在没有进行中的目标")
    if ask_task:
        today = ctx.get("today")
        today_items = sorted(
            [t for t in tasks if t.get("scheduled_date") == today],
            key=lambda t: (t.get("start_time") or "99:99"))
        if today_items:
            items = "、".join(f"{_fmt_task(t)}（{t.get('status')}）" if t.get("status") != "todo"
                              else _fmt_task(t) for t in today_items[:4])
            parts.append(f"今天有 {len(today_items)} 个安排：{items}")
        else:
            parts.append("今天还没有排任务")
        upcoming = [t for t in tasks if (t.get("scheduled_date") or "") > (today or "")]
        if upcoming and len(upcoming) > len(today_items):
            parts.append(f"接下来一周还有 {len(upcoming)} 个安排")
        if overdue:
            parts.append(f"另外有 {len(overdue)} 个逾期任务，需要的话我可以帮你顺延")
    if ask_event:
        if events:
            items = "；".join(
                f"{e['start_at'][5:16].replace('T', ' ')} {e['title']}" for e in events[:3])
            parts.append(f"最近的日程是 {items}")
        else:
            parts.append("最近没有日程")
    if ask_health:
        from . import health as health_mod
        hc = health_mod.health_context()
        assessment = hc.get("assessment") or {}
        summary = hc.get("summary") or {}
        if assessment.get("score") is not None:
            level = assessment.get("level_label") or ""
            conf = int(round(float(assessment.get("confidence") or 0) * 100))
            parts.append(f"今天精力 {assessment['score']} 分（{level}，参考度 {conf}%）")
            if assessment.get("factors"):
                top = assessment["factors"][0]
                parts.append(f"主要影响是{top['label']}：{top['detail']}")
        else:
            parts.append("今天的健康数据还不够，先做一次打卡我就能评估精力")
        if summary.get("sleep_hours") is not None:
            parts.append(f"昨晚睡了 {float(summary['sleep_hours']):g} 小时")

    reply = "。".join(parts) + "。"
    return {"kind": "query", "status": "answered", "summary": reply,
            "data": {"goals": len(goals), "tasks": len(tasks), "events": len(events)}}


def _dispatch(item: dict, text: str) -> dict:
    kind = item.get("kind") or guess_kind(text)
    if kind not in ITEM_KINDS:
        raise ValueError(f"不支持的输入类型：{kind}")
    # 安全网：模型把"你识别错了/删掉刚才那个"标成 task/event 时，一律降级为纠正
    if kind in ("task", "event", "goal") and is_correction(text):
        kind = "correction"

    if kind == "query":
        return answer_question(text)

    if kind == "correction":
        # 纠正/撤回类发言：只做澄清，绝不落库；把最近的待审批提案摆出来让用户点
        pending = svc.proposal_list(status="pending", limit=1)
        recent = pending[0] if pending else {}
        target = item.get("target_id") or item.get("proposal_id") or recent.get("id")
        detail = f"最近一条待确认是「{recent['title']}」" if recent.get("title") else "目前没有待确认的提案"
        return {
            "kind": "correction",
            "status": "needs_clarification",
            "summary": (f"收到你的纠正：「{text}」。我先不动任何数据（{detail}）。"
                        "请告诉我具体要改哪一条、正确内容是什么，我确认后再改。"),
            "data": {"target_proposal_id": target, "recent_proposal": recent or None,
                     "original_text": text},
        }

    if kind == "note":
        return {"kind": "note", "status": "answered",
                "summary": "这句我先记下，不当成任务/日程处理；要落成安排的话告诉我时间就行。",
                "data": {"text": text}}

    if kind == "goal":
        goal = _clean_goal(item)
        wants_plan = item.get("with_plan", True)
        if not wants_plan:
            created = svc.goal_create_direct(goal)
            return {"kind": kind, "status": "created", "summary": f"已创建目标「{created['title']}」",
                    "data": created}
        payload = build_plan_payload(
            goal,
            duration_min=int(item.get("duration_min") or 20),
            start_time=item.get("start_time"),
            days=int(item.get("days") or 30),
            recurrence=item.get("recurrence") or {"type": "daily"},
            task_title=item.get("task_title"),
        )
        proposal = svc.create_proposal(
            kind="plan_create",
            title=f"新建目标与计划：{goal['title']}",
            target_type="goal",
            target_id=None,
            payload=payload,
            rationale={"trigger": "用户提出新目标", "raw_text": text},
            diff={"goal": goal, "plan": payload["plan"], "task_count": len(payload["tasks"])},
        )
        return {"kind": kind, "status": "pending_approval", "summary":
                f"已生成「{goal['title']}」的计划：共 {len(payload['tasks'])} 个任务，等待你确认",
                "proposal_id": proposal["id"], "proposal": proposal, "data": payload["plan"]}

    if kind == "task":
        data = {
            "title": str(item.get("title") or "").strip(),
            "description": item.get("description"),
            "category": item.get("category") or guess_category(text),
            "scheduled_date": item.get("scheduled_date") or item.get("date") or today_str(),
            "start_time": item.get("start_time"),
            "duration_min": int(item.get("duration_min") or 30),
            "priority": item.get("priority") or 2,
            "goal_id": item.get("goal_id"),
            "deadline_at": item.get("deadline_at"),
        }
        if not data["title"]:
            raise ValueError("任务缺少标题")
        if data["start_time"] and "T" in str(data["start_time"]):
            data["start_time"] = str(data["start_time"]).split("T", 1)[1][:5]
        created = svc.task_create_direct(data, source_interaction_id=item.get("interaction_id"))
        return {"kind": kind, "status": "created", "summary":
                f"已创建任务「{created['title']}」（{created.get('scheduled_date')}）", "data": created}

    if kind == "event":
        start_raw = item.get("start_time") or item.get("start_at")
        if not start_raw:
            day = item.get("date") or today_str()
            start_raw = f"{day}T{item.get('start_hour') or '09:00'}:00" if "T" not in day else day
        start_at = svc._iso(start_raw, "09:00")  # noqa: SLF001 - 复用统一时间规范化
        if item.get("end_time") or item.get("end_at"):
            end_at = svc._iso(item.get("end_time") or item.get("end_at"), "10:00")  # noqa: SLF001
        else:
            minutes = int(item.get("duration_min") or 60)
            end_at = (datetime.fromisoformat(start_at) + timedelta(minutes=minutes)).isoformat()
        data = {
            "title": str(item.get("title") or "").strip(),
            "kind": item.get("event_kind") or "personal",
            "start_at": start_at,
            "end_at": end_at,
            "location": item.get("location"),
            "impact_level": item.get("impact_level") or "medium",
        }
        if not data["title"]:
            raise ValueError("日程缺少标题")
        created = svc.event_create_direct(data, source_interaction_id=item.get("interaction_id"))
        conflicts = [c for c in svc.detect_conflicts(start_at[:10], start_at[:10])
                     if c.get("severity") in ("high", "medium")]
        return {"kind": kind, "status": "created",
                "summary": f"已加入日程「{created['title']}」（{created['start_at'][:16].replace('T', ' ')}）",
                "data": created, "conflicts": conflicts}

    if kind == "preference":
        content = str(item.get("content") or text).strip()
        sensitive = any(word in content for word in HIGH_SENSITIVITY_HINTS)
        memory = svc.memory_create({
            "type": "procedural",
            "key": item.get("key") or "preference",
            "content": content,
            "source_type": "user_explicit",
            "status": "candidate" if sensitive else "confirmed",
            "confidence": 0.9,
            "sensitivity": "high" if sensitive else "normal",
            "normalized": item.get("normalized") or {},
        })
        if not sensitive and item.get("preference_key"):
            svc.preference_upsert(item["preference_key"], item.get("preference_value") or content,
                                  memory_id=memory["id"])
        return {"kind": kind, "status": "created" if not sensitive else "pending_confirm",
                "summary": ("已记住这条偏好" if not sensitive else "这条偏好较敏感，已存为候选记忆，等你确认"),
                "data": memory}

    # health：有明确数值就落健康记录 + 立即评估；没有数值才降级为候选记忆
    if kind == "health":
        from . import health as health_mod

        parsed = parse_health_fields(text)
        records = item.get("records") or parsed["records"]
        if records:
            day = item.get("record_date") or parsed["record_date"]
            saved = []
            for rec in records:
                saved.append(health_mod.record_create(
                    {**rec, "record_date": day},
                    source="agent",
                    source_interaction_id=item.get("interaction_id"),
                ))
            assessment = health_mod.assess(day)
            labels = []
            for rec in saved:
                spec = health_mod.RECORD_TYPES[rec["record_type"]]
                if rec["record_type"] == "energy":
                    labels.append(f"精力 {float(rec['value_num']):g}/5")
                elif rec["record_type"] == "sleep":
                    labels.append(f"睡眠 {float(rec['value_num']):g} 小时")
                elif rec["value_num"] is not None:
                    labels.append(f"{spec['label']} {float(rec['value_num']):g}{spec['unit'] or ''}")
                else:
                    labels.append(f"{spec['label']}：{rec['value_text']}")
            head = f"已记录：{'、'.join(labels)}"
            if assessment.get("score") is not None:
                head += (f"。今天精力 {assessment['score']} 分（{assessment['level_label']}，"
                         f"参考度 {int(round(assessment['confidence'] * 100))}%）")
                if assessment.get("suggestions"):
                    head += f"，{assessment['suggestions'][0]}"
            return {"kind": "health", "status": "created", "summary": head,
                    "data": {"records": saved, "assessment": assessment,
                             "summary": assessment.get("summary")}}

    # journal：只识别并落候选记忆，不做计划
    content = str(item.get("content") or text).strip()
    memory = svc.memory_create({
        "type": "episodic",
        "key": kind,
        "content": content,
        "source_type": "user_explicit",
        "status": "candidate",
        "confidence": 0.8,
        "sensitivity": item.get("sensitivity") or "high",
        "normalized": item.get("normalized") or {},
    })
    return {"kind": kind, "status": "pending_confirm",
            "summary": "已记录，待你确认后转为长期记忆", "data": memory}


def intake(text: str, items: list[dict] | None = None, channel: str = "ui",
           interaction_id: str | None = None, record: bool = True) -> dict:
    """统一入口：解析 → 路由 → 落库/提案 → 记录 interaction。"""
    text = (text or "").strip()
    if not items and not text:
        raise ValueError("输入为空")
    if not items:
        items = [quick_parse(text)]

    results: list[dict] = []
    errors: list[dict] = []
    for item in items:
        enriched = {**item, "interaction_id": interaction_id}
        try:
            results.append(_dispatch(enriched, text))
        except Exception as exc:  # 单条失败不拖垮整条输入
            errors.append({"kind": item.get("kind"), "title": item.get("title"), "error": str(exc)})

    if any(r["status"] == "needs_clarification" for r in results):
        status = "needs_clarification"
    elif results and all(r["status"] in ("created", "answered") for r in results):
        status = "completed"
    elif results:
        status = "pending_approval"
    else:
        status = "failed"

    reply_parts = [r["summary"] for r in results]
    reply_parts += [f"「{e.get('title') or e.get('kind')}」没有处理成功：{e['error']}" for e in errors]
    reply = "；".join(reply_parts) or "没有识别到可以执行的内容"

    rid = interaction_id
    if record:
        rid = svc.record_interaction(text, channel, items, {"results": results, "errors": errors},
                                     status, interaction_id=interaction_id)

    return {
        "ok": not errors,
        "interaction_id": rid,
        "status": status,
        "reply": reply,
        "results": results,
        "errors": errors,
    }


def plan_create_from_text(text: str, channel: str = "ui") -> dict:
    """"我想一个月内提升英语口语，每天 20 分钟" → 直接生成待审批计划。"""
    parsed = quick_parse(text)
    if parsed.get("kind") != "goal":
        parsed = {"kind": "goal", "title": text, "duration_min": parse_duration_min(text) or 20,
                  "recurrence": parse_recurrence(text), "start_time": parse_time_expr(text),
                  "days": parse_recurrence(text).get("days") or 30}
    return intake(text, [parsed], channel=channel)
