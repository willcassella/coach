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
        if p == "/activity-service/activity/activityTypes/simple" and self.headers.get("Authorization") == f"Bearer {tg.TOKEN}":
            return self._send(200, [
                {"typeId": 17, "typeKey": "all", "parentTypeId": None},
                {"typeId": 1, "typeKey": "running", "parentTypeId": 17},
                {"typeId": 6, "typeKey": "trail_running", "parentTypeId": 1},
                {"typeId": 9, "typeKey": "walking", "parentTypeId": 17},
                {"typeId": 29, "typeKey": "fitness_equipment", "parentTypeId": 17},
                {"typeId": 13, "typeKey": "strength_training", "parentTypeId": 29}])
        if p == "/activitylist-service/activities/search/activities" and self.headers.get("Authorization") == f"Bearer {tg.TOKEN}":
            from urllib.parse import parse_qs, urlparse
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            acts = []
            d, end = date.fromisoformat(q["startDate"]), date.fromisoformat(q["endDate"])
            kinds = {1: ("running", "Morning Run"), 3: ("trail_running", "Trail Run"), 5: ("walking", "Evening Walk")}
            while d <= end:
                if d.weekday() in kinds:
                    key, name = kinds[d.weekday()]
                    acts.append({"activityId": d.toordinal(), "activityName": OVERRIDE_NAME.get(d.toordinal(), name),
                                 "startTimeLocal": f"{d.isoformat()} 07:00:00",
                                 "activityType": {"typeId": 0, "typeKey": key}, "distance": 8000.0,
                                 "duration": 2700.0, "averageHR": 148, "maxHR": 171, "calories": 620,
                                 "activityTrainingLoad": 95.0})
                if d.weekday() == 2:
                    acts.append({"activityId": d.toordinal() * 10, "activityName": "Strength",
                                 "startTimeLocal": f"{d.isoformat()} 18:00:00",
                                 "activityType": {"typeId": 13, "typeKey": "strength_training"}, "duration": 3000.0})
                d += timedelta(days=1)
            start = int(q.get("start", 0))
            return self._send(200, acts[start:start + int(q.get("limit", 100))])
        if p == "/usersummary-service/usersummary/daily":
            d = self.path.split("calendarDate=")[1][:10]
            if d in OVERRIDE_STEPS:
                return self._send(200, {"calendarDate": d, "totalSteps": OVERRIDE_STEPS[d],
                                        "activeKilocalories": 500, "totalKilocalories": 2600})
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


def REL(n):
    return [a["value"] for a in n["attributes"] if a["type"] == "relation" and a["name"] == "template"]


def main():
    from http.server import ThreadingHTTPServer
    import threading
    gsrv = ThreadingHTTPServer(("127.0.0.1", 0), Garmin)
    threading.Thread(target=gsrv.serve_forever, daemon=True).start()
    gurl = f"http://127.0.0.1:{gsrv.server_address[1]}"
    from coach.sync import check, sync_activities
    publish_once = lambda *a, **k: sync_activities(*a, pull_garmin=True, **k)
    from coach.trilium import ScopeError, Trilium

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
    days = [n for n in store.notes.values() if L(store, n, "day")]
    acts = [n for n in store.notes.values() if L(store, n, "activityId")]
    assert len(days) == 7, [L(store, d, "day") for d in days]
    # tree shape: root/YYYY/MM - Month/DD - Weekday
    d0 = next(n for n in days if L(store, n, "day") == today.isoformat())
    month = store.notes[d0["parentNoteIds"][0]]
    year = store.notes[month["parentNoteIds"][0]]
    assert d0["title"] == f"{today.day:02d} - {today:%A}", d0["title"]
    assert month["title"] == f"{today.month:02d} - {today:%B}" and year["title"] == str(today.year)
    assert year["parentNoteIds"] == ["fitness"]
    assert L(store, d0, "steps") and L(store, d0, "sleepScore") and L(store, d0, "hrvLastNight")
    assert store.label(d0, "startDate") == today.isoformat() and not store.label(d0, "startTime"), "all-day event"
    assert store.label(d0, "calendar:title") == "fitSummaryTitle" and store.label(d0, "fitSummaryTitle").startswith("Sleep ")
    assert store.label(d0, "garminSleepScore") and store.label(d0, "fitSteps") and store.label(d0, "fitDay"), "namespaces"
    assert not store.label(d0, "sleepScore") and not store.label(d0, "steps"), "no unprefixed data labels"
    assert not store.label(d0, "color"), "colours come from templates, not the script"
    assert any(a["type"] == "relation" and a["name"] == "template" and a["value"] == "tpl" for a in d0["attributes"])
    assert "<h2>Notes</h2><ul><li>How I felt:</li></ul>" in d0["content"] and "Sleep" in d0["content"]
    # activities
    run = next(a for a in acts if L(store, a, "activityType") == "running")
    assert run["title"] == "Morning Run"
    assert store.notes[run["parentNoteIds"][0]]["title"].endswith(
        datetime.fromisoformat(store.label(run, "startDate")).strftime("%A"))
    assert store.label(run, "startTime") == "07:00" and store.label(run, "endTime") == "07:45"
    assert L(store, run, "zone2Min") and L(store, run, "hrDecouplingPct") and L(store, run, "avgPaceMinPerKm")
    assert store.label(run, "garminActivityId") and store.label(run, "garminTrainingLoad") == "95"
    assert store.label(run, "fitActivityType") == "running" and store.label(run, "fitDistanceKm") and store.label(run, "fitAvgHr")
    # template selection
    trail = next(a for a in acts if L(store, a, "activityType") == "trail_running")
    walk = next(a for a in acts if L(store, a, "activityType") == "walking")
    strength = next(a for a in acts if L(store, a, "activityType") == "strength_training")
    assert REL(d0) == ["tpl"], f"day note must only link the day template, got {REL(d0)}"
    assert REL(month) == [] and REL(year) == [], "folders get no template"
    assert REL(run) == ["t_run"] and REL(trail) == ["t_run"], "exact + parent-type match"
    assert REL(walk) == ["t_def"], "unmatched type -> default (and the stray note outside the folder is ignored)"
    assert walk["content"].endswith("<h2>Notes</h2>"), "template's Notes section copied verbatim (no placeholder)"
    assert d0["content"].endswith("<h2>Notes</h2><ul><li>How I felt:</li></ul>"), "verbatim from the day template"
    assert REL(strength) == ["t_str"], "'Strength Training' normalises to strength_training"
    assert "<p>Run notes: shoes?</p>" in run["content"] and "<p>Lifts felt:</p>" in strength["content"]
    assert not any(store.label(a, "color") or store.label(a, "iconClass") for a in acts), "no hard-coded colours"
    atts = {a["title"]: a for a in store.attachments.values() if a["ownerId"] == run["noteId"]}
    fit_att = next(a for t, a in atts.items() if t.endswith(".fit"))
    assert fit_att["content"] == FIT_BYTES[L(store, run, "activityId")], "FIT attachment must be the original bytes"
    assert fit_att["mime"] == "application/vnd.ant.fit" and "garmin-activity.json" in atts
    assert "Splits (km)" in run["content"] and "Heart rate zones" in run["content"]
    assert f'href="https://connect.garmin.com/modern/activity/{store.label(run, "garminActivityId")}"' in run["content"]
    # Every attachment the sync manages is linked from the generated section (else Trilium erases it).
    for note in (run, d0, strength):
        for att in (a for a in store.attachments.values() if a["ownerId"] == note["noteId"]):
            assert f"attachmentId={att['attachmentId']}" in note["content"].split("<h2>Notes</h2>")[0], \
                (note["title"], att["title"])
    # FIT positions are semicircles: 452000000 * 180 / 2**31 = 37.886202 (fake Garmin summary has no coordinates)
    assert store.label(run, "fitStartLoc") == "37.886202,-122.375786", store.label(run, "fitStartLoc")
    assert store.label(run, "geolocation") == "37.886202, -122.375786", "Geo Map position = start"
    assert '<a href="https://www.google.com/maps/search/?api=1&amp;query=37.886202,-122.375786"' in run["content"], \
        "external links must not be reference-links (Trilium won't open them)"
    assert 'class="reference-link" href="#root/' in run["content"], "attachment links stay internal links"
    assert "Bench Press" in strength["content"] and "60.0 kg" in strength["content"]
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
    print("run2: no-op, unchanged =", r2["unchanged"], "| garmin requests:", r2["garmin_requests"])
    assert r1["mode"] == "pull-garmin" and r1["garmin_requests"] > 7, r1["garmin_requests"]
    assert not any("didn't exist" in w for w in r1["warnings"]), "activity days get day notes in the day phase"

    # ------------------------------------------------------------ render mode (no --pull-garmin)
    import coach.trilium.labels as P
    old_rv, P.RENDER_VERSION = P.RENDER_VERSION, "render-test"
    rr = sync_activities(s, days=7)
    P.RENDER_VERSION = old_rv
    print("render:", len(rr["updated"]), "updated, garmin requests:", rr["garmin_requests"])
    assert rr["mode"] == "render" and not rr["created"] and not rr["errors"], rr
    assert len(rr["updated"]) == len(days) + len(acts), (len(rr["updated"]), len(days), len(acts))
    assert rr["garmin_requests"] <= 3, f"render mode only makes cheap Garmin requests: {rr['garmin_requests']}"
    assert d0["content"].endswith("<p>Slept badly, legs heavy.</p>") and run["content"].endswith(
        "<p>Felt great after mile 2.</p>"), "user notes survive a re-render"
    assert REL(trail) == ["t_run"], "parent-type template matching still works in render mode"
    assert rr["on_garmin_not_in_trilium"] == [], rr["on_garmin_not_in_trilium"]
    assert all(store.label(n, "garminRenderStamp") for n in days + acts), "every note is stamped"
    # Back on the real render version, the stamps no longer match -> one more re-render stamps them...
    assert len(sync_activities(s, days=7)["updated"]) == len(days) + len(acts)
    # ...after which every note is skipped without reading any stored data.
    reads, writes = store.attachment_reads, len(store.writes)
    rr2 = sync_activities(s, days=7)
    assert not rr2["updated"] and rr2["unchanged"] == len(days) + len(acts), rr2
    assert store.attachment_reads == reads and len(store.writes) == writes, "stamped notes are skipped cheaply"
    # --force re-reads everything but, with nothing changed, still writes nothing.
    rf = sync_activities(s, days=7, force=True)
    assert store.attachment_reads > reads and not rf["updated"] and len(store.writes) == writes, rf

    # ------------------------------------------------------------ --force: deep comparison
    # (a) someone edited the generated part of a note; its labels are intact, so shortcuts skip it...
    gen, notes_part = run["content"].split("<h2>Notes</h2>", 1)
    run["content"] = gen.replace("Heart rate zones", "Heart rate zonez") + "<h2>Notes</h2>" + notes_part
    sync_activities(s, days=7)
    publish_once(s, days=7)
    assert "zonez" in run["content"], "plain render and pull trust the hashes"
    # ...--force re-renders and compares the actual content, restoring it (user notes untouched).
    rfa = sync_activities(s, days=7, force=True)
    assert "zonez" not in run["content"] and run["content"].endswith("<p>Felt great after mile 2.</p>")
    assert rfa["updated"] == [f"activity {run['title']}"], rfa["updated"]
    # (b) a corrupted original file: --pull-garmin --force re-downloads it and replaces it.
    fit_att = next(a for a in store.attachments.values() if a["ownerId"] == run["noteId"] and a["title"].endswith(".fit"))
    fit_att["content"] = b"corrupted"
    rpf = publish_once(s, days=7, force=True)
    assert fit_att["content"] == FIT_BYTES[store.label(run, "garminActivityId")], "fresh file replaced the bad one"
    assert "Splits (km)" in run["content"] and not rpf["errors"], rpf
    # (c) nothing differs: pull + force downloads every file again but writes nothing.
    writes = len(store.writes)
    rpf2 = publish_once(s, days=7, force=True)
    assert not rpf2["updated"] and not rpf2["created"] and len(store.writes) == writes, \
        (rpf2["updated"], store.writes[writes:])
    assert rpf2["garmin_requests"] > rpf["garmin_requests"] - 5 and rpf2["unchanged"] > 0
    # an activity missing from Trilium is reported (not created) by render mode, created by pull mode
    walk_parent = walk["parentNoteIds"][0]
    store.notes[walk_parent]["childNoteIds"].remove(walk["noteId"])
    store.notes.pop(walk["noteId"])
    rm = sync_activities(s, days=7)
    assert any("Evening Walk" in x for x in rm["on_garmin_not_in_trilium"]) and not rm["created"], rm
    rp = publish_once(s, days=7)
    assert any(c.endswith("Evening Walk") for c in rp["created"]), rp["created"]
    walk = next(n for n in store.notes.values() if n["title"] == "Evening Walk")
    walk["content"] += ""  # (re-bound for later assertions)

    # ------------------------------------------------------------ activity whose day note vanished: warn + create
    from coach.sync import make_publisher
    from coach.garmin import fetch_activities
    pub = make_publisher(s)
    a_str = next(a for a in fetch_activities(pub.garmin, today - timedelta(days=6), today)
                 if a["activityType"]["typeKey"] == "strength_training")
    s_note = next(n for n in store.notes.values() if store.label(n, "garminActivityId") == str(a_str["activityId"]))
    s_day = store.notes[s_note["parentNoteIds"][0]]
    for nid in (s_note["noteId"], s_day["noteId"]):
        n = store.notes.pop(nid)
        for p_ in n["parentNoteIds"]:
            if p_ in store.notes:
                store.notes[p_]["childNoteIds"].remove(nid)
    pub.publish_activity(a_str, None)
    assert any("didn't exist; created it" in w for w in pub.res.warnings), pub.res.warnings
    new_day = next(n for n in store.notes.values() if store.label(n, "fitDay") == store.label(s_day, "fitDay"))
    assert any(store.label(store.notes[c], "garminActivityId") == str(a_str["activityId"]) for c in new_day["childNoteIds"])
    strength = next(n for n in store.notes.values() if store.label(n, "garminActivityId") == str(a_str["activityId"]))
    publish_once(s, days=7)  # restore the day note's data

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
    OVERRIDE_STEPS[L(store, d1, "day")] = 999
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

    # ------------------------------------------------------------ mapping change: add a Walking template
    store.add("t_walk", "Walking", "act_tpls", "<h2>Notes</h2>",
              attrs=[("label", "template", ""), ("label", "fitTemplateFor", "walking")])
    walk["content"] += "<p>Nice sunset.</p>"
    r_map = publish_once(s, days=7)
    assert REL(walk) == ["t_walk"], REL(walk)
    assert walk["content"].endswith("<p>Nice sunset.</p>"), "user notes survive a template switch"
    assert REL(run) == ["t_run"] and not any(u.endswith("Morning Run") for u in r_map["updated"]), "others untouched"

    # ------------------------------------------------------------ conflicting templates are reported
    store.add("t_run2", "Running 2", "act_tpls", "<h2>Notes</h2>",
              attrs=[("label", "fitTemplateFor", "running")])
    r_conf = publish_once(s, days=7)
    assert any("claimed by both" in w for w in r_conf["warnings"]), r_conf["warnings"]
    store.notes["act_tpls"]["childNoteIds"].remove("t_run2")
    store.notes["t_run2"]["parentNoteIds"] = ["root"]

    # ------------------------------------------------------------ no 'default' template -> no template
    from coach.trilium.templates import Templates
    from coach.trilium import Trilium as _T
    store.notes["act_tpls"]["childNoteIds"].remove("t_def")
    store.notes["t_def"]["parentNoteIds"] = ["root"]
    t = Templates(_T(turl, ft.TOKEN, "fitness", read_only=True), "act_tpls", lambda nid: P_load(nid), None)
    tpl_none, how = t.resolve({"activityType": {"typeKey": "kayaking"}})
    assert tpl_none.note_id is None and how == "none", (tpl_none, how)
    assert t.resolve({"activityType": {"typeKey": "day"}})[0].note_id is None, "'day' is never an activity match"
    store.notes["act_tpls"]["childNoteIds"].append("t_def")
    store.notes["t_def"]["parentNoteIds"] = ["act_tpls"]

    # ------------------------------------------------------------ publish-check mapping report
    rep = check(s)
    mapping = rep["recent_activity_types_last_30_days"]
    print("check mapping:", json.dumps(mapping))
    assert mapping["trail_running"]["template"].startswith("Running [t_run] (matched: running)"), mapping
    tm = rep["templates"]["type_map"]
    assert {"day", "strength_training", "hiit", "default"} <= set(tm), tm
    assert rep["day_template"]["title"] == "Fitness template", rep["day_template"]
    print("check sample:", json.dumps(rep["existing_notes_sample"])[:300])

    # ------------------------------------------------------------ labels from older versions are removed
    run["attributes"].append({"attributeId": "legacy1", "noteId": run["noteId"], "type": "label",
                              "name": "fitDistanceMi", "value": "4.97", "isInheritable": False})
    sync_activities(s, days=7, force=True)
    assert not store.label(run, "fitDistanceMi"), "retired imperial label removed"
    assert not any(store.label(n, "fitWeightLb") for n in store.notes.values())

    # ------------------------------------------------------------ attachment ownership comes from the Files links
    import re as _re

    def atts_of(n):
        return {a["attachmentId"]: a for a in store.attachments.values() if a["ownerId"] == n["noteId"]}

    def linked_ids(n):
        gen = n["content"].split("<h2>Notes</h2>")[0]
        return set(_re.findall(r"attachmentId=(\w+)", gen))

    def user_att(n, title, mime, data):
        aid = f"user{len(store.attachments)}"
        store.attachments[aid] = {"attachmentId": aid, "ownerId": n["noteId"], "title": title, "mime": mime,
                                  "role": "file", "content": data}
        return aid

    ours = {a["attachmentId"] for a in atts_of(run).values()}
    assert linked_ids(run) == ours and len(ours) == 3, (linked_ids(run), ours)
    # The user's own files, even ones named like the sync's, and even linked from the Notes section.
    gpx_id = user_att(run, "my-route.gpx", "application/gpx+xml", b"<gpx>mine</gpx>")
    json_id = user_att(run, "garmin-activity.json", "application/json", b'{"mine": true}')
    jpg_id = user_att(run, "photo.jpg", "image/jpeg", b"\xff\xd8jpeg")
    run["content"] += f'<p><a href="#root/{run["noteId"]}?viewMode=attachments&attachmentId={gpx_id}">route</a></p>'
    # ... and the sync's own attachments renamed by the user.
    fit_id = next(i for i in ours if atts_of(run)[i]["mime"] == "application/vnd.ant.fit")
    sum_id = next(i for i in ours if atts_of(run)[i]["mime"] == "application/json")
    ana_id = next(i for i in ours if i not in (fit_id, sum_id))
    assert json.loads(store.attachments[ana_id]["content"])["file_analysis"]["splits"]
    garmin_json = json.loads(store.attachments[sum_id]["content"])
    assert "file_analysis" not in garmin_json and "type_chain" not in garmin_json and garmin_json["activityId"]
    store.attachments[fit_id]["title"] = "race day.fit"
    store.attachments[sum_id]["title"] = "data.json"
    n_before = len(store.attachments)
    for kw in (dict(force=True), dict(pull_garmin=True, force=True)):
        sync_activities(s, days=7, **kw)
        assert len(store.attachments) == n_before, "no attachments added"
        assert store.attachments[gpx_id]["content"] == b"<gpx>mine</gpx>"
        assert store.attachments[json_id]["content"] == b'{"mine": true}'
        assert store.attachments[jpg_id]["content"] == b"\xff\xd8jpeg"
        assert linked_ids(run) == ours, "Files lists only the sync's attachments"
        assert "Splits (km)" in run["content"], "still analyses Garmin's FIT, not the user's GPX"
        assert store.attachments[fit_id]["title"] == "race day.fit" and store.attachments[sum_id]["title"] == "data.json"
        assert b'"activityName"' in store.attachments[sum_id]["content"]
    assert "route" in run["content"], "user's Notes section untouched"

    # A deleted original is downloaded again on --pull-garmin, and linked.
    del store.attachments[fit_id]
    r = sync_activities(s, days=7, force=True)  # render only: no file to analyse, says so
    assert any("no original file attached" in w for w in r["warnings"]), r["warnings"]
    assert gpx_id in store.attachments and fit_id not in linked_ids(run) and "Splits (km)" not in run["content"]
    sync_activities(s, days=7, pull_garmin=True)
    new_fit = [a for a in atts_of(run).values() if a["title"].endswith(".fit")]
    assert len(new_fit) == 1 and new_fit[0]["attachmentId"] in linked_ids(run), new_fit
    assert "Splits (km)" in run["content"]
    fit_id = new_fit[0]["attachmentId"]
    ours = {fit_id, sum_id, ana_id}

    # Old notes (no Files links): taken over by name if unambiguous ...
    for x in (gpx_id, json_id):
        del store.attachments[x]
    run["content"] = _re.sub(r"attachmentId=\w+", "attachmentId=gone", run["content"])
    store.attachments[sum_id]["title"] = "garmin-activity.json"
    store.attachments[fit_id]["title"] = "123_ACTIVITY.fit"
    n_before = len(store.attachments)
    r = sync_activities(s, days=7, force=True)
    assert not r["errors"] and len(store.attachments) == n_before, r
    assert linked_ids(run) == ours
    # ... and left alone, with an error, if not.
    run["content"] = _re.sub(r"attachmentId=\w+", "attachmentId=gone", run["content"])
    extra = user_att(run, "other.fit", "application/vnd.ant.fit", b"x")
    before = run["content"]
    r = sync_activities(s, days=7, force=True)
    assert any("can't tell which attachments" in e and "other.fit" in e for e in r["errors"]), r["errors"]
    assert run["content"] == before and len(store.attachments) == n_before + 1
    del store.attachments[extra]
    sync_activities(s, days=7, force=True)
    assert linked_ids(run) == ours

    # Links to another note's attachments (e.g. in a copied note) don't make them this note's.
    walk_ids = set(atts_of(walk))
    for mine, other in zip(sorted(ours, key=lambda i: store.attachments[i]["mime"]),
                           sorted(walk_ids, key=lambda i: store.attachments[i]["mime"])):
        run["content"] = run["content"].replace(mine, other)
    assert linked_ids(run) == walk_ids
    walk_bytes = {i: store.attachments[i]["content"] for i in walk_ids}
    r = sync_activities(s, days=7, force=True)
    assert not r["errors"] and linked_ids(run) == ours and linked_ids(walk) == walk_ids
    assert {i: store.attachments[i]["content"] for i in walk_ids} == walk_bytes
    del store.attachments[jpg_id]

    # ------------------------------------------------------------ strength sets corrected in Garmin Connect (CSV)
    strength = next(n for n in store.notes.values() if L(store, n, "activityType") == "strength_training")
    assert "detected by the watch" in strength["content"] and "60.0 kg" in strength["content"]
    fit_sets = store.label(strength, "fitSets")
    assert fit_sets and int(fit_sets) > 0
    csv1 = ('"Set","Exercise Name","Time","Rest","Reps","Weight","Volume"\n'
            '"1","Bench Press","0:35.4","3:00.8","6","88.5 kg","531 kg"\n'
            '"2","Weighted Hanging Leg Raise","0:25.4","2:42.7","8","--","--"\n'
            '"3","Sit-up","0:36.4","1:22.0","12","Bodyweight","Bodyweight"\n').encode()
    csv_id = user_att(strength, "activity_123.csv", "text/csv", csv1)
    user_att(strength, "notes.csv", "text/csv", b"a,b\n1,2\n")  # some other CSV: ignored
    r = sync_activities(s, days=7)  # plain render notices the new file
    assert any("activity_123.csv" in u or "Strength" in u for u in r["updated"]), r
    c = strength["content"]
    assert "As corrected in Garmin Connect (from activity_123.csv)" in c and "Weighted Hanging Leg Raise" in c, c
    assert "88.5 kg" in c and "Bodyweight" in c and "<th>Rest</th>" in c and "3:01" in c
    assert "detected by the watch" not in c and "60.0 kg" not in c
    assert store.label(strength, "fitSets") == "3" and store.label(strength, "garminSetsCsv")
    stored = json.loads(next(a for a in atts_of(strength).values() if a["mime"] == "application/json")["content"])
    assert "edited_sets" not in stored and "Bench Press" not in json.dumps(stored), "Garmin's JSON left as it came"
    from coach.trilium.reader import FitData
    det = FitData(Trilium(s.trilium_url, s.trilium_token(), s.activities_id, read_only=True)).activity_detail(
        store.label(strength, "garminActivityId"))
    assert det["sets"][0] == {"n": 1, "exercise": "Bench Press", "reps": 6, "weight_kg": 88.5,
                              "seconds": 35.4, "rest_seconds": 180.8}, det["sets"][0]
    assert "corrected" in det["sets_source"]
    assert any("isn't linked" in w for w in r["warnings"]), r["warnings"]
    assert csv_id not in linked_ids(strength) and store.attachments[csv_id]["content"] == csv1
    r = sync_activities(s, days=7)
    assert not any("Strength" in u for u in r["updated"]) and not r["warnings"], r
    # Linked in Notes and replaced with a newer export: picked up by a scheduled pull too.
    strength["content"] += f'<p><a href="#root/{strength["noteId"]}?viewMode=attachments&attachmentId={csv_id}">sets</a></p>'
    csv2 = csv1.replace(b"88.5 kg", b"200 lbs")
    store.attachments[csv_id].update(content=csv2, blobId="v2", utcDateModified=store.now(), contentLength=len(csv2))
    r = sync_activities(s, days=7, pull_garmin=True)
    assert "90.7 kg" in strength["content"] and "90.72" not in strength["content"] and not any("isn't linked" in w for w in r["warnings"]), r
    # Removed: back to the watch's sets.
    del store.attachments[csv_id]
    sync_activities(s, days=7)
    assert "detected by the watch" in strength["content"] and store.label(strength, "fitSets") == fit_sets
    assert store.label(strength, "garminSetsCsv"), "the other CSV still counts for change detection"

    # ------------------------------------------------------------ notes from before the Garmin/derived split
    sum_att = next(a for a in atts_of(run).values() if a["mime"] == "application/json")
    ana_att = next(a for a in atts_of(run).values() if a["mime"] == "application/vnd.coach-analysis+json")
    garmin_json = json.loads(sum_att["content"])
    sum_att["content"] = json.dumps({"summary": garmin_json, "file_analysis": {"old": 1},
                                     "type_chain": ["running"], "edited_sets": [{"n": 1}],
                                     "edited_sets_file": "x.csv"}).encode()
    del store.attachments[ana_att["attachmentId"]]
    r = sync_activities(s, days=7, force=True)
    assert not r["errors"], r
    assert json.loads(sum_att["content"]) == garmin_json, "unwrapped back to exactly Garmin's data"
    new_ana = [a for a in atts_of(run).values() if a["mime"] == "application/vnd.coach-analysis+json"]
    assert len(new_ana) == 1 and new_ana[0]["attachmentId"] in linked_ids(run)
    assert "Analysis" in run["content"] and "Garmin Summary" in run["content"]

    # ------------------------------------------------------------ titles: a rename in Trilium sticks, one in Garmin follows
    assert store.label(run, "garminName") == "Morning Run"
    run_id, walk_id = int(store.label(run, "garminActivityId")), int(store.label(walk, "garminActivityId"))
    run["title"] = "Morning Run - with notes"                     # renamed by the user in Trilium
    sync_activities(s, days=7, force=True)
    assert run["title"] == "Morning Run - with notes", run["title"]
    OVERRIDE_NAME.update({run_id: "Tempo Run", walk_id: "Sunset Walk"})  # renamed in Garmin Connect
    r = sync_activities(s, days=7, pull_garmin=True)
    assert run["title"] == "Morning Run - with notes", "user's rename wins over a Garmin rename"
    assert store.label(run, "garminName") == "Tempo Run"
    assert walk["title"] == "Sunset Walk" and store.label(walk, "garminName") == "Sunset Walk", walk["title"]
    run["title"] = "Tempo Run"                                    # renamed back to the Garmin name: follows again
    OVERRIDE_NAME[run_id] = "Threshold Run"
    sync_activities(s, days=7, pull_garmin=True)
    assert run["title"] == "Threshold Run", run["title"]
    # a note written before #garminName existed, with a different title: kept, with a warning
    run["attributes"] = [x for x in run["attributes"] if x["name"] != "garminName"]
    run["title"] = "My old rename"
    r = sync_activities(s, days=7, force=True)
    assert run["title"] == "My old rename" and store.label(run, "garminName") == "Threshold Run"
    assert any("kept it as a rename" in w for w in r["warnings"]), r["warnings"]
    OVERRIDE_NAME.clear()
    run["title"] = "Morning Run"
    sync_activities(s, days=7, pull_garmin=True)
    assert run["title"] == "Morning Run"

    # ------------------------------------------------------------ a range is required; --force is render-only
    for bad in (dict(), dict(start=today, end=today - timedelta(days=1))):
        try:
            sync_activities(s, **bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass

    # ------------------------------------------------------------ pull mode puts hand-edited summary labels back
    dist = next(x for x in run["attributes"] if x["name"] == "fitDistanceKm")
    real, dist["value"] = dist["value"], "99"
    publish_once(s, days=7)
    assert store.label(run, "fitDistanceKm") == real, "hand-edited label restored by --pull-garmin"

    # ------------------------------------------------------------ never duplicate an existing activity
    def count(aid):
        return sum(1 for n in store.notes.values() if store.label(n, "garminActivityId") == aid)
    run_id = store.label(run, "garminActivityId")
    # (a) its #startDate no longer matches the window search -> exact-ID lookup still finds it
    sd = next(a for a in run["attributes"] if a["name"] == "startDate")
    sd["value"] = "2001-01-01"
    publish_once(s, days=7)
    assert count(run_id) == 1, "an activity with a mismatched #startDate must not be duplicated"
    assert store.label(run, "startDate") != "2001-01-01", "and its labels are corrected"
    # (b) a duplicate already exists -> one note is kept and updated, the other reported, nothing new created
    dup = store.add("dupnote", run["title"], run["parentNoteIds"][0], run["content"],
                    attrs=[("label", "garminActivityId", run_id), ("label", "startDate", store.label(run, "startDate"))])
    r_dup = publish_once(s, days=7)
    assert count(run_id) == 2 and any("duplicate activity notes for " + run_id in w for w in r_dup["warnings"]), \
        r_dup["warnings"]
    store.notes[dup["parentNoteIds"][0]]["childNoteIds"].remove("dupnote")
    del store.notes["dupnote"]
    # (c) a search that hits the limit raises instead of returning truncated results
    from coach.trilium import Trilium as _T2, TriliumError as _TE
    try:
        _T2(turl, ft.TOKEN, "fitness").search("#garminActivityId", limit=2)
        raise AssertionError("truncated search was accepted")
    except _TE:
        pass

    # ------------------------------------------------------------ user deleted a month; search still returns it
    def ghost(nid):
        store.ghosts.add(nid)
        for c in store.notes[nid]["childNoteIds"]:
            ghost(c)
    month_id = d0["parentNoteIds"][0]
    month_key = store.label(store.notes[month_id], "fitMonth")
    ghost(month_id)
    r_ghost = publish_once(s, days=7)
    assert not r_ghost["errors"], r_ghost["errors"]
    live_months = [n for n in store.notes.values() if store.label(n, "fitMonth") == month_key
                   and n["noteId"] not in store.ghosts]
    assert len(live_months) == 1 and live_months[0]["childNoteIds"], "month folder and its days recreated"
    assert any(store.label(n, "fitDay") == today.isoformat() and n["noteId"] not in store.ghosts
               for n in store.notes.values()), "today's day note recreated"
    for nid in list(store.ghosts):  # really remove them now
        store.notes.pop(nid, None)
    store.ghosts.clear()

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
    md_day = next(n for n in store2.notes.values() if L(store2, n, "day"))
    assert md_day["type"] == "code" and md_day["mime"] == "text/x-markdown"
    assert md_day["content"].endswith("## Notes\n\n- How I felt:\n") and "| Sleep score |" in md_day["content"]
    print("\n--- sample markdown day note ---\n" + md_day["content"])
    md_run = next((n for n in store2.notes.values() if L(store2, n, "activityId")), None)
    if md_run:
        print("--- sample markdown activity note ---\n" + md_run["content"][:1200])
    tsrv2.shutdown()
    gsrv.shutdown()
    print("\nSYNC CHECKS PASSED")


if __name__ == "__main__":
    main()
