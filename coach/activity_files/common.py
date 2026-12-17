"""Helpers shared by the FIT, TCX and GPX analysers."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

SPLIT_M = 1000.0  # splits are per kilometre


SEMICIRCLE = 180 / 2 ** 31


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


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
