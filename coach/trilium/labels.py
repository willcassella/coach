"""Label names and the small helpers around them.

Labels are namespaced so they can never collide with Trilium's built-in attributes: "fit" for general
fitness data (#fitSteps, #fitDistanceKm), "garmin" for Garmin IDs, Garmin-proprietary scores and sync
bookkeeping (#garminActivityId, #garminSleepScore). Only built-ins used on purpose (startDate/startTime/
endDate/endTime, calendar:title, geolocation, ~template) are unprefixed."""

from __future__ import annotations

import hashlib
import json
from typing import Any

# Internal (short) label names; written to Trilium via tname().
# Data labels written by the render step (outputs only; see docs/sync-process.md).
DAY_LABELS = (
    "day", "steps", "floors", "activeKcal", "totalKcal", "restingHr", "minHr", "maxHr",
    "intensityMinutes", "stressAvg", "bodyBatteryHigh", "bodyBatteryLow", "bodyBatteryCharged",
    "bodyBatteryDrained", "spo2Avg", "respirationAvg", "sleepScore", "sleepHours", "deepSleepHours",
    "lightSleepHours", "remSleepHours", "awakeHours", "sleepStart", "sleepEnd", "hrvLastNight",
    "hrvWeeklyAvg", "hrvStatus", "weightKg", "bodyFatPct", "vo2max", "fitnessAge",
    "hydrationMl", "startDate", "summaryTitle", "calendar:title",
)


ACTIVITY_LABELS = (
    "activityId", "activityType", "startDate", "startTime", "endDate", "endTime", "durationMin",
    "movingMin", "distanceKm", "avgPaceMinPerKm", "avgSpeedKmh",
    "avgHr", "maxHr", "calories", "aerobicTe", "anaerobicTe", "trainingLoad", "elevationGainM",
    "hrDecouplingPct", "zone1Min", "zone2Min", "zone3Min", "zone4Min", "zone5Min", "startLoc", "endLoc",
    "geolocation", "sets",
)

# Bookkeeping labels: which attachments are the sync's, what the stamp is computed from, and the
# stamp itself. Set by the pull and render steps (and #fitSplitsFile by the user / upload widget).
SUMMARY_FILE, SUMMARY_HASH = "summaryFile", "summaryHash"                  # garmin...
ACTIVITY_FILE, ANALYSIS_FILE, SPLITS_FILE = "activityFile", "analysisFile", "splitsFile"
ACTIVITY_TYPES, NAME, RENDER_STAMP = "activityTypes", "name", "renderStamp"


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
BUILTIN = {"startDate", "startTime", "endDate", "endTime", "calendar:title", "geolocation"}


# Garmin IDs, Garmin/Firstbeat proprietary scores and our own sync bookkeeping -> "garmin" prefix.
GARMIN_SPECIFIC = {
    "activityId", "summaryFile", "summaryHash",
    "aerobicTe", "anaerobicTe", "trainingLoad",
    "bodyBatteryHigh", "bodyBatteryLow", "bodyBatteryCharged", "bodyBatteryDrained",
    "stressAvg", "sleepScore", "hrvStatus", "fitnessAge",
}


TEMPLATE_MATCH_LABEL = "fitTemplateFor"


DEFAULT_TEMPLATE_KEY = "default"


DAY_TEMPLATE_KEY = "day"


# Bump on any code change that affects a rendered note (layout, labels, the file parser, the analysis),
# so every note is re-rendered on the next run.
RENDER_VERSION = "1"


def render_stamp(template_id: str | None, summary_hash: str | None, activity_file: str | None,
                 analysis_file: str | None, splits_file: str | None) -> str:
    """Everything a rendered note depends on. If a note's #fitRenderStamp equals this, rendering it
    again would change nothing. All inputs are label values, so checking costs no requests."""
    return _hash(RENDER_VERSION, template_id, summary_hash, activity_file, analysis_file, splits_file)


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
