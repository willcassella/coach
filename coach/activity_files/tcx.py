"""TCX files (Garmin Training Center XML), parsed with the standard library."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from .common import SPLIT_M, _decoupling, _endpoints, _f, _splits, _t, _when
from .version import PARSER_VERSION

def summarise_tcx(data: bytes) -> dict:
    root = ET.fromstring(data)
    act = root.find(".//{*}Activity")
    if act is None:
        raise ValueError("TCX file has no Activity")
    laps, records = [], []
    for i, lap in enumerate(act.findall("{*}Lap")):
        laps.append({k: v for k, v in {
            "n": i + 1, "distance_m": _f(lap, "{*}DistanceMeters"), "seconds": _f(lap, "{*}TotalTimeSeconds"),
            "avg_hr": _f(lap, "{*}AverageHeartRateBpm/{*}Value"), "max_hr": _f(lap, "{*}MaximumHeartRateBpm/{*}Value"),
            "calories": _f(lap, "{*}Calories"),
        }.items() if v is not None})
        for tp in lap.findall(".//{*}Trackpoint"):
            ts = _when(_t(tp, "{*}Time"))
            if ts is None:
                continue
            records.append({"timestamp": ts, "distance": _f(tp, "{*}DistanceMeters"),
                            "heart_rate": _f(tp, "{*}HeartRateBpm/{*}Value"),
                            "enhanced_altitude": _f(tp, "{*}AltitudeMeters"),
                            "lat": _f(tp, "{*}Position/{*}LatitudeDegrees"),
                            "lon": _f(tp, "{*}Position/{*}LongitudeDegrees")})
    # Speeds from distance/time deltas (TCX rarely stores speed), for HR-decoupling.
    prev = None
    for r in records:
        if prev and r["distance"] is not None and prev["distance"] is not None:
            dt = (r["timestamp"] - prev["timestamp"]).total_seconds()
            if dt > 0:
                r["enhanced_speed"] = (r["distance"] - prev["distance"]) / dt
        prev = r
    hrs = [r["heart_rate"] for r in records if r.get("heart_rate")]
    timer = sum(l.get("seconds", 0) for l in laps) or None
    dist = sum(l.get("distance_m", 0) for l in laps) or (records[-1]["distance"] if records and records[-1].get("distance") else None)
    out: dict[str, Any] = {"parser_version": PARSER_VERSION, "source_format": "tcx"}
    out["session"] = {k: v for k, v in {
        "sport": (act.get("Sport") or "").lower() or None, "distance_m": dist, "timer_s": timer,
        "avg_hr": round(sum(hrs) / len(hrs)) if hrs else None, "max_hr": max(hrs) if hrs else None,
        "calories": sum(l.get("calories", 0) for l in laps) or None,
    }.items() if v is not None}
    out["laps"] = laps
    out["splits"] = _splits([r for r in records if r.get("distance") is not None], SPLIT_M)
    dec = _decoupling(records)
    if dec is not None:
        out["hr_decoupling_pct"] = dec
    out.update(_endpoints(records))
    return out
