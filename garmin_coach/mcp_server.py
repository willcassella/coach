"""MCP server (stdio) exposing the local Garmin database to Claude or any MCP-capable model.

All data tools open the database read-only. `sync_now` is the only tool that talks to Garmin.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from typing import Iterator

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import db, queries
from .config import settings

log = logging.getLogger(__name__)

INSTRUCTIONS = """\
You are the user's personal training and nutrition assistant. Their Garmin data is synced into a
local database you can query with these tools.

Start a coaching conversation by calling `get_athlete_profile` (goals, preferences, injuries) and
`get_overview`. Base advice on the actual numbers, cite the specific figures you used, and say when
data is missing or too sparse to conclude anything. Prefer trends (weekly averages, 7-day weight
average) over single days. Use the user's preferred units from their profile.

Garmin calorie and VO2 max figures are estimates. Advice is general wellness guidance, not medical
advice: recommend a clinician for pain, injury, medical conditions, or aggressive weight-loss goals.
"""

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

mcp = MCPServer(name="garmin-coach", instructions=INSTRUCTIONS)


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    if not settings.db_path.exists():
        raise RuntimeError("No data yet - the sync service hasn't created the database. "
                           "Check `docker compose logs garmin-coach`.")
    conn = db.connect(settings.db_path, read_only=True)
    try:
        yield conn
    finally:
        conn.close()


@mcp.tool(annotations=READ_ONLY)
def get_athlete_profile() -> dict:
    """The user's goals, preferences, injuries and equipment (from their profile file), plus Garmin
    profile settings (age, height, lactate threshold, units) and heart-rate zones. Call this first."""
    with _db() as conn:
        return queries.profile(conn, settings.profile_path)


@mcp.tool(annotations=READ_ONLY)
def get_overview() -> dict:
    """Snapshot of the last 7 days: steps, calories, sleep, resting HR, HRV, intensity minutes,
    activities, weight trend, recovery vs. baseline, and when data was last synced."""
    with _db() as conn:
        return queries.overview(conn)


@mcp.tool(annotations=READ_ONLY)
def get_daily_metrics(start_date: str | None = None, end_date: str | None = None) -> dict:
    """One row per day (max 120 days): steps, active/total kcal, resting HR, sleep hours/stages/score,
    HRV, Body Battery, stress, intensity minutes, weight, VO2 max. Dates are YYYY-MM-DD;
    defaults to the last 14 days."""
    with _db() as conn:
        return queries.daily_metrics(conn, start_date, end_date)


@mcp.tool(annotations=READ_ONLY)
def get_activities(start_date: str | None = None, end_date: str | None = None,
                   activity_type: str | None = None, limit: int = 50) -> dict:
    """Workouts in a date range (default last 30 days), newest first: type, duration, distance,
    pace for runs, elevation, HR, calories, training effect and load. `activity_type` filters by
    substring, e.g. 'running', 'cycling', 'strength'."""
    with _db() as conn:
        return queries.activities(conn, start_date, end_date, activity_type, limit)


@mcp.tool(annotations=READ_ONLY)
def get_weekly_training(weeks: int = 8) -> dict:
    """Weekly totals (Monday start) for the last N weeks: sessions, minutes, distance, training load,
    breakdown by activity type, plus weekly average steps, resting HR, sleep and HRV."""
    with _db() as conn:
        return queries.weekly_training(conn, weeks)


@mcp.tool(annotations=READ_ONLY)
def get_weight_trend(days: int = 90) -> dict:
    """Weigh-ins with a 7-day moving average, total change, and the rate of change per week over
    the last 28 days (linear fit)."""
    with _db() as conn:
        return queries.weight_trend(conn, days)


@mcp.tool(annotations=READ_ONLY)
def get_recovery_status() -> dict:
    """Last 7 days vs. the preceding 28-day baseline for resting HR, HRV, sleep, stress and Body
    Battery, plus Garmin's latest HRV status. Use before recommending hard sessions."""
    with _db() as conn:
        return queries.recovery_status(conn)


@mcp.tool(annotations=READ_ONLY)
def get_data_status() -> dict:
    """What's in the database: record counts and date ranges per data type, last sync time and any
    sync errors, plus the top-level JSON keys stored for each type (useful before `query_database`)."""
    with _db() as conn:
        status = queries.data_status(conn)
        for k in status["kinds"]:
            k["json_keys"] = queries.sample_keys(conn, k["kind"])
        return status


@mcp.tool(annotations=READ_ONLY)
def query_database(sql: str) -> dict:
    """Run one read-only SQL SELECT against the SQLite database for anything the other tools don't
    cover. Table `records(kind, key, date, json, fetched_at)` holds raw Garmin JSON; use
    json_extract(json, '$.field'). Kinds: daily_summary, daily_summary_v2, heart_rate, sleep, hrv,
    weight, body_battery, vo2max, activity, profile, hr_zones. Garmin units: meters, seconds,
    grams (weight). Returns at most 200 rows."""
    with _db() as conn:
        return queries.run_sql(conn, sql)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True))
def sync_now(days: int = 3) -> dict:
    """Pull the last N days (1-14) from Garmin right now, e.g. after a workout that just synced to
    Garmin Connect. The background service also syncs on a schedule."""
    from .sync import sync_once
    return sync_once(settings, days=max(1, min(days, 14)))


def main() -> None:
    mcp.run("stdio")
