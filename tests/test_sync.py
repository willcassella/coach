"""The Garmin → Trilium sync end to end: fake Garmin + fake Trilium.  Run: python -m tests.test_sync"""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from tests import fake_trilium as ft
from tests import fake_garmin as tg
from tests.fit_factory import run_fit, strength_fit

OVERRIDE_STEPS: dict[str, int] = {}
OVERRIDE_NAME: dict[int, str] = {}  # activityId -> name, as if renamed in Garmin Connect
FAIL_SLEEP = {"on": False}
EXTRA_PROPS: dict = {}  # added to every running/walking summary
PARENT_OVERRIDE: dict[str, int] = {}  # typeKey -> parentTypeId, to simulate an unknown parent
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
        if p == "/activitylist-service/activities/search/activities" and self.headers.get("Authorization") == f"Bearer {tg.TOKEN}":
            from urllib.parse import parse_qs, urlparse
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            acts = []
            d, end = date.fromisoformat(q["startDate"]), date.fromisoformat(q["endDate"])
            kinds = {1: ("running", "Morning Run"), 3: ("trail_running", "Trail Run"), 5: ("walking", "Evening Walk")}
            type_ids = {"running": (1, 17), "trail_running": (6, 1), "walking": (9, 17)}
            while d <= end:
                if d.weekday() in kinds:
                    key, name = kinds[d.weekday()]
                    acts.append({"activityId": d.toordinal(), "activityName": OVERRIDE_NAME.get(d.toordinal(), name),
                                 "startTimeLocal": f"{d.isoformat()} 07:00:00",
                                 "startTimeGMT": f"{d.isoformat()} 15:00:00",
                                 "activityType": {"typeId": type_ids[key][0], "typeKey": key,
                                                  "parentTypeId": PARENT_OVERRIDE.get(key, type_ids[key][1])},
                                 "distance": 8000.0,
                                 "duration": 2700.0, "averageHR": 148, "maxHR": 171, "calories": 620,
                                 "activityTrainingLoad": 95.0, **EXTRA_PROPS})
                if d.weekday() == 2:
                    acts.append({"activityId": d.toordinal() * 10, "activityName": "Strength",
                                 "startTimeLocal": f"{d.isoformat()} 18:00:00",
                                 "activityType": {"typeId": 13, "typeKey": "strength_training", "parentTypeId": 29},
                                 "duration": 3000.0})
                d += timedelta(days=1)
            start = int(q.get("start", 0))
            return self._send(200, acts[start:start + int(q.get("limit", 100))])
        if p == "/usersummary-service/v2/dailysummaries" and OVERRIDE_STEPS:
            from urllib.parse import parse_qs, urlparse
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            days_ = [date.fromisoformat(q["startDate"]) + timedelta(days=i) for i in
                     range((date.fromisoformat(q["endDate"]) - date.fromisoformat(q["startDate"])).days + 1)]
            return self._send(200, {"data": [tg.daily_summary(d, OVERRIDE_STEPS.get(d.isoformat())) for d in days_]})
        return super().do_GET()


def settings(tmp: Path, garmin_url: str, tri_url: str, root: str, template: str | None,
             activity_templates: str = "act_tpls"):
    from coach.config import Settings
    (tmp / "gkey").write_text(tg.KEY)
    (tmp / "ttoken").write_text(ft.TOKEN + "\n")
    return Settings(api_key_file=tmp / "gkey", base_url=garmin_url, request_delay=0,
                    trilium_url=tri_url, trilium_token_file=tmp / "ttoken", activities_id=root,
                    templates_id=activity_templates)


def build_world(template_type="text"):
    store = ft.Store()
    store.add("journal", "Journal", "root", attrs=[("label", "calendarRoot", "")])
    store.add("jday", "15 - Tuesday", "journal", "<p>private journal</p>", attrs=[("label", "dateNote", "2026-12-15")])
    store.add("fitness", "Fitness", "root", attrs=[("label", "viewType", "calendar")])
    # The calendar has an inheritable ~child:template (as for creating events by clicking): Trilium
    # would attach it to every note the sync creates. The sync must replace it with its own choice.
    store.attr("fitness", "relation", "child:template", "t_run")["isInheritable"] = True
    store.add("tpls", "Templates", "root")
    if template_type == "text":
        store.add("tpl", "Fitness template", "tpls",
                  "<h2>Summary</h2><p>placeholder</p><h2>Notes</h2><ul><li>How I felt:</li></ul>",
                  attrs=[("label", "template", "")])
    else:
        store.add("tpl", "Fitness template", "tpls", "## Summary\n\nplaceholder\n\n## Notes\n\n- How I felt:\n",
                  ntype="code", mime="text/x-markdown", attrs=[("label", "template", "")])
    store.add("act_tpls", "Activity templates", "tpls", attrs=[("label", "viewType", "table")])
    store.add("t_run", "Running", "act_tpls", "<h2>Notes</h2><p>Run notes: shoes?</p>",
              attrs=[("label", "template", ""), ("label", "fitTemplateFor", "running"),
                     ("label", "color", "#D32F2F"), ("label", "iconClass", "bx bx-run")])
    store.add("t_str", "Strength", "act_tpls", "<h2>Notes</h2><p>Lifts felt:</p>",
              attrs=[("label", "template", ""), ("label", "fitTemplateFor", "Strength Training, hiit"),
                     ("label", "color", "#F57C00")])
    store.add("t_def", "Other activity", "act_tpls", "<h2>Notes</h2>",
              attrs=[("label", "template", ""), ("label", "fitTemplateFor", "default"),
                     ("label", "color", "#388E3C")])
    # The day template lives in the same folder, marked #fitTemplateFor=day.
    store.notes["tpls"]["childNoteIds"].remove("tpl")
    store.notes["tpl"]["parentNoteIds"] = ["act_tpls"]
    store.notes["act_tpls"]["childNoteIds"].append("tpl")
    store.attr("tpl", "label", "fitTemplateFor", "day")
    # A note OUTSIDE the templates folder that inherits the label must never be treated as a template.
    store.add("stray", "Someone's run", "root", "<h2>Notes</h2>", attrs=[("label", "fitTemplateFor", "walking")])
    return store


def P_load(nid):
    from coach.trilium.templates import Template
    from coach.trilium.render import Format
    return Template(nid, Format(), "<h2>Notes</h2>", nid)


def L(store, n, name):
    from coach.trilium.labels import tname
    return store.label(n, tname(name))


def TYPE(store, n):
    """An activity's own type: the first of its #fitActivityTypes."""
    return (store.label(n, "fitActivityTypes") or "").split(",")[0]


def REL(n):
    return [a["value"] for a in n["attributes"] if a["type"] == "relation" and a["name"] == "template"]


def main():
    from http.server import ThreadingHTTPServer
    import threading
    gsrv = ThreadingHTTPServer(("127.0.0.1", 0), Garmin)
    threading.Thread(target=gsrv.serve_forever, daemon=True).start()
    gurl = f"http://127.0.0.1:{gsrv.server_address[1]}"
    from coach.sync import check, sync_activities
    pull = lambda *a, **k: sync_activities(*a, pull_garmin=True, **k)
    render = lambda *a, **k: sync_activities(*a, **k)
    from coach.trilium import ScopeError, Trilium
    import coach.trilium.labels as P

    # ------------------------------------------------------------ first pull
    store = build_world("text")
    tsrv = ft.serve(store)
    turl = f"http://127.0.0.1:{tsrv.server_address[1]}"
    tmp = Path(tempfile.mkdtemp())
    s = settings(tmp, gurl, turl, "fitness", "tpl")
    print("check:", json.dumps(check(s))[:300])

    r1 = pull(s, days=7)
    print("pull 1:", len(r1["created"]), "created;", r1["warnings"], r1["errors"])
    assert not r1["errors"] and not r1["warnings"], r1
    today = date.today()
    days = [n for n in store.notes.values() if L(store, n, "day")]
    acts = [n for n in store.notes.values() if L(store, n, "activityId")]
    everything = len(days) + len(acts)
    assert len(days) == 7, [L(store, d, "day") for d in days]
    # tree shape: root/YYYY/MM - Month/DD - Weekday
    d0 = next(n for n in days if L(store, n, "day") == today.isoformat())
    month = store.notes[d0["parentNoteIds"][0]]
    year = store.notes[month["parentNoteIds"][0]]
    assert d0["title"] == f"{today.day:02d} - {today:%A}", d0["title"]
    assert month["title"] == f"{today.month:02d} - {today:%B}" and year["title"] == str(today.year)
    assert year["parentNoteIds"] == ["fitness"]
    assert L(store, d0, "steps") and L(store, d0, "sleepScore") and L(store, d0, "hrvLastNight")
    assert L(store, d0, "restingHr") and L(store, d0, "bodyBatteryHigh") == "95" and L(store, d0, "stressAvg")
    assert L(store, d0, "respirationAvg") == "14" and L(store, d0, "spo2Avg") == "96" and L(store, d0, "intensityMinutes") == "40"
    assert not L(store, d0, "hydrationMl"), "nothing logged (0 ml) gives no label"
    # Daily summaries come one request per year: a 400-day backfill costs ~70 requests, not one per day.
    from coach.garmin import GarminPersonalApi, fetch_days
    api = GarminPersonalApi(tg.KEY, gurl, 0)
    got, _ = fetch_days(api, today - timedelta(days=399), today)
    assert api.requests < 80 and sum(1 for v in got.values() if v.get("summary")) == 400, api.requests
    assert store.label(d0, "startDate") == today.isoformat() and not store.label(d0, "startTime"), "all-day event"
    assert store.label(d0, "calendar:title") == "fitSummaryTitle" and store.label(d0, "fitSummaryTitle").startswith("Sleep ")
    assert store.label(d0, "garminSleepScore") and store.label(d0, "fitSteps") and store.label(d0, "fitDay"), "namespaces"
    assert not store.label(d0, "sleepScore") and not store.label(d0, "steps"), "no unprefixed data labels"
    assert any(a["type"] == "relation" and a["name"] == "template" and a["value"] == "tpl" for a in d0["attributes"])
    assert "<h2>Notes</h2><ul><li>How I felt:</li></ul>" in d0["content"] and "Sleep" in d0["content"]
    # bookkeeping labels
    for n in days + acts:
        assert store.label(n, "garminSummaryFile") and store.label(n, "garminSummaryHash") and store.label(n, "fitRenderStamp")
    run = next(a for a in acts if TYPE(store, a) == "running")
    trail = next(a for a in acts if TYPE(store, a) == "trail_running")
    walk = next(a for a in acts if TYPE(store, a) == "walking")
    strength = next(a for a in acts if TYPE(store, a) == "strength_training")
    assert store.label(trail, "fitActivityTypes") == "trail_running,running", store.label(trail, "fitActivityTypes")
    assert store.label(strength, "fitActivityTypes") == "strength_training,fitness_equipment"
    assert not any(store.label(n, "fitActivityType") for n in acts), "only the type hierarchy label"
    assert not r1["warnings"], "every property and parent type of the fake summaries is known"
    from coach.garmin import type_chain, type_index
    idx = type_index([])  # categories alone name trail running's parent
    assert type_chain({"activityType": {"typeId": 6, "typeKey": "trail_running", "parentTypeId": 1}}, idx) == \
        ["trail_running", "running"]
    assert type_chain({"activityType": {"typeId": 171, "typeKey": "cross_country_skiing_ws", "parentTypeId": 165}},
                      idx) == ["cross_country_skiing_ws", "winter_sports"]
    learned = type_index([{"activityType": {"typeId": 6, "typeKey": "trail_running", "parentTypeId": 1}}])
    assert type_chain({"activityType": {"typeId": 500, "typeKey": "ultra_trail", "parentTypeId": 6}}, learned) == \
        ["ultra_trail", "trail_running", "running"], "parents learned from other activities in the pull"
    assert store.label(run, "fitActivityFile") and store.label(run, "fitAnalysisFile") and store.label(run, "fitName") == "Morning Run"
    summary = store.attachments[store.label(run, "garminSummaryFile")]
    assert summary["title"] == "garmin-activity.json" and json.loads(summary["content"])["activityName"] == "Morning Run"
    assert not {"file_analysis", "type_chain", "summary"} & set(json.loads(summary["content"])), "Garmin's data as received"
    fit_att = store.attachments[store.label(run, "fitActivityFile")]
    assert fit_att["content"] == FIT_BYTES[L(store, run, "activityId")], "the original bytes"
    assert fit_att["mime"] == "application/vnd.ant.fit"
    analysis = json.loads(store.attachments[store.label(run, "fitAnalysisFile")]["content"])
    assert analysis["splits"] and store.attachments[store.label(run, "fitAnalysisFile")]["title"] == "coach-analysis.json"
    # activities
    assert run["title"] == "Morning Run"
    assert store.notes[run["parentNoteIds"][0]]["title"].endswith(
        datetime.fromisoformat(store.label(run, "startDate")).strftime("%A"))
    assert store.label(run, "startTime") == "07:00" and store.label(run, "endTime") == "07:45"
    assert f"<td>Start (local time)</td><td>{store.label(run, 'startDate')} 07:00 (UTC-8)</td>" in run["content"]
    from coach.trilium.content import utc_offset
    assert utc_offset({"startTimeLocal": "2026-03-01 20:30:00", "startTimeGMT": "2026-03-01 15:00:00"}) == "UTC+5:30"
    assert utc_offset({"startTimeLocal": "2026-03-01 07:00:00"}) is None
    assert L(store, run, "zone2Min") and L(store, run, "hrDecouplingPct") and L(store, run, "avgPaceMinPerKm")
    assert store.label(run, "garminActivityId") and store.label(run, "garminTrainingLoad") == "95"
    assert store.label(run, "fitDistanceKm") and store.label(run, "fitAvgHr")
    # templates (parent types come from #fitActivityTypes)
    assert REL(d0) == ["tpl"], f"day note must only link the day template, got {REL(d0)}"
    assert REL(month) == [] and REL(year) == [], "folders get no template"
    assert REL(run) == ["t_run"] and REL(trail) == ["t_run"], "exact + parent-type match"
    assert REL(walk) == ["t_def"], "unmatched type -> default (and the stray note outside the folder is ignored)"
    assert walk["content"].endswith("<h2>Notes</h2>"), "template's Notes section copied verbatim"
    assert d0["content"].endswith("<h2>Notes</h2><ul><li>How I felt:</li></ul>"), "verbatim from the day template"
    assert REL(strength) == ["t_str"], "'Strength Training' normalises to strength_training"
    assert "<p>Run notes: shoes?</p>" in run["content"] and "<p>Lifts felt:</p>" in strength["content"]
    assert "Splits (km)" in run["content"] and "Heart rate zones" in run["content"]
    assert f'href="https://connect.garmin.com/modern/activity/{store.label(run, "garminActivityId")}"' in run["content"]
    # Files table: every file the sync owns is linked from the generated part (else Trilium erases it).
    for note in (run, d0, strength):
        gen = note["content"].split("<h2>Notes</h2>")[0]
        for lbl in ("garminSummaryFile", "fitActivityFile", "fitAnalysisFile"):
            if store.label(note, lbl):
                assert f"attachmentId={store.label(note, lbl)}" in gen, (note["title"], lbl)
    assert "<td>Garmin Summary</td>" in run["content"] and "<td>Activity File</td>" in run["content"] \
        and "<td>Analysis</td>" in run["content"]
    # FIT positions are semicircles: 452000000 * 180 / 2**31 = 37.886202 (fake Garmin summary has no coordinates)
    assert store.label(run, "fitStartLoc") == "37.886202,-122.375786", store.label(run, "fitStartLoc")
    assert store.label(run, "geolocation") == "37.886202, -122.375786", "Geo Map position = start"
    assert '<a href="https://www.google.com/maps/search/?api=1&amp;query=37.886202,-122.375786"' in run["content"], \
        "external links must not be reference-links (Trilium won't open them)"
    assert 'class="reference-link" href="#root/' in run["content"], "attachment links stay internal links"
    assert "Bench Press" in strength["content"] and "60.0 kg" in strength["content"] and "detected by the watch" in strength["content"]
    assert store.label(strength, "fitSets")
    # journal untouched
    assert store.notes["jday"]["content"] == "<p>private journal</p>" and not any("jday" in w or "journal" in w for w in store.writes)

    # ------------------------------------------------------------ nothing changed: nothing written, nothing read
    d0["content"] += "<p>Slept badly, legs heavy.</p>"
    run["content"] += "<p>Felt great after mile 2.</p>"
    writes, reads = len(store.writes), store.attachment_reads
    r2 = pull(s, days=7)
    assert not r2["created"] and not r2["updated"] and r2["unchanged"] == everything, r2
    assert len(store.writes) == writes and store.attachment_reads == reads, store.writes[writes:]
    assert r1["garmin_requests"] > 7 and r2["garmin_requests"] < r1["garmin_requests"], (r1["garmin_requests"], r2["garmin_requests"])
    rr = render(s, days=7)
    assert rr["garmin_requests"] == 0 and not rr["updated"] and rr["unchanged"] == everything, rr
    assert len(store.writes) == writes and store.attachment_reads == reads, "stamped notes cost nothing"

    # ------------------------------------------------------------ a RENDER_VERSION bump re-renders everything
    old_rv, P.RENDER_VERSION = P.RENDER_VERSION, "render-test"
    rb = render(s, days=7)
    assert len(rb["updated"]) == everything and not rb["errors"] and rb["garmin_requests"] == 0, rb
    assert d0["content"].endswith("<p>Slept badly, legs heavy.</p>") and run["content"].endswith(
        "<p>Felt great after mile 2.</p>"), "user notes survive a re-render"
    assert REL(trail) == ["t_run"], "parent-type matching without Garmin"
    P.RENDER_VERSION = old_rv
    assert len(render(s, days=7)["updated"]) == everything, "stamps changed back"
    assert not render(s, days=7)["updated"]

    # ------------------------------------------------------------ --force-render: only real differences are written
    writes = len(store.writes)
    rf = render(s, days=7, force_render=True)
    assert not rf["updated"] and rf["unchanged"] == everything and len(store.writes) == writes, store.writes[writes:]
    gen, notes_part = run["content"].split("<h2>Notes</h2>", 1)
    run["content"] = gen.replace("Heart rate zones", "Heart rate zonez") + "<h2>Notes</h2>" + notes_part
    render(s, days=7)
    assert "zonez" in run["content"], "hand edits aren't detected by the stamp"
    rf = render(s, days=7, force_render=True)
    assert "zonez" not in run["content"] and run["content"].endswith("<p>Felt great after mile 2.</p>")
    assert rf["updated"] == [f"activity {run['title']}"], rf["updated"]

    # ------------------------------------------------------------ --force-pull
    try:
        render(s, days=7, force_pull=True)
        raise AssertionError("--force-pull without --pull-garmin was accepted")
    except ValueError:
        pass
    fit_att = store.attachments[store.label(run, "fitActivityFile")]
    fit_att["content"] = b"corrupted"
    rp = pull(s, days=7, force_pull=True)
    assert fit_att["content"] == FIT_BYTES[store.label(run, "garminActivityId")], "fresh file replaced the bad one"
    assert store.label(run, "fitActivityFile") == fit_att["attachmentId"], "replaced in place"
    assert f"activity {run['title']}" in rp["updated"] and "Splits (km)" in run["content"] and not rp["errors"], rp
    writes = len(store.writes)
    rp2 = pull(s, days=7, force_pull=True)
    assert not rp2["updated"] and not rp2["created"] and len(store.writes) == writes, (rp2, store.writes[writes:])
    assert rp2["garmin_requests"] > r2["garmin_requests"], "every activity file downloaded again"

    # ------------------------------------------------------------ Garmin data changes
    OVERRIDE_STEPS[today.isoformat()] = 12345
    r3 = pull(s, days=7)
    assert set(r3["updated"]) == {f"day {today.isoformat()} (Garmin data)", f"day {today.isoformat()}"}, r3["updated"]
    assert L(store, d0, "steps") == "12345" and "12,345" in d0["content"]
    assert d0["content"].endswith("<p>Slept badly, legs heavy.</p>"), "user notes must survive"

    # ------------------------------------------------------------ titles: a rename in Trilium sticks, one in Garmin follows
    run_id, walk_id = int(store.label(run, "garminActivityId")), int(store.label(walk, "garminActivityId"))
    run["title"] = "Morning Run - with notes"                     # renamed by the user in Trilium
    render(s, days=7, force_render=True)
    assert run["title"] == "Morning Run - with notes", run["title"]
    OVERRIDE_NAME.update({run_id: "Tempo Run", walk_id: "Sunset Walk"})  # renamed in Garmin Connect
    pull(s, days=7)
    assert run["title"] == "Morning Run - with notes", "user's rename wins over a Garmin rename"
    assert store.label(run, "fitName") == "Tempo Run"
    assert walk["title"] == "Sunset Walk" and store.label(walk, "fitName") == "Sunset Walk", walk["title"]
    run["title"] = "Tempo Run"                                    # renamed back to the Garmin name: follows again
    OVERRIDE_NAME[run_id] = "Threshold Run"
    pull(s, days=7)
    assert run["title"] == "Threshold Run", run["title"]
    OVERRIDE_NAME.clear()
    pull(s, days=7)
    assert run["title"] == "Morning Run" and walk["title"] == "Evening Walk"

    # ------------------------------------------------------------ an unknown parent type is reported
    PARENT_OVERRIDE["walking"] = 999
    r = pull(s, days=7)
    assert any("parent type ID(s) 999" in w for w in r["warnings"]), r["warnings"]
    assert store.label(walk, "fitActivityTypes") == "walking"
    PARENT_OVERRIDE.clear()

    # ------------------------------------------------------------ properties missing from the tables: ignored, reported
    EXTRA_PROPS.update({"run": "frontendStartup", "widget": 1, "brandNewMetric": 3.5})
    r = pull(s, days=7)
    warn = [w for w in r["warnings"] if "not in the property tables" in w]
    assert len(warn) == 1 and "brandNewMetric, run, widget" in warn[0], r["warnings"]
    assert not any(a["name"] in ("run", "widget", "brandNewMetric") or "frontendStartup" in str(a["value"])
                   for n in store.notes.values() for a in n["attributes"]), "never turned into labels"
    EXTRA_PROPS.clear()
    pull(s, days=7)

    # ------------------------------------------------------------ the user's own attachments are never touched
    def atts_of(n):
        return {a["attachmentId"]: a for a in store.attachments.values() if a["ownerId"] == n["noteId"]}

    def user_att(n, title, mime, data):
        aid = f"user{store.now()[-6:]}"
        store.attachments[aid] = {"attachmentId": aid, "ownerId": n["noteId"], "title": title, "mime": mime,
                                  "role": "file", "content": data}
        return aid

    mine = {user_att(run, "my-route.gpx", "application/gpx+xml", b"<gpx>mine</gpx>"): b"<gpx>mine</gpx>",
            user_att(run, "garmin-activity.json", "application/json", b'{"mine": true}'): b'{"mine": true}',
            user_att(run, "photo.jpg", "image/jpeg", b"\xff\xd8jpeg"): b"\xff\xd8jpeg"}
    store.attachments[store.label(run, "fitActivityFile")]["title"] = "race day.fit"  # renamed: still the sync's
    n_before = len(store.attachments)
    pull(s, days=7, force_pull=True, force_render=True)
    assert len(store.attachments) == n_before, "no attachments added"
    assert all(store.attachments[k]["content"] == v for k, v in mine.items())
    assert not any(f"attachmentId={k}" in run["content"] for k in mine), "the user's files aren't listed"
    assert "Splits (km)" in run["content"] and "race day.fit" in run["content"], "Garmin's file, not the user's GPX"
    for k in mine:
        del store.attachments[k]

    # ------------------------------------------------------------ missing files
    fid = store.label(run, "fitActivityFile")
    del store.attachments[fid]
    r = render(s, days=7, force_render=True)
    assert any("activity file is gone" in w for w in r["warnings"]), r["warnings"]
    assert not store.label(run, "fitActivityFile") and not store.label(run, "fitAnalysisFile")
    assert "Splits (km)" not in run["content"]
    pull(s, days=7)  # downloads it again (its label is gone), and the new ID re-renders the note
    assert store.label(run, "fitActivityFile") and store.label(run, "fitActivityFile") != fid
    assert "Splits (km)" in run["content"]
    sid = store.label(d0, "garminSummaryFile")
    saved = store.attachments.pop(sid)
    r = render(s, days=7, force_render=True)
    assert any(f"day {today.isoformat()}: no Garmin data attached" in w for w in r["warnings"]), r["warnings"]
    store.attachments[sid] = saved

    # ------------------------------------------------------------ a copied note gets its own copies of the files
    copy = store.add("copynote", "Morning Run (copy)", run["parentNoteIds"][0], run["content"],
                     attrs=[("label", a["name"], a["value"]) for a in run["attributes"] if a["type"] == "label"])
    orig_files = {k: store.label(run, k) for k in ("garminSummaryFile", "fitActivityFile", "fitAnalysisFile")}
    store.notes[run["parentNoteIds"][0]]["childNoteIds"].remove(run["noteId"])
    store.notes.pop(run["noteId"])  # the original is deleted; its attachments still exist (owned by it)
    r = render(s, days=7, force_render=True)
    assert not r["errors"], r["errors"]
    for k, old in orig_files.items():
        new = store.label(copy, k)
        assert new != old and store.attachments[new]["ownerId"] == "copynote", (k, new, old)
        assert store.attachments[new]["content"] == store.attachments[old]["content"] or k == "fitAnalysisFile"
        assert f"attachmentId={new}" in copy["content"]
    run = copy

    # ------------------------------------------------------------ corrected sets (what the upload widget does)
    def widget_upload(note, title, data):
        fid = store.label(note, "fitSplitsFile")
        if fid in store.attachments and store.attachments[fid]["ownerId"] == note["noteId"]:
            store.attachments[fid].update(title=title, content=data)
        else:
            fid = user_att(note, title, "text/csv", data)
            note["attributes"] = [a for a in note["attributes"] if a["name"] != "fitSplitsFile"]
            store.attr(note["noteId"], "label", "fitSplitsFile", fid)
        note["attributes"] = [a for a in note["attributes"] if a["name"] != "fitRenderStamp"]
        return fid

    csv1 = ('"Set","Exercise Name","Time","Rest","Reps","Weight","Volume"\n'
            '"1","Bench Press","0:35.4","3:00.8","6","88.5 kg","531 kg"\n'
            '"2","Weighted Hanging Leg Raise","0:25.4","2:42.7","8","--","--"\n'
            '"3","Sit-up","0:36.4","1:22.0","12","Bodyweight","Bodyweight"\n').encode()
    csv_id = widget_upload(strength, "activity_123.csv", csv1)
    r = pull(s, days=7)  # a scheduled pull re-renders it (its stamp is gone)
    assert r["updated"] == ["activity Strength"] and not r["warnings"], r
    c = strength["content"]
    assert "<h2>Corrected sets</h2>" in c and "From activity_123.csv." in c, c
    assert "<th>Exercise Name</th>" in c and "<th>Volume</th>" in c and "<td>88.5 kg</td>" in c, "verbatim"
    assert "<td>0:35.4</td>" in c and "<td>Bodyweight</td>" in c and "<td>--</td>" in c
    assert "detected by the watch" not in c and "60.0 kg" not in c
    assert f"attachmentId={csv_id}" in c.split("<h2>Notes</h2>")[0] and "<td>Corrected Sets</td>" in c, "in Files"
    assert store.label(strength, "fitSets") == "3"
    assert "Bench Press" not in store.attachments[store.label(strength, "garminSummaryFile")]["content"].decode()
    from coach.trilium.reader import FitData
    reader = FitData(Trilium(s.trilium_url, s.trilium_token(), s.activities_id, read_only=True))
    det = reader.activity_detail(store.label(strength, "garminActivityId"))
    assert det["sets"][0] == {"Set": "1", "Exercise Name": "Bench Press", "Time": "0:35.4", "Rest": "3:00.8",
                              "Reps": "6", "Weight": "88.5 kg", "Volume": "531 kg"}, det["sets"][0]
    assert "verbatim" in det["sets_source"].lower() and len(det["sets"]) == 3, det
    run_det = reader.activity_detail(store.label(run, "garminActivityId"))
    assert run_det["utc_offset"] == "UTC-8" and run_det["startTime"] == "07:00", run_det
    assert not render(s, days=7)["updated"]
    # Replaced in place (same ID) by the widget: its cleared stamp is what triggers the re-render.
    assert widget_upload(strength, "activity_123 (2).csv", csv1.replace(b"88.5 kg", b"195 lbs")) == csv_id
    r = render(s, days=7)
    assert r["updated"] == ["activity Strength"] and "<td>195 lbs</td>" in strength["content"], r
    assert "From activity_123 (2).csv." in strength["content"]
    # Label removed: the stamp no longer matches, and the watch's sets come back.
    strength["attributes"] = [a for a in strength["attributes"] if a["name"] != "fitSplitsFile"]
    render(s, days=7)
    assert "detected by the watch" in strength["content"] and f"attachmentId={csv_id}" not in strength["content"]
    # A label pointing at nothing: reported and removed.
    store.attr(strength["noteId"], "label", "fitSplitsFile", "nope")
    r = render(s, days=7)
    assert any("fitSplitsFile pointed at an attachment that's gone" in w for w in r["warnings"]), r["warnings"]
    assert not store.label(strength, "fitSplitsFile")
    del store.attachments[csv_id]

    # ------------------------------------------------------------ deleted notes are recreated by a pull
    for n in (strength, store.notes[strength["parentNoteIds"][0]]):
        for p_ in n["parentNoteIds"]:
            store.notes[p_]["childNoteIds"].remove(n["noteId"])
        store.notes.pop(n["noteId"])
    r = render(s, days=7)
    assert not r["created"], "render never creates notes"
    r = pull(s, days=7)
    assert any(c == "activity Strength" for c in r["created"]) and not r["errors"], r
    strength = next(n for n in store.notes.values() if TYPE(store, n) == "strength_training")
    assert "Bench Press" in strength["content"]

    # ------------------------------------------------------------ user removed the Notes heading
    d1 = next(n for n in store.notes.values() if L(store, n, "day") and L(store, n, "day") != today.isoformat())
    d1["content"] = "<p>I rewrote this whole note myself</p>"
    OVERRIDE_STEPS[L(store, d1, "day")] = 999
    r4 = pull(s, days=7)
    assert d1["content"] == "<p>I rewrote this whole note myself</p>" and L(store, d1, "steps") == "999"
    assert any("no 'Notes' heading" in w for w in r4["warnings"])

    # ------------------------------------------------------------ partial Garmin failure: no data loss
    OVERRIDE_STEPS[today.isoformat()] = 22222
    FAIL_SLEEP["on"] = True
    r5 = pull(s, days=7)
    FAIL_SLEEP["on"] = False
    assert L(store, d0, "sleepScore") and L(store, d0, "steps") == "12345", "existing days untouched on failure"
    assert any("Garmin request(s) failed" in w for w in r5["warnings"])
    OVERRIDE_STEPS.clear()

    # ------------------------------------------------------------ mapping change: picked up by a render alone
    store.add("t_walk", "Walking", "act_tpls", "<h2>Notes</h2>",
              attrs=[("label", "template", ""), ("label", "fitTemplateFor", "walking")])
    walk["content"] += "<p>Nice sunset.</p>"
    r_map = render(s, days=7)
    assert REL(walk) == ["t_walk"] and r_map["updated"] == ["activity Evening Walk"], (REL(walk), r_map["updated"])
    assert walk["content"].endswith("<p>Nice sunset.</p>"), "user notes survive a template switch"

    # ------------------------------------------------------------ conflicting templates are reported
    store.add("t_run2", "Running 2", "act_tpls", "<h2>Notes</h2>", attrs=[("label", "fitTemplateFor", "running")])
    assert any("claimed by both" in w for w in render(s, days=7)["warnings"])
    store.notes["act_tpls"]["childNoteIds"].remove("t_run2")
    store.notes["t_run2"]["parentNoteIds"] = ["root"]

    # ------------------------------------------------------------ no 'default' template -> no template
    from coach.trilium.templates import Templates
    store.notes["act_tpls"]["childNoteIds"].remove("t_def")
    store.notes["t_def"]["parentNoteIds"] = ["root"]
    t = Templates(Trilium(turl, ft.TOKEN, "fitness", read_only=True), "act_tpls", lambda nid: P_load(nid))
    tpl_none, how = t.resolve(["kayaking", "all"])
    assert tpl_none.note_id is None and how == "none", (tpl_none, how)
    assert t.resolve(["trail_running", "running"])[0].note_id == "t_run", "parent type match"
    assert t.resolve(["day"])[0].note_id is None, "'day' is never an activity match"
    store.notes["act_tpls"]["childNoteIds"].append("t_def")
    store.notes["t_def"]["parentNoteIds"] = ["act_tpls"]

    # ------------------------------------------------------------ sync-check mapping report
    rep = check(s)
    mapping = rep["recent_activity_types_last_30_days"]
    assert mapping["trail_running"]["template"].startswith("Running [t_run] (matched: running)"), mapping
    assert {"day", "strength_training", "hiit", "default"} <= set(rep["templates"]["type_map"])
    assert rep["day_template"]["title"] == "Fitness template", rep["day_template"]

    # ------------------------------------------------------------ never duplicate an existing activity
    def count(aid):
        return sum(1 for n in store.notes.values() if store.label(n, "garminActivityId") == aid)
    run_id = store.label(run, "garminActivityId")
    # (a) its #startDate is outside the window search -> the exact lookup still finds it
    next(a for a in run["attributes"] if a["name"] == "startDate")["value"] = "2001-01-01"
    pull(s, days=7)
    assert count(run_id) == 1, "an activity with an edited #startDate must not be duplicated"
    # (b) a duplicate already exists -> the oldest is used, the other reported, nothing new created
    next(a for a in run["attributes"] if a["name"] == "startDate")["value"] = str(today - timedelta(days=1))
    dup = store.add("dupnote", run["title"], run["parentNoteIds"][0], run["content"],
                    attrs=[("label", "garminActivityId", run_id), ("label", "startDate", store.label(run, "startDate"))])
    r_dup = pull(s, days=7)
    assert count(run_id) == 2 and any("duplicate activity notes for " + run_id in w for w in r_dup["warnings"]), \
        r_dup["warnings"]
    store.notes[dup["parentNoteIds"][0]]["childNoteIds"].remove("dupnote")
    del store.notes["dupnote"]
    # (c) a search that hits the limit raises instead of returning truncated results
    from coach.trilium import TriliumError
    try:
        Trilium(turl, ft.TOKEN, "fitness").search("#garminActivityId", limit=2)
        raise AssertionError("truncated search was accepted")
    except TriliumError:
        pass

    # ------------------------------------------------------------ user deleted a month; search still returns it
    def ghost(nid):
        store.ghosts.add(nid)
        for c in store.notes[nid]["childNoteIds"]:
            ghost(c)
    month_id = d0["parentNoteIds"][0]
    month_key = store.label(store.notes[month_id], "fitMonth")
    ghost(month_id)
    for nid in list(store.ghosts):  # deleted notes don't show up in searches any more
        store.notes[nid]["attributes"] = [a for a in store.notes[nid]["attributes"] if a["name"] not in ("fitDay", "garminActivityId")]
    r_ghost = pull(s, days=7)
    assert not r_ghost["errors"], r_ghost["errors"]
    live_months = [n for n in store.notes.values() if store.label(n, "fitMonth") == month_key
                   and n["noteId"] not in store.ghosts]
    assert len(live_months) == 1 and live_months[0]["childNoteIds"], "month folder and its days recreated"
    for nid in list(store.ghosts):
        store.notes.pop(nid, None)
    store.ghosts.clear()

    # ------------------------------------------------------------ a range is required
    for bad in (dict(), dict(start=today, end=today - timedelta(days=1))):
        try:
            sync_activities(s, **bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass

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
    r = pull(s2, days=2)
    assert not r["errors"], r["errors"]
    md_day = next(n for n in store2.notes.values() if L(store2, n, "day"))
    assert md_day["type"] == "code" and md_day["mime"] == "text/x-markdown"
    assert md_day["content"].endswith("## Notes\n\n- How I felt:\n") and "| Sleep score |" in md_day["content"]
    print("\n--- sample markdown day note ---\n" + md_day["content"])
    tsrv2.shutdown()
    gsrv.shutdown()
    print("\nSYNC CHECKS PASSED")


if __name__ == "__main__":
    main()
