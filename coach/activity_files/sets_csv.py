"""Garmin Connect's "Download Splits to CSV" export for strength (and other set-based) activities.

Garmin's watch guesses each set's exercise; corrections made afterwards in Garmin Connect aren't
in the FIT file or available through the Personal API, but this CSV (built by the website) has them.
Columns: "Set","Exercise Name","Time","Rest","Reps","Weight","Volume". Weights are "88.5 kg" or
"195 lbs" (converted to kg), "Bodyweight", or "--" for none.
"""

from __future__ import annotations

import csv
import io
import re

REQUIRED = ("Set", "Exercise Name", "Reps", "Weight")
LB_TO_KG = 0.45359237


def _seconds(text: str) -> float | None:
    """'0:35.4' / '1:02:03.4' -> seconds."""
    parts = text.strip().split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    total = 0.0
    for n in nums:
        total = total * 60 + n
    return round(total, 1)


def _weight(text: str) -> tuple[float | None, bool]:
    """-> (kg, bodyweight)."""
    t = text.strip().lower()
    if t == "bodyweight":
        return None, True
    m = re.fullmatch(r"([\d.,]+)\s*(kg|kgs|lb|lbs)", t)
    if not m:
        return None, False
    value = float(m.group(1).replace(",", ""))
    return round(value * LB_TO_KG if m.group(2).startswith("lb") else value, 2), False


def _int(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None


def parse_sets_csv(data: bytes) -> list[dict] | None:
    """Sets as [{"n", "exercise", "reps", "weight_kg", "bodyweight", "seconds", "rest_seconds"}],
    or None if this isn't Garmin's sets CSV."""
    text = data.decode("utf-8-sig", "replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or any(col not in rows[0] for col in REQUIRED):
        return None
    sets = []
    for row in rows:
        n = _int(row.get("Set") or "")
        if n is None:  # summary or blank rows
            continue
        kg, bodyweight = _weight(row.get("Weight") or "")
        s = {"n": n, "exercise": (row.get("Exercise Name") or "").strip() or None,
             "reps": _int(row.get("Reps") or ""), "weight_kg": kg, "bodyweight": bodyweight or None,
             "seconds": _seconds(row.get("Time") or ""), "rest_seconds": _seconds(row.get("Rest") or "")}
        sets.append({k: v for k, v in s.items() if v is not None})
    return sets or None
