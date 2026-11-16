"""精力评估规则引擎（纯函数：不访问数据库、不调用模型）。

四条设计原则：
1. 可解释——每个维度都给出分数、权重和一句话说明，Agent 可以据此解释。
2. 可复现——同一份输入永远得到同一个分数，规则版本写入评估记录。
3. 不猜——缺失数据不按「正常」处理，而是剔除该维度并下调 confidence。
4. 不越界——只输出生活节奏参考，不做医学诊断、不预测疾病风险。
"""
from __future__ import annotations

from typing import Any

RULES_VERSION = "energy-rules-1.0"

DISCLAIMER = "精力分数基于你自己记录的数据计算，只用来安排今天的节奏，不是医学诊断。"

# 权重之和为 1.0，缺失维度会重新归一化
WEIGHTS: dict[str, float] = {
    "sleep": 0.42,
    "subjective": 0.26,
    "load": 0.14,
    "mood": 0.10,
    "activity": 0.08,
}

LEVELS: list[dict[str, Any]] = [
    {"min": 80, "level": "energetic", "label": "精力充沛"},
    {"min": 60, "level": "good", "label": "状态良好"},
    {"min": 40, "level": "fair", "label": "精力一般"},
    {"min": 20, "level": "low", "label": "比较疲惫"},
    {"min": 0, "level": "exhausted", "label": "需要充分休息"},
]

PLAN_HINTS: dict[str, str] = {
    "energetic": "适合推进最难的那件事，把硬任务放在上午。",
    "good": "可以按原计划推进，中间留 10 分钟休息。",
    "fair": "只保留最重要的 1–2 件事，其余降到「最小可行动」。",
    "low": "先恢复再谈效率：高耗任务顺延，或缩到 5 分钟版本。",
    "exhausted": "今天不安排高强度任务，优先补觉、吃饭、喝水。",
}

# 睡眠时长的分段锚点（小时 → 分数）
_SLEEP_ANCHORS: list[tuple[float, float]] = [
    (0, 5), (3, 14), (4, 24), (5, 38), (6, 58), (7, 78),
    (7.5, 90), (8, 100), (9, 92), (10, 80), (12, 52),
]

_SUBJECTIVE_ANCHORS: list[tuple[float, float]] = [
    (1, 8), (2, 24), (3, 50), (4, 76), (5, 94),
]

MOOD_SCORES: dict[str, float] = {
    # 英文
    "energized": 96, "great": 94, "happy": 92, "good": 84, "calm": 80,
    "okay": 66, "ok": 66, "neutral": 66, "tired": 42, "low": 34,
    "bad": 28, "anxious": 32, "stressed": 30, "sad": 28,
    # 中文
    "很棒": 94, "开心": 92, "不错": 84, "平静": 80, "一般": 66, "还行": 66,
    "累": 42, "疲惫": 34, "低落": 34, "焦虑": 32, "烦躁": 30, "难过": 28, "很差": 24,
}


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _interp(x: float, anchors: list[tuple[float, float]]) -> float:
    if x <= anchors[0][0]:
        return anchors[0][1]
    if x >= anchors[-1][0]:
        return anchors[-1][1]
    for (x1, y1), (x2, y2) in zip(anchors, anchors[1:]):
        if x1 <= x <= x2:
            span = x2 - x1 or 1
            return y1 + (y2 - y1) * (x - x1) / span
    return anchors[-1][1]


def sleep_score(hours: float | None, quality: int | None = None) -> float | None:
    """睡眠维度：时长为主，主观质量做 ±14 分修正。"""
    if hours is None and quality is None:
        return None
    if hours is None:
        return _clamp(30 + float(quality) * 12)
    score = _interp(float(hours), _SLEEP_ANCHORS)
    if quality:
        score += (float(quality) - 3) * 7
    return _clamp(score)


def subjective_score(level: float | None) -> float | None:
    if level is None:
        return None
    return _clamp(_interp(float(level), _SUBJECTIVE_ANCHORS))


def load_score(study_load_min: float | None, screen_min: float | None) -> float | None:
    """负荷维度：学/工作负荷和屏幕时间越高，可支配精力越低。"""
    if study_load_min is None and screen_min is None:
        return None
    score = 100.0
    if study_load_min is not None:
        load = float(study_load_min)
        if load >= 540:
            score -= 30
        elif load >= 420:
            score -= 22
        elif load >= 300:
            score -= 14
        elif load >= 180:
            score -= 6
    if screen_min is not None:
        screen = float(screen_min)
        if screen >= 720:
            score -= 24
        elif screen >= 600:
            score -= 18
        elif screen >= 420:
            score -= 10
        elif screen >= 300:
            score -= 4
    return _clamp(score, 5)


def mood_score(mood: str | None) -> float | None:
    if not mood:
        return None
    text = str(mood).strip().lower()
    if not text:
        return None
    if text in MOOD_SCORES:
        return MOOD_SCORES[text]
    # 中文口语常见前缀/后缀（很累、有点累、比较疲惫）
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        for key in sorted(MOOD_SCORES, key=len, reverse=True):
            if key in text:
                return MOOD_SCORES[key]
    return None


def activity_score(exercise_min: float | None) -> float | None:
    if exercise_min is None:
        return None
    minutes = float(exercise_min)
    if minutes <= 0:
        return 70.0
    if minutes < 10:
        return 76.0
    if minutes < 30:
        return 86.0
    if minutes < 60:
        return 94.0
    if minutes < 90:
        return 90.0
    if minutes < 150:
        return 76.0
    return 60.0


def level_for(score: float | None) -> dict[str, Any]:
    if score is None:
        return {"min": 0, "level": "unknown", "label": "数据不足"}
    for item in LEVELS:
        if score >= item["min"]:
            return dict(item)
    return dict(LEVELS[-1])


def _freshness(days_ago: int) -> float:
    if days_ago <= 0:
        return 1.0
    if days_ago == 1:
        return 0.9
    if days_ago <= 2:
        return 0.75
    return 0.6


def assess(inputs: dict[str, Any]) -> dict[str, Any]:
    """输入一天的汇总数据，输出可解释的精力评估。

    inputs 允许的键：date, days_ago, record_count, sleep_hours, sleep_quality,
    energy_level, mood, exercise_min, study_load_min, screen_min。
    """
    sleep_hours = inputs.get("sleep_hours")
    quality = inputs.get("sleep_quality")
    energy_level = inputs.get("energy_level")
    mood = inputs.get("mood")
    exercise_min = inputs.get("exercise_min")
    study_load = inputs.get("study_load_min")
    screen = inputs.get("screen_min")
    days_ago = int(inputs.get("days_ago") or 0)
    record_count = int(inputs.get("record_count") or 0)

    dims: dict[str, dict[str, Any]] = {}

    s_score = sleep_score(sleep_hours, quality)
    if s_score is not None:
        detail = f"睡了 {float(sleep_hours):g} 小时" if sleep_hours is not None else "只记录了睡眠质量"
        if quality:
            detail += f"，质量 {int(quality)}/5"
        dims["sleep"] = {"key": "sleep", "label": "睡眠", "score": round(s_score),
                         "weight": WEIGHTS["sleep"], "available": True, "detail": detail}

    sub_score = subjective_score(energy_level)
    if sub_score is not None:
        dims["subjective"] = {"key": "subjective", "label": "主观精力", "score": round(sub_score),
                              "weight": WEIGHTS["subjective"], "available": True,
                              "detail": f"自评 {float(energy_level):g}/5"}

    ld_score = load_score(study_load, screen)
    if ld_score is not None:
        parts = []
        if study_load is not None:
            parts.append(f"学习/工作 {float(study_load):g} 分钟")
        if screen is not None:
            parts.append(f"屏幕 {float(screen):g} 分钟")
        dims["load"] = {"key": "load", "label": "负荷", "score": round(ld_score),
                        "weight": WEIGHTS["load"], "available": True, "detail": "、".join(parts)}

    md_score = mood_score(mood)
    if md_score is not None:
        dims["mood"] = {"key": "mood", "label": "心情", "score": round(md_score),
                        "weight": WEIGHTS["mood"], "available": True, "detail": f"心情：{mood}"}

    ac_score = activity_score(exercise_min)
    if ac_score is not None:
        dims["activity"] = {"key": "activity", "label": "活动", "score": round(ac_score),
                            "weight": WEIGHTS["activity"], "available": True,
                            "detail": f"运动 {float(exercise_min):g} 分钟"}

    coverage = sum(d["weight"] for d in dims.values())
    score: float | None = None
    if coverage > 0:
        score = sum(d["score"] * d["weight"] for d in dims.values()) / coverage
        score = round(score, 1)

    confidence = 0.0
    if score is not None:
        thin = 1.0 if record_count >= 3 else (0.94 if record_count == 2 else 0.88)
        confidence = round(min(0.95, coverage * _freshness(days_ago) * thin), 2)

    status = "ok"
    if score is None or coverage < 0.35:
        status = "insufficient_data"

    factors: list[dict[str, Any]] = []
    if score is not None and coverage > 0:
        for dim in dims.values():
            impact = round((dim["score"] - 70) * (dim["weight"] / coverage))
            if abs(impact) < 5:
                continue
            factors.append({
                "key": dim["key"],
                "label": dim["label"],
                "direction": "positive" if impact > 0 else "negative",
                "impact": impact,
                "detail": dim["detail"],
            })
        factors.sort(key=lambda f: abs(f["impact"]), reverse=True)

    level = level_for(score)
    suggestions: list[str] = []
    if status == "ok":
        suggestions.append(PLAN_HINTS.get(level["level"], ""))
        if dims.get("sleep", {}).get("score", 100) < 60:
            suggestions.append("今晚提前 30–60 分钟上床，先把睡眠补回来。")
        if dims.get("load", {}).get("score", 100) < 60:
            suggestions.append("把不紧急的任务挪到明天，别连着排高强度。")
        if exercise_min is None or float(exercise_min or 0) < 10:
            suggestions.append("白天走 10 分钟，比一直坐着更容易回血。")
        if dims.get("mood", {}).get("score", 100) < 60:
            suggestions.append("先照顾情绪：离开屏幕 10 分钟，或者找人说两句。")
        if level["level"] in ("low", "exhausted"):
            suggestions.append("今天的目标不是做完，而是别把状态拖得更差。")
        suggestions = [s for s in suggestions if s][:5]
    else:
        suggestions.append("今天的数据还不够评估精力，先花 10 秒做个打卡。")

    return {
        "date": inputs.get("date"),
        "rules_version": RULES_VERSION,
        "status": status,
        "score": score,
        "level": level["level"],
        "level_label": level["label"],
        "confidence": confidence,
        "coverage": round(coverage, 2),
        "dimensions": dims,
        "factors": factors,
        "suggestions": suggestions,
        "plan_hint": PLAN_HINTS.get(level["level"], "") if status == "ok" else "",
        "inputs": {
            "sleep_hours": sleep_hours,
            "sleep_quality": quality,
            "energy_level": energy_level,
            "mood": mood,
            "exercise_min": exercise_min,
            "study_load_min": study_load,
            "screen_min": screen,
            "record_count": record_count,
            "days_ago": days_ago,
        },
        "disclaimer": DISCLAIMER,
    }
