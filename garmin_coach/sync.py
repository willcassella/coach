"""Pull data from the Garmin Personal API into SQLite.

First run backfills GARMIN_BACKFILL_DAYS of history. Later runs re-fetch the last
GARMIN_RESYNC_DAYS (Garmin revises recent days as the watch syncs) plus anything missed.
Endpoint paths and range limits follow Garmin's Personal API Swagger spec.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterator

from . import db
from .api import GarminApiError, GarminPersonalApi
from .config import Settings
from .extract import first_key

log = logging.getLogger(__name__)


def _chunks(start: date, end: date, size: int) -> Iterator[tuple[date, date]]:
    cur = start
    while cur <= end:
        stop = min(end, cur + timedelta(days=size - 1))
        yield cur, stop
        cur = stop + timedelta(days=1)


def _days(start: date, end: date) -> Iterator[date]:
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(days=1)


def _as_list(payload: Any, *keys: str) -> list:
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in keys:
            if isinstance(payload.get(k), list):
                return payload[k]
    return []


def _date_of(item: dict, keys: tuple[str, ...]) -> str | None:
    val = first_key(item, keys)
    if isinstance(val, str) and len(val) >= 10:
        return val[:10]
    return None


class Syncer:
    def __init__(self, api: GarminPersonalApi, conn: sqlite3.Connection):
        self.api = api
        self.conn = conn
        self.counts: dict[str, int] = {}
        self.errors: list[str] = []

    def _step(self, name: str, fn: Callable[[], int]) -> None:
        try:
            n = fn()
            self.counts[name] = self.counts.get(name, 0) + n
        except GarminApiError as e:
            # One failing endpoint shouldn't stop the rest of the sync.
            log.error("%s: %s", name, e)
            self.errors.append(f"{name}: {e}")

    # ------------------------------------------------------------ per-day endpoints
    def daily_summary(self, d: date) -> int:
        data = self.api.request("/usersummary-service/usersummary/daily", {"calendarDate": d.isoformat()})
        return db.upsert(self.conn, "daily_summary", [(d.isoformat(), d.isoformat(), data)]) if data else 0

    def heart_rate(self, d: date) -> int:
        data = self.api.request("/wellness-service/wellness/dailyHeartRate", {"date": d.isoformat()})
        if not data:
            return 0
        data.pop("heartRateValues", None)  # intraday samples: large and not needed for coaching
        return db.upsert(self.conn, "heart_rate", [(d.isoformat(), d.isoformat(), data)])

    # ------------------------------------------------------------ range endpoints
    def daily_summaries_v2(self, s: date, e: date) -> int:
        data = self.api.request("/usersummary-service/v2/dailysummaries",
                                {"startDate": s.isoformat(), "endDate": e.isoformat()})
        rows = []
        for item in _as_list(data, "data"):
            d = _date_of(item, ("calendarDate", "date", "summaryDate"))
            if d:
                rows.append((d, d, item))
        return db.upsert(self.conn, "daily_summary_v2", rows)

    def sleep(self, s: date, e: date) -> int:
        data = self.api.request("/sleep-service/sleep/dailySleepSummariesByDate",
                                {"startDate": s.isoformat(), "endDate": e.isoformat()})
        rows = []
        for item in _as_list(data, "dailySleepDTOs", "data"):
            d = _date_of(item, ("calendarDate",))
            if d:
                rows.append((d, d, item))
        return db.upsert(self.conn, "sleep", rows)

    def hrv(self, s: date, e: date) -> int:
        data = self.api.request(f"/hrv-service/hrv/daily/{s.isoformat()}/{e.isoformat()}")
        rows = []
        for item in _as_list(data, "hrvSummaries"):
            d = _date_of(item, ("calendarDate",))
            if d:
                rows.append((d, d, item))
        return db.upsert(self.conn, "hrv", rows)

    def body_battery(self, s: date, e: date) -> int:
        data = self.api.request("/wellness-service/wellness/bodyBattery/reports/daily",
                                {"startDate": s.isoformat(), "endDate": e.isoformat()})
        rows = []
        for item in _as_list(data):
            d = _date_of(item, ("date", "calendarDate"))
            if d:
                item.pop("bodyBatteryValuesArray", None)  # intraday samples
                rows.append((d, d, item))
        return db.upsert(self.conn, "body_battery", rows)

    def weight(self, s: date, e: date) -> int:
        data = self.api.request(f"/weight-service/weight/range/{s.isoformat()}/{e.isoformat()}",
                                {"includeAll": "true"})
        rows = []
        for item in _as_list(data, "dailyWeightSummaries"):
            d = _date_of(item, ("summaryDate", "calendarDate", "date"))
            if d:
                rows.append((d, d, item))
        return db.upsert(self.conn, "weight", rows)

    def vo2max(self, s: date, e: date) -> int:
        data = self.api.request(f"/metrics-service/metrics/maxmet/daily/{s.isoformat()}/{e.isoformat()}")
        rows = []
        for item in _as_list(data):
            d = _date_of(item, ("calendarDate",))
            if d:
                rows.append((d, d, item))
        return db.upsert(self.conn, "vo2max", rows)

    def activities(self, s: date, e: date) -> int:
        total, start = 0, 0
        while True:
            page = self.api.request("/activitylist-service/activities/search/activities", {
                "start": start, "limit": 100,
                "startDate": s.isoformat(), "endDate": e.isoformat(),
            })
            items = _as_list(page)
            rows = []
            for item in items:
                aid = item.get("activityId")
                if aid is None:
                    continue
                rows.append((str(aid), _date_of(item, ("startTimeLocal", "startTimeGMT")), item))
            total += db.upsert(self.conn, "activity", rows)
            if len(items) < 100:
                return total
            start += 100

    def profile(self) -> int:
        n = 0
        settings = self.api.request("/userprofile-service/userprofile/settings")
        if settings:
            n += db.upsert(self.conn, "profile", [("settings", None, settings)])
        zones = self.api.request("/biometric-service/heartRateZones/v2")
        if zones:
            n += db.upsert(self.conn, "hr_zones", [("current", None, zones)])
        return n

    # ------------------------------------------------------------ orchestration
    def run(self, start: date, end: date) -> dict:
        t0 = time.time()
        log.info("Syncing %s -> %s", start, end)
        self._step("profile", self.profile)
        self._step("activities", lambda: self.activities(start, end))
        for s, e in _chunks(start, end, 31):  # 31 days = strictest documented range limit
            for name, fn in (("sleep", self.sleep), ("hrv", self.hrv), ("body_battery", self.body_battery)):
                self._step(name, lambda fn=fn, s=s, e=e: fn(s, e))
        for s, e in _chunks(start, end, 90):
            for name, fn in (("weight", self.weight), ("vo2max", self.vo2max),
                             ("daily_summary_v2", self.daily_summaries_v2)):
                self._step(name, lambda fn=fn, s=s, e=e: fn(s, e))
        for d in _days(start, end):
            self._step("daily_summary", lambda d=d: self.daily_summary(d))
            self._step("heart_rate", lambda d=d: self.heart_rate(d))
            # Record progress so an interrupted backfill resumes rather than restarting.
            db.set_state(self.conn, "synced_through", d.isoformat())
        db.set_state(self.conn, "last_sync_at", datetime.now().isoformat(timespec="seconds"))
        if self.errors:
            db.set_state(self.conn, "last_sync_errors", "\n".join(self.errors[-20:]))
        else:
            db.set_state(self.conn, "last_sync_errors", "")
        result = {"start": start.isoformat(), "end": end.isoformat(), "records": self.counts,
                  "errors": self.errors, "seconds": round(time.time() - t0, 1)}
        log.info("Sync finished: %s", result)
        return result


def sync_once(settings: Settings, days: int | None = None) -> dict:
    """Sync from where we left off (minus the resync window), or the last `days` days if given."""
    conn = db.connect(settings.db_path)
    try:
        today = date.today()
        if days is not None:
            start = today - timedelta(days=days - 1)
        else:
            through = db.get_state(conn, "synced_through")
            if through:
                start = min(date.fromisoformat(through), today) - timedelta(days=settings.resync_days)
            else:
                start = today - timedelta(days=settings.backfill_days - 1)
        api = GarminPersonalApi(settings.api_key(), settings.base_url, settings.request_delay)
        return Syncer(api, conn).run(start, today)
    finally:
        conn.close()


def sync_forever(settings: Settings) -> None:
    while True:
        try:
            sync_once(settings)
        except Exception:
            log.exception("Sync run failed")
        log.info("Next sync in %s hours", settings.sync_interval_hours)
        time.sleep(settings.sync_interval_hours * 3600)
