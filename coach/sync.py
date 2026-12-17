"""`coach sync-activities` and `coach sync-check`: keep the day and activity notes in Trilium in step
with Garmin (--pull-garmin), or re-render them from the data stored on them."""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Any

from .config import Settings
from .extract import chunks as _chunks
from .garmin import GarminApiError, GarminPersonalApi, fetch_activities, fetch_days
from .trilium.client import Trilium, label_values, labels as note_labels
from .trilium.content import day_labels
from .trilium.files import AmbiguousFiles
from .trilium.labels import DAY_LABELS, TEMPLATE_MATCH_LABEL, day_has_data, render_stamp, tname
from .trilium.render import Format
from .trilium.templates import Templates, template_keys
from .trilium.writer import Publisher

log = logging.getLogger(__name__)

def run_pull(pub: Publisher, start: date, end: date) -> None:
    """Fetch everything for the range from Garmin; create and update notes as needed."""
    acts = fetch_activities(pub.garmin, start, end)
    act_days = {str(a.get("startTimeLocal"))[:10] for a in acts}
    days, failures = fetch_days(pub.garmin, start, end)
    pub.raw_days = days
    if failures:
        pub.res.warnings.append(f"{len(failures)} Garmin request(s) failed (first: {failures[0]}); existing "
                                 "day notes were left as they are this run so no metrics are lost.")
    for d, raw in days.items():
        has_data = bool(raw) and day_has_data(day_labels(d, raw))
        if not has_data and d not in act_days:
            continue  # nothing recorded that day
        try:
            existing = pub._day_note(d)
            if failures and existing:
                continue  # keep the existing note rather than overwrite it with partial data
            pub.publish_day(d, raw, existing)
        except Exception as e:  # one bad day shouldn't stop the run
            pub.res.errors.append(f"day {d}: {type(e).__name__}: {e}")
            if isinstance(e, AmbiguousFiles):
                log.warning("%s: %s", d, e)
            else:
                log.exception("day %s failed", d)
    id_label = tname("activityId")
    for a in acts:
        try:
            aid = str(a["activityId"])
            pub.publish_activity(a, pub._find_one(f'#{id_label}="{aid}"', id_label, aid, "activity"))
        except Exception as e:
            pub.res.errors.append(f"activity {a.get('activityId')}: {type(e).__name__}: {e}")
            if isinstance(e, AmbiguousFiles):
                log.warning("%s: %s", a.get("activityId"), e)
            else:
                log.exception("activity %s failed", a.get("activityId"))

def run_render(pub: Publisher, start: date, end: date, force: bool = False) -> None:
    """Re-render existing day/activity notes from the data stored on them (garmin-*.json and the
    original activity file). Notes whose #garminRenderStamp matches the current render version,
    parser version and template are skipped without reading their attachments (unless `force`).
    Notes are listed with month-sized searches (listing only: nothing is ever created here).
    Garmin is only asked for the activity list (to report activities missing from Trilium) and
    the activity-type hierarchy (for template matching)."""
    try:
        on_garmin = {str(a["activityId"]): a.get("activityName") for a in fetch_activities(pub.garmin, start, end)}
    except GarminApiError as e:
        on_garmin = None
        pub.res.warnings.append(f"could not list Garmin activities for comparison: {e}")
    day_label, id_label, stamp_label = tname("day"), tname("activityId"), tname("renderStamp")
    rev = {tname(n): n for n in DAY_LABELS}

    def stamped(note: dict, template_id: str | None) -> bool:
        return not force and note_labels(note).get(stamp_label, {}).get("value") == render_stamp(template_id)

    seen: set[str] = set()
    for ws, we in _chunks(start, end, 31):
        WS, WE = ws.isoformat(), we.isoformat()
        for day in pub.tri.search(f'#{day_label} >= "{WS}" and #{day_label} <= "{WE}"'):
            D = note_labels(day)[day_label]["value"]
            try:
                if stamped(day, pub.day_tpl.note_id):
                    pub.res.unchanged += 1
                    continue
                raw = pub.stored_json(day, "day")
                if raw is None and day_has_data({rev[k]: v["value"] for k, v in note_labels(day).items() if k in rev}):
                    pub.res.warnings.append(f"day {D}: no stored garmin-daily.json - left as is "
                                            "(run with --pull-garmin to rebuild it)")
                    continue
                pub.publish_day(D, raw or {}, day)
            except Exception as e:
                pub.res.errors.append(f"day {D}: {type(e).__name__}: {e}")
                if isinstance(e, AmbiguousFiles):
                    log.warning("%s: %s", D, e)
                else:
                    log.exception("day %s failed", D)
        for act in pub.tri.search(f'#{id_label} and #startDate >= "{WS}" and #startDate <= "{WE}"'):
            aid = note_labels(act)[id_label]["value"]
            seen.add(aid)
            try:
                atype = note_labels(act).get(tname("activityType"), {}).get("value", "")
                tpl, _ = pub.templates.resolve({"activityType": {"typeKey": atype}})
                if stamped(act, tpl.note_id):
                    pub.res.unchanged += 1
                    continue
                stored = pub.stored_json(act, "activity")
                if not stored or not stored.get("summary"):
                    pub.res.warnings.append(f"activity {aid}: no stored garmin-activity.json - left as is")
                    continue
                pub.publish_activity(stored["summary"], act, download=False, stored_chain=stored.get("type_chain"))
            except Exception as e:
                pub.res.errors.append(f"activity {aid}: {type(e).__name__}: {e}")
                if isinstance(e, AmbiguousFiles):
                    log.warning("%s: %s", aid, e)
                else:
                    log.exception("activity %s failed", aid)
    if on_garmin is not None:
        missing = sorted(set(on_garmin) - seen)
        pub.res.extra["on_garmin_not_in_trilium"] = [f"{aid} ({on_garmin[aid]})" for aid in missing]
        if missing:
            pub.res.warnings.append(f"{len(missing)} activit{'y is' if len(missing) == 1 else 'ies are'} on "
                                    "Garmin but not in Trilium - run with --pull-garmin to add them")


def make_publisher(settings: Settings) -> Publisher:
    if not settings.activities_id:
        raise RuntimeError("FITNESS_ACTIVITIES_NOTE_ID is not set (see .env).")
    tri = Trilium(settings.trilium_url, settings.trilium_token(),
                  settings.activities_id)
    garmin = GarminPersonalApi(settings.api_key(), settings.base_url, settings.request_delay)
    return Publisher(garmin, tri, settings)


def sync_activities(settings: Settings, start: date | None = None, end: date | None = None,
                    days: int | None = None, pull_garmin: bool = False, force: bool = False) -> dict:
    """`coach sync-activities` over [start or end-days+1, end or today]. With pull_garmin: fetch from
    Garmin and create/update notes. Without: re-render existing notes from their stored data
    `force`: skip none of the "probably unchanged" shortcuts; re-analyse files, re-render every note
    and compare it in depth, writing only real differences (with pull_garmin, original files are
    re-downloaded and compared too)."""
    end = end or date.today()
    if start is None:
        if not days:
            raise ValueError("give a range: --days N or --start YYYY-MM-DD")
        start = end - timedelta(days=days - 1)
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    t0 = time.time()
    pub = make_publisher(settings)
    pub.force = force
    mode = "pull-garmin" if pull_garmin else "render"
    log.info("sync-activities (%s): %s -> %s", mode, start, end)
    if pull_garmin:
        run_pull(pub, start, end)
    else:
        run_render(pub, start, end, force)
    out = {"mode": mode, "start": start.isoformat(), "end": end.isoformat(), **pub.res.as_dict(),
           "garmin_requests": pub.garmin.requests, "seconds": round(time.time() - t0, 1)}
    log.info("sync-activities finished: %d created, %d updated, %d unchanged, %d warnings, %d errors, "
             "%d Garmin requests", len(pub.res.created), len(pub.res.updated), pub.res.unchanged,
             len(pub.res.warnings), len(pub.res.errors), pub.garmin.requests)
    return out


def check(settings: Settings, recent_days: int = 30) -> dict:
    """Verify credentials and configured notes, and show which template each recent activity type
    resolves to. Never writes."""
    tri = Trilium(settings.trilium_url, settings.trilium_token(),
                  settings.activities_id or "-", read_only=True)
    out: dict[str, Any] = {"trilium_version": tri.app_info().get("appVersion")}
    root = tri.note(settings.activities_id)
    out["activities"] = {"id": root["noteId"], "title": root["title"], "type": root["type"],
                   "relations": {a["name"]: a["value"] for a in root.get("attributes", [])
                                 if a.get("type") == "relation" and a.get("noteId") == root["noteId"]}}

    def title_of(nid: str) -> str:
        try:
            return f"{tri.note(nid)['title']} [{nid}]"
        except Exception:
            return f"? [{nid}]"

    sample = []
    for label in (tname("day"), tname("activityId")):
        for n in tri.search(f"#{label}", limit=4, sample=True):
            links = [title_of(a["value"]) for a in n.get("attributes", [])
                     if a.get("type") == "relation" and a.get("name") == "template" and a.get("noteId") == n["noteId"]]
            sample.append({"note": n["title"], "kind": "day" if label == tname("day") else "activity",
                           "template_links": links})
    out["existing_notes_sample"] = sample

    def describe(nid: str | None, missing: str) -> Any:
        if not nid:
            return missing
        t = tri.note(nid)
        fmt = Format(t["type"], t.get("mime"))
        return {"id": nid, "title": t["title"], "type": t["type"],
                "has_notes_heading": fmt.find_user_section(tri.content(nid)) is not None}

    garmin = GarminPersonalApi(settings.api_key(), settings.base_url, settings.request_delay)
    try:
        garmin.check()
        out["garmin"] = "ok"
    except GarminApiError as e:
        out["garmin"] = f"ERROR: {e}"
        garmin = None  # still report the Trilium side; skip Garmin-dependent checks

    stub = Publisher.__new__(Publisher)  # reuse template loading without a writable client
    stub.tri, stub._templates = tri, {}
    templates = Templates(tri, settings.templates_id, stub.load_template, garmin)
    out["day_template"] = (describe(templates.day.note_id, "") if templates.day.note_id
                           else "none - add #fitTemplateFor=day to a template to use one")
    if not settings.templates_id:
        out["templates"] = "FITNESS_TEMPLATES_NOTE_ID not set - notes are created without templates"
    else:
        folder = tri.note(settings.templates_id)
        listing = []
        for cid in folder.get("childNoteIds", []):
            c = tri.note(cid)
            listing.append({"id": cid, "title": c["title"],
                            "fitTemplateFor (raw)": label_values(c, TEMPLATE_MATCH_LABEL),
                            "matches": template_keys(c)})
        out["templates"] = {
            "folder": {"id": folder["noteId"], "title": folder["title"]},
            "children": listing,
            "type_map": {k: f"{t.title} [{t.note_id}]" for k, t in sorted(templates.by_type.items())},
        }
    if templates.conflicts:
        out["template_conflicts"] = templates.conflicts
    seen: dict[str, Any] = {}
    today = date.today()
    recent = fetch_activities(garmin, today - timedelta(days=recent_days - 1), today) if garmin else []
    for a in recent:
        at = a.get("activityType") if isinstance(a.get("activityType"), dict) else {}
        chain = templates.chain(a)
        key = chain[0] if chain else repr(at)
        if key in seen:
            continue
        tpl, how = templates.resolve(a)
        seen[key] = {"example": a.get("activityName"), "garmin_activityType": at, "tried": chain,
                     "template": f"{tpl.title} [{tpl.note_id}] (matched: {how})" if tpl.note_id else "NO TEMPLATE"}
    out[f"recent_activity_types_last_{recent_days}_days"] = seen if garmin else "skipped (Garmin unavailable)"
    return out
