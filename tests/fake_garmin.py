"""A fake Garmin Connect Personal API for tests (no network, no real data)."""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TOKEN = "fake.jwt.token"
KEY = "test-key-123"
hits: dict[str, int] = {}
rate_limited_once = {"done": False}


def _dates(s: str, e: str):
    d, end = date.fromisoformat(s), date.fromisoformat(e)
    while d <= end:
        yield d
        d += timedelta(days=1)


def _rng(d: date) -> random.Random:
    return random.Random(d.toordinal())


class FakeGarmin(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code: int, body=None, headers=None):
        raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        if self.path.endswith("/personal-api-key/token"):
            if self.headers.get("Authorization") != f"ApiKey {KEY}":
                return self._send(401, {"error": "bad key"})
            return self._send(200, TOKEN.encode())  # plain-text JWT, as observed in the wild
        self._send(404)

    def do_GET(self):
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._send(401)
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path
        seg = p.strip("/").split("/")
        hits[seg[0]] = hits.get(seg[0], 0) + 1

        # Simulate one rate-limit response to exercise retry logic.
        if p.startswith("/hrv-service") and not rate_limited_once["done"]:
            rate_limited_once["done"] = True
            return self._send(429, {"retryInSeconds": 1}, {"Retry-After": "1"})

        if p == "/usersummary-service/usersummary/daily":
            r = _rng(date.fromisoformat(q["calendarDate"]))
            return self._send(200, {"calendarDate": q["calendarDate"], "totalSteps": r.randint(4000, 15000),
                                    "activeKilocalories": r.randint(300, 900), "totalKilocalories": r.randint(2200, 3100),
                                    "highlyActiveSeconds": r.randint(600, 3600), "restingHeartRate": r.randint(50, 58),
                                    "minHeartRate": 48, "maxHeartRate": 165})
        if p == "/wellness-service/wellness/dailyHeartRate":
            r = _rng(date.fromisoformat(q["date"]))
            return self._send(200, {"calendarDate": q["date"], "restingHeartRate": r.randint(50, 58),
                                    "maxHeartRate": 170, "heartRateValues": [[1, 60]] * 50})
        if p == "/usersummary-service/v2/dailysummaries":
            return self._send(200, {"data": [{"calendarDate": d.isoformat(),
                                              "stress": {"averageStressLevel": _rng(d).randint(20, 45)},
                                              "intensityMinutes": {"moderateIntensityMinutes": 20, "vigorousIntensityMinutes": 10}}
                                             for d in _dates(q["startDate"], q["endDate"])]})
        if p == "/sleep-service/sleep/dailySleepSummariesByDate":
            return self._send(200, [{"calendarDate": d.isoformat(), "sleepTimeSeconds": _rng(d).randint(21000, 29000),
                                     "deepSleepSeconds": 5000, "remSleepSeconds": 6000,
                                     "sleepScores": {"overall": {"value": _rng(d).randint(60, 90)}}}
                                    for d in _dates(q["startDate"], q["endDate"])])
        if p.startswith("/hrv-service/hrv/daily/"):
            s, e = seg[-2], seg[-1]
            return self._send(200, {"hrvSummaries": [{"calendarDate": d.isoformat(), "lastNightAvg": _rng(d).randint(40, 60),
                                                      "status": "BALANCED"} for d in _dates(s, e)]})
        if p == "/wellness-service/wellness/bodyBattery/reports/daily":
            return self._send(200, [{"date": d.isoformat(), "charged": 60, "drained": 55, "bodyBatteryValuesArray": [[1, 2]]}
                                    for d in _dates(q["startDate"], q["endDate"])])
        if p.startswith("/weight-service/weight/range/"):
            s, e = seg[-2], seg[-1]
            out = []
            for i, d in enumerate(_dates(s, e)):
                if d.weekday() in (0, 3):  # weighs in twice a week, slowly losing
                    grams = 90000 - (d - date(2025, 1, 1)).days * 15
                    out.append({"summaryDate": d.isoformat(), "latestWeight": {"weight": grams, "bodyFat": 22.5}})
            return self._send(200, {"dailyWeightSummaries": out})
        if p.startswith("/metrics-service/metrics/maxmet/daily/"):
            return self._send(200, [{"generic": {"calendarDate": seg[-1], "vo2MaxPreciseValue": 47.3}}])
        if p == "/activitylist-service/activities/search/activities":
            start = int(q.get("start", 0))
            acts = []
            for d in _dates(q["startDate"], q["endDate"]):
                if d.weekday() in (1, 3, 5):
                    acts.append({"activityId": d.toordinal(), "activityName": "Morning Run",
                                 "startTimeLocal": f"{d.isoformat()} 07:00:00",
                                 "activityType": {"typeKey": "running"}, "distance": 8000.0, "duration": 2700.0,
                                 "averageHR": 148, "maxHR": 171, "calories": 620, "activityTrainingLoad": 95.0})
                if d.weekday() == 2:
                    acts.append({"activityId": d.toordinal() * 10, "activityName": "Strength",
                                 "startTimeLocal": f"{d.isoformat()} 18:00:00",
                                 "activityType": {"typeKey": "strength_training"}, "duration": 3000.0})
            return self._send(200, acts[start:start + int(q.get("limit", 100))])
        if p == "/userprofile-service/userprofile/settings":
            return self._send(200, {"userData": {"gender": "MALE", "weight": 88000.0, "height": 180.0,
                                                 "measurementSystem": "statute_us"}})
        if p == "/biometric-service/heartRateZones/v2":
            return self._send(200, [{"sport": "DEFAULT", "zone1Floor": 98, "zone5Floor": 170}])
        self._send(204)
