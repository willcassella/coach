"""FIT files, decoded with Garmin's official FIT SDK."""

from __future__ import annotations

from typing import Any

from garmin_fit_sdk import Decoder, Stream

from .common import SPLIT_M, SEMICIRCLE, _decoupling, _endpoints, _num, _splits
from .version import PARSER_VERSION

def decode(fit: bytes) -> dict[str, list[dict]]:
    stream = Stream.from_byte_array(bytearray(fit))
    decoder = Decoder(stream)
    if not decoder.is_fit():
        raise ValueError("not a FIT file")
    messages, errors = decoder.read()
    if errors and not messages:
        raise ValueError(f"FIT decode failed: {errors[0]}")
    return messages


def _cat(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        value = next((v for v in value if v not in (None, "unknown")), value[0] if value else None)
    return str(value or "exercise").replace("_", " ")


def summarise(fit: bytes) -> dict:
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

    out["splits"] = _splits(records, SPLIT_M)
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
