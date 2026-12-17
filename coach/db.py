"""SQLite storage. Raw Garmin JSON is kept verbatim so nothing is lost if Garmin adds fields;
analysis code extracts what it needs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    kind        TEXT NOT NULL,   -- daily_summary, daily_summary_v2, heart_rate, sleep, hrv, weight,
                                 -- body_battery, vo2max, activity, profile, hr_zones
    key         TEXT NOT NULL,   -- usually the calendar date (YYYY-MM-DD); activity id for activities
    date        TEXT,            -- calendar date the record belongs to
    json        TEXT NOT NULL,   -- raw Garmin payload
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (kind, key)
);
CREATE INDEX IF NOT EXISTS records_kind_date ON records(kind, date);

CREATE TABLE IF NOT EXISTS sync_state (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect(path: Path, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        conn.execute("PRAGMA query_only = ON")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
    conn.row_factory = sqlite3.Row
    return conn


def upsert(conn: sqlite3.Connection, kind: str, rows: Iterable[tuple[str, str | None, Any]]) -> int:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    data = [(kind, str(key), date, json.dumps(payload, separators=(",", ":")), now) for key, date, payload in rows]
    conn.executemany(
        "INSERT INTO records(kind, key, date, json, fetched_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(kind, key) DO UPDATE SET date=excluded.date, json=excluded.json, fetched_at=excluded.fetched_at",
        data,
    )
    conn.commit()
    return len(data)


def get_state(conn: sqlite3.Connection, name: str) -> str | None:
    row = conn.execute("SELECT value FROM sync_state WHERE name = ?", (name,)).fetchone()
    return row["value"] if row else None


def set_state(conn: sqlite3.Connection, name: str, value: str) -> None:
    conn.execute("INSERT INTO sync_state(name, value) VALUES (?, ?) "
                 "ON CONFLICT(name) DO UPDATE SET value = excluded.value", (name, value))
    conn.commit()


def records(conn: sqlite3.Connection, kind: str, start: str | None = None, end: str | None = None) -> list[tuple[str, Any]]:
    sql, args = "SELECT date, json FROM records WHERE kind = ?", [kind]
    if start:
        sql += " AND date >= ?"
        args.append(start)
    if end:
        sql += " AND date <= ?"
        args.append(end)
    sql += " ORDER BY date"
    return [(r["date"], json.loads(r["json"])) for r in conn.execute(sql, args)]
