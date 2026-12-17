"""Label names and the small helpers around them.

Labels are namespaced so they can never collide with Trilium's built-in attributes: "fit" for general
fitness data (#fitSteps, #fitDistanceKm), "garmin" for Garmin IDs, Garmin-proprietary scores and sync
bookkeeping (#garminActivityId, #garminSleepScore). Only built-ins used on purpose (startDate/startTime/
endDate/endTime, calendar:title, ~template) are unprefixed."""

from __future__ import annotations

import hashlib
import json
from typing import Any

# Internal (short) label names; written to Trilium via tname().
DAY_LABELS = (
    "day", "steps", "floors", "activeKcal", "totalKcal", "restingHr", "minHr", "maxHr",
    "intensityMinutes", "stressAvg", "bodyBatteryHigh", "bodyBatteryLow", "bodyBatteryCharged",
    "bodyBatteryDrained", "spo2Avg", "respirationAvg", "sleepScore", "sleepHours", "deepSleepHours",
    "lightSleepHours", "remSleepHours", "awakeHours", "sleepStart", "sleepEnd", "hrvLastNight",
    "hrvWeeklyAvg", "hrvStatus", "weightKg", "bodyFatPct", "vo2max", "fitnessAge",
    "hydrationMl", "startDate", "summaryTitle", "calendar:title", "renderStamp", "syncHash",
)


ACTIVITY_LABELS = (
    "activityId", "activityType", "startDate", "startTime", "endDate", "endTime", "durationMin",
    "movingMin", "distanceKm", "avgPaceMinPerKm", "avgSpeedKmh",
    "avgHr", "maxHr", "calories", "aerobicTe", "anaerobicTe", "trainingLoad", "elevationGainM",
    "hrDecouplingPct", "zone1Min", "zone2Min", "zone3Min", "zone4Min", "zone5Min", "startLoc", "endLoc",
    "summaryHash", "renderStamp", "syncHash",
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


# Labels earlier versions wrote; removed from existing notes when they're next updated.
RETIRED_DAY_LABELS = ("weightLb",)
RETIRED_ACTIVITY_LABELS = ("distanceMi", "avgPaceMinPerMi", "avgSpeedMph")

# Trilium built-ins we set deliberately; everything else gets the "garmin" prefix.
BUILTIN = {"startDate", "startTime", "endDate", "endTime", "calendar:title"}


# Garmin IDs, Garmin/Firstbeat proprietary scores and our own sync bookkeeping -> "garmin" prefix.
GARMIN_SPECIFIC = {
    "activityId", "syncHash", "summaryHash", "renderStamp",
    "aerobicTe", "anaerobicTe", "trainingLoad",
    "bodyBatteryHigh", "bodyBatteryLow", "bodyBatteryCharged", "bodyBatteryDrained",
    "stressAvg", "sleepScore", "hrvStatus", "fitnessAge",
}


TEMPLATE_MATCH_LABEL = "fitTemplateFor"


DEFAULT_TEMPLATE_KEY = "default"


DAY_TEMPLATE_KEY = "day"


# Bump when note rendering or labels change, so existing notes are refreshed on the next run.
RENDER_VERSION = "6"  # 6: metric only


def render_stamp(template_id: str | None) -> str:
    """What a note was last rendered with: render version, file-parser version and template. If a
    note's #garminRenderStamp still matches, re-rendering it from stored data would change nothing."""
    from ..activity_files import PARSER_VERSION
    return _hash(RENDER_VERSION, PARSER_VERSION, template_id)[:12]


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


def _label_val(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, float):
        v = round(v, 2)
        return str(int(v)) if v.is_integer() else str(v)
    return str(v)


def _hash(*parts: Any) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(json.dumps(p, sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]
