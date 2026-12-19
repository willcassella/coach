"""What goes into day and activity notes: labels and the generated summary (above "Notes")."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ..extract import body_fat, first_key, num, weight_kg
from .labels import _label_val
from .render import GENERATED_BY, Doc, Link, fmt_duration

GARMIN_ACTIVITY_URL = "https://connect.garmin.com/modern/activity/{id}"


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


def _fmt_num(v: float | None, nd: int = 0) -> str | None:
    if v is None:
        return None
    return f"{v:,.{nd}f}" if nd else f"{round(v):,}"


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


def _at(obj: Any, *path: str) -> float | None:
    """A number at an exact path in Garmin's grouped daily summary (never searched for elsewhere)."""
    for key in path:
        obj = obj.get(key) if isinstance(obj, dict) else None
    return float(obj) if isinstance(obj, (int, float)) and not isinstance(obj, bool) else None


def day_labels(d: str, raw: dict) -> dict[str, str]:
    """Labels from a day's Garmin data. `summary` is the day from /usersummary-service/v2/dailysummaries
    (grouped: movement, calories, heartRate, stress, bodyBattery, ...)."""
    s, sl, hrv = raw.get("summary") or {}, raw.get("sleep", {}), raw.get("hrv", {})
    mod, vig = _at(s, "intensityMinutes", "moderate"), _at(s, "intensityMinutes", "vigorous")
    water = _at(s, "hydration", "consumedInFractionalMl")
    kg = weight_kg(raw["weight"]) if raw.get("weight") else None
    vo2 = raw.get("vo2max")
    vals = {
        "day": d,
        "steps": _at(s, "movement", "steps", "value"), "floors": _at(s, "movement", "floorsAscended", "value"),
        "activeKcal": _at(s, "calories", "burnedActive"), "totalKcal": _at(s, "calories", "burnedTotal"),
        "restingHr": _at(s, "heartRate", "restingValue"),
        "minHr": _at(s, "heartRate", "minValue"), "maxHr": _at(s, "heartRate", "maxValue"),
        "intensityMinutes": (mod or 0) + 2 * (vig or 0) if mod is not None or vig is not None else None,
        "stressAvg": _at(s, "stress", "avgLevel"),
        "bodyBatteryHigh": _at(s, "bodyBattery", "maxValue"), "bodyBatteryLow": _at(s, "bodyBattery", "minValue"),
        "bodyBatteryCharged": _at(s, "bodyBattery", "chargedValue"),
        "bodyBatteryDrained": _at(s, "bodyBattery", "drainedValue"),
        "spo2Avg": _at(s, "pulseOx", "avgValue"), "respirationAvg": _at(s, "respiration", "avgValue"),
        "sleepScore": num(sl, "overall", "sleepScore"),
        "sleepHours": _hours(num(sl, "sleepTimeSeconds")), "deepSleepHours": _hours(num(sl, "deepSleepSeconds")),
        "lightSleepHours": _hours(num(sl, "lightSleepSeconds")), "remSleepHours": _hours(num(sl, "remSleepSeconds")),
        "awakeHours": _hours(num(sl, "awakeSleepSeconds")),
        "sleepStart": _local_clock(num(sl, "sleepStartTimestampLocal")),
        "sleepEnd": _local_clock(num(sl, "sleepEndTimestampLocal")),
        "hrvLastNight": num(hrv, "lastNightAvg"), "hrvWeeklyAvg": num(hrv, "weeklyAvg"),
        "hrvStatus": first_key(hrv, ("status",)),
        "weightKg": kg,
        "bodyFatPct": body_fat(raw["weight"]) if raw.get("weight") else None,
        "vo2max": num((vo2 or {}).get("generic") or vo2 or {}, "vo2MaxPreciseValue", "vo2MaxValue") if vo2 else None,
        "fitnessAge": num(raw.get("fitness_age") or {}, "fitnessAge"),
        "hydrationMl": round(water) if water else None,
    }
    return {k: v for k, v in ((k, _label_val(v)) for k, v in vals.items()) if v is not None}


def day_doc(lbl: dict[str, str]) -> Doc:
    g = lbl.get
    doc = Doc().p(GENERATED_BY, italic=True)
    sleep = [("Sleep score", g("sleepScore")),
             ("Sleep duration", _hdur(g("sleepHours"))),
             ("Bedtime → wake", f"{g('sleepStart')} → {g('sleepEnd')}" if g("sleepStart") and g("sleepEnd") else None),
             ("Deep / light / REM / awake", " / ".join(_hdur(g(k)) or "–" for k in
              ("deepSleepHours", "lightSleepHours", "remSleepHours", "awakeHours")) if g("sleepHours") else None)]
    recovery = [("Resting HR", f"{g('restingHr')} bpm" if g("restingHr") else None),
                ("HRV (last night / 7-day)", f"{g('hrvLastNight')} / {g('hrvWeeklyAvg') or '–'} ms" if g("hrvLastNight") else None),
                ("HRV status", (g("hrvStatus") or "").replace("_", " ").title() or None),
                ("Body Battery (high / low)", f"{g('bodyBatteryHigh')} / {g('bodyBatteryLow')}" if g("bodyBatteryHigh") else None),
                ("Body Battery (charged / drained)", f"+{g('bodyBatteryCharged')} / −{g('bodyBatteryDrained')}" if g("bodyBatteryCharged") else None),
                ("Avg stress", g("stressAvg")), ("Avg SpO₂", f"{g('spo2Avg')}%" if g("spo2Avg") else None),
                ("Avg respiration", f"{g('respirationAvg')} brpm" if g("respirationAvg") else None)]
    activity = [("Steps", _fmt_num(float(g("steps"))) if g("steps") else None), ("Floors", g("floors")),
                ("Intensity minutes", g("intensityMinutes")),
                ("Calories (active / total)", f"{_fmt_num(float(g('activeKcal')))} / {_fmt_num(float(g('totalKcal')))}"
                 if g("activeKcal") and g("totalKcal") else None),
                ("Heart rate (min / max)", f"{g('minHr')} / {g('maxHr')} bpm" if g("minHr") and g("maxHr") else None)]
    body = [("Weight", f"{g('weightKg')} kg" if g("weightKg") else None),
            ("Body fat", f"{g('bodyFatPct')}%" if g("bodyFatPct") else None),
            ("VO₂ max", g("vo2max")), ("Fitness age", g("fitnessAge")),
            ("Hydration", f"{g('hydrationMl')} ml" if g("hydrationMl") else None)]
    for title, rows in (("Sleep", sleep), ("Recovery", recovery), ("Activity", activity), ("Body", body)):
        if any(v not in (None, "") for _, v in rows):
            doc.h(2, title).kv(rows)
    return doc


# --- Garmin activity summary properties ---------------------------------------------------------
# Every top-level property of Garmin's activity summary is listed in exactly one of the three tables
# below. Label names only ever come from this code, never from Garmin's data, so nothing Garmin sends
# can create a label Trilium would act on (#run, #widget, ...); label values are numbers or fixed
# formats. A property in none of the tables is ignored and reported, so it can be classified here.

# Property -> (label, conversion). Missing or zero values produce no label.
ACTIVITY_PROPERTY_LABELS: dict[str, tuple[str, Callable[[float], Any]]] = {
    "activityId": ("activityId", int),
    "duration": ("durationMin", lambda v: round(v / 60, 1)),
    "movingDuration": ("movingMin", lambda v: round(v / 60, 1)),
    "distance": ("distanceKm", lambda v: round(v / 1000, 2)),
    "averageHR": ("avgHr", lambda v: v),
    "maxHR": ("maxHr", lambda v: v),
    "calories": ("calories", lambda v: v),
    "aerobicTrainingEffect": ("aerobicTe", lambda v: v),
    "anaerobicTrainingEffect": ("anaerobicTe", lambda v: v),
    "activityTrainingLoad": ("trainingLoad", round),
    "elevationGain": ("elevationGainM", round),
}

# Used, but not as a label of their own.
ACTIVITY_PROPERTIES_USED = {
    "activityName",     # the note's title
    "description",      # shown in the note
    "activityType",     # #fitActivityTypes (with Garmin's type hierarchy), template matching, pace vs speed
    "startTimeLocal",   # #startDate / #startTime (local time where the activity happened), and its day
    "startTimeGMT",     # the UTC offset shown with the start time
    "elapsedDuration",  # #endDate / #endTime
    "startLatitude", "startLongitude", "endLatitude", "endLongitude",  # #fitStartLoc / #fitEndLoc / #geolocation
}

# Deliberately not used (still in garmin-activity.json, as Garmin sent it).
ACTIVITY_PROPERTIES_IGNORED = {
    "activityUUID", "endTimeGMT", "beginTimestamp", "timeZoneId", "eventType", "sportTypeId",
    "averageSpeed", "maxSpeed", "avgGradeAdjustedSpeed", "maxVerticalSpeed", "elevationLoss", "minElevation",
    "maxElevation", "bmrCalories", "caloriesConsumed", "waterEstimated", "waterConsumed", "steps",
    "averageRunningCadenceInStepsPerMinute", "maxRunningCadenceInStepsPerMinute", "maxDoubleCadence",
    "avgStrideLength", "avgVerticalOscillation", "avgGroundContactTime", "avgVerticalRatio",
    "avgPower", "maxPower", "normPower", "minTemperature", "maxTemperature",
    "averageSwimCadenceInStrokesPerMinute", "averageSwolf", "poolLength", "unitOfPoolLength", "activeLengths",
    "vO2MaxValue", "trainingEffectLabel", "aerobicTrainingEffectMessage", "anaerobicTrainingEffectMessage",
    "moderateIntensityMinutes", "vigorousIntensityMinutes", "differenceBodyBattery",
    "hrTimeInZone_1", "hrTimeInZone_2", "hrTimeInZone_3", "hrTimeInZone_4", "hrTimeInZone_5",
    "powerTimeInZone_1", "powerTimeInZone_2", "powerTimeInZone_3", "powerTimeInZone_4", "powerTimeInZone_5",
    "fastestSplit_1000", "fastestSplit_1609", "fastestSplit_5000", "fastestSplit_10000",
    "lapCount", "minActivityLapDuration", "splitSummaries", "summarizedExerciseSets", "summarizedDiveInfo",
    "totalSets", "activeSets", "totalReps", "workoutId", "courseId",
    "ownerId", "ownerDisplayName", "ownerFullName", "ownerProfileImageUrlSmall", "ownerProfileImageUrlMedium",
    "ownerProfileImageUrlLarge", "userRoles", "userPro", "privacy", "deviceId", "manufacturer", "locationName",
    "hasPolyline", "hasImages", "hasVideo", "hasHeatMap", "hasSplits", "hasSeedFirstbeatProfile", "favorite", "pr",
    "parent", "purposeful", "manualActivity", "autoCalcCalories", "elevationCorrected", "atpActivity", "decoDive",
    "avgElevation", "avgRespirationRate", "minRespirationRate", "maxRespirationRate",
    "avgStress", "startStress", "endStress", "maxStress", "differenceStress", "packWeightCalories", "qualifyingDive",
    "isAutoCalcCalories", "isDecoDive", "isElevationCorrected", "isFavorite", "isManualActivity", "isPR", "isParent",
    "averageBikingCadenceInRevPerMinute", "maxBikingCadenceInRevPerMinute", "avgVerticalSpeed",
    "avgStrokeDistance", "avgStrokes", "strokes", "maxStrokeCadence", "maxSwimCadenceInStrokesPerMinute",
    "fastestSplit_91", "fastestSplit_457", "fastestSplit_914", "fastestSplit_21098", "fastestSplit_40000",
    "fastestSplit_42195", "fastestSplit_100", "fastestSplit_400", "fastestSplit_750",
    "bottomTime", "maxDepth", "grit", "intensityFactor", "trainingStressScore",
}

_overlap = (ACTIVITY_PROPERTY_LABELS.keys() & ACTIVITY_PROPERTIES_USED) | (
    ACTIVITY_PROPERTY_LABELS.keys() & ACTIVITY_PROPERTIES_IGNORED) | (ACTIVITY_PROPERTIES_USED & ACTIVITY_PROPERTIES_IGNORED)
assert not _overlap, f"activity properties listed more than once: {sorted(_overlap)}"


def _prop(a: dict, key: str) -> float | None:
    """A top-level numeric property (never searched for in nested objects)."""
    v = a.get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def utc_offset(a: dict) -> str | None:
    """'UTC-8' / 'UTC+5:30': the offset of the activity's local time, from Garmin's local and GMT
    start times (both kept in garmin-activity.json)."""
    try:
        local = datetime.fromisoformat(str(a["startTimeLocal"])[:19].replace(" ", "T"))
        gmt = datetime.fromisoformat(str(a["startTimeGMT"])[:19].replace(" ", "T"))
    except (KeyError, ValueError):
        return None
    minutes = round((local - gmt).total_seconds() / 60)
    sign, minutes = ("+" if minutes >= 0 else "-"), abs(minutes)
    return f"UTC{sign}{minutes // 60}" + (f":{minutes % 60:02d}" if minutes % 60 else "")


def unknown_activity_properties(a: dict) -> set[str]:
    """Top-level properties of a Garmin activity summary that none of the tables above lists."""
    return set(a) - ACTIVITY_PROPERTY_LABELS.keys() - ACTIVITY_PROPERTIES_USED - ACTIVITY_PROPERTIES_IGNORED


def activity_labels(a: dict, fit: dict | None) -> dict[str, str]:
    """Labels from Garmin's summary (via the tables above) and from the file analysis."""
    at = a.get("activityType") if isinstance(a.get("activityType"), dict) else {}
    atype = str(at.get("typeKey") or "activity")  # only to choose pace vs speed
    start_local = str(a.get("startTimeLocal") or "")[:19]
    start_dt = datetime.fromisoformat(start_local.replace(" ", "T")) if start_local else None
    elapsed = _prop(a, "elapsedDuration") or _prop(a, "duration")
    end_dt = start_dt + timedelta(seconds=elapsed) if start_dt and elapsed else None
    dist, dur = _prop(a, "distance"), _prop(a, "duration")
    vals: dict[str, Any] = {
        "startDate": start_dt.date().isoformat() if start_dt else None,
        "startTime": start_dt.strftime("%H:%M") if start_dt else None,
        "endDate": end_dt.date().isoformat() if end_dt else None,
        "endTime": end_dt.strftime("%H:%M") if end_dt else None,
    }
    for prop, (label, convert) in ACTIVITY_PROPERTY_LABELS.items():
        v = _prop(a, prop)
        if v:
            vals[label] = convert(v)
    if dist and dur and dist > 100:
        if any(k in atype for k in ("run", "walk", "hik")):
            vals["avgPaceMinPerKm"] = round(dur / 60 / (dist / 1000), 2)
        elif any(k in atype for k in ("cycl", "bik")):
            vals["avgSpeedKmh"] = round(dist / 1000 / (dur / 3600), 1)
    # Start/end position as "lat,lon": Garmin's summary first, else the original file.
    for key, glat, glon, fkey in (("startLoc", "startLatitude", "startLongitude", "start_position"),
                                  ("endLoc", "endLatitude", "endLongitude", "end_position")):
        lat, lon = _prop(a, glat), _prop(a, glon)
        if (lat is None or lon is None) and fit and fit.get(fkey):
            lat, lon = fit[fkey]
        if lat is not None and lon is not None and not (lat == 0 and lon == 0):
            vals[key] = f"{lat:.6f},{lon:.6f}"
    if "startLoc" in vals:  # Trilium's Geo Map collection places the note at its #geolocation
        vals["geolocation"] = vals["startLoc"].replace(",", ", ")
    if fit:
        if fit.get("hr_decoupling_pct") is not None:
            vals["hrDecouplingPct"] = fit["hr_decoupling_pct"]
        for z in fit.get("hr_zones", []):
            if 1 <= z["zone"] <= 5:
                vals[f"zone{z['zone']}Min"] = round(z["seconds"] / 60, 1)
    return {k: v for k, v in ((k, _label_val(v)) for k, v in vals.items()) if v is not None}


GOOGLE_MAPS_URL = "https://www.google.com/maps/search/?api=1&query={loc}"


def _map_link(loc: str | None) -> Link | None:
    """A "lat,lon" position as a link that opens it in Google Maps."""
    return Link(GOOGLE_MAPS_URL.format(loc=loc), loc) if loc else None


WATCH_SETS_NOTE = "Exercises as detected by the watch."


def activity_doc(a: dict, lbl: dict[str, str], fit: dict | None, fit_error: str | None,
                 info: str | None = None, corrected: tuple[str, list[str], list[list[str]]] | None = None) -> Doc:
    """`corrected`: (file name, header, rows) of the corrected sets CSV, shown verbatim."""
    g = lbl.get
    doc = Doc().p(GENERATED_BY, italic=True)
    if g("activityId"):
        doc.link(GARMIN_ACTIVITY_URL.format(id=g("activityId")), "Open in Garmin Connect")
    dist = _prop(a, "distance")
    pace = None
    if g("avgPaceMinPerKm"):
        pace = _pace(_prop(a, "duration"), dist, 1000.0) + " /km"
    elif g("avgSpeedKmh"):
        pace = f"{g('avgSpeedKmh')} km/h"
    summary = [
        ("Type", (g("activityTypes") or "").split(",")[0].replace("_", " ").title()),
        ("Start (local time)", f"{g('startDate')} {g('startTime')}" + (f" ({utc_offset(a)})" if utc_offset(a) else "")
         if g("startTime") else None),
        ("Duration", fmt_duration(_prop(a, "duration"))),
        ("Moving time", fmt_duration(_prop(a, "movingDuration"))),
        ("Distance", f"{g('distanceKm')} km" if g("distanceKm") else None),
        ("Pace" if g("avgPaceMinPerKm") else "Speed", pace),
        ("Elevation gain", f"{g('elevationGainM')} m" if g("elevationGainM") else None),
        ("Heart rate (avg / max)", f"{g('avgHr')} / {g('maxHr')} bpm" if g("avgHr") else None),
        ("Calories", g("calories")),
        ("Training effect (aerobic / anaerobic)", f"{g('aerobicTe')} / {g('anaerobicTe')}" if g("aerobicTe") else None),
        ("Training load", g("trainingLoad")),
        ("HR decoupling", f"{g('hrDecouplingPct')}%" if g("hrDecouplingPct") else None),
        ("Start location", _map_link(g("startLoc"))),
        ("End location", _map_link(g("endLoc")) if g("endLoc") != g("startLoc") else None),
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
            doc.h(2, "Splits (km)").table(["Km", "Time", "Pace", "Avg HR", "Elev"], [[
                s["n"] if s["distance_m"] >= 950 else f"{s['distance_m'] / 1000:.2f}",
                fmt_duration(s["seconds"]), _pace(s["seconds"], s["distance_m"], 1000.0),
                s.get("avg_hr") or "",
                f"{round(s['elev_change_m']):+} m" if s.get("elev_change_m") is not None else ""] for s in splits])
        laps = fit.get("laps") or []
        if len(laps) > 1:
            doc.h(2, "Laps").table(["Lap", "Distance", "Time", "Avg HR", "Max HR"], [[
                l["n"], (f"{l['distance_m'] / 1000:.2f} km" if l.get("distance_m") else ""),
                fmt_duration(l.get("seconds")), l.get("avg_hr") or "", l.get("max_hr") or ""] for l in laps])
        if fit.get("sets") and not corrected:
            doc.h(2, "Sets").p(WATCH_SETS_NOTE, italic=True).table(["Set", "Exercise", "Reps", "Weight", "Time"], [[
                s["n"], s.get("exercise", "").title(), s.get("reps") or "",
                f"{s['weight_kg']} kg" if s.get("weight_kg") else "",
                fmt_duration(s.get("seconds"))] for s in fit["sets"]])
    elif fit_error:
        doc.p(f"The original file could not be analysed: {fit_error}", italic=True)
    elif info:
        doc.p(info, italic=True)
    if corrected:
        name, header, rows = corrected
        doc.h(2, "Corrected sets").p(f"From {name}.", italic=True).table(header, rows)
    return doc
