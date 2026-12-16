"""Read-only analysis over the local database. Each function returns JSON-friendly data that
the MCP server hands to the model."""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import db
from .extract import body_fat, first_key, num, weight_kg
from .profile_source import load_profile

KG_TO_LB = 2.20462
M_TO_MI = 0.000621371


def _r(x: float | None, nd: int = 1) -> float | None:
    return None if x is None else round(x, nd)


def _div(x: float | None, d: float) -> float | None:
    return None if x is None else x / d


def _mean(vals: list[float | None]) -> float | None:
    vals = [v for v in vals if v is not None]
    return statistics.fmean(vals) if vals else None


def _range(start: str | None, end: str | None, default_days: int) -> tuple[str, str]:
    end_d = date.fromisoformat(end) if end else date.today()
    start_d = date.fromisoformat(start) if start else end_d - timedelta(days=default_days - 1)
    return start_d.isoformat(), end_d.isoformat()


# --------------------------------------------------------------------------- daily
def daily_rows(conn: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    days: dict[str, dict[str, Any]] = defaultdict(dict)

    for d, j in db.records(conn, "daily_summary", start, end):
        days[d].update(steps=num(j, "totalSteps"), active_kcal=num(j, "activeKilocalories"),
                       total_kcal=num(j, "totalKilocalories"),
                       highly_active_min=_r(_div(num(j, "highlyActiveSeconds"), 60), 0))
    for d, j in db.records(conn, "daily_summary_v2", start, end):
        row = days[d]
        row.setdefault("steps", num(j, "totalSteps", "steps"))
        mod, vig = num(j, "moderateIntensityMinutes"), num(j, "vigorousIntensityMinutes")
        if mod is not None or vig is not None:
            row["intensity_min"] = (mod or 0) + 2 * (vig or 0)  # Garmin counts vigorous double
        row["stress_avg"] = num(j, "averageStressLevel", "avgStressLevel", "overallStressLevel")
        if row.get("rhr") is None:
            row["rhr"] = num(j, "restingHeartRate", "restingHr")
    for d, j in db.records(conn, "heart_rate", start, end):
        days[d]["rhr"] = num(j, "restingHeartRate") or days[d].get("rhr")
    for d, j in db.records(conn, "sleep", start, end):
        secs = num(j, "sleepTimeSeconds")
        days[d].update(sleep_h=_r(_div(secs, 3600), 2),
                       deep_h=_r(_div(num(j, "deepSleepSeconds"), 3600), 2),
                       rem_h=_r(_div(num(j, "remSleepSeconds"), 3600), 2),
                       sleep_score=num(j, "overall", "sleepScore"))
    for d, j in db.records(conn, "hrv", start, end):
        days[d].update(hrv_ms=num(j, "lastNightAvg"), hrv_status=first_key(j, ("status",)))
    for d, j in db.records(conn, "body_battery", start, end):
        days[d].update(bb_charged=num(j, "charged"), bb_drained=num(j, "drained"))
    for d, j in db.records(conn, "weight", start, end):
        kg = weight_kg(j)
        if kg:
            days[d].update(weight_kg=kg, weight_lb=_r(kg * KG_TO_LB), body_fat_pct=body_fat(j))
    for d, j in db.records(conn, "vo2max", start, end):
        days[d]["vo2max"] = num(j.get("generic") or j, "vo2MaxPreciseValue", "vo2MaxValue")

    out = []
    for d in sorted(days):
        row = {k: v for k, v in days[d].items() if v is not None}
        if row:
            out.append({"date": d, **row})
    return out


def daily_metrics(conn, start: str | None = None, end: str | None = None) -> dict:
    start, end = _range(start, end, 14)
    if (date.fromisoformat(end) - date.fromisoformat(start)).days > 120:
        raise ValueError("Range too long - ask for 120 days or fewer, or use weekly tools for longer trends.")
    return {"start": start, "end": end, "days": daily_rows(conn, start, end),
            "notes": "hrv_ms = last-night average; intensity_min counts vigorous minutes double; "
                     "missing keys mean Garmin had no data for that day."}


# --------------------------------------------------------------------------- activities
def _activity(j: dict) -> dict:
    dist = num(j, "distance")
    dur = num(j, "duration")
    atype = first_key(j, ("typeKey",)) or j.get("activityType")
    row = {
        "id": j.get("activityId"),
        "start": first_key(j, ("startTimeLocal",)),
        "name": j.get("activityName"),
        "type": atype,
        "duration_min": _r(dur / 60 if dur else None),
        "distance_km": _r(dist / 1000 if dist else None, 2),
        "distance_mi": _r(dist * M_TO_MI if dist else None, 2),
        "elevation_gain_m": _r(num(j, "elevationGain"), 0),
        "avg_hr": num(j, "averageHR"),
        "max_hr": num(j, "maxHR"),
        "calories": num(j, "calories"),
        "aerobic_te": num(j, "aerobicTrainingEffect"),
        "anaerobic_te": num(j, "anaerobicTrainingEffect"),
        "training_load": _r(num(j, "activityTrainingLoad"), 0),
    }
    if dist and dur and atype and "run" in str(atype):
        row["pace_min_per_km"] = _r(dur / 60 / (dist / 1000), 2)
        row["pace_min_per_mi"] = _r(dur / 60 / (dist * M_TO_MI), 2)
    return {k: v for k, v in row.items() if v is not None}


def activities(conn, start: str | None = None, end: str | None = None,
               activity_type: str | None = None, limit: int = 50) -> dict:
    start, end = _range(start, end, 30)
    acts = [_activity(j) for _, j in db.records(conn, "activity", start, end)]
    if activity_type:
        acts = [a for a in acts if activity_type.lower() in str(a.get("type", "")).lower()]
    acts.sort(key=lambda a: a.get("start") or "", reverse=True)
    return {"start": start, "end": end, "count": len(acts), "activities": acts[: max(1, min(limit, 300))]}


def weekly_training(conn, weeks: int = 8) -> dict:
    weeks = max(1, min(weeks, 104))
    today = date.today()
    first_monday = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
    buckets: dict[str, dict] = {}
    for i in range(weeks):
        wk = (first_monday + timedelta(weeks=i)).isoformat()
        buckets[wk] = {"week_of": wk, "sessions": 0, "minutes": 0.0, "km": 0.0, "training_load": 0.0, "by_type": {}}
    for d, j in db.records(conn, "activity", first_monday.isoformat(), today.isoformat()):
        a = _activity(j)
        wk = (date.fromisoformat(d) - timedelta(days=date.fromisoformat(d).weekday())).isoformat()
        b = buckets.get(wk)
        if b is None:
            continue
        b["sessions"] += 1
        b["minutes"] += a.get("duration_min", 0)
        b["km"] += a.get("distance_km", 0)
        b["training_load"] += a.get("training_load", 0)
        t = b["by_type"].setdefault(str(a.get("type", "other")), {"sessions": 0, "minutes": 0.0, "km": 0.0})
        t["sessions"] += 1
        t["minutes"] = round(t["minutes"] + a.get("duration_min", 0), 1)
        t["km"] = round(t["km"] + a.get("distance_km", 0), 2)
    for b in buckets.values():
        b["minutes"] = round(b["minutes"], 1)
        b["km"] = round(b["km"], 2)
        b["mi"] = round(b["km"] * 0.621371, 2)
        b["training_load"] = round(b["training_load"])
    # Daily averages per week for recovery context
    for b in buckets.values():
        wk_end = (date.fromisoformat(b["week_of"]) + timedelta(days=6)).isoformat()
        rows = daily_rows(conn, b["week_of"], wk_end)
        b["avg_steps"] = _r(_mean([r.get("steps") for r in rows]), 0)
        b["avg_rhr"] = _r(_mean([r.get("rhr") for r in rows]))
        b["avg_sleep_h"] = _r(_mean([r.get("sleep_h") for r in rows]), 2)
        b["avg_hrv_ms"] = _r(_mean([r.get("hrv_ms") for r in rows]))
    return {"weeks": list(buckets.values()), "note": "Current week is partial."}


# --------------------------------------------------------------------------- trends
def _slope_per_week(points: list[tuple[date, float]]) -> float | None:
    if len(points) < 4:
        return None
    x0 = points[0][0]
    xs = [(d - x0).days for d, _ in points]
    ys = [v for _, v in points]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * 7


def weight_trend(conn, days: int = 90) -> dict:
    start, end = _range(None, None, max(7, min(days, 730)))
    pts = [(date.fromisoformat(d), weight_kg(j)) for d, j in db.records(conn, "weight", start, end)]
    pts = [(d, w) for d, w in pts if w]
    if not pts:
        return {"start": start, "end": end, "message": "No weigh-ins in this range."}
    series = []
    for i, (d, w) in enumerate(pts):
        window = [v for dd, v in pts[: i + 1] if (d - dd).days < 7]
        series.append({"date": d.isoformat(), "kg": w, "lb": _r(w * KG_TO_LB),
                       "avg7_kg": _r(statistics.fmean(window), 2)})
    last28 = [(d, w) for d, w in pts if (pts[-1][0] - d).days < 28]
    slope = _slope_per_week(last28)
    return {
        "start": start, "end": end, "weigh_ins": len(pts),
        "latest_kg": pts[-1][1], "latest_lb": _r(pts[-1][1] * KG_TO_LB),
        "change_kg_over_range": _r(pts[-1][1] - pts[0][1], 2),
        "trend_last_28d_kg_per_week": _r(slope, 2),
        "trend_last_28d_lb_per_week": _r(slope * KG_TO_LB if slope is not None else None, 2),
        "series": series[-120:],
    }


def recovery_status(conn) -> dict:
    """Compare the last 7 days with the 28 days before them."""
    today = date.today()
    recent = daily_rows(conn, (today - timedelta(days=6)).isoformat(), today.isoformat())
    base = daily_rows(conn, (today - timedelta(days=34)).isoformat(), (today - timedelta(days=7)).isoformat())
    out = {}
    for key, label in (("rhr", "resting_hr"), ("hrv_ms", "hrv_ms"), ("sleep_h", "sleep_hours"),
                       ("sleep_score", "sleep_score"), ("stress_avg", "stress_avg"),
                       ("bb_charged", "body_battery_charged")):
        r, b = _mean([x.get(key) for x in recent]), _mean([x.get(key) for x in base])
        if r is None and b is None:
            continue
        out[label] = {"last_7d": _r(r, 2), "baseline_28d": _r(b, 2),
                      "diff": _r(r - b, 2) if r is not None and b is not None else None}
    latest_hrv = next((x.get("hrv_status") for x in reversed(recent) if x.get("hrv_status")), None)
    return {"as_of": today.isoformat(), "metrics": out, "latest_hrv_status": latest_hrv,
            "interpretation_hint": "Resting HR well above baseline, HRV below baseline and short sleep "
                                   "together suggest accumulated fatigue, illness or stress."}


def overview(conn) -> dict:
    today = date.today()
    week = daily_rows(conn, (today - timedelta(days=6)).isoformat(), today.isoformat())
    acts = activities(conn, (today - timedelta(days=6)).isoformat(), today.isoformat(), limit=20)
    wt = weight_trend(conn, 60)
    return {
        "as_of": today.isoformat(),
        "last_7_days": {
            "avg_steps": _r(_mean([r.get("steps") for r in week]), 0),
            "avg_active_kcal": _r(_mean([r.get("active_kcal") for r in week]), 0),
            "avg_total_kcal": _r(_mean([r.get("total_kcal") for r in week]), 0),
            "avg_sleep_h": _r(_mean([r.get("sleep_h") for r in week]), 2),
            "avg_rhr": _r(_mean([r.get("rhr") for r in week])),
            "avg_hrv_ms": _r(_mean([r.get("hrv_ms") for r in week])),
            "intensity_min_total": sum(r.get("intensity_min", 0) for r in week),
            "activities": acts["activities"],
        },
        "weight": {k: wt.get(k) for k in ("latest_kg", "latest_lb", "trend_last_28d_kg_per_week",
                                          "trend_last_28d_lb_per_week", "weigh_ins") if k in wt},
        "recovery": recovery_status(conn)["metrics"],
        "sync": data_status(conn)["sync"],
    }


# --------------------------------------------------------------------------- meta
def data_status(conn) -> dict:
    kinds = [dict(r) for r in conn.execute(
        "SELECT kind, COUNT(*) AS records, MIN(date) AS first_date, MAX(date) AS last_date "
        "FROM records GROUP BY kind ORDER BY kind")]
    state = {r["name"]: r["value"] for r in conn.execute("SELECT name, value FROM sync_state")}
    return {"sync": {"last_sync_at": state.get("last_sync_at"), "synced_through": state.get("synced_through"),
                     "last_errors": state.get("last_sync_errors") or None},
            "kinds": kinds}


def profile(conn, profile_path: Path, profile_url_file: Path = Path("/nonexistent")) -> dict:
    out: dict[str, Any] = {}
    row = conn.execute("SELECT json FROM records WHERE kind='profile' AND key='settings'").fetchone()
    if row:
        s = json.loads(row["json"])
        ud = s.get("userData", s)
        out["garmin_settings"] = {k: ud.get(k) for k in (
            "gender", "birthDate", "height", "weight", "measurementSystem", "timeZone",
            "lactateThresholdHeartRate", "lactateThresholdSpeed", "vo2MaxRunning", "vo2MaxCycling",
            "firstDayOfWeek") if ud.get(k) is not None}
        if out["garmin_settings"].get("weight", 0) > 500:  # grams
            out["garmin_settings"]["weight_kg"] = round(out["garmin_settings"].pop("weight") / 1000, 1)
    row = conn.execute("SELECT json FROM records WHERE kind='hr_zones' AND key='current'").fetchone()
    if row:
        out["heart_rate_zones"] = json.loads(row["json"])
    loaded = load_profile(profile_url_file, profile_path)
    out["athlete_profile"] = loaded["text"]
    out["athlete_profile_source"] = loaded["source"]
    if loaded.get("warning"):
        out["note"] = loaded["warning"]
    return out


_SQL_OK = re.compile(r"^\s*(select|with)\b", re.I)


def run_sql(conn, query: str, max_rows: int = 200) -> dict:
    if not _SQL_OK.match(query) or ";" in query.strip().rstrip(";"):
        raise ValueError("Only a single SELECT (or WITH ... SELECT) statement is allowed.")
    cur = conn.execute(query.strip().rstrip(";"))
    cols = [c[0] for c in cur.description or []]
    rows = cur.fetchmany(max_rows + 1)
    return {"columns": cols, "rows": [list(r) for r in rows[:max_rows]], "truncated": len(rows) > max_rows}


def sample_keys(conn, kind: str) -> list[str]:
    row = conn.execute("SELECT json FROM records WHERE kind = ? ORDER BY date DESC LIMIT 1", (kind,)).fetchone()
    if not row:
        return []
    obj = json.loads(row["json"])
    return sorted(obj.keys()) if isinstance(obj, dict) else [f"<{type(obj).__name__}>"]
