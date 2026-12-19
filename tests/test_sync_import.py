"""Imported pre-watch history: empty days and months are skipped, TCX/GPX originals are handled.
Run: python -m tests.test_sync_import"""

from __future__ import annotations

import io
import tempfile
import threading
import zipfile
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from tests import fake_trilium as ft
from tests import fake_garmin as tg
from tests import test_sync as tp
from tests.tcx_factory import run_gpx, run_tcx, walk_gpx

TCX_RUN = date(2020, 3, 5)
GPX_WALK = date(2020, 3, 7)


class OldGarmin(tp.Garmin):
    """Before 2021 there was no watch: Garmin returns placeholder/null data, plus two imported activities."""

    def do_GET(self):
        if self.headers.get("Authorization") != f"Bearer {tg.TOKEN}":
            return super().do_GET()
        u = urlparse(self.path)
        p, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}
        dates = [x for x in [q.get("calendarDate"), q.get("date"), q.get("startDate"), *p.split("/")]
                 if x and len(x) == 10 and x[4] == "-"]
        old = bool(dates) and min(dates) < "2021-01-01"
        if p.startswith("/download-service/files/activity/"):
            aid = int(p.rsplit("/", 1)[1])
            if aid in (TCX_RUN.toordinal(), GPX_WALK.toordinal()):
                d = date.fromordinal(aid)
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    if d == TCX_RUN:
                        zf.writestr(f"{aid}.tcx", run_tcx(datetime(d.year, d.month, d.day, 15, tzinfo=timezone.utc)))
                    else:
                        zf.writestr(f"{aid}.gpx", run_gpx(datetime(d.year, d.month, d.day, 15, tzinfo=timezone.utc)))
                return self._send(200, buf.getvalue(), {"Content-Type": "application/zip"})
        if not old:
            return super().do_GET()
        if p == "/activitylist-service/activities/search/activities":
            acts = []
            for d, key, name in ((TCX_RUN, "running", "Imported run"), (GPX_WALK, "walking", "Imported walk")):
                if q["startDate"] <= d.isoformat() <= q["endDate"]:
                    acts.append({"activityId": d.toordinal(), "activityName": name,
                                 "startTimeLocal": f"{d.isoformat()} 07:00:00",
                                 "activityType": {"typeKey": key}, "distance": 6437.4, "duration": 2400.0})
            return self._send(200, acts if int(q.get("start", 0)) == 0 else [])
        if p == "/usersummary-service/v2/dailysummaries":  # Garmin still answers, mostly with nulls
            s, e = date.fromisoformat(q["startDate"]), date.fromisoformat(q["endDate"])
            return self._send(200, {"data": [
                {"calendarDate": (s + timedelta(days=i)).isoformat(), "movement": {"steps": {"value": None}},
                 "calories": {"burnedResting": 1750, "burnedActive": 0, "burnedTotal": 1750},
                 "heartRate": {"restingValue": None}} for i in range((e - s).days + 1)]})
        if p.startswith("/fitnessage-service/"):
            return self._send(200, {"fitnessAge": 38.0, "chronologicalAge": 38})
        if p.startswith("/hrv-service/"):
            return self._send(200, {"hrvSummaries": []})
        if p.startswith("/weight-service/"):
            return self._send(200, {"dailyWeightSummaries": []})
        return self._send(200, [])  # sleep, vo2max, hydration ranges: nothing


def main():
    gsrv = ThreadingHTTPServer(("127.0.0.1", 0), OldGarmin)
    threading.Thread(target=gsrv.serve_forever, daemon=True).start()
    store = tp.build_world("text")
    tsrv = ft.serve(store)
    tmp = Path(tempfile.mkdtemp())
    s = tp.settings(tmp, f"http://127.0.0.1:{gsrv.server_address[1]}",
                    f"http://127.0.0.1:{tsrv.server_address[1]}", "fitness", None)
    from coach.sync import sync_activities
    publish_once = lambda *a, **k: sync_activities(*a, pull_garmin=True, **k)

    r = publish_once(s, date(2020, 3, 1), date(2020, 4, 30))
    print("publish:", r["created"], "warnings:", r["warnings"], "errors:", r["errors"])
    assert not r["errors"] and not r["warnings"], r
    L = lambda n, k: store.label(n, k)
    days = sorted(L(n, "fitDay") for n in store.notes.values() if L(n, "fitDay") and L(n, "fitDay") >= "2020-03")
    assert days == ["2020-03-05", "2020-03-07"], f"only activity days get notes: {days}"
    months = sorted(L(n, "fitMonth") for n in store.notes.values() if L(n, "fitMonth"))
    assert months == ["2020-03"], f"no folders for empty months: {months}"
    run = next(n for n in store.notes.values() if n["title"] == "Imported run")
    walk = next(n for n in store.notes.values() if n["title"] == "Imported walk")
    run_atts = {a["title"]: a for a in store.attachments.values() if a["ownerId"] == run["noteId"]}
    tcx = run_atts[f"{TCX_RUN.toordinal()}.tcx"]
    assert tcx["mime"] == "application/vnd.garmin.tcx+xml" and b"TrainingCenterDatabase" in tcx["content"]
    assert "Splits (km)" in run["content"] and "Laps" in run["content"] and L(run, "fitHrDecouplingPct"), "TCX analysed"
    assert "Heart rate zones" not in run["content"] and not L(run, "fitZone3Min"), "no zones unless the file has them"
    assert f"attachmentId={tcx['attachmentId']}" in run["content"], "TCX attachment linked"
    walk_atts = [a["title"] for a in store.attachments.values() if a["ownerId"] == walk["noteId"]]
    assert f"{GPX_WALK.toordinal()}.gpx" in walk_atts
    assert "Splits (km)" in walk["content"] and "Heart rate zones" not in walk["content"], "GPX analysed, no zones"
    assert L(walk, "fitStartLoc") == "45.500000,-122.600000" and L(walk, "fitEndLoc").startswith("45.562"), \
        (L(walk, "fitStartLoc"), L(walk, "fitEndLoc"))
    assert L(run, "fitStartLoc") == "45.500000,-122.600000", "TCX start position"
    assert L(walk, "geolocation") == "45.500000, -122.600000"
    assert "45.500000,-122.600000" in run["content"], "location shown in the summary"

    # A degenerate GPX (one point, no HR) must not break publishing.
    from coach import activity_files as fitparse
    tiny = fitparse.analyse(walk_gpx(datetime(2020, 1, 1, tzinfo=timezone.utc)), "gpx")
    assert tiny["start_position"] == [45.5, -122.6] and tiny["splits"] == [], tiny

    # Second run: nothing changes (the TCX is re-read from Trilium, not Garmin).
    r2 = publish_once(s, date(2020, 3, 1), date(2020, 4, 30))
    assert not r2["created"] and not r2["updated"], r2

    tsrv.shutdown()
    gsrv.shutdown()
    print("\nIMPORT CHECKS PASSED")


if __name__ == "__main__":
    main()
