"""garmin-sync: publish Garmin data to Trilium.

Tree (under the configured root, e.g. your Fitness calendar collection):
    2026 / 12 - December / 15 - Tuesday            day note: daily metrics as labels + summary
                                └── Morning Run      activity note: labels (incl. #startDate/#startTime
                                                     for the Calendar view), summary, .FIT attached
Labels are namespaced so they can never collide with Trilium's built-in attributes: "fit" for general
fitness data (#fitSteps, #fitDistanceKm, #fitAvgHr), "garmin" for Garmin IDs, Garmin-proprietary
scores and sync bookkeeping (#garminActivityId, #garminSleepScore, #garminTrainingLoad). Only the
built-ins we use on purpose (startDate/startTime/endDate/endTime, calendar:title, ~template) are
unprefixed. Colours and icons come from the
templates in FITNESS_TEMPLATES_NOTE_ID (see Templates).
Existing notes are found by exact lookup (#fitDay="..." / #garminActivityId="..."), so re-running never
duplicates. A
#garminSyncHash label lets unchanged notes be skipped without rewriting (no revision noise).
Everything from the "Notes" heading down is the user's and is never modified.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import logging
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import fitparse
from .api import GarminApiError, GarminPersonalApi
from .config import Settings
from .extract import as_list as _as_list, body_fat, chunks as _chunks, date_of as _date_of, days as _days, first_key, num, weight_kg
from .render import GENERATED_BY, Doc, Format, fmt_duration, merge, user_section_from_template
from .trilium import Trilium, TriliumError, attachment_href, label_values, labels as note_labels, own_relations

log = logging.getLogger(__name__)

KG_TO_LB = 2.20462
M_PER_MI = 1609.344
ORIGINAL_EXTS = (".fit", ".tcx", ".gpx", ".bin")
GARMIN_ACTIVITY_URL = "https://connect.garmin.com/modern/activity/{id}"

# Internal (short) label names; written to Trilium via tname().
DAY_LABELS = (
    "day", "steps", "floors", "activeKcal", "totalKcal", "restingHr", "minHr", "maxHr",
    "intensityMinutes", "stressAvg", "bodyBatteryHigh", "bodyBatteryLow", "bodyBatteryCharged",
    "bodyBatteryDrained", "spo2Avg", "respirationAvg", "sleepScore", "sleepHours", "deepSleepHours",
    "lightSleepHours", "remSleepHours", "awakeHours", "sleepStart", "sleepEnd", "hrvLastNight",
    "hrvWeeklyAvg", "hrvStatus", "weightKg", "weightLb", "bodyFatPct", "vo2max", "fitnessAge",
    "hydrationMl", "startDate", "summaryTitle", "calendar:title", "syncHash",
)
ACTIVITY_LABELS = (
    "activityId", "activityType", "startDate", "startTime", "endDate", "endTime", "durationMin",
    "movingMin", "distanceKm", "distanceMi", "avgPaceMinPerMi", "avgPaceMinPerKm", "avgSpeedMph",
    "avgHr", "maxHr", "calories", "aerobicTe", "anaerobicTe", "trainingLoad", "elevationGainM",
    "hrDecouplingPct", "zone1Min", "zone2Min", "zone3Min", "zone4Min", "zone5Min", "startLoc", "endLoc",
    "summaryHash", "syncHash",
)
# Day metrics that only exist if something was actually recorded or logged. Garmin fills in other
# values (e.g. BMR calories, fitness age) even for days with no data, so those don't count.
MEANINGFUL_DAY = {
    "steps", "floors", "activeKcal", "restingHr", "minHr", "maxHr", "intensityMinutes", "stressAvg",
    "bodyBatteryHigh", "bodyBatteryLow", "bodyBatteryCharged", "bodyBatteryDrained", "spo2Avg",
    "respirationAvg", "sleepScore", "sleepHours", "hrvLastNight", "weightKg", "bodyFatPct", "vo2max",
    "hydrationMl",
}


def day_has_data(lbls: dict[str, str]) -> bool:
    """lbls: internal names -> values."""
    return any(k in MEANINGFUL_DAY and v not in ("0", "0.0", "") for k, v in lbls.items())


# Trilium built-ins we set deliberately; everything else gets the "garmin" prefix.
BUILTIN = {"startDate", "startTime", "endDate", "endTime", "calendar:title"}
# Garmin IDs, Garmin/Firstbeat proprietary scores and our own sync bookkeeping -> "garmin" prefix.
GARMIN_SPECIFIC = {
    "activityId", "syncHash", "summaryHash",
    "aerobicTe", "anaerobicTe", "trainingLoad",
    "bodyBatteryHigh", "bodyBatteryLow", "bodyBatteryCharged", "bodyBatteryDrained",
    "stressAvg", "sleepScore", "hrvStatus", "fitnessAge",
}
TEMPLATE_MATCH_LABEL = "fitTemplateFor"
DEFAULT_TEMPLATE_KEY = "default"
DAY_TEMPLATE_KEY = "day"
# Bump when note rendering or labels change, so existing notes are refreshed on the next run.
RENDER_VERSION = "5"  # 4: attachment links; 5: Garmin Connect link


def tname(name: str) -> str:
    """Internal label name -> Trilium label name (steps -> fitSteps, sleepScore -> garminSleepScore)."""
    if name in BUILTIN:
        return name
    prefix = "garmin" if name in GARMIN_SPECIFIC else "fit"
    return prefix + name[0].upper() + name[1:]


def to_trilium(lbls: dict[str, str]) -> dict[str, str]:
    return {tname(k): v for k, v in lbls.items()}


def norm_type(value: str) -> str:
    """'Trail Running' / 'trail-running' / 'TRAIL_RUNNING' -> 'trail_running'"""
    return "_".join(value.strip().lower().replace("-", " ").split())


def _k(v: str | None) -> str | None:
    """8412 -> '8.4k'"""
    if v is None:
        return None
    n = float(v)
    return f"{n / 1000:.1f}k" if n >= 1000 else str(round(n))


def day_summary_title(lbl: dict[str, str]) -> str:
    parts = [f"Sleep {lbl['sleepScore']}" if lbl.get("sleepScore") else None,
             f"RHR {lbl['restingHr']}" if lbl.get("restingHr") else None,
             f"HRV {lbl['hrvLastNight']}" if lbl.get("hrvLastNight") else None,
             f"{_k(lbl.get('steps'))} steps" if lbl.get("steps") else None]
    return " · ".join(p for p in parts if p) or "Daily summary"


# ============================================================================ helpers
def _fmt_num(v: float | None, nd: int = 0) -> str | None:
    if v is None:
        return None
    return f"{v:,.{nd}f}" if nd else f"{round(v):,}"


def _label_val(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, float):
        v = round(v, 2)
        return str(int(v)) if v.is_integer() else str(v)
    return str(v)


def _hdur(hours: str | None) -> str | None:
    """'7.25' (hours, as stored in a label) -> '7:15:00'."""
    return fmt_duration(float(hours) * 3600) if hours not in (None, "") else None


def _hours(sec: float | None) -> float | None:
    return round(sec / 3600, 2) if sec is not None else None


def _local_clock(ms: float | None) -> str | None:
    """Garmin '...TimestampLocal' values are epoch ms of local wall-clock time."""
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%H:%M")


def _pace(seconds: float, meters: float, unit: float) -> str:
    p = seconds / (meters / unit)
    return f"{int(p // 60)}:{int(round(p % 60)):02d}"


def _hash(*parts: Any) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(json.dumps(p, sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]


# ============================================================================ Garmin fetch
def fetch_days(api: GarminPersonalApi, start: date, end: date) -> tuple[dict[str, dict], list[str]]:
    """Per-day raw Garmin payloads, plus a list of requests that failed."""
    days: dict[str, dict] = {d.isoformat(): {} for d in _days(start, end)}
    failures: list[str] = []

    def put(kind: str, d: str | None, payload: Any) -> None:
        if d in days and payload:
            days[d][kind] = payload

    def safe(fn):
        try:
            fn()
        except GarminApiError as e:
            log.warning("Garmin: %s", e)
            failures.append(str(e)[:200])

    for s, e in _chunks(start, end, 28):
        S, E = s.isoformat(), e.isoformat()
        safe(lambda: [put("sleep", _date_of(i, ("calendarDate",)), i) for i in _as_list(api.request(
            "/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": S, "endDate": E}), "dailySleepDTOs")])
        safe(lambda: [put("hrv", _date_of(i, ("calendarDate",)), i) for i in _as_list(api.request(
            f"/hrv-service/hrv/daily/{S}/{E}"), "hrvSummaries")])
        safe(lambda: [put("weight", _date_of(i, ("summaryDate", "calendarDate", "date")), i) for i in _as_list(
            api.request(f"/weight-service/weight/range/{S}/{E}", {"includeAll": "true"}), "dailyWeightSummaries")])
        safe(lambda: [put("vo2max", _date_of(i, ("calendarDate",)), i) for i in _as_list(api.request(
            f"/metrics-service/metrics/maxmet/daily/{S}/{E}"))])
        safe(lambda: [put("hydration", _date_of(i, ("calendarDate", "date")), i) for i in _as_list(api.request(
            f"/usersummary-service/stats/hydration/daily/{S}/{E}"), "values", "data")])
    # One request per day: the daily summary also carries resting/min/max HR. Fitness age only changes
    # slowly and Garmin reports it whether or not anything was recorded, so it's fetched for the last
    # week only (i.e. by the scheduled sync), not for every day of a backfill.
    recent = date.today() - timedelta(days=6)
    for d in _days(start, end):
        D = d.isoformat()
        safe(lambda: put("summary", D, api.request("/usersummary-service/usersummary/daily", {"calendarDate": D})))
        if d >= recent:
            safe(lambda: put("fitness_age", D, api.request(f"/fitnessage-service/fitnessage/v2/{D}")))
    return days, failures


def fetch_activities(api: GarminPersonalApi, start: date, end: date) -> list[dict]:
    out, offset = [], 0
    while True:
        page = _as_list(api.request("/activitylist-service/activities/search/activities", {
            "start": offset, "limit": 100, "startDate": start.isoformat(), "endDate": end.isoformat()}))
        out += [a for a in page if a.get("activityId") is not None]
        if len(page) < 100:
            return out
        offset += 100


# ============================================================================ content builders
def day_labels(d: str, raw: dict) -> dict[str, str]:
    s, hr, sl, hrv = raw.get("summary", {}), raw.get("heart_rate", {}), raw.get("sleep", {}), raw.get("hrv", {})
    mod, vig = num(s, "moderateIntensityMinutes"), num(s, "vigorousIntensityMinutes")
    kg = weight_kg(raw["weight"]) if raw.get("weight") else None
    vo2 = raw.get("vo2max")
    vals = {
        "day": d,
        "steps": num(s, "totalSteps"), "floors": num(s, "floorsAscended"),
        "activeKcal": num(s, "activeKilocalories"), "totalKcal": num(s, "totalKilocalories"),
        "restingHr": num(hr, "restingHeartRate") or num(s, "restingHeartRate"),
        "minHr": num(hr, "minHeartRate") or num(s, "minHeartRate"),
        "maxHr": num(hr, "maxHeartRate") or num(s, "maxHeartRate"),
        "intensityMinutes": (mod or 0) + 2 * (vig or 0) if mod is not None or vig is not None else None,
        "stressAvg": num(s, "averageStressLevel"),
        "bodyBatteryHigh": num(s, "bodyBatteryHighestValue"), "bodyBatteryLow": num(s, "bodyBatteryLowestValue"),
        "bodyBatteryCharged": num(s, "bodyBatteryChargedValue"), "bodyBatteryDrained": num(s, "bodyBatteryDrainedValue"),
        "spo2Avg": num(s, "averageSpo2"), "respirationAvg": num(s, "avgWakingRespirationValue"),
        "sleepScore": num(sl, "overall", "sleepScore"),
        "sleepHours": _hours(num(sl, "sleepTimeSeconds")), "deepSleepHours": _hours(num(sl, "deepSleepSeconds")),
        "lightSleepHours": _hours(num(sl, "lightSleepSeconds")), "remSleepHours": _hours(num(sl, "remSleepSeconds")),
        "awakeHours": _hours(num(sl, "awakeSleepSeconds")),
        "sleepStart": _local_clock(num(sl, "sleepStartTimestampLocal")),
        "sleepEnd": _local_clock(num(sl, "sleepEndTimestampLocal")),
        "hrvLastNight": num(hrv, "lastNightAvg"), "hrvWeeklyAvg": num(hrv, "weeklyAvg"),
        "hrvStatus": first_key(hrv, ("status",)),
        "weightKg": kg, "weightLb": round(kg * KG_TO_LB, 1) if kg else None,
        "bodyFatPct": body_fat(raw["weight"]) if raw.get("weight") else None,
        "vo2max": num((vo2 or {}).get("generic") or vo2 or {}, "vo2MaxPreciseValue", "vo2MaxValue") if vo2 else None,
        "fitnessAge": num(raw.get("fitness_age") or {}, "fitnessAge"),
        "hydrationMl": num(raw.get("hydration") or {}, "valueInML", "totalIntakeInML", "intakeInML"),
    }
    return {k: v for k, v in ((k, _label_val(v)) for k, v in vals.items()) if v is not None}


def day_doc(lbl: dict[str, str], imperial: bool) -> Doc:
    g = lbl.get
    doc = Doc().p(GENERATED_BY, italic=True)
    sleep = [("Sleep score", g("sleepScore")),
             ("Asleep", _hdur(g("sleepHours"))),
             ("Bedtime → wake", f"{g('sleepStart')} → {g('sleepEnd')}" if g("sleepStart") and g("sleepEnd") else None),
             ("Deep / light / REM / awake", " / ".join(_hdur(g(k)) or "–" for k in
              ("deepSleepHours", "lightSleepHours", "remSleepHours", "awakeHours")) if g("sleepHours") else None)]
    recovery = [("Resting HR", f"{g('restingHr')} bpm" if g("restingHr") else None),
                ("HRV (last night / 7-day)", f"{g('hrvLastNight')} / {g('hrvWeeklyAvg') or '–'} ms" if g("hrvLastNight") else None),
                ("HRV status", (g("hrvStatus") or "").replace("_", " ").title() or None),
                ("Body Battery (high / low)", f"{g('bodyBatteryHigh')} / {g('bodyBatteryLow')}" if g("bodyBatteryHigh") else None),
                ("Body Battery (charged / drained)", f"+{g('bodyBatteryCharged')} / −{g('bodyBatteryDrained')}" if g("bodyBatteryCharged") else None),
                ("Avg stress", g("stressAvg")), ("Avg SpO₂", f"{g('spo2Avg')}%" if g("spo2Avg") else None),
                ("Avg waking respiration", f"{g('respirationAvg')} brpm" if g("respirationAvg") else None)]
    activity = [("Steps", _fmt_num(float(g("steps"))) if g("steps") else None), ("Floors", g("floors")),
                ("Intensity minutes", g("intensityMinutes")),
                ("Calories (active / total)", f"{_fmt_num(float(g('activeKcal')))} / {_fmt_num(float(g('totalKcal')))}"
                 if g("activeKcal") and g("totalKcal") else None),
                ("Heart rate (min / max)", f"{g('minHr')} / {g('maxHr')} bpm" if g("minHr") and g("maxHr") else None)]
    weight = None
    if g("weightKg"):
        weight = f"{g('weightLb')} lb" if imperial else f"{g('weightKg')} kg"
    body = [("Weight", weight), ("Body fat", f"{g('bodyFatPct')}%" if g("bodyFatPct") else None),
            ("VO₂ max", g("vo2max")), ("Fitness age", g("fitnessAge")),
            ("Hydration", (f"{round(float(g('hydrationMl')) / 29.5735)} fl oz" if imperial else f"{g('hydrationMl')} ml")
             if g("hydrationMl") else None)]
    for title, rows in (("Sleep", sleep), ("Recovery", recovery), ("Activity", activity), ("Body", body)):
        if any(v not in (None, "") for _, v in rows):
            doc.h(2, title).kv(rows)
    return doc


def activity_labels(a: dict, fit: dict | None) -> dict[str, str]:
    atype = str(first_key(a, ("typeKey",)) or "activity")
    start_local = str(a.get("startTimeLocal") or "")[:19]
    start_dt = datetime.fromisoformat(start_local.replace(" ", "T")) if start_local else None
    elapsed = num(a, "elapsedDuration", "duration")
    end_dt = start_dt + timedelta(seconds=elapsed) if start_dt and elapsed else None
    dist, dur = num(a, "distance"), num(a, "duration")
    moving = num(a, "movingDuration")
    vals: dict[str, Any] = {
        "activityId": a.get("activityId"), "activityType": atype,
        "startDate": start_dt.date().isoformat() if start_dt else None,
        "startTime": start_dt.strftime("%H:%M") if start_dt else None,
        "endDate": end_dt.date().isoformat() if end_dt else None,
        "endTime": end_dt.strftime("%H:%M") if end_dt else None,
        "durationMin": round(dur / 60, 1) if dur else None, "movingMin": round(moving / 60, 1) if moving else None,
        "distanceKm": round(dist / 1000, 2) if dist else None, "distanceMi": round(dist / M_PER_MI, 2) if dist else None,
        "avgHr": num(a, "averageHR"), "maxHr": num(a, "maxHR"), "calories": num(a, "calories"),
        "aerobicTe": num(a, "aerobicTrainingEffect"), "anaerobicTe": num(a, "anaerobicTrainingEffect"),
        "trainingLoad": round(num(a, "activityTrainingLoad")) if num(a, "activityTrainingLoad") else None,
        "elevationGainM": round(num(a, "elevationGain")) if num(a, "elevationGain") else None,
    }
    if dist and dur and dist > 100:
        if any(k in atype for k in ("run", "walk", "hik")):
            vals["avgPaceMinPerMi"] = round(dur / 60 / (dist / M_PER_MI), 2)
            vals["avgPaceMinPerKm"] = round(dur / 60 / (dist / 1000), 2)
        elif any(k in atype for k in ("cycl", "bik")):
            vals["avgSpeedMph"] = round(dist / M_PER_MI / (dur / 3600), 1)
    # Start/end position as "lat,lon": Garmin's summary first, else the original file.
    for key, glat, glon, fkey in (("startLoc", "startLatitude", "startLongitude", "start_position"),
                                  ("endLoc", "endLatitude", "endLongitude", "end_position")):
        lat, lon = num(a, glat), num(a, glon)
        if (lat is None or lon is None) and fit and fit.get(fkey):
            lat, lon = fit[fkey]
        if lat is not None and lon is not None and not (lat == 0 and lon == 0):
            vals[key] = f"{lat:.6f},{lon:.6f}"
    if fit:
        if fit.get("hr_decoupling_pct") is not None:
            vals["hrDecouplingPct"] = fit["hr_decoupling_pct"]
        for z in fit.get("hr_zones", []):
            if 1 <= z["zone"] <= 5:
                vals[f"zone{z['zone']}Min"] = round(z["seconds"] / 60, 1)
    return {k: v for k, v in ((k, _label_val(v)) for k, v in vals.items()) if v is not None}


def activity_doc(a: dict, lbl: dict[str, str], fit: dict | None, imperial: bool, fit_error: str | None,
                 info: str | None = None) -> Doc:
    g = lbl.get
    unit, uname = (M_PER_MI, "mi") if imperial else (1000.0, "km")
    doc = Doc().p(GENERATED_BY, italic=True)
    if a.get("activityId") is not None:
        doc.link(GARMIN_ACTIVITY_URL.format(id=a["activityId"]), "Open in Garmin Connect")
    dist = num(a, "distance")
    pace = None
    if g("avgPaceMinPerMi"):
        pace = _pace(num(a, "duration"), dist, unit) + f" /{uname}"
    elif g("avgSpeedMph"):
        pace = f"{g('avgSpeedMph')} mph" if imperial else f"{round(dist / 1000 / (num(a, 'duration') / 3600), 1)} km/h"
    summary = [
        ("Type", g("activityType", "").replace("_", " ").title()),
        ("Start", f"{g('startDate')} {g('startTime')}" if g("startTime") else None),
        ("Duration", fmt_duration(num(a, "duration"))),
        ("Moving time", fmt_duration(num(a, "movingDuration"))),
        ("Distance", f"{g('distanceMi')} mi" if imperial and g("distanceMi") else (f"{g('distanceKm')} km" if g("distanceKm") else None)),
        ("Pace" if g("avgPaceMinPerMi") else "Speed", pace),
        ("Elevation gain", (f"{round(float(g('elevationGainM')) * 3.28084)} ft" if imperial else f"{g('elevationGainM')} m")
         if g("elevationGainM") else None),
        ("Heart rate (avg / max)", f"{g('avgHr')} / {g('maxHr')} bpm" if g("avgHr") else None),
        ("Calories", g("calories")),
        ("Training effect (aerobic / anaerobic)", f"{g('aerobicTe')} / {g('anaerobicTe')}" if g("aerobicTe") else None),
        ("Training load", g("trainingLoad")),
        ("HR decoupling", f"{g('hrDecouplingPct')}%" if g("hrDecouplingPct") else None),
        ("Start location", g("startLoc")),
        ("End location", g("endLoc") if g("endLoc") != g("startLoc") else None),
    ]
    doc.h(2, "Summary").kv(summary)
    if a.get("description"):
        doc.p(str(a["description"]))
    if fit:
        zones = [z for z in fit.get("hr_zones", []) if 1 <= z["zone"] <= 5]
        if zones and any(z["seconds"] for z in zones):
            total = sum(z["seconds"] for z in zones) or 1
            doc.h(2, "Heart rate zones").table(["Zone", "Up to", "Time", "%"], [
                [z["zone"], f"{z['upper_bpm']} bpm" if z.get("upper_bpm") else "", fmt_duration(z["seconds"]),
                 f"{round(100 * z['seconds'] / total)}%"] for z in zones])
        splits = fit.get("splits") or []
        if len(splits) > 1 and dist:
            doc.h(2, f"Splits ({uname})").table(["Mile" if imperial else "Km", "Time", "Pace", "Avg HR", "Elev"], [[
                s["n"] if s["distance_m"] >= unit * 0.95 else f"{s['distance_m'] / unit:.2f}",
                fmt_duration(s["seconds"]), _pace(s["seconds"], s["distance_m"], unit),
                s.get("avg_hr") or "",
                (f"{round(s['elev_change_m'] * 3.28084):+} ft" if imperial else f"{round(s['elev_change_m']):+} m")
                if s.get("elev_change_m") is not None else ""] for s in splits])
        laps = fit.get("laps") or []
        if len(laps) > 1:
            doc.h(2, "Laps").table(["Lap", "Distance", "Time", "Avg HR", "Max HR"], [[
                l["n"], (f"{l['distance_m'] / unit:.2f} {uname}" if l.get("distance_m") else ""),
                fmt_duration(l.get("seconds")), l.get("avg_hr") or "", l.get("max_hr") or ""] for l in laps])
        if fit.get("sets"):
            doc.h(2, "Sets").table(["Set", "Exercise", "Reps", "Weight", "Time"], [[
                s["n"], s.get("exercise", "").title(), s.get("reps") or "",
                (f"{round(s['weight_kg'] * KG_TO_LB)} lb" if imperial else f"{s['weight_kg']} kg") if s.get("weight_kg") else "",
                fmt_duration(s.get("seconds"))] for s in fit["sets"]])
    elif fit_error:
        doc.p(f"The original file could not be analysed: {fit_error}", italic=True)
    elif info:
        doc.p(info, italic=True)
    return doc


# ============================================================================ publisher
@dataclass
class Template:
    note_id: str | None
    fmt: Format
    user_section: str
    title: str = "(none)"


NO_TEMPLATE = Template(None, Format(), Format().notes_heading())


@dataclass
class Result:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"created": self.created, "updated": self.updated, "unchanged": self.unchanged,
                "warnings": self.warnings, "errors": self.errors, **self.extra}


def template_keys(note: dict) -> list[str]:
    """Normalised types a template claims; one label may list several ('running, trail_running')."""
    keys = []
    for raw in label_values(note, TEMPLATE_MATCH_LABEL):
        keys += [norm_type(part) for part in raw.replace(";", ",").split(",") if norm_type(part)]
    return keys


class Templates:
    """Template notes under FITNESS_TEMPLATES_NOTE_ID, matched by #fitTemplateFor labels:
    'day' for day notes; Garmin activity types (running, trail_running, strength_training, ...)
    and 'default' for activities. Activity resolution: exact type -> Garmin parent type(s) ->
    'default' -> no template. Day notes: 'day' -> no template.
    """

    def __init__(self, tri: Trilium, folder_id: str | None, load: callable, garmin: GarminPersonalApi | None):
        self.by_type: dict[str, Template] = {}
        self.conflicts: list[str] = []
        self._parents: dict[str, str] | None = None
        self._garmin = garmin
        if folder_id:
            for n in tri.search_elsewhere(f"#{TEMPLATE_MATCH_LABEL}", folder_id):
                for key in template_keys(n):
                    if key in self.by_type and self.by_type[key].note_id != n["noteId"]:
                        self.conflicts.append(f"'{key}' is claimed by both '{self.by_type[key].title}' "
                                              f"and '{n['title']}' - using the first")
                        continue
                    self.by_type[key] = load(n["noteId"])

    def _parent_map(self) -> dict[str, str]:
        """typeKey -> parent typeKey, from Garmin's activity type list (fetched once, lazily)."""
        if self._parents is None:
            self._parents = {}
            if self._garmin:
                try:
                    types = _as_list(self._garmin.request("/activity-service/activity/activityTypes/simple"))
                    by_id = {t.get("typeId"): t.get("typeKey") for t in types}
                    self._parents = {t["typeKey"]: by_id[t["parentTypeId"]] for t in types
                                     if t.get("typeKey") and by_id.get(t.get("parentTypeId"))}
                except GarminApiError as e:
                    log.warning("Could not load Garmin activity types (parent matching disabled): %s", e)
        return self._parents

    def chain(self, activity: dict) -> list[str]:
        """Type keys to try, most specific first."""
        at = activity.get("activityType") if isinstance(activity.get("activityType"), dict) else {}
        key = norm_type(str(at.get("typeKey") or first_key(activity, ("typeKey",)) or ""))
        out, seen = [], set()
        parents = self._parent_map()
        while key and key not in seen and len(out) < 5:
            out.append(key)
            seen.add(key)
            key = norm_type(parents.get(key, ""))
        return out

    @property
    def day(self) -> Template:
        return self.by_type.get(DAY_TEMPLATE_KEY, NO_TEMPLATE)

    def resolve(self, activity: dict, chain: list[str] | None = None) -> tuple[Template, str]:
        """(template, how it matched) for an activity. `chain` (e.g. stored with the activity) is used
        if Garmin's type hierarchy isn't available."""
        computed = self.chain(activity)
        if chain and len(chain) > len(computed):
            computed = [norm_type(k) for k in chain]
        for key in computed:
            if key in self.by_type and key != DAY_TEMPLATE_KEY:
                return self.by_type[key], key
        if DEFAULT_TEMPLATE_KEY in self.by_type:
            return self.by_type[DEFAULT_TEMPLATE_KEY], DEFAULT_TEMPLATE_KEY
        return NO_TEMPLATE, "none"


class Publisher:
    def __init__(self, garmin: GarminPersonalApi, tri: Trilium, settings: Settings):
        self.garmin, self.tri, self.s = garmin, tri, settings
        self.imperial = settings.display_units != "metric"
        self.res = Result()
        self._templates: dict[str, Template] = {}
        self.templates = Templates(tri, settings.templates_id, self.load_template, garmin)
        self.day_tpl = self.templates.day
        self.res.warnings += self.templates.conflicts
        self.raw_days: dict[str, dict] = {}

    def load_template(self, note_id: str | None) -> Template:
        if not note_id:
            return NO_TEMPLATE
        if note_id not in self._templates:
            n = self.tri.note(note_id)
            fmt = Format(n.get("type", "text"), n.get("mime"))
            self._templates[note_id] = Template(note_id, fmt, user_section_from_template(
                fmt, self.tri.content(note_id)), n.get("title", note_id))
        return self._templates[note_id]

    # -------------------------------------------------------------- folders
    def _ensure_folder(self, key: str, parent: str, title: str, label: str, position: int) -> str:
        """Find (by exact lookup, now) or create a folder note - like `mkdir -p`, one level."""
        found = self._find_one(f'#{label}="{key}"', label, key, "folder")
        if found:
            return found["noteId"]
        note = self.tri.create_note(parent, title, "", "text", position=position)
        self.tri.add_attribute(note["noteId"], "label", label, key)
        self._fix_template_relation(note["noteId"], self.tri.note(note["noteId"]).get("attributes", []),
                                    NO_TEMPLATE)
        self.res.created.append(f"folder {title}")
        return note["noteId"]

    def _month_folder(self, d: date) -> str:
        """Resolved at the moment a day note is inserted, so folders deleted earlier are recreated."""
        year = self._ensure_folder(str(d.year), self.tri.root, str(d.year), tname("year"), d.year)
        return self._ensure_folder(f"{d:%Y-%m}", year, f"{d.month:02d} - {calendar.month_name[d.month]}",
                                   tname("month"), d.month * 10)

    # -------------------------------------------------------------- lookups
    def _remember(self, index: dict, key: str, note: dict, kind: str) -> None:
        """Index a note by key; if two notes share a key, keep the oldest and report the other."""
        other = index.get(key)
        if other is None or other["noteId"] == note["noteId"]:
            index[key] = note
            return
        keep, extra = sorted((other, note), key=lambda n: (n.get("utcDateCreated") or "", n["noteId"]))
        index[key] = keep
        msg = (f"duplicate {kind} notes for {key}: keeping '{keep.get('title')}' [{keep['noteId']}], "
               f"please delete '{extra.get('title')}' [{extra['noteId']}]")
        if msg not in self.res.warnings:
            self.res.warnings.append(msg)

    def _day_note(self, d: str) -> dict | None:
        """The day note for a date, looked up now (no caching across the run)."""
        return self._find_one(f'#{tname("day")}="{d}"', tname("day"), d, "day")

    def _json_attachment(self, note_id: str, title: str) -> Any:
        att = next((a for a in self.tri.attachments(note_id) if a.get("title") == title), None)
        return json.loads(self.tri.attachment_content(att["attachmentId"])) if att else None

    def _find_one(self, query: str, label: str, key: str, kind: str) -> dict | None:
        """Exact lookup of an existing note by its key (date, month, year or Garmin activity ID).
        Each search hit is re-fetched by ID: Trilium's search has been seen returning notes that were
        just deleted, and a note that no longer exists must be treated as missing (and recreated)."""
        found: dict[str, dict] = {}
        for hit in self.tri.search(query):
            try:
                n = self.tri.note(hit["noteId"])
            except TriliumError as e:
                if e.status == 404:
                    log.info("Ignoring search hit %s for %s: note no longer exists", hit["noteId"], key)
                    continue
                raise
            if note_labels(n).get(label, {}).get("value") == key:
                self._remember(found, key, n, kind)
        return found.get(key)

    # -------------------------------------------------------------- template relation
    def _fix_template_relation(self, nid: str, attributes: list[dict], tpl: "Template") -> bool:
        """Ensure the note's own ~template relations are exactly [tpl]. Trilium can add others by
        itself (e.g. a ~child:template on a parent). Returns True if anything changed."""
        rels = [a for a in attributes if a.get("type") == "relation" and a.get("name") == "template"
                and a.get("noteId", nid) == nid]
        want = [tpl.note_id] if tpl.note_id else []
        if [r.get("value") for r in rels] == want:
            return False
        for r in rels:
            self.tri.delete_attribute(nid, r["attributeId"])
        if tpl.note_id:
            self.tri.add_attribute(nid, "relation", "template", tpl.note_id)
        return True

    # -------------------------------------------------------------- attachments
    @staticmethod
    def _is_ours(title: str) -> bool:
        return title.startswith("garmin-") and title.endswith(".json") or title.lower().endswith(ORIGINAL_EXTS)

    def _with_files(self, doc: Doc, nid: str, atts: list[dict]) -> Doc:
        """Append links to the attachments the sync manages. Trilium erases attachments that
        aren't referenced from their note's text after a timeout (eraseUnusedAttachmentsAfterSeconds,
        30 days by default), so the generated section must always link them."""
        ours = sorted((a for a in atts if self._is_ours(a.get("title", ""))), key=lambda a: a["title"])
        if not ours:
            return doc
        out = Doc(list(doc.blocks))
        return out.h(2, "Files").links([(attachment_href(nid, a["attachmentId"]), a["title"]) for a in ours])

    # -------------------------------------------------------------- generic note upsert
    def _upsert(self, *, kind: str, existing: dict | None, parent: str | None, title: str, position: int,
                tpl: Template, doc: Doc, lbls: dict[str, str], managed: tuple[str, ...],
                attachments: list[tuple[str, str, bytes]], always_attach: list[tuple[str, str, bytes]] = ()) -> dict:
        """lbls/managed use internal names; they're prefixed here."""
        generated = tpl.fmt.render(doc)
        tl = to_trilium(lbls)
        digest = _hash(generated, tl, title, tpl.note_id, RENDER_VERSION,
                       [(t, m, hashlib.sha256(b).hexdigest()) for t, m, b in attachments])
        tl[tname("syncHash")] = digest
        have_labels = note_labels(existing) if existing else {}
        labels_intact = all(have_labels.get(k, {}).get("value") == v for k, v in tl.items())
        if existing and labels_intact:
            if self._fix_template_relation(existing["noteId"], existing.get("attributes", []), tpl):
                self.res.updated.append(f"{kind} {title} (template link)")
            else:
                self.res.unchanged += 1
            return existing

        if existing is None:
            # Create, upload attachments, then write the content (which links the attachments).
            note = self.tri.create_note(parent, title, merge(tpl.fmt, generated, None, tpl.user_section),
                                        tpl.fmt.note_type, tpl.fmt.mime, position)
            nid = note["noteId"]
            for name, value in tl.items():
                self.tri.add_attribute(nid, "label", name, value)
            # Re-read: Trilium may already have attached a template (e.g. from a parent's ~child:template).
            self._fix_template_relation(nid, self.tri.note(nid).get("attributes", []), tpl)
            atts = [self.tri.put_attachment(nid, t, m, b, existing=[]) for t, m, b in [*attachments, *always_attach]]
            if atts:
                self.tri.set_content(nid, merge(tpl.fmt, tpl.fmt.render(self._with_files(doc, nid, atts)),
                                                None, tpl.user_section))
            self.res.created.append(f"{kind} {title}")
            return note

        nid = existing["noteId"]
        if existing.get("title") != title:
            self.tri.set_title(nid, title)
        # Attachments first, so the content saved below references every one of them.
        current_att = self.tri.attachments(nid)
        for t, m, b in attachments:
            att = self.tri.put_attachment(nid, t, m, b, existing=current_att)
            if att not in current_att and not any(c.get("attachmentId") == att.get("attachmentId") for c in current_att):
                current_att.append(att)
        current = self.tri.content(nid)
        new = merge(tpl.fmt, tpl.fmt.render(self._with_files(doc, nid, current_att)), current, tpl.user_section)
        if new is None:
            self.res.warnings.append(f"{kind} '{existing.get('title')}' has no 'Notes' heading - left its content "
                                     "unchanged (labels still updated). Add the heading to resume updates; until "
                                     "then Trilium may erase this note's attachments after its timeout.")
        elif new != current:
            self.tri.set_content(nid, new)
        have = note_labels(existing)
        for name, value in tl.items():
            if name not in have:
                self.tri.add_attribute(nid, "label", name, value)
            elif have[name].get("value") != value:
                self.tri.set_attribute_value(nid, have[name]["attributeId"], value)
        for name in {tname(m) for m in managed}:
            if name in have and name not in tl:
                self.tri.delete_attribute(nid, have[name]["attributeId"])
        # Point ~template at the right template (it changes if the type->template mapping changes).
        self._fix_template_relation(nid, existing.get("attributes", []), tpl)
        self.res.updated.append(f"{kind} {title}")
        return existing

    # -------------------------------------------------------------- days
    def publish_day(self, d: str, raw: dict, existing: dict | None = None) -> dict:
        day = date.fromisoformat(d)
        lbls = day_labels(d, raw)
        # All-day calendar event, titled with the day's key numbers (the tree keeps "16 - Wednesday").
        lbls.update({"startDate": d, "summaryTitle": day_summary_title(lbls),
                     "calendar:title": tname("summaryTitle")})
        title = f"{day.day:02d} - {calendar.day_name[day.weekday()]}"
        existing = existing or self._day_note(d)
        parent = None if existing else self._month_folder(day)
        attach = [("garmin-daily.json", "application/json",
                   json.dumps(raw, indent=1, sort_keys=True, default=str).encode())] if raw else []
        note = self._upsert(kind="day", existing=existing, parent=parent, title=title, position=day.day * 10,
                            tpl=self.day_tpl, doc=day_doc(lbls, self.imperial), lbls=lbls, managed=DAY_LABELS,
                            attachments=attach)
        return note

    # -------------------------------------------------------------- activities
    def _original_for(self, a: dict, existing: dict | None, download: bool = True
                      ) -> tuple[str | None, bytes | None, str, str | None, bool]:
        """(filename, bytes, kind, error, already_attached). Re-uses the attachment in Trilium if present,
        otherwise (if `download`) downloads the original file (FIT, TCX, GPX, ...) from Garmin."""
        if existing:
            for att in self.tri.attachments(existing["noteId"]):
                title = att.get("title", "")
                if title.lower().endswith(ORIGINAL_EXTS):
                    data = self.tri.attachment_content(att["attachmentId"])
                    return title, data, fitparse.sniff(title, data), None, True
        if not download:
            return None, None, "other", None, False
        try:
            blob = self.garmin.request(f"/download-service/files/activity/{a['activityId']}", raw=True)
            if not blob:
                return None, None, "other", "Garmin returned no file", False
            name, data, kind = fitparse.extract_original(blob, str(a["activityId"]))
            return name, data, kind, None, False
        except (GarminApiError, ValueError, OSError, zipfile.BadZipFile) as e:
            return None, None, "other", str(e)[:200], False

    def publish_activity(self, a: dict, existing: dict | None, download: bool = True,
                         stored_chain: list[str] | None = None) -> None:
        aid = str(a["activityId"])
        tpl, _ = self.templates.resolve(a, stored_chain)
        summary_hash = _hash(a, fitparse.PARSER_VERSION, RENDER_VERSION, tpl.note_id)
        # Cheap check first: unchanged Garmin summary + same template + correct calendar placement ->
        # skip without downloading anything.
        have = note_labels(existing) if existing else {}
        expected = activity_labels(a, None)
        placed = all(have.get(k, {}).get("value") == expected.get(k)
                     for k in ("startDate", "startTime", "endDate", "endTime"))
        if existing and placed and have.get(tname("summaryHash"), {}).get("value") == summary_hash:
            if self._fix_template_relation(existing["noteId"], existing.get("attributes", []), tpl):
                self.res.updated.append(f"activity {existing.get('title')} (template link)")
            else:
                self.res.unchanged += 1
            return
        name, data, kind, err, attached = self._original_for(a, existing, download)
        analysis, note = None, None
        if data and kind in fitparse.ANALYSABLE:
            try:
                analysis = fitparse.analyse(data, kind, M_PER_MI if self.imperial else 1000.0)
            except Exception as e:  # malformed or unusual file: still publish the summary
                err = f"{kind.upper()} file could not be analysed: {type(e).__name__}: {e}"[:200]
        elif data:
            note = ("The original file is in a format that can't be analysed; detailed analysis (splits, "
                    "laps, zones) is available for FIT, TCX and GPX files.")
        if err:
            self.res.warnings.append(f"activity {aid}: {err}")
        lbls = activity_labels(a, analysis)
        start = datetime.fromisoformat(str(a.get("startTimeLocal"))[:19].replace(" ", "T"))
        day_key = start.date().isoformat()
        parent = None
        if existing is None:
            day = self._day_note(day_key)  # resolved at insertion time
            if day is None:
                self.res.warnings.append(f"activity {aid}: its day note {day_key} didn't exist; created it")
                day = self.publish_day(day_key, self.raw_days.get(day_key, {}))
            parent = day["noteId"]
        title = str(a.get("activityName") or lbls.get("activityType", "Activity").replace("_", " ").title())
        attach = [("garmin-activity.json", "application/json",
                   json.dumps({"summary": a, "file_analysis": analysis,
                               "type_chain": self.templates.chain(a) or stored_chain},
                              indent=1, sort_keys=True, default=str).encode())]
        original = [(name, fitparse.MIMES.get(kind, fitparse.MIMES["other"]), data)] if data and not attached else []
        lbls["summaryHash"] = summary_hash if not err else "retry"
        self._upsert(kind="activity", existing=existing, parent=parent, title=title,
                     position=start.hour * 100 + start.minute, tpl=tpl,
                     doc=activity_doc(a, lbls, analysis, self.imperial, err, note), lbls=lbls,
                     managed=ACTIVITY_LABELS, attachments=attach + (original if existing else []),
                     always_attach=original if existing is None else [])

    # -------------------------------------------------------------- run: pull from Garmin
    def run_pull(self, start: date, end: date) -> None:
        """Fetch everything for the range from Garmin; create and update notes as needed."""
        acts = fetch_activities(self.garmin, start, end)
        act_days = {str(a.get("startTimeLocal"))[:10] for a in acts}
        days, failures = fetch_days(self.garmin, start, end)
        self.raw_days = days
        if failures:
            self.res.warnings.append(f"{len(failures)} Garmin request(s) failed (first: {failures[0]}); existing "
                                     "day notes were left as they are this run so no metrics are lost.")
        for d, raw in days.items():
            has_data = bool(raw) and day_has_data(day_labels(d, raw))
            if not has_data and d not in act_days:
                continue  # nothing recorded that day
            try:
                existing = self._day_note(d)
                if failures and existing:
                    continue  # keep the existing note rather than overwrite it with partial data
                self.publish_day(d, raw, existing)
            except Exception as e:  # one bad day shouldn't stop the run
                self.res.errors.append(f"day {d}: {type(e).__name__}: {e}")
                log.exception("day %s failed", d)
        id_label = tname("activityId")
        for a in acts:
            try:
                aid = str(a["activityId"])
                self.publish_activity(a, self._find_one(f'#{id_label}="{aid}"', id_label, aid, "activity"))
            except Exception as e:
                self.res.errors.append(f"activity {a.get('activityId')}: {type(e).__name__}: {e}")
                log.exception("activity %s failed", a.get("activityId"))

    # -------------------------------------------------------------- run: re-render from stored data
    def run_render(self, start: date, end: date) -> None:
        """Re-render existing day/activity notes from the data stored on them (garmin-*.json and the
        original activity file). Garmin is only asked for the activity list (to report activities
        missing from Trilium) and the activity-type hierarchy (for template matching)."""
        try:
            on_garmin = {str(a["activityId"]): a.get("activityName") for a in fetch_activities(self.garmin, start, end)}
        except GarminApiError as e:
            on_garmin = None
            self.res.warnings.append(f"could not list Garmin activities for comparison: {e}")
        seen: set[str] = set()
        id_label = tname("activityId")
        for d in _days(start, end):
            D = d.isoformat()
            try:
                day = self._day_note(D)
                if day is None:
                    continue
                raw = self._json_attachment(day["noteId"], "garmin-daily.json")
                rev = {tname(n): n for n in DAY_LABELS}
                if raw is None and day_has_data({rev[k]: v["value"] for k, v in note_labels(day).items() if k in rev}):
                    self.res.warnings.append(f"day {D}: no stored garmin-daily.json - left as is "
                                             "(run with --pull-garmin to rebuild it)")
                else:
                    self.publish_day(D, raw or {}, day)
                for child in self.tri.children(day["noteId"]):
                    aid = note_labels(child).get(id_label, {}).get("value")
                    if not aid:
                        continue
                    seen.add(aid)
                    stored = self._json_attachment(child["noteId"], "garmin-activity.json")
                    if not stored or not stored.get("summary"):
                        self.res.warnings.append(f"activity {aid}: no stored garmin-activity.json - left as is")
                        continue
                    self.publish_activity(stored["summary"], child, download=False,
                                          stored_chain=stored.get("type_chain"))
            except Exception as e:
                self.res.errors.append(f"day {D}: {type(e).__name__}: {e}")
                log.exception("day %s failed", D)
        if on_garmin is not None:
            missing = sorted(set(on_garmin) - seen)
            self.res.extra["on_garmin_not_in_trilium"] = [f"{aid} ({on_garmin[aid]})" for aid in missing]
            if missing:
                self.res.warnings.append(f"{len(missing)} activit{'y is' if len(missing) == 1 else 'ies are'} on "
                                         "Garmin but not in Trilium - run with --pull-garmin to add them")


# ============================================================================ entry points
def make_publisher(settings: Settings) -> Publisher:
    if not settings.activities_id:
        raise RuntimeError("FITNESS_ACTIVITIES_NOTE_ID is not set (see .env).")
    tri = Trilium(settings.trilium_url, settings.trilium_token(settings.trilium_sync_token_file),
                  settings.activities_id)
    garmin = GarminPersonalApi(settings.api_key(), settings.base_url, settings.request_delay)
    return Publisher(garmin, tri, settings)


def sync_activities(settings: Settings, start: date | None = None, end: date | None = None,
                    days: int | None = None, pull_garmin: bool = False) -> dict:
    """`coach sync-activities`. With pull_garmin: fetch from Garmin and create/update notes.
    Without: re-render existing notes from their stored data. Default range: from the newest day
    note (within 30 days) minus SYNC_RESYNC_DAYS, or the last SYNC_INITIAL_DAYS if there is none."""
    t0 = time.time()
    pub = make_publisher(settings)
    end = end or date.today()
    if start is None:
        if days:
            start = end - timedelta(days=days - 1)
        else:
            day_label = tname("day")
            recent = pub.tri.search(f'#{day_label} >= "{(end - timedelta(days=30)).isoformat()}"')
            latest = max((note_labels(n)[day_label]["value"] for n in recent), default=None)
            if latest:
                start = min(date.fromisoformat(latest), end) - timedelta(days=settings.sync_resync_days)
            else:
                start = end - timedelta(days=settings.sync_initial_days - 1)
    mode = "pull-garmin" if pull_garmin else "render"
    log.info("sync-activities (%s): %s -> %s", mode, start, end)
    (pub.run_pull if pull_garmin else pub.run_render)(start, end)
    out = {"mode": mode, "start": start.isoformat(), "end": end.isoformat(), **pub.res.as_dict(),
           "garmin_requests": pub.garmin.requests, "seconds": round(time.time() - t0, 1)}
    log.info("sync-activities finished: %d created, %d updated, %d unchanged, %d warnings, %d errors, "
             "%d Garmin requests", len(pub.res.created), len(pub.res.updated), pub.res.unchanged,
             len(pub.res.warnings), len(pub.res.errors), pub.garmin.requests)
    return out


def check(settings: Settings, recent_days: int = 30) -> dict:
    """Verify credentials and configured notes, and show which template each recent activity type
    resolves to. Never writes."""
    tri = Trilium(settings.trilium_url, settings.trilium_token(settings.trilium_sync_token_file),
                  settings.activities_id or "-", read_only=True)
    out: dict[str, Any] = {"trilium_version": tri.app_info().get("appVersion")}
    root = tri.note(settings.activities_id)
    out["activities"] = {"id": root["noteId"], "title": root["title"], "type": root["type"],
                   "relations": {a["name"]: a["value"] for a in root.get("attributes", [])
                                 if a.get("type") == "relation" and a.get("noteId") == root["noteId"]}}

    def title_of(nid: str) -> str:
        try:
            return f"{tri.note(nid)['title']} [{nid}]"
        except Exception:
            return f"? [{nid}]"

    sample = []
    for label in (tname("day"), tname("activityId")):
        for n in tri.search(f"#{label}", limit=4, sample=True):
            links = [title_of(a["value"]) for a in n.get("attributes", [])
                     if a.get("type") == "relation" and a.get("name") == "template" and a.get("noteId") == n["noteId"]]
            sample.append({"note": n["title"], "kind": "day" if label == tname("day") else "activity",
                           "template_links": links})
    out["existing_notes_sample"] = sample

    def describe(nid: str | None, missing: str) -> Any:
        if not nid:
            return missing
        t = tri.note(nid)
        fmt = Format(t["type"], t.get("mime"))
        return {"id": nid, "title": t["title"], "type": t["type"],
                "has_notes_heading": fmt.find_user_section(tri.content(nid)) is not None}

    garmin = GarminPersonalApi(settings.api_key(), settings.base_url, settings.request_delay)
    try:
        garmin.check()
        out["garmin"] = "ok"
    except GarminApiError as e:
        out["garmin"] = f"ERROR: {e}"
        garmin = None  # still report the Trilium side; skip Garmin-dependent checks

    stub = Publisher.__new__(Publisher)  # reuse template loading without a writable client
    stub.tri, stub._templates = tri, {}
    templates = Templates(tri, settings.templates_id, stub.load_template, garmin)
    out["day_template"] = (describe(templates.day.note_id, "") if templates.day.note_id
                           else "none - add #fitTemplateFor=day to a template to use one")
    if not settings.templates_id:
        out["templates"] = "FITNESS_TEMPLATES_NOTE_ID not set - notes are created without templates"
    else:
        folder = tri.note(settings.templates_id)
        listing = []
        for cid in folder.get("childNoteIds", []):
            c = tri.note(cid)
            listing.append({"id": cid, "title": c["title"],
                            "fitTemplateFor (raw)": label_values(c, TEMPLATE_MATCH_LABEL),
                            "matches": template_keys(c)})
        out["templates"] = {
            "folder": {"id": folder["noteId"], "title": folder["title"]},
            "children": listing,
            "type_map": {k: f"{t.title} [{t.note_id}]" for k, t in sorted(templates.by_type.items())},
        }
    if templates.conflicts:
        out["template_conflicts"] = templates.conflicts
    seen: dict[str, Any] = {}
    today = date.today()
    recent = fetch_activities(garmin, today - timedelta(days=recent_days - 1), today) if garmin else []
    for a in recent:
        at = a.get("activityType") if isinstance(a.get("activityType"), dict) else {}
        chain = templates.chain(a)
        key = chain[0] if chain else repr(at)
        if key in seen:
            continue
        tpl, how = templates.resolve(a)
        seen[key] = {"example": a.get("activityName"), "garmin_activityType": at, "tried": chain,
                     "template": f"{tpl.title} [{tpl.note_id}] (matched: {how})" if tpl.note_id else "NO TEMPLATE"}
    out[f"recent_activity_types_last_{recent_days}_days"] = seen if garmin else "skipped (Garmin unavailable)"
    return out
