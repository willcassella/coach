"""`coach sync-activities` and `coach sync-check`. See docs/sync-process.md.

sync-activities runs up to two steps over a date range: pull (with --pull-garmin) stores Garmin's
data on the day and activity notes, creating them as needed; render (always) rebuilds every note
whose #fitRenderStamp no longer matches its inputs."""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Any

from .config import Settings
from .extract import chunks as _chunks
from .garmin import (GarminApiError, GarminPersonalApi, fetch_activities, fetch_days, fetch_type_parents,
                     type_chain)
from .trilium.client import Trilium, label_values, labels as note_labels
from .trilium.content import day_labels
from .trilium.labels import TEMPLATE_MATCH_LABEL, day_has_data, tname
from .trilium.render import Format
from .trilium.templates import Templates, template_keys
from .trilium.writer import Publisher

log = logging.getLogger(__name__)


def _existing(pub: Publisher, start: date, end: date) -> tuple[dict[str, dict], dict[str, dict]]:
    """Day notes by date and activity notes by Garmin activity ID in the range: one search per month
    window. Duplicates (two notes for one key) are reported and the oldest is used."""
    day_label, id_label = tname("day"), tname("activityId")
    days: dict[str, dict] = {}
    acts: dict[str, dict] = {}
    for ws, we in _chunks(start, end, 31):
        WS, WE = ws.isoformat(), we.isoformat()
        for n in pub.tri.search(f'#{day_label} >= "{WS}" and #{day_label} <= "{WE}"'):
            pub.remember(days, note_labels(n)[day_label]["value"], n, "day")
        for n in pub.tri.search(f'#{id_label} and #startDate >= "{WS}" and #startDate <= "{WE}"'):
            pub.remember(acts, note_labels(n)[id_label]["value"], n, "activity")
    return days, acts


def _attempt(pub: Publisher, what: str, fn) -> Any:
    """Run one note's work; one bad note shouldn't stop the run."""
    try:
        return fn()
    except Exception as e:
        pub.res.errors.append(f"{what}: {type(e).__name__}: {e}")
        log.exception("%s failed", what)
        return None


def run_pull(pub: Publisher, start: date, end: date) -> None:
    """Step 1: download Garmin's data for the range in bulk and store it on the notes."""
    acts = fetch_activities(pub.garmin, start, end)
    try:
        parents = fetch_type_parents(pub.garmin)
    except GarminApiError as e:
        parents = {}
        pub.res.warnings.append(f"couldn't load Garmin's activity types (parent types not recorded): {e}")
    days, failures = fetch_days(pub.garmin, start, end)
    if failures:
        pub.res.warnings.append(f"{len(failures)} Garmin request(s) failed (first: {failures[0]}); existing "
                                "day notes were left as they are this run so no metrics are lost.")
    day_notes, act_notes = _existing(pub, start, end)
    act_days = {str(a.get("startTimeLocal"))[:10] for a in acts}

    for d, raw in days.items():
        if not (raw and day_has_data(day_labels(d, raw))) and d not in act_days:
            continue  # nothing recorded that day
        if failures and d in day_notes:
            continue  # keep the existing note rather than overwrite it with partial data
        note = _attempt(pub, f"day {d}", lambda: pub.pull_day(d, raw, day_notes.get(d)))
        if note:
            day_notes[d] = note

    id_label = tname("activityId")
    for a in acts:
        aid = str(a["activityId"])

        def one(a=a, aid=aid):
            # Not in its month window (e.g. its date was edited): an exact lookup before creating it.
            existing = act_notes.get(aid) or pub.find_one(id_label, aid, "activity")
            day_note = None
            if existing is None:
                d = str(a.get("startTimeLocal"))[:10]
                day_note = day_notes.get(d) or pub.find_one(tname("day"), d, "day")
                if day_note is None:
                    pub.res.warnings.append(f"activity {aid}: its day note {d} didn't exist; created it")
                    day_note = day_notes[d] = pub.pull_day(d, days.get(d, {}), None)
            pub.pull_activity(a, type_chain(a, parents), existing, day_note)
        _attempt(pub, f"activity {aid}", one)


def run_render(pub: Publisher, start: date, end: date) -> None:
    """Step 2: re-render every note in the range whose #fitRenderStamp no longer matches its inputs.
    Checking a note costs nothing beyond the month-window searches; nothing is sent to Garmin."""
    day_notes, act_notes = _existing(pub, start, end)
    for d, note in sorted(day_notes.items()):
        if pub.needs_render(note, pub.day_tpl.note_id):
            _attempt(pub, f"day {d}", lambda note=note: pub.render_day(note))
        else:
            pub.res.unchanged += 1
    for aid, note in act_notes.items():
        if pub.needs_render(note, pub.activity_template(note).note_id):
            _attempt(pub, f"activity {aid}", lambda note=note: pub.render_activity(note))
        else:
            pub.res.unchanged += 1


def sync_activities(settings: Settings, start: date | None = None, end: date | None = None,
                    days: int | None = None, pull_garmin: bool = False, force_pull: bool = False,
                    force_render: bool = False) -> dict:
    """`coach sync-activities` over [start or end-days+1, end or today]."""
    end = end or date.today()
    if start is None:
        if not days:
            raise ValueError("give a range: --days N or --start YYYY-MM-DD")
        start = end - timedelta(days=days - 1)
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    if force_pull and not pull_garmin:
        raise ValueError("--force-pull needs a pull flag (--pull-garmin)")
    if not settings.activities_id:
        raise RuntimeError("FITNESS_ACTIVITIES_NOTE_ID is not set (see .env).")
    t0 = time.time()
    tri = Trilium(settings.trilium_url, settings.trilium_token(), settings.activities_id)
    # Without --pull-garmin nothing at all is sent to Garmin (not even a token request).
    garmin = (GarminPersonalApi(settings.api_key(), settings.base_url, settings.request_delay)
              if pull_garmin else None)
    pub = Publisher(tri, settings, garmin, force_pull=force_pull, force_render=force_render)
    log.info("sync-activities: %s -> %s (pull-garmin=%s, force-pull=%s, force-render=%s)",
             start, end, pull_garmin, force_pull, force_render)
    if pull_garmin:
        run_pull(pub, start, end)
    run_render(pub, start, end)
    if pub.unknown_properties:
        names = sorted(pub.unknown_properties)
        pub.res.warnings.append(
            f"{len(names)} Garmin activity propert{'y is' if len(names) == 1 else 'ies are'} not in the property "
            f"tables (coach/trilium/content.py), so ignored: {', '.join(names[:40])}"
            + (f" and {len(names) - 40} more" if len(names) > 40 else ""))
    requests = garmin.requests if garmin else 0
    out = {"start": start.isoformat(), "end": end.isoformat(), "pull_garmin": pull_garmin, **pub.res.as_dict(),
           "garmin_requests": requests, "seconds": round(time.time() - t0, 1)}
    log.info("sync-activities finished: %d created, %d updated, %d unchanged, %d warnings, %d errors, "
             "%d Garmin requests", len(pub.res.created), len(pub.res.updated), pub.res.unchanged,
             len(pub.res.warnings), len(pub.res.errors), requests)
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
    templates = Templates(tri, settings.templates_id, stub.load_template)
    parents = {}
    if garmin:
        try:
            parents = fetch_type_parents(garmin)
        except GarminApiError as e:
            out["garmin_activity_types"] = f"ERROR: {e}"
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
        chain = type_chain(a, parents)
        key = chain[0] if chain else repr(at)
        if key in seen:
            continue
        tpl, how = templates.resolve(chain)
        seen[key] = {"example": a.get("activityName"), "garmin_activityType": at, "tried": chain,
                     "template": f"{tpl.title} [{tpl.note_id}] (matched: {how})" if tpl.note_id else "NO TEMPLATE"}
    out[f"recent_activity_types_last_{recent_days}_days"] = seen if garmin else "skipped (Garmin unavailable)"
    return out
