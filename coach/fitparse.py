"""Summarise an activity's original file: FIT via Garmin's official FIT SDK, TCX and GPX via the
standard library. Other formats are kept as attachments but not analysed.

Produces coaching-relevant aggregates (laps, splits, zones, decoupling, sets) plus start/end
positions; the full track stays in the attached original file.
"""

from __future__ import annotations

import io
import math
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from typing import Any

from garmin_fit_sdk import Decoder, Stream

PARSER_VERSION = "4"  # 2: TCX; 3: GPX, start/end positions; 4: zones only when the file has them
MILE = 1609.344


MIMES = {"fit": "application/vnd.ant.fit", "tcx": "application/vnd.garmin.tcx+xml",
         "gpx": "application/gpx+xml", "other": "application/octet-stream"}
ANALYSABLE = ("fit", "tcx", "gpx")
SEMICIRCLE = 180 / 2 ** 31


def sniff(name: str, data: bytes) -> str:
    """'fit' | 'tcx' | 'gpx' | 'other', by content first, then extension."""
    if len(data) >= 12 and data[8:12] == b".FIT":
        return "fit"
    head = data[:4096].lower()
    if b"trainingcenterdatabase" in head:
        return "tcx"
    if b"<gpx" in head:
        return "gpx"
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    return ext if ext in MIMES else "other"


def extract_original(blob: bytes, activity_id: str) -> tuple[str, bytes, str]:
    """Garmin's download endpoint returns a ZIP holding the originally uploaded file (FIT for watch
    recordings; TCX/GPX/... for imports). Returns (filename, bytes, kind)."""
    if blob[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            # Prefer a file we can analyse if the ZIP holds several.
            names.sort(key=lambda n: (sniff(n, b"") not in ANALYSABLE, n))
            if not names:
                raise ValueError("empty activity archive")
            name, data = names[0].rsplit("/", 1)[-1], zf.read(names[0])
    else:
        name, data = f"{activity_id}", blob
    kind = sniff(name, data)
    if "." not in name:
        name = f"{name}.{kind if kind != 'other' else 'bin'}"
    return name, data, kind


def decode(fit: bytes) -> dict[str, list[dict]]:
    stream = Stream.from_byte_array(bytearray(fit))
    decoder = Decoder(stream)
    if not decoder.is_fit():
        raise ValueError("not a FIT file")
    messages, errors = decoder.read()
    if errors and not messages:
        raise ValueError(f"FIT decode failed: {errors[0]}")
    return messages


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _cat(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        value = next((v for v in value if v not in (None, "unknown")), value[0] if value else None)
    return str(value or "exercise").replace("_", " ")


def _splits(records: list[dict], unit_m: float) -> list[dict]:
    pts = [(r["timestamp"], r["distance"], r.get("heart_rate"), r.get("enhanced_altitude", r.get("altitude")))
           for r in records if isinstance(r.get("timestamp"), datetime) and _num(r.get("distance")) is not None]
    if len(pts) < 2:
        return []
    out, start, hrs = [], pts[0], []
    target = unit_m
    for p in pts[1:]:
        if p[2]:
            hrs.append(p[2])
        if p[1] >= target or p is pts[-1]:
            dist = p[1] - start[1]
            if dist < unit_m * 0.2 and out:  # tiny remainder: skip
                break
            secs = (p[0] - start[0]).total_seconds()
            elev = (p[3] - start[3]) if _num(p[3]) is not None and _num(start[3]) is not None else None
            out.append({"n": len(out) + 1, "distance_m": round(dist, 1), "seconds": round(secs),
                        "avg_hr": round(sum(hrs) / len(hrs)) if hrs else None,
                        "elev_change_m": round(elev, 1) if elev is not None else None})
            start, hrs, target = p, [], target + unit_m
    return out


def _decoupling(records: list[dict]) -> float | None:
    """Pa:HR decoupling: % drop in speed/HR from the first to the second half (moving time)."""
    pts = [(r["timestamp"], _num(r.get("enhanced_speed", r.get("speed"))), _num(r.get("heart_rate")))
           for r in records if isinstance(r.get("timestamp"), datetime)]
    pts = [p for p in pts if p[1] and p[2] and p[1] > 0.5]
    if len(pts) < 60 or (pts[-1][0] - pts[0][0]).total_seconds() < 20 * 60:
        return None
    half = len(pts) // 2

    def ef(seg):
        return (sum(p[1] for p in seg) / len(seg)) / (sum(p[2] for p in seg) / len(seg))
    first, second = ef(pts[:half]), ef(pts[half:])
    return round((first - second) / first * 100, 1)


def summarise(fit: bytes, unit_m: float = MILE) -> dict:
    msgs = decode(fit)
    session = (msgs.get("session_mesgs") or [{}])[0]
    records = msgs.get("record_mesgs") or []
    out: dict[str, Any] = {"parser_version": PARSER_VERSION}

    out["session"] = {k: v for k, v in {
        "sport": session.get("sport"), "sub_sport": session.get("sub_sport"),
        "distance_m": _num(session.get("total_distance")),
        "timer_s": _num(session.get("total_timer_time")), "elapsed_s": _num(session.get("total_elapsed_time")),
        "avg_hr": _num(session.get("avg_heart_rate")), "max_hr": _num(session.get("max_heart_rate")),
        "ascent_m": _num(session.get("total_ascent")), "descent_m": _num(session.get("total_descent")),
        "calories": _num(session.get("total_calories")),
        "avg_cadence": _num(session.get("avg_running_cadence", session.get("avg_cadence"))),
        "avg_power": _num(session.get("avg_power")), "normalized_power": _num(session.get("normalized_power")),
        "training_effect": _num(session.get("total_training_effect")),
    }.items() if v is not None}

    out["laps"] = [{k: v for k, v in {
        "n": i + 1, "distance_m": _num(l.get("total_distance")), "seconds": _num(l.get("total_timer_time")),
        "avg_hr": _num(l.get("avg_heart_rate")), "max_hr": _num(l.get("max_heart_rate")),
        "ascent_m": _num(l.get("total_ascent")), "avg_power": _num(l.get("avg_power")),
        "intensity": l.get("intensity"),
    }.items() if v is not None} for i, l in enumerate(msgs.get("lap_mesgs") or [])]

    out["splits"] = _splits(records, unit_m)
    out.update(_endpoints([{"lat": r["position_lat"] * SEMICIRCLE, "lon": r["position_long"] * SEMICIRCLE}
                           for r in records if _num(r.get("position_lat")) is not None
                           and _num(r.get("position_long")) is not None]))

    tiz = next((z for z in msgs.get("time_in_zone_mesgs") or [] if z.get("reference_mesg") == "session"), None)
    if tiz and tiz.get("time_in_hr_zone"):
        secs = [round(s or 0) for s in tiz["time_in_hr_zone"]]
        bounds = tiz.get("hr_zone_high_boundary") or []
        out["hr_zones"] = [{"zone": i, "seconds": s, "upper_bpm": bounds[i] if i < len(bounds) else None}
                           for i, s in enumerate(secs)]

    dec = _decoupling(records)
    if dec is not None:
        out["hr_decoupling_pct"] = dec

    sets = [s for s in msgs.get("set_mesgs") or [] if s.get("set_type") == "active"]
    if sets:
        out["sets"] = [{k: v for k, v in {
            "n": i + 1, "exercise": _cat(s.get("category")), "reps": s.get("repetitions"),
            "weight_kg": _num(s.get("weight")), "seconds": _num(s.get("duration")),
        }.items() if v is not None} for i, s in enumerate(sets)]
    return out


def _t(el, path: str) -> str | None:
    found = el.find(path)
    return found.text.strip() if found is not None and found.text else None


def _f(el, path: str) -> float | None:
    v = _t(el, path)
    try:
        return float(v) if v is not None else None
    except ValueError:
        return None


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def summarise_tcx(data: bytes, unit_m: float = MILE) -> dict:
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
    out["splits"] = _splits([r for r in records if r.get("distance") is not None], unit_m)
    dec = _decoupling(records)
    if dec is not None:
        out["hr_decoupling_pct"] = dec
    out.update(_endpoints(records))
    return out


def _endpoints(records: list[dict]) -> dict:
    """First/last known position as {"start_position": [lat, lon], "end_position": [lat, lon]}."""
    pos = [(r["lat"], r["lon"]) for r in records if r.get("lat") is not None and r.get("lon") is not None]
    if not pos:
        return {}
    return {"start_position": [round(pos[0][0], 6), round(pos[0][1], 6)],
            "end_position": [round(pos[-1][0], 6), round(pos[-1][1], 6)]}


def _haversine(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(math.sqrt(h))


def summarise_gpx(data: bytes, unit_m: float = MILE) -> dict:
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
    out["splits"] = _splits(timed, unit_m)
    dec = _decoupling(timed)
    if dec is not None:
        out["hr_decoupling_pct"] = dec
    out.update(_endpoints(records))
    return out


def analyse(data: bytes, kind: str, unit_m: float = MILE) -> dict | None:
    """Summary for FIT/TCX/GPX (None for formats we don't analyse). HR zones are only reported when
    the file itself carries time-in-zone data (FIT from a Garmin watch)."""
    if kind == "fit":
        return {**summarise(data, unit_m), "source_format": "fit"}
    if kind == "tcx":
        return summarise_tcx(data, unit_m)
    if kind == "gpx":
        return summarise_gpx(data, unit_m)
    return None
