"""Defensive field extraction. Garmin omits and nulls fields freely, and some payloads nest
values differently between endpoints, so we look keys up breadth-first."""

from __future__ import annotations

from collections import deque
from typing import Any, Iterable


def first_key(obj: Any, keys: Iterable[str], max_depth: int = 4) -> Any:
    """Return the first non-null value for any of `keys`, searching nested dicts breadth-first.
    Keys earlier in the list win at the same depth."""
    keys = tuple(keys)
    queue: deque[tuple[Any, int]] = deque([(obj, 0)])
    while queue:
        cur, depth = queue.popleft()
        if isinstance(cur, dict):
            for k in keys:
                if cur.get(k) is not None:
                    return cur[k]
            if depth < max_depth:
                queue.extend((v, depth + 1) for v in cur.values() if isinstance(v, dict))
    return None


def num(obj: Any, *keys: str) -> float | None:
    val = first_key(obj, keys)
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict):  # e.g. sleepScores.overall = {"value": 82}
        inner = val.get("value")
        return float(inner) if isinstance(inner, (int, float)) else None
    return None


def weight_kg(item: dict) -> float | None:
    """Garmin reports weight in grams in most payloads."""
    latest = item.get("latestWeight") if isinstance(item.get("latestWeight"), dict) else item
    w = num(latest, "weight")
    if w is None:
        return None
    return round(w / 1000, 2) if w > 500 else round(w, 2)


def body_fat(item: dict) -> float | None:
    latest = item.get("latestWeight") if isinstance(item.get("latestWeight"), dict) else item
    return num(latest, "bodyFat")
