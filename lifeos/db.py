"""SQLite 连接、迁移与通用工具。数据库是 LifeOS 的唯一事实源。"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("LIFEOS_DATA_DIR", BASE_DIR / "data"))
DB_PATH = Path(os.environ.get("LIFEOS_DB_PATH", DATA_DIR / "lifeos.db"))
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

SCHEMA_VERSION = 7


def now_iso() -> str:
    """本地时间 ISO 字符串（演示环境单时区，避免前端换算）。"""
    return datetime.now().replace(microsecond=0).isoformat()


def today_str() -> str:
    return datetime.now().date().isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


@contextmanager
def read() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate(conn)
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )
    finally:
        conn.close()


def _extract_block(text: str, table: str) -> str | None:
    match = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \(.*?\n\);", text, re.S)
    return match.group(0) if match else None


def _migrate(conn: sqlite3.Connection) -> None:
    """就地迁移：只做增量表结构修补，新表由 schema.sql 的 IF NOT EXISTS 兜底。"""
    _migrate_events(conn)
    _migrate_proposals(conn)
    _migrate_health(conn)
    _migrate_pet_appearance(conn)


def _migrate_proposals(conn: sqlite3.Connection) -> None:
    """proposals.kind 的 CHECK 需要容纳 event_batch（课表批量导入）。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='proposals'"
    ).fetchone()
    if not row or "event_batch" in (row["sql"] or ""):
        return
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    create = _extract_block(text, "proposals")
    if not create:
        return
    indexes = re.findall(r"CREATE INDEX IF NOT EXISTS \w+ ON proposals\([^;]*\);", text)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA legacy_alter_table = ON")  # 保留子表 FK 指向 proposals
    try:
        conn.execute("ALTER TABLE proposals RENAME TO proposals_legacy")
        conn.execute("DROP INDEX IF EXISTS idx_proposals_open")
        conn.execute(create)
        old_cols = [r["name"] for r in conn.execute("PRAGMA table_info(proposals_legacy)")]
        new_cols = [r["name"] for r in conn.execute("PRAGMA table_info(proposals)")]
        cols = ", ".join(name for name in new_cols if name in old_cols)
        conn.execute(f"INSERT INTO proposals({cols}) SELECT {cols} FROM proposals_legacy")
        conn.execute("DROP TABLE proposals_legacy")
        for statement in indexes:
            conn.execute(statement)
    finally:
        conn.execute("PRAGMA legacy_alter_table = OFF")
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_events(conn: sqlite3.Connection) -> None:
    """早期 events.kind 的 CHECK 不含 social/work/travel/study。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='events'"
    ).fetchone()
    if not row or "'study'" in (row["sql"] or ""):
        return
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    create = _extract_block(text, "events")
    if not create:
        return
    indexes = re.findall(r"CREATE INDEX IF NOT EXISTS idx_events_\w+ ON events\([^;]*\);", text)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA legacy_alter_table = ON")
    try:
        conn.execute("ALTER TABLE events RENAME TO events_legacy")
        conn.execute("DROP INDEX IF EXISTS idx_events_range")
        conn.execute(create)
        old_cols = [r["name"] for r in conn.execute("PRAGMA table_info(events_legacy)")]
        new_cols = [r["name"] for r in conn.execute("PRAGMA table_info(events)")]
        cols = ", ".join(name for name in new_cols if name in old_cols)
        conn.execute(f"INSERT INTO events({cols}) SELECT {cols} FROM events_legacy")
        conn.execute("DROP TABLE events_legacy")
        for statement in indexes:
            conn.execute(statement)
    finally:
        conn.execute("PRAGMA legacy_alter_table = OFF")
        conn.execute("PRAGMA foreign_keys = ON")


HEALTH_COLUMNS = {
    "health_records": {
        "source_interaction_id": "TEXT",
        "sensitivity": "TEXT NOT NULL DEFAULT 'sensitive'",
        "status": "TEXT NOT NULL DEFAULT 'active'",
    },
    "daily_health_summaries": {
        "study_load_min": "REAL",
        "screen_min": "REAL",
        "note": "TEXT",
    },
    "energy_assessments": {
        "coverage": "REAL NOT NULL DEFAULT 0",
        "suggestions": "TEXT",
        "level_label": "TEXT",
        "note": "TEXT",
    },
}


def _migrate_health(conn: sqlite3.Connection) -> None:
    """v2 → v3：补齐健康表缺失列，保证旧库能直接升级。"""
    for table, columns in HEALTH_COLUMNS.items():
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not row:
            continue
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _migrate_pet_appearance(conn: sqlite3.Connection) -> None:
    """v3 -> v4: add the cat breed while keeping the legacy shape column."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='pet_appearances'"
    ).fetchone()
    if not row:
        return
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(pet_appearances)")}
    if "cat_type" not in existing:
        conn.execute(
            "ALTER TABLE pet_appearances ADD COLUMN cat_type TEXT NOT NULL DEFAULT 'black'"
        )


def backup(label: str = "") -> Path | None:
    """VACUUM INTO 备份，保留最近 7 份。"""
    if not DB_PATH.exists():
        return None
    backup_dir = DATA_DIR / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = f"-{label}" if label else ""
    target = backup_dir / f"lifeos-{stamp}{suffix}.db"
    conn = connect()
    try:
        conn.execute("VACUUM INTO ?", (str(target),))
    finally:
        conn.close()
    kept = sorted(backup_dir.glob("lifeos-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in kept[7:]:
        try:
            old.unlink()
        except OSError:
            pass
    return target


def get_meta(key: str, default: str | None = None) -> str | None:
    with read() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(key: str, value: str) -> None:
    with tx() as conn:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def rows_to_dicts(rows) -> list[dict]:
    return [dict(r) for r in rows]


def days_between(start: str, end: str) -> list[str]:
    s = datetime.fromisoformat(start).date()
    e = datetime.fromisoformat(end).date()
    out = []
    while s <= e:
        out.append(s.isoformat())
        s += timedelta(days=1)
    return out


def utc_now_plus(minutes: int) -> str:
    return (datetime.now() + timedelta(minutes=minutes)).replace(microsecond=0).isoformat()


__all__ = [
    "BASE_DIR", "DATA_DIR", "DB_PATH", "SCHEMA_VERSION",
    "now_iso", "today_str", "new_id", "dumps", "loads",
    "connect", "tx", "read", "init_db", "backup",
    "get_meta", "set_meta", "row_to_dict", "rows_to_dicts",
    "days_between", "utc_now_plus",
]
