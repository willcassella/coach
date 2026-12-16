"""Summarise a FIT activity file with Garmin's official FIT SDK.

Produces coaching-relevant aggregates only. GPS coordinates are deliberately never read
into the output (the original .FIT attachment still contains them).
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime
from typing import Any

from garmin_fit_sdk import Decoder, Stream

PARSER_VERSION = "1"
MILE = 1609.344


def extract_fit(blob: bytes) -> tuple[str, bytes]:
    """Garmin's download endpoint returns a ZIP holding the original file; accept a bare FIT too."""
    if blob[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".fit")] or zf.namelist()
            return names[0].rsplit("/", 1)[-1], zf.read(names[0])
    return "activity.fit", blob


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
