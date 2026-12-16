"""garmin-sync end to end: fake Garmin + fake Trilium.  Run: python -m tests.test_publish"""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from tests import fake_trilium as ft
from tests import test_end_to_end as tg
from tests.fit_factory import run_fit, strength_fit

OVERRIDE_STEPS: dict[str, int] = {}
FAIL_SLEEP = {"on": False}
FIT_BYTES: dict[str, bytes] = {}


class Garmin(tg.FakeGarmin):
    def do_GET(self):
        p = self.path.split("?")[0]
        if p.startswith("/download-service/files/activity/") and self.headers.get("Authorization") == f"Bearer {tg.TOKEN}":
            aid = int(p.rsplit("/", 1)[1])
            strength = aid > 1_000_000
            d = date.fromordinal(aid // 10 if strength else aid)
            fit = (strength_fit if strength else run_fit)(datetime(d.year, d.month, d.day, 15))
            FIT_BYTES[str(aid)] = fit
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(f"{aid}_ACTIVITY.fit", fit)
            return self._send(200, buf.getvalue(), {"Content-Type": "application/zip"})
        if p == "/sleep-service/sleep/dailySleepSummariesByDate" and FAIL_SLEEP["on"]:
            return self._send(400, {"message": "simulated failure"})
        if p == "/usersummary-service/usersummary/daily":
            d = self.path.split("calendarDate=")[1][:10]
            if d in OVERRIDE_STEPS:
                return self._send(200, {"calendarDate": d, "totalSteps": OVERRIDE_STEPS[d],
                                        "activeKilocalories": 500, "totalKilocalories": 2600})
        return super().do_GET()


def settings(tmp: Path, garmin_url: str, tri_url: str, root: str, template: str | None):
    from garmin_coach.config import Settings
    (tmp / "gkey").write_text(tg.KEY)
    (tmp / "ttoken").write_text(ft.TOKEN + "\n")
    return Settings(db_path=tmp / "unused.db", api_key_file=tmp / "gkey", base_url=garmin_url, request_delay=0,
                    trilium_url=tri_url, trilium_sync_token_file=tmp / "ttoken", fitness_root_id=root,
                    day_template_id=template or "", activity_template_id="", display_units="imperial",
                    publish_initial_days=7, publish_resync_days=3)


def build_world(template_type="text"):
    store = ft.Store()
    store.add("journal", "Journal", "root", attrs=[("label", "calendarRoot", "")])
    store.add("jday", "15 - Tuesday", "journal", "<p>private journal</p>", attrs=[("label", "dateNote", "2026-12-15")])
    store.add("fitness", "Fitness", "root", attrs=[("label", "viewType", "calendar")])
    store.add("tpls", "Templates", "root")
    if template_type == "text":
        store.add("tpl", "Fitness template", "tpls",
                  "<h2>Summary</h2><p>placeholder</p><h2>Notes</h2><ul><li>How I felt:</li></ul>",
                  attrs=[("label", "template", "")])
    else:
        store.add("tpl", "Fitness template", "tpls", "## Summary\n\nplaceholder\n\n## Notes\n\n- How I felt:\n",
                  ntype="code", mime="text/x-markdown", attrs=[("label", "template", "")])
    return store


def L(store, n, name):
    return store.label(n, name)


def main():
    from http.server import ThreadingHTTPServer
    import threading
    gsrv = ThreadingHTTPServer(("127.0.0.1", 0), Garmin)
    threading.Thread(target=gsrv.serve_forever, daemon=True).start()
    gurl = f"http://127.0.0.1:{gsrv.server_address[1]}"
    from garmin_coach.publish import publish_once, check
    from garmin_coach.trilium import ScopeError, Trilium

    # ------------------------------------------------------------ text template, first run
    store = build_world("text")
    tsrv = ft.serve(store)
    turl = f"http://127.0.0.1:{tsrv.server_address[1]}"
    tmp = Path(tempfile.mkdtemp())
    s = settings(tmp, gurl, turl, "fitness", "tpl")
    print("check:", json.dumps(check(s)))

    r1 = publish_once(s, days=7)
    print("run1:", len(r1["created"]), "created;", r1["warnings"], r1["errors"])
    assert not r1["errors"], r1["errors"]
    today = date.today()
    days = [n for n in store.notes.values() if L(store, n, "fitnessDay")]
    acts = [n for n in store.notes.values() if L(store, n, "garminActivityId")]
    assert len(days) == 7, [L(store, d, "fitnessDay") for d in days]
    # tree shape: root/YYYY/MM - Month/DD - Weekday
    d0 = next(n for n in days if L(store, n, "fitnessDay") == today.isoformat())
    month = store.notes[d0["parentNoteIds"][0]]
    year = store.notes[month["parentNoteIds"][0]]
    assert d0["title"] == f"{today.day:02d} - {today:%A}", d0["title"]
    assert month["title"] == f"{today.month:02d} - {today:%B}" and year["title"] == str(today.year)
    assert year["parentNoteIds"] == ["fitness"]
    assert L(store, d0, "steps") and L(store, d0, "sleepScore") and L(store, d0, "hrvLastNight")
    assert not L(store, d0, "startDate"), "day notes must not appear on the calendar"
    assert any(a["type"] == "relation" and a["name"] == "template" and a["value"] == "tpl" for a in d0["attributes"])
    assert "<h2>Notes</h2><ul><li>How I felt:</li></ul>" in d0["content"] and "Sleep" in d0["content"]
    # activities
    run = next(a for a in acts if "run" in L(store, a, "activityType"))
    assert run["title"] == "Morning Run"
    assert store.notes[run["parentNoteIds"][0]]["title"].endswith(
        datetime.fromisoformat(L(store, run, "startDate")).strftime("%A"))
    assert L(store, run, "startTime") == "07:00" and L(store, run, "endTime") == "07:45"
    assert L(store, run, "zone2Min") and L(store, run, "hrDecouplingPct") and L(store, run, "avgPaceMinPerMi")
    atts = {a["title"]: a for a in store.attachments.values() if a["ownerId"] == run["noteId"]}
    fit_att = next(a for t, a in atts.items() if t.endswith(".fit"))
    assert fit_att["content"] == FIT_BYTES[L(store, run, "garminActivityId")], "FIT attachment must be the original bytes"
    assert fit_att["mime"] == "application/vnd.ant.fit" and "garmin-activity.json" in atts
    assert "Splits (mi)" in run["content"] and "Heart rate zones" in run["content"]
    assert "45200" not in json.dumps(json.loads(atts["garmin-activity.json"]["content"])["fit_analysis"]), "no GPS"
    strength = next(a for a in acts if "strength" in L(store, a, "activityType"))
    assert "Bench Press" in strength["content"] and "132 lb" in strength["content"]
    # journal untouched
    assert store.notes["jday"]["content"] == "<p>private journal</p>" and not any("jday" in w or "journal" in w for w in store.writes)

    # ------------------------------------------------------------ user writes notes; re-run is a no-op
    d0["content"] += "<p>Slept badly, legs heavy.</p>"
    run["content"] += "<p>Felt great after mile 2.</p>"
    puts_before = sum(store.content_puts.values())
    writes_before = len(store.writes)
    r2 = publish_once(s, days=7)
    assert not r2["created"] and not r2["updated"], r2
    assert sum(store.content_puts.values()) == puts_before and len(store.writes) == writes_before, \
        store.writes[writes_before:]
    print("run2: no-op, unchanged =", r2["unchanged"])

    # ------------------------------------------------------------ Garmin data changes for one day
    OVERRIDE_STEPS[today.isoformat()] = 12345
    r3 = publish_once(s, days=7)
    assert [u for u in r3["updated"] if u.startswith("day")] == [f"day {d0['title']}"], r3["updated"]
    assert L(store, d0, "steps") == "12345" and "12,345" in d0["content"]
    assert d0["content"].endswith("<p>Slept badly, legs heavy.</p>"), "user notes must survive"
    print("run3: updated", r3["updated"])

    # ------------------------------------------------------------ user removed the Notes heading
    d1 = next(n for n in days if n is not d0)
    d1["content"] = "<p>I rewrote this whole note myself</p>"
    OVERRIDE_STEPS[L(store, d1, "fitnessDay")] = 999
    r4 = publish_once(s, days=7)
    assert d1["content"] == "<p>I rewrote this whole note myself</p>" and L(store, d1, "steps") == "999"
    assert any("no 'Notes' heading" in w for w in r4["warnings"])

    # ------------------------------------------------------------ partial Garmin failure: no data loss
    OVERRIDE_STEPS[today.isoformat()] = 22222
    FAIL_SLEEP["on"] = True
    r5 = publish_once(s, days=7)
    FAIL_SLEEP["on"] = False
    assert L(store, d0, "sleepScore") and L(store, d0, "steps") == "12345", "existing days untouched on failure"
    assert any("Garmin request(s) failed" in w for w in r5["warnings"])

    # ------------------------------------------------------------ resume mode (no --days)
    r6 = publish_once(s)
    assert r6["start"] == (today - timedelta(days=3)).isoformat(), r6["start"]

    # ------------------------------------------------------------ scope guard
    tri = Trilium(turl, ft.TOKEN, "fitness")
    for fn in (lambda: tri.set_content("jday", "x"), lambda: tri.create_note("journal", "x", ""),
               lambda: tri.add_attribute("jday", "label", "x", "y")):
        try:
            fn()
            raise AssertionError("scope guard failed")
        except ScopeError:
            pass
    ro = Trilium(turl, ft.TOKEN, "fitness", read_only=True)
    try:
        ro.set_content("fitness", "x")
        raise AssertionError("read-only guard failed")
    except ScopeError:
        pass
    tsrv.shutdown()

    # ------------------------------------------------------------ markdown template
    store2 = build_world("markdown")
    tsrv2 = ft.serve(store2)
    s2 = settings(tmp, gurl, f"http://127.0.0.1:{tsrv2.server_address[1]}", "fitness", "tpl")
    r = publish_once(s2, days=2)
    assert not r["errors"], r["errors"]
    md_day = next(n for n in store2.notes.values() if L(store2, n, "fitnessDay"))
    assert md_day["type"] == "code" and md_day["mime"] == "text/x-markdown"
    assert md_day["content"].endswith("## Notes\n\n- How I felt:\n") and "| Sleep score |" in md_day["content"]
    print("\n--- sample markdown day note ---\n" + md_day["content"])
    md_run = next((n for n in store2.notes.values() if L(store2, n, "garminActivityId")), None)
    if md_run:
        print("--- sample markdown activity note ---\n" + md_run["content"][:1200])
    tsrv2.shutdown()
    gsrv.shutdown()
    print("\nPUBLISH CHECKS PASSED")


if __name__ == "__main__":
    main()
