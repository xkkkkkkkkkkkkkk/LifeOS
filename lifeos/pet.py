"""Phase 3：数字宠物（井井的陪伴小伙伴）。

设计红线：
- 宠物状态只能由真实生活数据 + 规则推导，模型不能直接改数值。
- 经验值只能由已完成事件产生，同一事件不会重复给经验。
- 休息、疲劳、生病、任务未完成都不扣经验、不羞辱用户。
- 陪伴以「不打扰」为先：去重、冷却、安静时段、可关闭、拒绝后静默。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from .db import (
    dumps,
    loads,
    new_id,
    now_iso,
    read,
    row_to_dict,
    rows_to_dicts,
    today_str,
    tx,
)
from . import services as svc

# ---------------------------------------------------------------- 常量

PERSONALITIES: dict[str, dict[str, Any]] = {
    "gentle": {
        "label": "温柔型",
        "desc": "轻声细语，先照顾你的感受。",
        "lines": {
            "pet": "（轻轻蹭了蹭你的手）我在呢。",
            "talk": "慢慢说，我不着急。",
            "play": "好呀，我们走一小圈，十分钟就回来。",
            "feed": "谢谢你，刚好有点饿。你也吃点东西。",
            "rest": "那就一起歇一会儿，什么都不用做。",
            "comfort": "谢谢你。今天你也要对自己温柔一点。",
        },
        "suffix": "",
    },
    "lively": {
        "label": "活泼型",
        "desc": "精力充沛，喜欢把小事变成庆祝。",
        "lines": {
            "pet": "嘿嘿，再来一下！",
            "talk": "在在在，我听着呢。",
            "play": "出发！十分钟也算运动。",
            "feed": "哇，是我喜欢的！你也别饿着。",
            "rest": "好，躺平模式启动。",
            "comfort": "抱一下！今天辛苦啦。",
        },
        "suffix": "",
    },
    "calm": {
        "label": "沉稳型",
        "desc": "话不多，但一直在。",
        "lines": {
            "pet": "嗯，我在。",
            "talk": "你说，我听着。",
            "play": "可以，走一会儿，让脑子透透气。",
            "feed": "谢谢，正好补充一点能量。",
            "rest": "好，安静地待一会儿。",
            "comfort": "我在，不用急着好起来。",
        },
        "suffix": "",
    },
    "tsundere": {
        "label": "傲娇型",
        "desc": "嘴上不饶人，行动很诚实。",
        "lines": {
            "pet": "……就一下哦。",
            "talk": "说吧，我勉强听一下。",
            "play": "陪你走一圈也不是不行。",
            "feed": "哼，算你有心。",
            "rest": "休息就休息，别硬撑。",
            "comfort": "……别难过太久，我会在的。",
        },
        "suffix": "……才不是特意等你的。",
    },
}

PERSONALITY_ALIASES = {
    "gentle": "gentle", "温柔": "gentle", "温柔型": "gentle", "soft": "gentle",
    "lively": "lively", "活泼": "lively", "活泼型": "lively", "cheerful": "lively",
    "calm": "calm", "沉稳": "calm", "沉稳型": "calm", "quiet": "calm",
    "tsundere": "tsundere", "傲娇": "tsundere", "傲娇型": "tsundere",
}

INTERACTIONS: dict[str, dict[str, Any]] = {
    "pet": {"label": "摸摸", "happiness": 3.0, "energy": 0.0, "fatigue": -1.0, "affection": 2.0},
    "talk": {"label": "聊天", "happiness": 2.5, "energy": 0.0, "fatigue": 0.0, "affection": 1.5},
    "play": {"label": "陪玩", "happiness": 4.0, "energy": -4.0, "fatigue": 5.0, "affection": 2.0},
    "feed": {"label": "投喂", "happiness": 3.0, "energy": 3.0, "fatigue": -1.0, "affection": 1.5},
    "rest": {"label": "一起休息", "happiness": 1.5, "energy": 5.0, "fatigue": -8.0, "affection": 1.0},
    "comfort": {"label": "安慰", "happiness": 3.0, "energy": 1.0, "fatigue": -2.0, "affection": 3.0},
}

INTERACTION_ALIASES = {
    "pet": "pet", "touch": "pet", "pat": "pet", "摸": "pet", "摸摸": "pet", "抚摸": "pet",
    "talk": "talk", "chat": "talk", "聊天": "talk", "说话": "talk",
    "play": "play", "陪玩": "play", "玩": "play", "玩耍": "play",
    "feed": "feed", "投喂": "feed", "喂": "feed", "喂食": "feed",
    "rest": "rest", "休息": "rest", "一起休息": "rest", "躺": "rest",
    "comfort": "comfort", "安慰": "comfort", "抱抱": "comfort", "鼓励": "comfort",
}

# 经验只来自规则表；MCP 工具不接受模型自报的数值。
XP_RULES = {
    "task_completed": 12,
    "goal_milestone": 20,
    "interaction": 2,
    "care": 3,
    "milestone": 25,
}

INTERACTION_XP_DAILY_CAP = 5  # 每天最多 5 次互动给经验，避免刷经验

LEVEL_THRESHOLDS = [0, 100, 250, 450, 700, 1000]
LEVEL_TITLES = ["初识的小伙伴", "熟悉的朋友", "默契的伙伴", "可靠的搭档", "重要的家人", "长久陪伴者"]

MOOD_LABELS = {
    "calm": "安静",
    "happy": "开心",
    "sleepy": "困倦",
    "worried": "担心",
    "proud": "骄傲",
    "missing": "想念",
}

DEFAULT_PREFERENCES: dict[str, Any] = {
    "proactive_enabled": True,
    "allow_health_care": True,
    "allow_task_celebrate": True,
    "quiet_start": "23:00",
    "quiet_end": "07:00",
    "cooldown_minutes": 90,
}

DISCLAIMER = "宠物状态是生活节奏的陪伴式映射，不是医学判断；休息不会扣任何东西。"

# 外观生成器版本：算法变更时递增，前端据此判断是否需要重新生成轮廓。
APPEARANCE_GENERATOR_VERSION = 2
APPEARANCE_SHAPES = ("random", "circle", "pebble", "buddy", "star")
CAT_TYPES = (
    "black", "white", "orange", "calico", "cow",
    "tortoiseshell", "tabby", "blue", "ragdoll", "siamese",
)
DEFAULT_CAT_TYPE = "black"
DEFAULT_BODY_COLOR = "#DDD5F5"
_APPEARANCE_SEED_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")
_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


# ---------------------------------------------------------------- 小工具

def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _round(value: float) -> float:
    return round(float(value), 1)


def _day(value: str | None = None) -> str:
    return (value or today_str())[:10]


def _hours_since(value: str | None) -> float | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value)[:19])
    except ValueError:
        return None
    return round(max(0.0, (datetime.now() - dt).total_seconds() / 3600), 1)


def _personality(value: Any) -> tuple[str, str]:
    raw = str(value or "").strip()
    key = PERSONALITY_ALIASES.get(raw.lower()) or PERSONALITY_ALIASES.get(raw) or "gentle"
    return key, PERSONALITIES[key]["label"]


def _interaction_type(value: Any) -> str:
    raw = str(value or "").strip()
    key = INTERACTION_ALIASES.get(raw.lower()) or INTERACTION_ALIASES.get(raw)
    if not key:
        raise ValueError("互动类型只支持：摸摸/聊天/陪玩/投喂/一起休息/安慰")
    return key


def _level_info(xp: int) -> dict[str, Any]:
    xp = max(0, int(xp or 0))
    if xp >= 1000:
        extra = (xp - 1000) // 400
        level = 6 + extra
        base = 1000 + extra * 400
        nxt = base + 400
    else:
        idx = 0
        for i, threshold in enumerate(LEVEL_THRESHOLDS):
            if xp >= threshold:
                idx = i
        level = idx + 1
        base = LEVEL_THRESHOLDS[idx]
        nxt = LEVEL_THRESHOLDS[idx + 1]
    title = LEVEL_TITLES[min(level - 1, len(LEVEL_TITLES) - 1)]
    span = max(1, nxt - base)
    return {
        "experience": xp,
        "level": level,
        "level_title": title,
        "level_base_xp": base,
        "next_level_xp": nxt,
        "xp_to_next": max(0, nxt - xp),
        "progress_to_next": round(min(100, max(0, (xp - base) * 100 / span))),
    }


def _mood(value: Any) -> str:
    raw = str(value or "calm")
    return raw if raw in MOOD_LABELS else "calm"


def _clean_state(row: Any) -> dict[str, Any]:
    data = row_to_dict(row) if hasattr(row, "keys") else dict(row or {})
    if not data:
        data = {
            "happiness": 70, "energy": 70, "fatigue": 20, "affection": 20,
            "experience": 0, "growth_level": 1, "current_mood": "calm",
        }
    for key in ("happiness", "energy", "fatigue", "affection"):
        data[key] = _round(data.get(key) or 0)
    data["experience"] = int(data.get("experience") or 0)
    data["growth_level"] = int(data.get("growth_level") or 1)
    data["current_mood"] = _mood(data.get("current_mood"))
    data["mood_label"] = data.get("mood_label") or MOOD_LABELS[data["current_mood"]]
    data["context"] = loads(data.get("context"), {})
    return data


def _pet_public(row: Any) -> dict[str, Any]:
    pet = row_to_dict(row) if hasattr(row, "keys") else dict(row or {})
    if not pet:
        return {}
    key = pet.get("personality") if pet.get("personality") in PERSONALITIES else "gentle"
    pet["personality"] = key
    pet["personality_label"] = PERSONALITIES[key]["label"]
    pet["personality_desc"] = PERSONALITIES[key]["desc"]
    if pet.get("created_at"):
        try:
            pet["days_together"] = max(0, (date.today() - date.fromisoformat(pet["created_at"][:10])).days) + 1
        except ValueError:
            pet["days_together"] = 1
    return pet


# ---------------------------------------------------------------- 读取

def _pet_row(conn, pet_id: str | None = None) -> dict | None:
    if pet_id:
        row = conn.execute(
            "SELECT * FROM pet_profiles WHERE id=? AND user_id=?", (pet_id, svc.DEFAULT_USER)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM pet_profiles WHERE user_id=? AND status='active'"
            " ORDER BY created_at LIMIT 1", (svc.DEFAULT_USER,)
        ).fetchone()
    return row_to_dict(row)


def _latest_state(conn, pet_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM pet_states WHERE pet_id=? ORDER BY recorded_at DESC, rowid DESC LIMIT 1",
        (pet_id,),
    ).fetchone()
    return _clean_state(row)


def _insert_state(conn, pet_id: str, state: dict[str, Any], source: str,
                  context: dict[str, Any] | None = None) -> str:
    state_id = new_id("ps")
    conn.execute(
        "INSERT INTO pet_states(id, pet_id, state_date, happiness, energy, fatigue, affection,"
        " experience, growth_level, current_mood, mood_label, last_interaction_at, source,"
        " context, recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            state_id, pet_id, today_str(),
            _round(state.get("happiness", 70)), _round(state.get("energy", 70)),
            _round(state.get("fatigue", 20)), _round(state.get("affection", 20)),
            int(state.get("experience") or 0), int(state.get("growth_level") or 1),
            _mood(state.get("current_mood")), MOOD_LABELS[_mood(state.get("current_mood"))],
            state.get("last_interaction_at"), source, dumps(context or {}), now_iso(),
        ),
    )
    return state_id


def _state_changed(prev: dict[str, Any], new: dict[str, Any]) -> bool:
    for key in ("happiness", "energy", "fatigue", "affection"):
        if abs(float(prev.get(key) or 0) - float(new.get(key) or 0)) >= 0.5:
            return True
    return (
        _mood(prev.get("current_mood")) != _mood(new.get("current_mood"))
        or int(prev.get("experience") or 0) != int(new.get("experience") or 0)
        or int(prev.get("growth_level") or 1) != int(new.get("growth_level") or 1)
    )


def get_pet(pet_id: str | None = None) -> dict | None:
    with read() as conn:
        row = _pet_row(conn, pet_id)
        if not row:
            return None
        pet = _pet_public(row)
        state = _latest_state(conn, row["id"])
        interactions = conn.execute(
            "SELECT COUNT(*) AS n, MAX(created_at) AS last_at FROM pet_interactions WHERE pet_id=?",
            (row["id"],),
        ).fetchone()
        memories = conn.execute(
            "SELECT COUNT(*) AS n FROM pet_memories WHERE pet_id=?", (row["id"],)
        ).fetchone()
    pet["state"] = state
    pet["growth"] = _level_info(state["experience"])
    pet["relationship"] = {
        "days_together": pet.get("days_together", 1),
        "interactions_total": int(interactions["n"] or 0),
        "last_interaction_at": interactions["last_at"],
        "memories_total": int(memories["n"] or 0),
    }
    return pet


def require_pet(pet_id: str | None = None) -> dict:
    pet = get_pet(pet_id)
    if not pet:
        raise ValueError("还没有创建宠物。先给小伙伴起个名字吧。")
    return pet


# ---------------------------------------------------------------- 身份

def create_pet(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = payload or {}
    name = str(payload.get("name") or "").strip()[:20]
    if not name:
        raise ValueError("请先给宠物起一个名字（1-20 个字）")
    personality, personality_label = _personality(payload.get("personality"))
    species = str(payload.get("species") or "小井灵").strip()[:20] or "小井灵"
    color = str(payload.get("color") or "").strip()[:20] or None

    with tx() as conn:
        svc._ensure_user(conn)
        existing = _pet_row(conn)
        if existing:
            pet_id = existing["id"]
            created = False
            status = "exists"
        else:
            pet_id = new_id("pet")
            now = now_iso()
            conn.execute(
                "INSERT INTO pet_profiles(id, user_id, name, species, personality, color, status,"
                " version, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (pet_id, svc.DEFAULT_USER, name, species, personality, color, "active", 1, now, now),
            )
            initial = {
                "happiness": 72, "energy": 70, "fatigue": 18, "affection": 20,
                "experience": 0, "growth_level": 1, "current_mood": "calm",
            }
            _insert_state(conn, pet_id, initial, source="created",
                          context={"reason": "第一次见面", "personality": personality})
            for key, value in DEFAULT_PREFERENCES.items():
                conn.execute(
                    "INSERT INTO pet_preferences(id, pet_id, key, value, status, created_at, updated_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (new_id("pp"), pet_id, key, dumps(value), "confirmed", now, now),
                )
            _memory_upsert(
                conn, pet_id, "bond", "first_meeting",
                f"第一次见面：{name}来到了 LifeOS。",
                "system", pet_id, confidence=1.0,
            )
            svc._log(conn, "lifeos_pet_create", {"name": name, "personality": personality},
                     "success", f"创建宠物：{name}（{personality_label}）",
                     after={"pet_id": pet_id})
            created = True
            status = "created"
    if created:
        # 如果今天已经有健康数据，初次见面的状态就直接反映真实节奏。
        try:
            if _health_brief(today_str()).get("has_data"):
                refresh_state(pet_id, reason="created", force=True)
        except Exception:
            pass
    return {"status": status, "created": created, "pet": get_pet(pet_id)}


def update_pet(fields: dict[str, Any], pet_id: str | None = None,
               reason: str | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    allowed = {k: v for k, v in (fields or {}).items()
               if k in {"name", "species", "personality", "color"} and v is not None}
    if not allowed:
        raise ValueError("可修改的字段只有：name / species / personality / color")
    updates: dict[str, Any] = {}
    if "name" in allowed:
        name = str(allowed["name"]).strip()[:20]
        if not name:
            raise ValueError("名字不能为空")
        updates["name"] = name
    if "species" in allowed:
        updates["species"] = str(allowed["species"]).strip()[:20] or "小井灵"
    if "personality" in allowed:
        updates["personality"] = _personality(allowed["personality"])[0]
    if "color" in allowed:
        updates["color"] = str(allowed["color"]).strip()[:20] or None

    with tx() as conn:
        current = _pet_row(conn, pet["id"])
        if not current:
            raise ValueError("宠物不存在")
        sets = ", ".join(f"{key}=?" for key in updates)
        conn.execute(
            f"UPDATE pet_profiles SET {sets}, version=version+1, updated_at=? WHERE id=?",
            (*updates.values(), now_iso(), pet["id"]),
        )
        if "personality" in updates:
            _memory_upsert(
                conn, pet["id"], "preference", "personality",
                f"主人把性格调整为{PERSONALITIES[updates['personality']]['label']}。",
                "system", pet["id"], confidence=0.9,
            )
        svc._log(conn, "lifeos_pet_update", {"fields": updates}, "success",
                 f"更新宠物信息：{'、'.join(updates)}",
                 before={k: current.get(k) for k in updates}, after=updates)
    return {"status": "updated", "pet": get_pet(pet["id"]), "reason": reason}


# ---------------------------------------------------------------- 外观
# 外观与状态/成长完全解耦：刷新精力、互动、升级都不会改变轮廓或颜色。

def default_appearance(pet_id: str, user_id: str | None = None) -> dict[str, Any]:
    """首次读取时的确定性默认值；同一只宠物永远得到同一个种子。"""
    owner = user_id or svc.DEFAULT_USER
    return {
        "pet_id": pet_id,
        "user_id": owner,
        "generator_version": APPEARANCE_GENERATOR_VERSION,
        # seed 显式包含用户与宠物，避免跨用户/跨宠物撞形。
        "appearance_seed": f"lifeos-pet-v1:{owner}:{pet_id}",
        "shape_type": "random",
        "cat_type": DEFAULT_CAT_TYPE,
        "body_color": DEFAULT_BODY_COLOR,
        "motion_enabled": True,
        "updated_at": None,
    }


def _appearance_public(row: Any, pet_id: str, user_id: str | None = None) -> dict[str, Any]:
    return {
        "pet_id": pet_id,
        "user_id": user_id,
        "generator_version": int(row["generator_version"] or APPEARANCE_GENERATOR_VERSION),
        "appearance_seed": row["appearance_seed"],
        "shape_type": _shape(row["shape_type"]),
        "cat_type": _cat(row["cat_type"] if "cat_type" in row.keys() else DEFAULT_CAT_TYPE),
        "body_color": _color(row["body_color"], keep_default=True),
        "motion_enabled": bool(row["motion_enabled"]),
        "updated_at": row["updated_at"],
    }


def _shape(value: Any) -> str:
    shape = str(value or "").strip().lower()
    if shape not in APPEARANCE_SHAPES:
        raise ValueError("形状类型只能是 random / circle / pebble / buddy / star")
    return shape


def _cat(value: Any) -> str:
    cat = str(value or "").strip().lower()
    if cat not in CAT_TYPES:
        raise ValueError("猫品种不在支持列表中")
    return cat


def _color(value: Any, keep_default: bool = False) -> str:
    text = str(value or "").strip()
    match = _HEX_RE.match(text)
    if not match:
        if keep_default:
            return DEFAULT_BODY_COLOR
        raise ValueError("颜色需要是 #RRGGBB 格式")
    return f"#{match.group(1).upper()}"


def _motion(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and int(value) in (0, 1):
        return bool(int(value))
    if isinstance(value, str) and value.strip().lower() in ("true", "1", "on", "yes"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "0", "off", "no"):
        return False
    raise ValueError("motion_enabled 必须是布尔值")


def _normalize_appearance(data: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("外观参数格式不正确")
    result = dict(base)
    if "generator_version" in data:
        try:
            version = int(data["generator_version"])
        except (TypeError, ValueError):
            raise ValueError("generator_version 必须是整数") from None
        if version < 1 or version > 999:
            raise ValueError("generator_version 超出范围")
        result["generator_version"] = version
    if "appearance_seed" in data or "seed" in data:
        seed = str(data.get("appearance_seed", data.get("seed")) or "").strip()
        if not _APPEARANCE_SEED_RE.match(seed):
            raise ValueError("appearance_seed 只能包含字母、数字和 _ . : -，长度 1-96")
        result["appearance_seed"] = seed
    if "shape_type" in data or "shape" in data:
        result["shape_type"] = _shape(data.get("shape_type", data.get("shape")))
    if "cat_type" in data or "cat" in data:
        result["cat_type"] = _cat(data.get("cat_type", data.get("cat")))
    if "body_color" in data or "color" in data:
        result["body_color"] = _color(data.get("body_color", data.get("color")))
    if "motion_enabled" in data or "motion" in data:
        result["motion_enabled"] = _motion(data.get("motion_enabled", data.get("motion")))
    result.pop("updated_at", None)
    return result


def appearance_get(pet_id: str | None = None) -> dict[str, Any]:
    with read() as conn:
        pet = _pet_row(conn, pet_id)
        if not pet:
            return {"status": "no_pet", "pet_id": None, "appearance": None}
        row = conn.execute(
            "SELECT * FROM pet_appearances WHERE pet_id=?", (pet["id"],)
        ).fetchone()
    if not row:
        return {
            "status": "ok",
            "pet_id": pet["id"],
            "appearance": default_appearance(pet["id"], pet["user_id"]),
            "source": "default",
        }
    return {
        "status": "ok",
        "pet_id": pet["id"],
        "appearance": _appearance_public(row, pet["id"], pet["user_id"]),
        "source": "server",
    }


def appearance_update(payload: dict[str, Any] | None = None,
                      pet_id: str | None = None,
                      reason: str | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    raw = payload or {}
    data = raw.get("appearance") if isinstance(raw.get("appearance"), dict) else raw
    current = appearance_get(pet["id"])["appearance"] or default_appearance(
        pet["id"], pet["user_id"]
    )
    next_appearance = _normalize_appearance(data, current)
    now = now_iso()
    with tx() as conn:
        conn.execute(
            "INSERT INTO pet_appearances(pet_id, generator_version, appearance_seed,"
            " shape_type, cat_type, body_color, motion_enabled, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(pet_id) DO UPDATE SET"
            " generator_version=excluded.generator_version,"
            " appearance_seed=excluded.appearance_seed,"
            " shape_type=excluded.shape_type,"
            " cat_type=excluded.cat_type,"
            " body_color=excluded.body_color,"
            " motion_enabled=excluded.motion_enabled,"
            " updated_at=excluded.updated_at",
            (
                pet["id"], next_appearance["generator_version"],
                next_appearance["appearance_seed"], next_appearance["shape_type"],
                next_appearance["cat_type"],
                next_appearance["body_color"], 1 if next_appearance["motion_enabled"] else 0,
                now, now,
            ),
        )
        svc._log(
            conn, "lifeos_pet_appearance_update",
            {"cat": next_appearance["cat_type"], "color": next_appearance["body_color"],
             "motion": next_appearance["motion_enabled"]},
            "success", f"更新宠物外观：{pet['name']}",
            before={k: current.get(k) for k in
                    ("appearance_seed", "shape_type", "cat_type", "body_color", "motion_enabled")},
            after={k: next_appearance.get(k) for k in
                   ("appearance_seed", "shape_type", "cat_type", "body_color", "motion_enabled")},
        )
    return {
        "status": "updated",
        "pet_id": pet["id"],
        "appearance": {**next_appearance, "updated_at": now},
        "source": "server",
        "reason": reason,
    }


# ---------------------------------------------------------------- 生活上下文

def _health_brief(day: str) -> dict[str, Any]:
    from . import health as health_mod

    summary = health_mod.summary_get(day) or {}
    assessment = health_mod.assessment_get(day) or {}
    try:
        base = health_mod.baseline(7)
    except Exception:
        base = {}
    score = assessment.get("score")
    return {
        "date": day,
        "status": assessment.get("status") or ("ok" if score is not None else "no_data"),
        "score": round(float(score), 1) if score is not None else None,
        "level": assessment.get("level"),
        "level_label": assessment.get("level_label"),
        "confidence": assessment.get("confidence"),
        "sleep_hours": summary.get("sleep_hours"),
        "sleep_quality": summary.get("sleep_quality"),
        "energy_level": summary.get("energy_level"),
        "mood": summary.get("mood"),
        "exercise_min": summary.get("exercise_min"),
        "study_load_min": summary.get("study_load_min"),
        "screen_min": summary.get("screen_min"),
        "record_count": summary.get("record_count") or 0,
        "has_data": bool(summary.get("record_count")),
        "baseline": {
            "days": base.get("days"),
            "avg_score": base.get("avg_score"),
            "avg_sleep_hours": base.get("avg_sleep_hours"),
            "sleep_debt_hours": base.get("sleep_debt_hours"),
            "trend": base.get("trend"),
            "days_with_data": base.get("days_with_data"),
        },
    }


def _task_brief(day: str) -> dict[str, Any]:
    today_tasks = svc.task_list(date_from=day, date_to=day, limit=200)
    done = [t for t in today_tasks if t.get("status") == "done"]
    open_tasks = [t for t in today_tasks if t.get("status") in ("todo", "doing")]
    all_open = svc.task_list(status="open", limit=300)
    overdue = [t for t in all_open if (t.get("scheduled_date") or "") and t["scheduled_date"] < day]
    latest_done = None
    if done:
        latest_done = sorted(done, key=lambda t: t.get("updated_at") or "", reverse=True)[0]
    return {
        "date": day,
        "total": len(today_tasks),
        "done_today": len(done),
        "open_today": len(open_tasks),
        "overdue": len(overdue),
        "latest_done_title": latest_done.get("title") if latest_done else None,
    }


def _goal_brief(limit: int = 3) -> list[dict[str, Any]]:
    goals = svc.goal_list("active", 20)
    brief = []
    for goal in goals[:limit]:
        brief.append({
            "id": goal["id"],
            "title": goal.get("title"),
            "progress_pct": goal.get("computed_progress", goal.get("progress_pct", 0)),
            "target_date": goal.get("target_date"),
        })
    return brief


def _interaction_brief(conn, pet_id: str, day: str) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT id, interaction_type, created_at, xp_granted FROM pet_interactions"
        " WHERE pet_id=? AND substr(created_at,1,10)=? ORDER BY created_at DESC",
        (pet_id, day),
    ).fetchall()
    last = conn.execute(
        "SELECT interaction_type, created_at FROM pet_interactions WHERE pet_id=?"
        " ORDER BY created_at DESC LIMIT 1", (pet_id,),
    ).fetchone()
    by_type: dict[str, int] = {}
    for row in rows:
        by_type[row["interaction_type"]] = by_type.get(row["interaction_type"], 0) + 1
    return {
        "today": len(rows),
        "xp_today": sum(1 for row in rows if int(row["xp_granted"] or 0) > 0),
        "by_type": by_type,
        "last_at": last["created_at"] if last else None,
        "last_type": last["interaction_type"] if last else None,
        "last_type_label": INTERACTIONS.get(last["interaction_type"], {}).get("label") if last else None,
    }


def _life_context(pet: dict[str, Any], day: str | None = None) -> dict[str, Any]:
    day = _day(day)
    health = _health_brief(day)
    tasks = _task_brief(day)
    with read() as conn:
        interactions = _interaction_brief(conn, pet["id"], day)
    return {
        "date": day,
        "pet": {
            "id": pet["id"], "name": pet["name"],
            "personality": pet.get("personality", "gentle"),
            "days_together": pet.get("days_together", 1),
        },
        "health": health,
        "tasks": tasks,
        "goals": _goal_brief(),
        "interactions": interactions,
    }


# ---------------------------------------------------------------- 状态推导

def _derive_state(prev: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """由健康/任务/互动推导目标状态，并以惯性混合，避免数值跳变。"""
    health = ctx["health"]
    tasks = ctx["tasks"]
    inter = ctx["interactions"]
    score = health.get("score")
    sleep = health.get("sleep_hours")
    exercise = health.get("exercise_min")

    prev_h = float(prev.get("happiness", 70))
    prev_e = float(prev.get("energy", 70))
    prev_f = float(prev.get("fatigue", 20))
    prev_a = float(prev.get("affection", 20))

    target_h = 64.0
    if score is not None:
        if score >= 60:
            target_h += 6
        elif score >= 40:
            target_h += 2
        else:
            target_h -= 3
    target_h += min(12, tasks["done_today"] * 4)
    target_h += min(12, inter["today"] * 3)
    target_h += min(6, prev_a * 0.1)
    if inter["last_at"] and (_hours_since(inter["last_at"]) or 99) <= 6:
        target_h += 4
    target_h = _clamp(target_h, 40, 96)

    target_f = 38.0
    if score is not None:
        target_f += (60 - float(score)) * 0.35
    if sleep is not None and float(sleep) < 6.5:
        target_f += (6.5 - float(sleep)) * 8
    load = health.get("study_load_min")
    if load is not None:
        target_f += 6 if float(load) >= 300 else (10 if float(load) >= 420 else 0)
    if exercise is not None:
        target_f += 4 if float(exercise) >= 60 else (-2 if float(exercise) >= 20 else 0)
    target_f -= min(12, inter["by_type"].get("rest", 0) * 6)
    target_f += min(9, inter["by_type"].get("play", 0) * 3)
    target_f = _clamp(target_f, 8, 88)

    target_e = 60.0
    if score is not None:
        target_e += (float(score) - 60) * 0.25
    if sleep is not None:
        target_e += (float(sleep) - 7) * 3.5
    if exercise is not None and 20 <= float(exercise) <= 60:
        target_e += 3
    target_e -= min(8, inter["by_type"].get("play", 0) * 2)
    target_e = _clamp(target_e, 30, 96)

    new_h = _round(prev_h * 0.55 + target_h * 0.45)
    new_e = _round(prev_e * 0.55 + target_e * 0.45)
    new_f = _round(prev_f * 0.55 + target_f * 0.45)
    # 亲密度只增不减，避免用户因忙碌被「扣感情」。
    new_a = _round(_clamp(prev_a + (1.2 if inter["today"] > 0 else 0.0), 0, 100))

    state = {
        "happiness": _clamp(new_h, 35, 96),
        "energy": _clamp(new_e, 35, 95),
        "fatigue": _clamp(new_f, 5, 85),
        "affection": new_a,
        "experience": int(prev.get("experience") or 0),
        "growth_level": int(prev.get("growth_level") or 1),
        "last_interaction_at": inter["last_at"] or prev.get("last_interaction_at"),
    }
    state["current_mood"] = _derive_mood(state, ctx)
    return state


def _derive_mood(state: dict[str, Any], ctx: dict[str, Any]) -> str:
    health = ctx["health"]
    score = health.get("score")
    sleep = health.get("sleep_hours")
    inter = ctx["interactions"]
    if state["fatigue"] >= 66:
        return "sleepy"
    if sleep is not None and float(sleep) < 5.5 and (score is None or float(score) < 45):
        return "sleepy"
    if score is not None and float(score) < 38 and inter["today"] == 0:
        return "worried"
    if sleep is not None and float(sleep) < 6.2 and (score is None or float(score) < 50):
        return "sleepy"
    if ctx["tasks"]["done_today"] and state["happiness"] >= 66:
        return "proud"
    if state["happiness"] >= 82 and state["affection"] >= 40:
        return "happy"
    if inter["last_at"]:
        hours = _hours_since(inter["last_at"])
        if hours is not None and hours >= 20:
            return "missing"
    return "calm"


def refresh_state(pet_id: str | None = None, reason: str = "manual", force: bool = False) -> dict[str, Any]:
    pet = require_pet(pet_id)
    ctx = _life_context(pet)
    with tx() as conn:
        prev = _latest_state(conn, pet["id"])
        new = _derive_state(prev, ctx)
        if not force and not _state_changed(prev, new):
            return {
                "status": "unchanged", "updated": False, "pet_id": pet["id"],
                "state": prev, "derived_from": _context_brief(ctx),
            }
        _insert_state(conn, pet["id"], new, source=reason,
                      context={**_context_brief(ctx), "reason": reason})
        if reason in ("manual", "profile_update"):
            svc._log(conn, "lifeos_pet_state_update", {"reason": reason}, "success",
                     f"刷新宠物状态：{pet['name']}（{MOOD_LABELS[new['current_mood']]}）",
                     before={k: prev.get(k) for k in ("happiness", "energy", "fatigue", "affection")},
                     after={k: new.get(k) for k in ("happiness", "energy", "fatigue", "affection")})
    return {
        "status": "updated", "updated": True, "pet_id": pet["id"],
        "state": {**new, "mood_label": MOOD_LABELS[new["current_mood"]]},
        "derived_from": _context_brief(ctx),
    }


def _context_brief(ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        "date": ctx["date"],
        "health_score": ctx["health"].get("score"),
        "sleep_hours": ctx["health"].get("sleep_hours"),
        "exercise_min": ctx["health"].get("exercise_min"),
        "tasks_done_today": ctx["tasks"].get("done_today"),
        "tasks_overdue": ctx["tasks"].get("overdue"),
        "interactions_today": ctx["interactions"].get("today"),
        "xp_interactions_today": ctx["interactions"].get("xp_today"),
    }


def state_get(pet_id: str | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    ctx = _life_context(pet)
    with read() as conn:
        state = _latest_state(conn, pet["id"])
    return {
        "pet_id": pet["id"],
        "name": pet["name"],
        "state": state,
        "derived_from": _context_brief(ctx),
        "freshness": {
            "last_interaction_at": ctx["interactions"]["last_at"],
            "hours_since_interaction": _hours_since(ctx["interactions"]["last_at"]),
            "state_recorded_at": state.get("recorded_at"),
        },
        "note": DISCLAIMER,
    }


def state_history(pet_id: str | None = None, date_from: str | None = None,
                  date_to: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    pet = require_pet(pet_id)
    start = _day(date_from) if date_from else (date.today() - timedelta(days=29)).isoformat()
    end = _day(date_to) if date_to else today_str()
    with read() as conn:
        rows = rows_to_dicts(conn.execute(
            "SELECT * FROM pet_states WHERE pet_id=? AND state_date>=? AND state_date<=?"
            " ORDER BY recorded_at DESC, rowid DESC LIMIT ?",
            (pet["id"], start, end, max(1, min(int(limit or 30), 200))),
        ).fetchall())
    return [_clean_state(row) for row in rows]


# ---------------------------------------------------------------- 成长

def _grant_xp(conn, pet: dict[str, Any], source_type: str, source_id: str | None,
              event_type: str, source_key: str, title: str | None = None,
              detail: str | None = None, xp: int | None = None,
              occurred_at: str | None = None) -> dict[str, Any]:
    """在给定事务内授予经验。幂等：同一 source_key 只给一次。"""
    if event_type not in XP_RULES:
        raise ValueError("未知的成长事件类型")
    state = _latest_state(conn, pet["id"])
    existing = conn.execute(
        "SELECT * FROM pet_growth_events WHERE pet_id=? AND source_key=?",
        (pet["id"], source_key),
    ).fetchone()
    if existing:
        row = row_to_dict(existing)
        return {
            "granted": False, "already": True, "event_id": row["id"],
            "xp": 0, "xp_before": state["experience"], "xp_after": state["experience"],
            "level_before": state["growth_level"], "level_after": state["growth_level"],
            "source_key": source_key, "title": row.get("title"),
        }

    amount = int(XP_RULES[event_type] if xp is None else xp)
    amount = max(0, amount)
    xp_before = int(state["experience"])
    level_before = _level_info(xp_before)["level"]
    if amount == 0:
        return {
            "granted": False, "already": False, "event_id": None,
            "xp": 0, "xp_before": xp_before, "xp_after": xp_before,
            "level_before": level_before, "level_after": level_before,
            "source_key": source_key, "title": title,
        }
    xp_after = xp_before + amount
    level_after = _level_info(xp_after)["level"]
    event_id = new_id("pge")
    now = now_iso()
    conn.execute(
        "INSERT INTO pet_growth_events(id, pet_id, event_type, source_type, source_id, source_key,"
        " experience, growth_level_before, growth_level_after, title, detail, occurred_at, created_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (event_id, pet["id"], event_type, source_type, source_id, source_key, amount,
         level_before, level_after, title, detail, occurred_at or now, now),
    )
    if level_after > level_before:
        _memory_upsert(
            conn, pet["id"], "milestone", f"level:{level_after}",
            f"成长到 Lv.{level_after}「{_level_info(xp_after)['level_title']}」。",
            "growth", event_id, confidence=1.0,
        )
    return {
        "granted": True, "already": False, "event_id": event_id, "xp": amount,
        "xp_before": xp_before, "xp_after": xp_after,
        "level_before": level_before, "level_after": level_after,
        "source_key": source_key, "title": title,
    }


def gain_experience(pet_id: str | None = None, source_type: str = "system",
                    source_id: str | None = None, event_type: str | None = None,
                    title: str | None = None, detail: str | None = None,
                    source_key: str | None = None, xp: int | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    event_map = {
        "task": "task_completed", "goal": "goal_milestone", "interaction": "interaction",
        "health": "care", "system": "milestone",
    }
    source_type = str(source_type or "system").lower()
    if source_type not in event_map:
        raise ValueError("source_type 只支持 task/goal/interaction/health/system")
    event_type = event_type or event_map[source_type]
    if event_type not in XP_RULES:
        raise ValueError("event_type 只支持 task_completed/goal_milestone/interaction/care/milestone")
    ref = source_id or new_id("src")
    key = source_key or f"{source_type}:{ref}"

    with tx() as conn:
        result = _grant_xp(conn, pet, source_type, ref, event_type, key,
                           title=title, detail=detail, xp=xp)
        if result["granted"]:
            state = _latest_state(conn, pet["id"])
            state["experience"] = result["xp_after"]
            state["growth_level"] = result["level_after"]
            _insert_state(conn, pet["id"], state, source=f"growth:{event_type}",
                          context={"source_key": key, "event_id": result["event_id"],
                                   "xp": result["xp"]})
            svc._log(conn, "lifeos_pet_gain_experience",
                     {"source_type": source_type, "source_id": ref, "event_type": event_type},
                     "success", f"{pet['name']} 获得 {result['xp']} 经验",
                     after={"event_id": result["event_id"], "xp_after": result["xp_after"]})
    result["state"] = state_get(pet["id"])["state"]
    result["growth"] = _level_info(result["xp_after"])
    result["pet_id"] = pet["id"]
    return result


def growth_summary(pet_id: str | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    with read() as conn:
        state = _latest_state(conn, pet["id"])
        counts = rows_to_dicts(conn.execute(
            "SELECT event_type, COUNT(*) AS n, SUM(experience) AS xp FROM pet_growth_events"
            " WHERE pet_id=? GROUP BY event_type", (pet["id"],),
        ).fetchall())
        total = conn.execute(
            "SELECT COUNT(*) AS n, MIN(occurred_at) AS first_at FROM pet_growth_events WHERE pet_id=?",
            (pet["id"],),
        ).fetchone()
        recent = rows_to_dicts(conn.execute(
            "SELECT * FROM pet_growth_events WHERE pet_id=? ORDER BY occurred_at DESC LIMIT 5",
            (pet["id"],),
        ).fetchall())
        tasks = conn.execute(
            "SELECT COUNT(*) AS n FROM pet_growth_events WHERE pet_id=? AND event_type='task_completed'",
            (pet["id"],),
        ).fetchone()
        goals = conn.execute(
            "SELECT COUNT(*) AS n FROM pet_growth_events WHERE pet_id=? AND event_type='goal_milestone'",
            (pet["id"],),
        ).fetchone()
    info = _level_info(state["experience"])
    info.update({
        "pet_id": pet["id"],
        "name": pet["name"],
        "events_total": int(total["n"] or 0),
        "first_event_at": total["first_at"],
        "by_type": {row["event_type"]: {"count": row["n"], "xp": row["xp"] or 0} for row in counts},
        "tasks_completed": int(tasks["n"] or 0),
        "goal_milestones": int(goals["n"] or 0),
        "recent": recent,
    })
    return info


def growth_history(pet_id: str | None = None, date_from: str | None = None,
                   date_to: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    pet = require_pet(pet_id)
    start = _day(date_from) if date_from else (date.today() - timedelta(days=59)).isoformat()
    end = _day(date_to) if date_to else today_str()
    with read() as conn:
        return rows_to_dicts(conn.execute(
            "SELECT * FROM pet_growth_events WHERE pet_id=? AND substr(occurred_at,1,10)>=?"
            " AND substr(occurred_at,1,10)<=? ORDER BY occurred_at DESC LIMIT ?",
            (pet["id"], start, end, max(1, min(int(limit or 30), 200))),
        ).fetchall())


def sync_task_completion(task_id: str) -> dict[str, Any] | None:
    """任务完成钩子：失败不影响主流程。"""
    try:
        pet = get_pet()
        if not pet:
            return None
        task = svc.task_get(task_id)
        if not task or task.get("status") != "done":
            return None
        result = gain_experience(
            pet_id=pet["id"], source_type="task", source_id=task_id,
            event_type="task_completed", title=task.get("title"),
            detail="完成任务", source_key=f"task:{task_id}",
        )
        refresh_state(pet["id"], reason="task_completed")
        return result
    except Exception as exc:  # 陪伴功能不能拖垮主流程
        return {"status": "skipped", "error": str(exc)[:120]}


def sync_goal_progress(goal_id: str) -> dict[str, Any] | None:
    try:
        pet = get_pet()
        if not pet:
            return None
        goal = svc.goal_get(goal_id)
        if not goal:
            return None
        pct = int(goal.get("progress_pct") or 0)
        crossed = [m for m in (25, 50, 75, 100) if pct >= m]
        if not crossed:
            return None
        already = set()
        with read() as conn:
            rows = conn.execute(
                "SELECT source_key FROM pet_growth_events WHERE pet_id=? AND source_type='goal'",
                (pet["id"],),
            ).fetchall()
            already = {row["source_key"] for row in rows}
        best = max(crossed)
        key = f"goal:{goal_id}:{best}"
        if key in already:
            return None
        result = gain_experience(
            pet_id=pet["id"], source_type="goal", source_id=goal_id,
            event_type="goal_milestone", title=f"目标「{goal['title']}」达到 {best}%",
            detail="目标阶段进展", source_key=key,
        )
        refresh_state(pet["id"], reason="goal_milestone")
        return result
    except Exception as exc:
        return {"status": "skipped", "error": str(exc)[:120]}


def reconcile(days: int = 7) -> dict[str, Any]:
    """补记其他路径完成的任务/目标，保证经验不依赖单一入口。"""
    pet = get_pet()
    if not pet:
        return {"status": "no_pet", "tasks": 0, "goals": 0}
    days = max(1, min(int(days or 7), 60))
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    granted_tasks = 0
    granted_goals = 0
    for task in svc.task_list(status="done", limit=400):
        if (task.get("updated_at") or "")[:10] < start:
            continue
        result = gain_experience(
            pet_id=pet["id"], source_type="task", source_id=task["id"],
            event_type="task_completed", title=task.get("title"), detail="完成任务",
            source_key=f"task:{task['id']}",
        )
        if result.get("granted"):
            granted_tasks += 1
    for goal in svc.goal_list(None, 50):
        if (goal.get("updated_at") or "")[:10] < start:
            continue
        pct = int(goal.get("computed_progress") or 0)
        crossed = [m for m in (25, 50, 75, 100) if pct >= m]
        if not crossed:
            continue
        key = f"goal:{goal['id']}:{max(crossed)}"
        result = gain_experience(
            pet_id=pet["id"], source_type="goal", source_id=goal["id"],
            event_type="goal_milestone",
            title=f"目标「{goal['title']}」达到 {max(crossed)}%",
            detail="目标阶段进展", source_key=key,
        )
        if result.get("granted"):
            granted_goals += 1
    if granted_tasks or granted_goals:
        refresh_state(pet["id"], reason="reconcile")
    return {"status": "ok", "tasks": granted_tasks, "goals": granted_goals,
            "window_days": days, "pet_id": pet["id"]}


# ---------------------------------------------------------------- 互动

def _reply_text(pet: dict[str, Any], itype: str, message: str | None,
                ctx: dict[str, Any], state: dict[str, Any]) -> str:
    key = pet.get("personality") if pet.get("personality") in PERSONALITIES else "gentle"
    conf = PERSONALITIES[key]
    parts = [conf["lines"][itype]]
    health = ctx["health"]
    score = health.get("score")
    sleep = health.get("sleep_hours")
    if itype == "rest":
        parts.append("休息不会扣任何东西，我就在旁边。")
    elif score is not None and float(score) < 40:
        parts.append(f"今天你的精力只有 {round(float(score))} 分，我们不赶进度，先把身体照顾好。")
    elif sleep is not None and float(sleep) < 6.5:
        parts.append(f"昨晚只睡了 {float(sleep):g} 小时，今天慢一点也没关系。")
    elif ctx["tasks"]["done_today"]:
        parts.append(f"你今天已经完成了 {ctx['tasks']['done_today']} 件事，我看见了。")
    elif score is not None and float(score) >= 80 and state["fatigue"] < 50:
        parts.append("今天状态不错，适合做一点喜欢的事。")
    if itype == "talk" and message:
        parts.append("你说的我记住了，想继续聊就跟我说。")
    if key == "tsundere" and itype != "rest":
        parts.append(conf["suffix"])
    text = " ".join(part for part in parts if part)
    return text[:280]


def interact(interaction_type: str = "pet", message: str | None = None,
             channel: str = "web", pet_id: str | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    itype = _interaction_type(interaction_type)
    channel = channel if channel in ("web", "agent", "system") else "web"
    message = (str(message).strip()[:500] if message else None)
    ctx = _life_context(pet)
    effect = INTERACTIONS[itype]

    with tx() as conn:
        prev = _latest_state(conn, pet["id"])
        # 互动是即时反馈：在当前状态上加减，健康趋势由 refresh_state 统一收敛。
        state = dict(prev)
        state["happiness"] = _clamp(state["happiness"] + effect["happiness"], 0, 100)
        state["energy"] = _clamp(state["energy"] + effect["energy"], 0, 100)
        state["fatigue"] = _clamp(state["fatigue"] + effect["fatigue"], 0, 100)
        state["affection"] = _clamp(state["affection"] + effect["affection"], 0, 100)
        if itype == "rest":
            state["current_mood"] = "calm" if state["fatigue"] < 66 else "sleepy"
        elif itype in ("play", "feed", "pet", "talk") and state["fatigue"] < 70:
            state["current_mood"] = "happy" if state["happiness"] >= 60 else "calm"
        elif itype == "comfort":
            state["current_mood"] = "calm" if state["happiness"] >= 45 else "worried"

        reply = _reply_text(pet, itype, message, ctx, state)
        interaction_id = new_id("pi")
        xp_ok = ctx["interactions"]["xp_today"] < INTERACTION_XP_DAILY_CAP
        grant = _grant_xp(
            conn, pet, "interaction", interaction_id, "interaction",
            f"interaction:{interaction_id}",
            title=f"{effect['label']}互动", detail=message,
            xp=XP_RULES["interaction"] if xp_ok else 0,
        )
        if grant["granted"]:
            state["experience"] = grant["xp_after"]
            state["growth_level"] = grant["level_after"]
        else:
            state["experience"] = max(int(state["experience"]), grant["xp_after"])
            state["growth_level"] = max(int(state["growth_level"]), grant["level_after"])
        state["last_interaction_at"] = now_iso()

        conn.execute(
            "INSERT INTO pet_interactions(id, pet_id, interaction_type, channel, message, reply,"
            " mood_before, mood_after, happiness_delta, energy_delta, fatigue_delta, affection_delta,"
            " xp_granted, context, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                interaction_id, pet["id"], itype, channel, message, reply,
                prev.get("current_mood"), state["current_mood"],
                _round(state["happiness"] - prev["happiness"]),
                _round(state["energy"] - prev["energy"]),
                _round(state["fatigue"] - prev["fatigue"]),
                _round(state["affection"] - prev["affection"]),
                grant["xp"] if grant["granted"] else 0,
                dumps(_context_brief(ctx)), now_iso(),
            ),
        )
        _insert_state(conn, pet["id"], state, source="interaction",
                      context={**_context_brief(ctx), "interaction_id": interaction_id,
                               "type": itype})
        if itype in ("rest", "comfort"):
            _memory_upsert(
                conn, pet["id"], "care", f"care:{ctx['date']}",
                "在你需要的时候，一起休息过/被安慰过。",
                "interaction", interaction_id, confidence=0.7,
            )
        svc._log(conn, "lifeos_pet_interact", {"type": itype, "channel": channel},
                 "success", f"和{pet['name']}{effect['label']}",
                 after={"interaction_id": interaction_id, "xp": grant["xp"]})

    return {
        "status": "ok",
        "interaction": {
            "id": interaction_id, "type": itype, "label": effect["label"],
            "reply": reply, "channel": channel,
            "mood_before": prev.get("current_mood"), "mood_after": state["current_mood"],
            "happiness_delta": _round(state["happiness"] - prev["happiness"]),
            "energy_delta": _round(state["energy"] - prev["energy"]),
            "fatigue_delta": _round(state["fatigue"] - prev["fatigue"]),
            "affection_delta": _round(state["affection"] - prev["affection"]),
            "xp_granted": grant["xp"] if grant["granted"] else 0,
        },
        "level_up": grant["granted"] and grant["level_after"] > grant["level_before"],
        "state": {**state, "mood_label": MOOD_LABELS[state["current_mood"]]},
        "pet": get_pet(pet["id"]),
    }


def interaction_history(pet_id: str | None = None, limit: int = 20,
                        interaction_type: str | None = None) -> list[dict[str, Any]]:
    pet = require_pet(pet_id)
    sql = "SELECT * FROM pet_interactions WHERE pet_id=?"
    params: list[Any] = [pet["id"]]
    if interaction_type:
        sql += " AND interaction_type=?"
        params.append(_interaction_type(interaction_type))
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(max(1, min(int(limit or 20), 200)))
    with read() as conn:
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())
    for row in rows:
        row["label"] = INTERACTIONS.get(row.get("interaction_type"), {}).get("label", row.get("interaction_type"))
        row["context"] = loads(row.get("context"), {})
    return rows


# ---------------------------------------------------------------- 宠物记忆

def _memory_upsert(conn, pet_id: str, kind: str, key: str, content: str,
                   source_type: str, source_ref: str | None = None,
                   confidence: float = 0.85, sensitivity: str = "normal",
                   status: str = "confirmed") -> str:
    now = now_iso()
    existing = conn.execute(
        "SELECT id FROM pet_memories WHERE pet_id=? AND key=?", (pet_id, key)
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE pet_memories SET content=?, source_type=?, source_ref=?, confidence=?,"
            " status=?, sensitivity=?, updated_at=? WHERE id=?",
            (content, source_type, source_ref, confidence, status, sensitivity, now, existing["id"]),
        )
        return existing["id"]
    memory_id = new_id("pmem")
    conn.execute(
        "INSERT INTO pet_memories(id, pet_id, kind, key, content, source_type, source_ref,"
        " confidence, status, sensitivity, created_at, updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (memory_id, pet_id, kind, key, content, source_type, source_ref,
         confidence, status, sensitivity, now, now),
    )
    return memory_id


def memory_list(pet_id: str | None = None, limit: int = 30,
                kind: str | None = None) -> list[dict[str, Any]]:
    pet = require_pet(pet_id)
    sql = "SELECT * FROM pet_memories WHERE pet_id=?"
    params: list[Any] = [pet["id"]]
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(max(1, min(int(limit or 30), 100)))
    with read() as conn:
        return rows_to_dicts(conn.execute(sql, params).fetchall())


# ---------------------------------------------------------------- 偏好与陪伴

def _pref_rows(pet_id: str) -> dict[str, Any]:
    with read() as conn:
        rows = conn.execute(
            "SELECT key, value, status FROM pet_preferences WHERE pet_id=? ORDER BY key",
            (pet_id,),
        ).fetchall()
    values = dict(DEFAULT_PREFERENCES)
    for row in rows:
        if row["status"] == "confirmed":
            values[row["key"]] = loads(row["value"], row["value"])
    return values


def preferences(pet_id: str | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    values = _pref_rows(pet["id"])
    with read() as conn:
        rows = rows_to_dicts(conn.execute(
            "SELECT * FROM pet_preferences WHERE pet_id=? ORDER BY key", (pet["id"],),
        ).fetchall())
    return {"pet_id": pet["id"], "values": values, "items": rows}


def set_preference(key: str, value: Any, pet_id: str | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    key = str(key or "").strip()
    if not key or len(key) > 40:
        raise ValueError("偏好 key 不合法")
    now = now_iso()
    with tx() as conn:
        existing = conn.execute(
            "SELECT id FROM pet_preferences WHERE pet_id=? AND key=?", (pet["id"], key)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE pet_preferences SET value=?, status='confirmed', updated_at=? WHERE id=?",
                (dumps(value), now, existing["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO pet_preferences(id, pet_id, key, value, status, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (new_id("pp"), pet["id"], key, dumps(value), "confirmed", now, now),
            )
        svc._log(conn, "lifeos_pet_set_preference", {"key": key, "value": value},
                 "success", f"更新宠物偏好：{key}")
    return {"status": "ok", "key": key, "value": value, "preferences": _pref_rows(pet["id"])}


def _in_quiet(prefs: dict[str, Any]) -> bool:
    def parse(value: Any, fallback: str) -> tuple[int, int]:
        try:
            hour, minute = str(value or fallback).split(":")[:2]
            return int(hour), int(minute)
        except (ValueError, TypeError):
            return (23, 0) if fallback == "23:00" else (7, 0)
    sh, sm = parse(prefs.get("quiet_start"), "23:00")
    eh, em = parse(prefs.get("quiet_end"), "07:00")
    now = datetime.now()
    minutes = now.hour * 60 + now.minute
    start, end = sh * 60 + sm, eh * 60 + em
    if start == end:
        return False
    if start < end:
        return start <= minutes < end
    return minutes >= start or minutes < end


def _last_shown(pet_id: str) -> str | None:
    with read() as conn:
        row = conn.execute(
            "SELECT created_at FROM pet_behavior_events WHERE pet_id=?"
            " AND event_type='suggestion_shown' ORDER BY created_at DESC LIMIT 1",
            (pet_id,),
        ).fetchone()
    return row["created_at"] if row else None


def _suggest_kind(ctx: dict[str, Any]) -> str | None:
    health = ctx["health"]
    score = health.get("score")
    sleep = health.get("sleep_hours")
    if score is not None and float(score) < 40:
        return "care_rest"
    if sleep is not None and float(sleep) < 6.0:
        return "care_sleep"
    if ctx["tasks"]["done_today"]:
        return "celebrate"
    last = ctx["interactions"]["last_at"]
    hours = _hours_since(last)
    if last and hours is not None and hours >= 30:
        return "miss_you"
    if ctx["interactions"]["today"] == 0 and 8 <= datetime.now().hour <= 21:
        return "daily_hello"
    return None


def _kind_allowed(kind: str, prefs: dict[str, Any]) -> bool:
    if kind in ("care_rest", "care_sleep"):
        return bool(prefs.get("allow_health_care", True))
    if kind == "celebrate":
        return bool(prefs.get("allow_task_celebrate", True))
    return True


def _suggest_text(kind: str, pet: dict[str, Any], ctx: dict[str, Any]) -> tuple[str, str]:
    health = ctx["health"]
    score = health.get("score")
    sleep = health.get("sleep_hours")
    if kind == "care_rest":
        text = f"今天的精力只有 {round(float(score))} 分。要不要一起休息十分钟？不做任务也可以。"
        return text, "rest"
    if kind == "care_sleep":
        text = f"昨晚只睡了 {float(sleep):g} 小时。我今天安静一点，陪你慢慢来。"
        return text, "rest"
    if kind == "celebrate":
        title = ctx["tasks"].get("latest_done_title") or "今天的任务"
        text = f"你完成了「{title}」，我有点骄傲。要不要击个掌？"
        return text, "pet"
    if kind == "miss_you":
        return "有点想你了。你忙你的，我在这里。", "talk"
    return "我在。今天想先做什么？", "talk"


def suggest_interaction(pet_id: str | None = None, trigger: str | None = None,
                        record: bool = True) -> dict[str, Any]:
    pet = require_pet(pet_id)
    prefs = _pref_rows(pet["id"])
    if not prefs.get("proactive_enabled", True):
        return {"status": "disabled", "reason": "主动陪伴已关闭", "pet_id": pet["id"]}
    ctx = _life_context(pet)
    kind = trigger if trigger in ("care_rest", "care_sleep", "celebrate", "miss_you", "daily_hello") else _suggest_kind(ctx)
    if not kind:
        return {"status": "nothing", "reason": "现在没有需要提醒的事", "pet_id": pet["id"]}
    if not _kind_allowed(kind, prefs):
        return {"status": "disabled", "reason": f"{kind} 类型提醒已关闭", "pet_id": pet["id"]}
    if _in_quiet(prefs):
        return {"status": "quiet", "reason": "现在是安静时段", "pet_id": pet["id"]}
    mute_until = prefs.get(f"mute_{kind}")
    if mute_until and str(mute_until) > now_iso():
        return {"status": "muted", "reason": "你之前说过先不要这类提醒",
                "muted_until": mute_until, "pet_id": pet["id"]}

    trigger_key = f"{kind}:{ctx['date']}"
    with read() as conn:
        seen = conn.execute(
            "SELECT 1 FROM pet_behavior_events WHERE pet_id=? AND trigger_key=?"
            " AND event_type IN ('suggestion_shown','suggestion_rejected','suggestion_accepted')"
            " LIMIT 1",
            (pet["id"], trigger_key),
        ).fetchone()
    if seen:
        return {"status": "deduped", "reason": "同类提醒今天已经出现过", "pet_id": pet["id"]}

    last = _last_shown(pet["id"])
    gap = _hours_since(last)
    cooldown = float(prefs.get("cooldown_minutes") or 90) / 60
    if gap is not None and gap < cooldown:
        return {"status": "cooldown", "reason": "离上次提醒太近了", "pet_id": pet["id"],
                "next_after_minutes": round((cooldown - gap) * 60)}

    text, itype = _suggest_text(kind, pet, ctx)
    if pet.get("personality") == "tsundere":
        text = text + " ……只是顺便问问。"
    with tx() as conn:
        if record:
            conn.execute(
                "INSERT INTO pet_behavior_events(id, pet_id, event_type, trigger_key, kind, payload, created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (new_id("pbe"), pet["id"], "suggestion_shown", trigger_key, kind,
                 dumps({"text": text, "interaction_type": itype}), now_iso()),
            )
            svc._log(conn, "lifeos_pet_suggest_interaction", {"kind": kind},
                     "success", f"{pet['name']} 主动关心：{kind}")
    return {
        "status": "suggested", "pet_id": pet["id"], "kind": kind,
        "trigger_key": trigger_key, "message": text,
        "interaction_type": itype, "mood": ctx["health"].get("level"),
        "actions": ["accepted", "dismissed"],
    }


def record_feedback(feedback: str, trigger_key: str | None = None,
                    kind: str | None = None, detail: str | None = None,
                    pet_id: str | None = None) -> dict[str, Any]:
    pet = require_pet(pet_id)
    raw = str(feedback or "").strip().lower()
    mapping = {
        "accepted": "accepted", "accept": "accepted", "yes": "accepted",
        "喜欢": "accepted", "可以": "accepted", "好": "accepted",
        "dismissed": "dismissed", "dismiss": "dismissed", "later": "dismissed",
        "拒绝": "dismissed", "不用": "dismissed", "以后": "dismissed",
        "muted": "muted", "mute": "muted", "静音": "muted", "别提醒": "muted",
    }
    action = mapping.get(raw)
    if not action:
        raise ValueError("反馈只支持 accepted / dismissed / muted")
    mute_hours = 48 if action == "dismissed" else (24 * 7 if action == "muted" else 0)
    muted_until = (datetime.now() + timedelta(hours=mute_hours)).replace(microsecond=0).isoformat() if mute_hours else None
    event_type = "suggestion_accepted" if action == "accepted" else "suggestion_rejected"
    with tx() as conn:
        conn.execute(
            "INSERT INTO pet_behavior_events(id, pet_id, event_type, trigger_key, kind, payload, created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (new_id("pbe"), pet["id"], event_type, trigger_key, kind,
             dumps({"feedback": action, "detail": detail, "muted_until": muted_until}), now_iso()),
        )
        if muted_until and kind:
            key = f"mute_{kind}"
            existing = conn.execute(
                "SELECT id FROM pet_preferences WHERE pet_id=? AND key=?", (pet["id"], key)
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE pet_preferences SET value=?, status='confirmed', updated_at=? WHERE id=?",
                    (dumps(muted_until), now_iso(), existing["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO pet_preferences(id, pet_id, key, value, status, created_at, updated_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (new_id("pp"), pet["id"], key, dumps(muted_until), "confirmed", now_iso(), now_iso()),
                )
            _memory_upsert(
                conn, pet["id"], "care", f"feedback:{kind}",
                f"主人暂时不想被「{kind}」提醒，先安静到 {muted_until[:16].replace('T', ' ')}。",
                "interaction", trigger_key, confidence=0.9,
            )
        elif action == "accepted" and kind:
            _memory_upsert(
                conn, pet["id"], "habit", f"likes:{kind}",
                "主人接受过这类主动关心，之后可以继续用。",
                "interaction", trigger_key, confidence=0.7,
            )
        svc._log(conn, "lifeos_pet_record_feedback", {"feedback": action, "kind": kind},
                 "success", f"记录宠物互动反馈：{action}")
    return {
        "status": "ok", "feedback": action, "kind": kind,
        "trigger_key": trigger_key, "muted_until": muted_until,
        "preferences": _pref_rows(pet["id"]),
    }


# ---------------------------------------------------------------- 上下文检索

def context_retrieve(pet_id: str | None = None, include_reconcile: bool = True) -> dict[str, Any]:
    pet = get_pet(pet_id)
    if not pet:
        return {
            "status": "no_pet",
            "message": "还没有宠物。可以先问用户想给小伙伴起什么名字、选哪种性格，再调用 lifeos_pet_create。",
            "suggestion": {"name": None, "personalities": [
                {"key": key, "label": value["label"], "desc": value["desc"]}
                for key, value in PERSONALITIES.items()
            ]},
        }
    if include_reconcile:
        try:
            reconcile(7)
            pet = get_pet(pet["id"]) or pet
        except Exception:
            pass
    ctx = _life_context(pet)
    memories = memory_list(pet["id"], limit=8)
    user_memories = []
    try:
        user_memories = [
            {"type": m.get("type"), "key": m.get("key"), "content": m.get("content")}
            for m in svc.memory_search("作息 睡眠 精力 学习", limit=4)
        ]
    except Exception:
        pass
    guidance = []
    score = ctx["health"].get("score")
    if score is not None and float(score) < 40:
        guidance.append("先照顾身体：建议一起休息，不安排高强度任务。")
    elif ctx["health"].get("sleep_hours") is not None and float(ctx["health"]["sleep_hours"]) < 6.5:
        guidance.append("睡眠偏少：用安静陪伴的语气，不要催任务。")
    if ctx["tasks"]["done_today"]:
        guidance.append("肯定已完成的事，不评价没完成的部分。")
    if ctx["tasks"]["overdue"]:
        guidance.append("有逾期任务，但不要责备；用户主动问起再一起拆最小一步。")
    if not guidance:
        guidance.append("正常陪伴即可，短句、具体、不打扰。")
    with read() as conn:
        state = _latest_state(conn, pet["id"])
    return {
        "status": "ok",
        "pet": {k: pet.get(k) for k in ("id", "name", "species", "personality",
                                        "personality_label", "days_together")},
        "state": state,
        "growth": growth_summary(pet["id"]),
        "health": ctx["health"],
        "today": ctx["tasks"],
        "goals": ctx["goals"],
        "interaction": ctx["interactions"],
        "pet_memories": memories,
        "user_memories": user_memories,
        "suggestion": suggest_interaction(pet["id"], record=False),
        "guidance": guidance,
        "red_lines": [
            "休息/疲劳/生病/任务未完成都不扣经验、不责备。",
            "成长值只由规则计算，不凭空修改。",
            "主动提醒要遵守去重、冷却、安静时段与用户关闭意愿。",
        ],
        "note": DISCLAIMER,
    }
