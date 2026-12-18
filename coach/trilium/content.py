"""What goes into day and activity notes: labels and the generated summary (above "Notes")."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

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
        "weightKg": kg,
        "bodyFatPct": body_fat(raw["weight"]) if raw.get("weight") else None,
        "vo2max": num((vo2 or {}).get("generic") or vo2 or {}, "vo2MaxPreciseValue", "vo2MaxValue") if vo2 else None,
        "fitnessAge": num(raw.get("fitness_age") or {}, "fitnessAge"),
        "hydrationMl": num(raw.get("hydration") or {}, "valueInML", "totalIntakeInML", "intakeInML"),
    }
    return {k: v for k, v in ((k, _label_val(v)) for k, v in vals.items()) if v is not None}


def day_doc(lbl: dict[str, str]) -> Doc:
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
    body = [("Weight", f"{g('weightKg')} kg" if g("weightKg") else None),
            ("Body fat", f"{g('bodyFatPct')}%" if g("bodyFatPct") else None),
            ("VO₂ max", g("vo2max")), ("Fitness age", g("fitnessAge")),
            ("Hydration", f"{g('hydrationMl')} ml" if g("hydrationMl") else None)]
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
        "distanceKm": round(dist / 1000, 2) if dist else None,
        "avgHr": num(a, "averageHR"), "maxHr": num(a, "maxHR"), "calories": num(a, "calories"),
        "aerobicTe": num(a, "aerobicTrainingEffect"), "anaerobicTe": num(a, "anaerobicTrainingEffect"),
        "trainingLoad": round(num(a, "activityTrainingLoad")) if num(a, "activityTrainingLoad") else None,
        "elevationGainM": round(num(a, "elevationGain")) if num(a, "elevationGain") else None,
    }
    if dist and dur and dist > 100:
        if any(k in atype for k in ("run", "walk", "hik")):
            vals["avgPaceMinPerKm"] = round(dur / 60 / (dist / 1000), 2)
        elif any(k in atype for k in ("cycl", "bik")):
            vals["avgSpeedKmh"] = round(dist / 1000 / (dur / 3600), 1)
    # Start/end position as "lat,lon": Garmin's summary first, else the original file.
    for key, glat, glon, fkey in (("startLoc", "startLatitude", "startLongitude", "start_position"),
                                  ("endLoc", "endLatitude", "endLongitude", "end_position")):
        lat, lon = num(a, glat), num(a, glon)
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


SETS_CSV_HINT = ("Exercises as detected by the watch. To use your corrections, attach the file from Garmin "
                 "Connect's “Download Splits to CSV” to this note (and link it in your Notes).")


def _weight_cell(s: dict) -> str:
    if s.get("bodyweight"):
        return "Bodyweight"
    return f"{s['weight_kg']:.1f} kg" if s.get("weight_kg") else ""  # lb entries make long decimals


def activity_doc(a: dict, lbl: dict[str, str], fit: dict | None, fit_error: str | None,
                 info: str | None = None, edited_sets: list[dict] | None = None,
                 edited_file: str | None = None) -> Doc:
    g = lbl.get
    doc = Doc().p(GENERATED_BY, italic=True)
    if a.get("activityId") is not None:
        doc.link(GARMIN_ACTIVITY_URL.format(id=a["activityId"]), "Open in Garmin Connect")
    dist = num(a, "distance")
    pace = None
    if g("avgPaceMinPerKm"):
        pace = _pace(num(a, "duration"), dist, 1000.0) + " /km"
    elif g("avgSpeedKmh"):
        pace = f"{g('avgSpeedKmh')} km/h"
    summary = [
        ("Type", g("activityType", "").replace("_", " ").title()),
        ("Start", f"{g('startDate')} {g('startTime')}" if g("startTime") else None),
        ("Duration", fmt_duration(num(a, "duration"))),
        ("Moving time", fmt_duration(num(a, "movingDuration"))),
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
        if fit.get("sets") and not edited_sets:
            doc.h(2, "Sets").p(SETS_CSV_HINT, italic=True).table(["Set", "Exercise", "Reps", "Weight", "Time"], [[
                s["n"], s.get("exercise", "").title(), s.get("reps") or "", _weight_cell(s),
                fmt_duration(s.get("seconds"))] for s in fit["sets"]])
    elif fit_error:
        doc.p(f"The original file could not be analysed: {fit_error}", italic=True)
    elif info:
        doc.p(info, italic=True)
    if edited_sets:
        doc.h(2, "Sets").p(f"As corrected in Garmin Connect (from {edited_file}).", italic=True).table(
            ["Set", "Exercise", "Reps", "Weight", "Time", "Rest"], [[
                s["n"], s.get("exercise") or "", s.get("reps") or "", _weight_cell(s),
                fmt_duration(s.get("seconds")), fmt_duration(s.get("rest_seconds"))] for s in edited_sets])
    return doc
