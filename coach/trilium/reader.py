"""Read-only access to the fitness data the sync keeps in Trilium, for the coach's MCP tools.

Day notes carry daily metrics as labels (#fitSteps, #garminSleepScore, ...), activity notes carry
per-activity labels plus attachments named by labels: Garmin's summary (#garminSummaryFile), the
sync's analysis of the activity file (#fitAnalysisFile) and corrected sets (#fitSplitsFile). Values are returned under their short internal names (steps, sleepScore, distanceKm, ...).
"""

from __future__ import annotations

import csv
import io
import json
import statistics
from datetime import date, timedelta
from typing import Any

from ..extract import chunks
from .client import Trilium, TriliumError, labels as note_labels
from .content import GARMIN_ACTIVITY_URL, utc_offset
from .labels import (ACTIVITY_FILE, ACTIVITY_LABELS, ACTIVITY_TYPES, ANALYSIS_FILE, DAY_LABELS, NAME, RENDER_STAMP,
                     SPLITS_FILE, SUMMARY_FILE, SUMMARY_HASH, tname)
from .profile import html_to_text
from .render import NOTES_HEADING, Format

DAY_REV = {tname(n): n for n in DAY_LABELS}
ACT_REV = {tname(n): n for n in (*ACTIVITY_LABELS, ACTIVITY_TYPES)}
# Sync bookkeeping (file IDs, hashes, stamp): not shown to the model.
BOOKKEEPING = {tname(n) for n in (SUMMARY_FILE, SUMMARY_HASH, ACTIVITY_FILE, ANALYSIS_FILE, SPLITS_FILE,
                                  NAME, RENDER_STAMP)}
HIDDEN = {"geolocation", "summaryTitle", "calendar:title", "day", "activityId"}


def _val(v: str) -> Any:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return int(f) if f.is_integer() and "." not in v else f


def _mean(vals: list) -> float | None:
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(statistics.fmean(vals), 2) if vals else None


def _range(start: str | None, end: str | None, default_days: int) -> tuple[date, date]:
    e = date.fromisoformat(end) if end else date.today()
    s = date.fromisoformat(start) if start else e - timedelta(days=default_days - 1)
    return s, e


class FitData:
    def __init__(self, tri: Trilium):
        self.tri = tri  # read-only client rooted at the Activities note

    # ------------------------------------------------------------------ raw access
    def _search_range(self, query: str, label: str, start: date, end: date) -> list[dict]:
        """`query` AND label within [start, end], searched in month-sized windows."""
        seen: dict[str, dict] = {}
        for ws, we in chunks(start, end, 31):
            cond = f'#{label} >= "{ws.isoformat()}" and #{label} <= "{we.isoformat()}"'
            q = f"{query} and {cond}" if query else cond
            for n in self.tri.search(q):
                seen[n["noteId"]] = n
        return list(seen.values())

    def day_row(self, note: dict) -> dict:
        lb = {DAY_REV[k]: _val(v["value"]) for k, v in note_labels(note).items() if k in DAY_REV}
        return {"date": lb.get("day"), **{k: v for k, v in sorted(lb.items()) if k not in HIDDEN}}

    def activity_row(self, note: dict) -> dict:
        lb = {ACT_REV[k]: _val(v["value"]) for k, v in note_labels(note).items() if k in ACT_REV}
        aid = lb.get("activityId")
        row = {"id": str(aid) if aid is not None else None, "title": note.get("title"),
               **{k: v for k, v in lb.items() if k not in HIDDEN}}
        if aid is not None:
            row["garmin_url"] = GARMIN_ACTIVITY_URL.format(id=aid)
        return row

    def day_rows(self, start: date, end: date) -> list[dict]:
        rows = [self.day_row(n) for n in self._search_range("", tname("day"), start, end)]
        return sorted((r for r in rows if r.get("date")), key=lambda r: r["date"])

    def activity_rows(self, start: date, end: date) -> list[dict]:
        rows = [self.activity_row(n) for n in self._search_range(f"#{tname('activityId')}", "startDate", start, end)]
        return sorted(rows, key=lambda r: (str(r.get("startDate")), str(r.get("startTime"))))

    def _one(self, label: str, value: str) -> dict | None:
        hits = [n for n in self.tri.search(f'#{label}="{value}"')
                if note_labels(n).get(label, {}).get("value") == value]
        return hits[0] if hits else None

    def user_notes(self, note: dict) -> str | None:
        """Text of the note's Notes section (what the user wrote), without the heading."""
        content = self.tri.content(note["noteId"])
        fmt = Format(note.get("type", "text"), note.get("mime"))
        idx = fmt.find_user_section(content)
        if idx is None:
            return None
        section = content[idx:]
        text = section if fmt.markdown else html_to_text(section)
        lines = [l for l in text.strip().splitlines() if l.strip().lstrip("#").strip() != NOTES_HEADING]
        return "\n".join(lines).strip() or None

    def latest_day(self) -> str | None:
        recent = self._search_range("", tname("day"), date.today() - timedelta(days=60), date.today())
        return max((note_labels(n)[tname("day")]["value"] for n in recent), default=None)

    # ------------------------------------------------------------------ tools
    def daily_metrics(self, start: str | None, end: str | None) -> dict:
        s, e = _range(start, end, 14)
        if (e - s).days > 120:
            raise ValueError("Range too long - ask for 120 days or fewer, or use get_weekly_training.")
        return {"start": s.isoformat(), "end": e.isoformat(), "days": self.day_rows(s, e),
                "notes": "Days without any recorded data have no note and are omitted. All values are metric "
                         "(kg, km, ml); hrvLastNight is in ms; intensityMinutes counts vigorous minutes double; "
                         "sleep values are hours."}

    def day_detail(self, day: str) -> dict:
        note = self._one(tname("day"), day)
        if note is None:
            return {"date": day, "message": "No day note - nothing was recorded that day."}
        acts = [self.activity_row(c) for c in self.tri.children(note["noteId"])
                if note_labels(c).get(tname("activityId"))]
        return {**self.day_row(note), "user_notes": self.user_notes(note), "activities": acts}

    def activities(self, start: str | None, end: str | None, activity_type: str | None, limit: int) -> dict:
        s, e = _range(start, end, 30)
        rows = self.activity_rows(s, e)
        if activity_type:
            want = activity_type.strip().lower().replace(" ", "_")
            rows = [r for r in rows if any(want in t for t in str(r.get("activityTypes", "")).split(","))]
        rows.reverse()
        return {"start": s.isoformat(), "end": e.isoformat(), "count": len(rows),
                "activities": rows[: max(1, min(limit, 300))]}

    def activity_detail(self, activity_id: str) -> dict:
        note = self._one(tname("activityId"), str(activity_id))
        if note is None:
            return {"id": activity_id, "message": "No such activity in Trilium."}
        out = self.activity_row(note)
        lb = note_labels(note)

        def file(label: str) -> bytes | None:
            """An attachment named by a file label, if it's there."""
            fid = lb.get(tname(label), {}).get("value")
            try:
                return self.tri.attachment_content(fid) if fid else None
            except TriliumError:
                return None

        summary = json.loads(file(SUMMARY_FILE) or b"{}")
        analysis = json.loads(file(ANALYSIS_FILE) or b"{}") or {}
        for k in ("laps", "splits", "hr_zones", "sets", "session", "source_format"):
            if analysis.get(k):
                out[k] = analysis[k]
        if summary.get("description"):
            out["description"] = summary["description"]
        if utc_offset(summary):
            out["utc_offset"] = utc_offset(summary)  # startDate/startTime are local time there
        # Sets the user corrected in Garmin Connect: Garmin's CSV export (#fitSplitsFile), verbatim.
        corrected = file(SPLITS_FILE)
        if corrected:
            rows = list(csv.DictReader(io.StringIO(corrected.decode("utf-8-sig", "replace"))))
            out["sets"] = [r for r in rows if any((v or "").strip() for v in r.values())]
            out["sets_source"] = ("corrected by the user in Garmin Connect (accurate). Verbatim from Garmin's CSV "
                                  "export: values are text as Garmin wrote them, weights in the units shown "
                                  "(e.g. '88.5 kg' or '195 lbs')")
        elif out.get("sets"):
            out["sets_source"] = "detected automatically by the watch (exercise names may be wrong)"
        out["user_notes"] = self.user_notes(note)
        out["units"] = ("all metric: splits are per km; distance_m in metres, seconds, weight_kg "
                        "(except corrected sets, which are verbatim - see sets_source)")
        return out

    def weekly_training(self, weeks: int) -> dict:
        weeks = max(1, min(weeks, 104))
        today = date.today()
        first = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
        buckets = {(first + timedelta(weeks=i)).isoformat(): {
            "week_of": (first + timedelta(weeks=i)).isoformat(), "sessions": 0, "minutes": 0.0, "km": 0.0,
            "training_load": 0.0, "by_type": {}, "_days": []} for i in range(weeks)}

        def week(d: str) -> dict | None:
            dd = date.fromisoformat(d)
            return buckets.get((dd - timedelta(days=dd.weekday())).isoformat())

        for a in self.activity_rows(first, today):
            b = week(str(a.get("startDate")))
            if not b:
                continue
            b["sessions"] += 1
            b["minutes"] += a.get("durationMin") or 0
            b["km"] += a.get("distanceKm") or 0
            b["training_load"] += a.get("trainingLoad") or 0
            t = b["by_type"].setdefault(str(a.get("activityTypes") or "other").split(",")[0],
                                        {"sessions": 0, "minutes": 0.0, "km": 0.0})
            t["sessions"] += 1
            t["minutes"] = round(t["minutes"] + (a.get("durationMin") or 0), 1)
            t["km"] = round(t["km"] + (a.get("distanceKm") or 0), 2)
        for r in self.day_rows(first, today):
            b = week(r["date"])
            if b:
                b["_days"].append(r)
        for b in buckets.values():
            ds = b.pop("_days")
            b.update(minutes=round(b["minutes"], 1), km=round(b["km"], 2),
                     training_load=round(b["training_load"]), avg_steps=_mean([d.get("steps") for d in ds]),
                     avg_resting_hr=_mean([d.get("restingHr") for d in ds]),
                     avg_sleep_hours=_mean([d.get("sleepHours") for d in ds]),
                     avg_hrv_ms=_mean([d.get("hrvLastNight") for d in ds]))
        return {"weeks": list(buckets.values()), "note": "Weeks start Monday; the current week is partial."}

    def weight_trend(self, days: int) -> dict:
        s, e = _range(None, None, max(7, min(days, 730)))
        pts = [(date.fromisoformat(r["date"]), r["weightKg"]) for r in self.day_rows(s, e)
               if isinstance(r.get("weightKg"), (int, float))]
        if not pts:
            return {"start": s.isoformat(), "end": e.isoformat(), "message": "No weigh-ins in this range."}
        series = []
        for i, (d, w) in enumerate(pts):
            window = [v for dd, v in pts[: i + 1] if (d - dd).days < 7]
            series.append({"date": d.isoformat(), "kg": w,
                           "avg7_kg": round(statistics.fmean(window), 2)})
        last28 = [(d, w) for d, w in pts if (pts[-1][0] - d).days < 28]
        slope = None
        if len(last28) >= 4:
            xs = [(d - last28[0][0]).days for d, _ in last28]
            ys = [w for _, w in last28]
            mx, my = statistics.fmean(xs), statistics.fmean(ys)
            den = sum((x - mx) ** 2 for x in xs)
            if den:
                slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * 7
        return {"start": s.isoformat(), "end": e.isoformat(), "weigh_ins": len(pts),
                "latest_kg": pts[-1][1],
                "change_kg_over_range": round(pts[-1][1] - pts[0][1], 2),
                "trend_last_28d_kg_per_week": round(slope, 2) if slope is not None else None,
                "series": series[-120:]}

    def recovery_status(self) -> dict:
        today = date.today()
        recent = self.day_rows(today - timedelta(days=6), today)
        base = self.day_rows(today - timedelta(days=34), today - timedelta(days=7))
        metrics = {}
        for key in ("restingHr", "hrvLastNight", "sleepHours", "sleepScore", "stressAvg", "bodyBatteryCharged"):
            r, b = _mean([x.get(key) for x in recent]), _mean([x.get(key) for x in base])
            if r is not None or b is not None:
                metrics[key] = {"last_7d": r, "baseline_28d": b,
                                "diff": round(r - b, 2) if r is not None and b is not None else None}
        status = next((x.get("hrvStatus") for x in reversed(recent) if x.get("hrvStatus")), None)
        return {"as_of": today.isoformat(), "metrics": metrics, "latest_hrv_status": status,
                "interpretation_hint": "Resting HR well above baseline, HRV below baseline and short sleep together "
                                       "suggest accumulated fatigue, illness or stress."}

    def overview(self) -> dict:
        today = date.today()
        week = self.day_rows(today - timedelta(days=6), today)
        wt = self.weight_trend(60)
        return {
            "as_of": today.isoformat(),
            "last_7_days": {
                "avg_steps": _mean([r.get("steps") for r in week]),
                "avg_active_kcal": _mean([r.get("activeKcal") for r in week]),
                "avg_total_kcal": _mean([r.get("totalKcal") for r in week]),
                "avg_sleep_hours": _mean([r.get("sleepHours") for r in week]),
                "avg_resting_hr": _mean([r.get("restingHr") for r in week]),
                "avg_hrv_ms": _mean([r.get("hrvLastNight") for r in week]),
                "intensity_minutes_total": sum(r.get("intensityMinutes") or 0 for r in week),
                "activities": list(reversed(self.activity_rows(today - timedelta(days=6), today))),
            },
            "weight": {k: wt.get(k) for k in ("latest_kg", "trend_last_28d_kg_per_week", "weigh_ins") if k in wt},
            "recovery": self.recovery_status()["metrics"],
            "data_through": self.latest_day(),
        }

    def search(self, query: str, limit: int) -> dict:
        limit = max(1, min(limit, 100))
        hits = self.tri.search(query, limit=limit + 1, sample=True)
        rows = []
        for n in hits[:limit]:
            lb = note_labels(n)
            rows.append({"note_id": n["noteId"], "title": n.get("title"),
                         "labels": {k: v["value"] for k, v in lb.items()
                                    if (k.startswith(("fit", "garmin")) or k in ("startDate", "startTime"))
                                    and k not in BOOKKEEPING}})
        return {"query": query, "results": rows, "truncated": len(hits) > limit}

    def data_status(self) -> dict:
        today = date.today()
        return {"newest_day_note": self.latest_day(),
                "day_notes_last_30_days": len(self.day_rows(today - timedelta(days=29), today)),
                "activities_last_30_days": len(self.activity_rows(today - timedelta(days=29), today))}
