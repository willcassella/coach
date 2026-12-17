"""GPX files: distance is computed from the track coordinates."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any

from .common import SPLIT_M, _decoupling, _endpoints, _f, _haversine, _splits, _t, _when
from .version import PARSER_VERSION

def summarise_gpx(data: bytes) -> dict:
    """GPX holds positions and times (plus elevation, and HR/cadence in Garmin's extension);
    distance is computed from the coordinates."""
    root = ET.fromstring(data)
    records: list[dict] = []
    for pt in root.findall(".//{*}trkpt"):
        try:
            lat, lon = float(pt.get("lat")), float(pt.get("lon"))
        except (TypeError, ValueError):
            continue
        hr = next((e.text for e in pt.iter() if e.tag.rsplit("}", 1)[-1] == "hr" and e.text), None)
        records.append({"timestamp": _when(_t(pt, "{*}time")), "lat": lat, "lon": lon,
                        "enhanced_altitude": _f(pt, "{*}ele"), "heart_rate": float(hr) if hr else None})
    dist = 0.0
    for prev, r in zip([None, *records], records):
        if prev is not None:
            step = _haversine((prev["lat"], prev["lon"]), (r["lat"], r["lon"]))
            dist += step
            if prev["timestamp"] and r["timestamp"]:
                dt = (r["timestamp"] - prev["timestamp"]).total_seconds()
                if dt > 0:
                    r["enhanced_speed"] = step / dt
        r["distance"] = dist
    timed = [r for r in records if isinstance(r.get("timestamp"), datetime)]
    hrs = [r["heart_rate"] for r in records if r.get("heart_rate")]
    elev = [r["enhanced_altitude"] for r in records if r.get("enhanced_altitude") is not None]
    ascent = sum(max(0.0, b - a) for a, b in zip(elev, elev[1:])) if elev else None
    out: dict[str, Any] = {"parser_version": PARSER_VERSION, "source_format": "gpx"}
    out["session"] = {k: v for k, v in {
        "distance_m": round(dist, 1) if records else None,
        "elapsed_s": (timed[-1]["timestamp"] - timed[0]["timestamp"]).total_seconds() if len(timed) > 1 else None,
        "avg_hr": round(sum(hrs) / len(hrs)) if hrs else None, "max_hr": max(hrs) if hrs else None,
        "ascent_m": round(ascent, 1) if ascent is not None else None,
    }.items() if v is not None}
    out["laps"] = []
    out["splits"] = _splits(timed, SPLIT_M)
    dec = _decoupling(timed)
    if dec is not None:
        out["hr_decoupling_pct"] = dec
    out.update(_endpoints(records))
    return out
