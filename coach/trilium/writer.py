"""Creates and renders day and activity notes under the Activities note.

See docs/sync-process.md. In short:
- pull (`Publisher.pull_day` / `pull_activity`): store Garmin's data on the notes, creating them as
  needed. Garmin's summary and the activity file are attachments named by labels
  (#garminSummaryFile, #fitActivityFile); #garminSummaryHash records which summary is stored.
- render (`needs_render`, `render_day` / `render_activity`): rebuild a note from what's attached to
  it whenever its #fitRenderStamp no longer matches its inputs.

A note's content is [generated part] + [the user's "Notes" section]; only the former is rewritten.
The file labels are the record of which attachments belong to the sync; anything else is the user's.
"""

from __future__ import annotations

import calendar
import csv
import io
import json
import logging
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime

from .. import activity_files
from ..config import Settings
from ..garmin import GarminApiError, GarminPersonalApi
from .client import Trilium, TriliumError, attachment_href, labels as note_labels
from .content import (activity_doc, activity_labels, day_doc, day_labels, day_summary_title,
                      unknown_activity_properties)
from .labels import (ACTIVITY_FILE, ACTIVITY_LABELS, ACTIVITY_TYPES, ANALYSIS_FILE, DAY_LABELS, NAME,
                     RENDER_STAMP, SPLITS_FILE, SUMMARY_FILE, SUMMARY_HASH, _hash, render_stamp, tname)
from .render import Doc, Format, Link, merge, user_section_from_template
from .templates import NO_TEMPLATE, Template, Templates

log = logging.getLogger(__name__)

JSON_MIME = "application/json"
ANALYSIS_MIME = "application/vnd.coach-analysis+json"
DAY_SUMMARY_TITLE, ACTIVITY_SUMMARY_TITLE, ANALYSIS_TITLE = "garmin-daily.json", "garmin-activity.json", "coach-analysis.json"
# The Files table: file label -> description, in table order.
FILE_LABELS = {SUMMARY_FILE: "Garmin Summary", ACTIVITY_FILE: "Activity File", SPLITS_FILE: "Corrected Sets",
               ANALYSIS_FILE: "Analysis"}
_MISSING = object()


def as_json_bytes(data) -> bytes:
    return json.dumps(data, indent=1, sort_keys=True, default=str).encode()


def day_title(d: date) -> str:
    return f"{d.day:02d} - {calendar.day_name[d.weekday()]}"


def stamp_of(note: dict, template_id: str | None) -> str:
    """The correct #fitRenderStamp for a note, from its labels (no requests)."""
    lb = note_labels(note)
    v = lambda name: lb.get(tname(name), {}).get("value")
    return render_stamp(template_id, v(SUMMARY_HASH), v(ACTIVITY_FILE), v(ANALYSIS_FILE), v(SPLITS_FILE))


def chain_of(note: dict) -> list[str]:
    raw = note_labels(note).get(tname(ACTIVITY_TYPES), {}).get("value") or ""
    return [k.strip() for k in raw.split(",") if k.strip()]


@dataclass
class Result:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"created": self.created, "updated": self.updated, "unchanged": self.unchanged,
                "warnings": self.warnings, "errors": self.errors}


class _Labels:
    """A note's own labels, written through to Trilium and tracked locally (Trilium names)."""

    def __init__(self, tri: Trilium, note: dict):
        self.tri, self.nid = tri, note["noteId"]
        self.have = note_labels(note)
        self.wrote = False

    def get(self, name: str) -> str | None:
        a = self.have.get(name)
        return a.get("value") if a else None

    def set(self, name: str, value: str | None) -> None:
        if value is None:
            return self.delete(name)
        a = self.have.get(name)
        if a is None:
            self.have[name] = self.tri.add_attribute(self.nid, "label", name, value)
        elif a.get("value") != value:
            self.tri.set_attribute_value(self.nid, a["attributeId"], value)
            a["value"] = value
        else:
            return
        self.wrote = True

    def delete(self, name: str) -> None:
        a = self.have.pop(name, None)
        if a:
            self.tri.delete_attribute(self.nid, a["attributeId"])
            self.wrote = True


class Publisher:
    def __init__(self, tri: Trilium, settings: Settings, garmin: GarminPersonalApi | None = None,
                 force_pull: bool = False, force_render: bool = False):
        self.tri, self.s, self.garmin = tri, settings, garmin
        self.force_pull, self.force_render = force_pull, force_render
        self.res = Result()
        self._templates: dict[str, Template] = {}
        self.templates = Templates(tri, settings.templates_id, self.load_template)
        self.day_tpl = self.templates.day
        self.res.warnings += self.templates.conflicts
        self.unknown_properties: set[str] = set()  # Garmin activity properties not in content.py's tables

    def load_template(self, note_id: str | None) -> Template:
        if not note_id:
            return NO_TEMPLATE
        if note_id not in self._templates:
            n = self.tri.note(note_id)
            fmt = Format(n.get("type", "text"), n.get("mime"))
            self._templates[note_id] = Template(note_id, fmt, user_section_from_template(
                fmt, self.tri.content(note_id)), n.get("title", note_id))
        return self._templates[note_id]

    def activity_template(self, note: dict) -> Template:
        return self.templates.resolve(chain_of(note))[0]

    # ================================================================== lookups and folders
    def remember(self, index: dict, key: str, note: dict, kind: str) -> None:
        """Index a note by key; if two notes share a key, keep the oldest and report the other."""
        other = index.get(key)
        if other is None or other["noteId"] == note["noteId"]:
            index[key] = note
            return
        keep, extra = sorted((other, note), key=lambda n: (n.get("utcDateCreated") or "", n["noteId"]))
        index[key] = keep
        msg = (f"duplicate {kind} notes for {key}: keeping '{keep.get('title')}' [{keep['noteId']}], "
               f"please delete '{extra.get('title')}' [{extra['noteId']}]")
        if msg not in self.res.warnings:
            self.res.warnings.append(msg)

    def find_one(self, label: str, key: str, kind: str) -> dict | None:
        """Exact lookup by key, now. Each search hit is re-fetched by ID: Trilium's search has been seen
        returning notes that were just deleted, and those must be treated as missing (and recreated)."""
        found: dict[str, dict] = {}
        for hit in self.tri.search(f'#{label}="{key}"'):
            try:
                n = self.tri.note(hit["noteId"])
            except TriliumError as e:
                if e.status == 404:
                    continue
                raise
            if note_labels(n).get(label, {}).get("value") == key:
                self.remember(found, key, n, kind)
        return found.get(key)

    def _ensure_folder(self, key: str, parent: str, title: str, label: str, position: int) -> str:
        """Find (by exact lookup, now) or create a folder note - like `mkdir -p`, one level."""
        found = self.find_one(label, key, "folder")
        if found:
            return found["noteId"]
        note = self.tri.create_note(parent, title, "", "text", position=position)
        self.tri.add_attribute(note["noteId"], "label", label, key)
        self._fix_template_relation(note["noteId"], self.tri.note(note["noteId"]).get("attributes", []), NO_TEMPLATE)
        self.res.created.append(f"folder {title}")
        return note["noteId"]

    def _month_folder(self, d: date) -> str:
        """Resolved at the moment a day note is inserted, so folders deleted earlier are recreated."""
        year = self._ensure_folder(str(d.year), self.tri.root, str(d.year), tname("year"), d.year)
        return self._ensure_folder(f"{d:%Y-%m}", year, f"{d.month:02d} - {calendar.month_name[d.month]}",
                                   tname("month"), d.month * 10)

    def _fix_template_relation(self, nid: str, attributes: list[dict], tpl: Template) -> bool:
        """Make the note's own ~template relations exactly [tpl]. Trilium can add others by itself
        (e.g. a ~child:template on a parent). Returns True if anything changed."""
        rels = [a for a in attributes if a.get("type") == "relation" and a.get("name") == "template"
                and a.get("noteId", nid) == nid]
        want = [tpl.note_id] if tpl.note_id else []
        if [r.get("value") for r in rels] == want:
            return False
        for r in rels:
            self.tri.delete_attribute(nid, r["attributeId"])
        if tpl.note_id:
            self.tri.add_attribute(nid, "relation", "template", tpl.note_id)
        return True

    # ================================================================== pull
    def _store_summary(self, note: dict, L: _Labels, title: str, data) -> None:
        """Keep Garmin's summary on the note: rewritten only when its hash changed (or, with
        --force-pull, when the stored bytes differ)."""
        nid, raw, h = note["noteId"], as_json_bytes(data), _hash(data)
        fid = L.get(tname(SUMMARY_FILE))
        meta = None
        if fid and L.get(tname(SUMMARY_HASH)) == h:
            if not self.force_pull:
                return
            meta = self.tri.attachment(fid)
            if meta and meta.get("ownerId") == nid and self.tri.attachment_content(fid) == raw:
                return
        elif fid:
            meta = self.tri.attachment(fid)
        if meta and meta.get("ownerId") == nid:
            self.tri.put_attachment(nid, title, JSON_MIME, raw, attachment_id=fid)
        else:
            L.set(tname(SUMMARY_FILE), self.tri.put_attachment(nid, title, JSON_MIME, raw)["attachmentId"])
        L.set(tname(SUMMARY_HASH), h)
        L.wrote = True

    def _download_activity_file(self, a: dict) -> tuple[str, bytes, str] | None:
        """(file name, bytes, kind) of the activity's original file, or None (reported)."""
        aid = a["activityId"]
        try:
            blob = self.garmin.request(f"/download-service/files/activity/{aid}", raw=True)
            if not blob:
                raise ValueError("Garmin returned no file")
            return activity_files.extract_original(blob, str(aid))
        except (GarminApiError, ValueError, OSError, zipfile.BadZipFile) as e:
            self.res.warnings.append(f"activity {aid}: couldn't download its file: {str(e)[:200]}")
            return None

    def pull_day(self, d: str, raw: dict, existing: dict | None) -> dict:
        if existing is None:
            day = date.fromisoformat(d)
            tpl = self.day_tpl
            note = self.tri.create_note(self._month_folder(day), day_title(day), tpl.user_section,
                                        tpl.fmt.note_type, tpl.fmt.mime, position=day.day * 10)
            L = _Labels(self.tri, note)
            L.set(tname("day"), d)
            self._store_summary(note, L, DAY_SUMMARY_TITLE, raw)
            self.res.created.append(f"day {d}")
            return note
        L = _Labels(self.tri, existing)
        self._store_summary(existing, L, DAY_SUMMARY_TITLE, raw)
        if L.wrote:
            self.res.updated.append(f"day {d} (Garmin data)")
        return existing

    def pull_activity(self, a: dict, chain: list[str], existing: dict | None, day_note: dict | None) -> dict:
        aid = str(a["activityId"])
        types = ",".join(chain) or None
        if existing is None:
            start = datetime.fromisoformat(str(a.get("startTimeLocal"))[:19].replace(" ", "T"))
            tpl, _ = self.templates.resolve(chain)
            title = str(a.get("activityName") or (chain[0] if chain else "activity").replace("_", " ").title())
            note = self.tri.create_note(day_note["noteId"], title, tpl.user_section, tpl.fmt.note_type,
                                        tpl.fmt.mime, position=start.hour * 100 + start.minute)
            L = _Labels(self.tri, note)
            L.set(tname("activityId"), aid)
            L.set("startDate", start.date().isoformat())  # so the render step finds it
            L.set(tname(ACTIVITY_TYPES), types)
            self._store_summary(note, L, ACTIVITY_SUMMARY_TITLE, a)
            got = self._download_activity_file(a)
            if got:
                name, data, kind = got
                att = self.tri.put_attachment(note["noteId"], name, activity_files.MIMES.get(kind, activity_files.MIMES["other"]), data)
                L.set(tname(ACTIVITY_FILE), att["attachmentId"])
            self.res.created.append(f"activity {title}")
            return note
        nid = existing["noteId"]
        L = _Labels(self.tri, existing)
        self._store_summary(existing, L, ACTIVITY_SUMMARY_TITLE, a)
        L.set(tname(ACTIVITY_TYPES), types)
        fid = L.get(tname(ACTIVITY_FILE))
        if not fid or self.force_pull:
            got = self._download_activity_file(a)
            if got:
                name, data, kind = got
                meta = self.tri.attachment(fid) if fid else None
                if meta and meta.get("ownerId") == nid:
                    if self.tri.attachment_content(fid) != data:
                        # Replaced in place, so its ID (in the stamp) doesn't change: clear the stamp.
                        self.tri.put_attachment(nid, meta.get("title", name), meta.get("mime", ""), data, attachment_id=fid)
                        L.delete(tname(RENDER_STAMP))
                        L.wrote = True
                else:
                    mime = activity_files.MIMES.get(kind, activity_files.MIMES["other"])
                    L.set(tname(ACTIVITY_FILE), self.tri.put_attachment(nid, name, mime, data)["attachmentId"])
        if L.wrote:
            self.res.updated.append(f"activity {existing.get('title')} (Garmin data)")
        return existing

    # ================================================================== render
    def needs_render(self, note: dict, template_id: str | None) -> bool:
        current = note_labels(note).get(tname(RENDER_STAMP), {}).get("value")
        return self.force_render or current != stamp_of(note, template_id)

    def _file(self, note: dict, L: _Labels, label: str):
        """(attachment, bytes) for a file label; None without the label; _MISSING if the attachment is
        gone. An attachment that belongs to another note (this note is a copy of it) is copied here
        and the label updated."""
        fid = L.get(tname(label))
        if not fid:
            return None
        meta = self.tri.attachment(fid)
        if meta is None:
            return _MISSING
        data = self.tri.attachment_content(fid)
        if meta.get("ownerId") != note["noteId"]:
            meta = self.tri.put_attachment(note["noteId"], meta.get("title", "file"), meta.get("mime", ""), data)
            L.set(tname(label), meta["attachmentId"])
        return meta, data

    def _write_body(self, note: dict, tpl: Template, doc: Doc, files: dict[str, dict], kind: str) -> bool:
        """Generated part (with the Files table) + the note's own Notes section. Returns whether it wrote."""
        nid = note["noteId"]
        rows = [[desc, Link(attachment_href(nid, files[lbl]["attachmentId"]), files[lbl].get("title", ""))]
                for lbl, desc in FILE_LABELS.items() if lbl in files]
        if rows:
            doc = Doc(list(doc.blocks)).h(2, "Files").table(["Contents", "Attachment"], rows)
        current = self.tri.content(nid)
        new = merge(tpl.fmt, tpl.fmt.render(doc), current, tpl.user_section)
        if new is None:
            self.res.warnings.append(f"{kind} '{note.get('title')}' has no 'Notes' heading - left its content "
                                     "unchanged (labels still updated). Add the heading to resume updates; until "
                                     "then Trilium may erase this note's attachments after its timeout.")
            return False
        if new != current:
            self.tri.set_content(nid, new)
            return True
        return False

    def _finish(self, note: dict, L: _Labels, tpl: Template, lbls: dict[str, str], outputs: tuple[str, ...],
                wrote: bool, kind: str, key: str) -> None:
        for name in outputs:
            L.set(tname(name), lbls.get(name))
        wrote |= self._fix_template_relation(note["noteId"], note.get("attributes", []), tpl)
        L.set(tname(RENDER_STAMP), render_stamp(tpl.note_id, L.get(tname(SUMMARY_HASH)), L.get(tname(ACTIVITY_FILE)),
                                                L.get(tname(ANALYSIS_FILE)), L.get(tname(SPLITS_FILE))))
        if wrote or L.wrote:
            self.res.updated.append(f"{kind} {key}")
        else:
            self.res.unchanged += 1

    def render_day(self, note: dict) -> None:
        L = _Labels(self.tri, note)
        d = L.get(tname("day"))
        summary = self._file(note, L, SUMMARY_FILE)
        if summary is None or summary is _MISSING:
            self.res.warnings.append(f"day {d}: no Garmin data attached - left as is (run with --pull-garmin)")
            return
        meta, data = summary
        raw = json.loads(data)
        lbls = day_labels(d, raw)
        lbls.update({"startDate": d, "summaryTitle": day_summary_title(lbls),
                     "calendar:title": tname("summaryTitle")})
        tpl = self.day_tpl
        wrote = self._write_body(note, tpl, day_doc(lbls), {SUMMARY_FILE: meta}, "day")
        title = day_title(date.fromisoformat(d))
        if note.get("title") != title:
            self.tri.set_title(note["noteId"], title)
            wrote = True
        self._finish(note, L, tpl, lbls, DAY_LABELS, wrote, "day", d)

    def render_activity(self, note: dict) -> None:
        L = _Labels(self.tri, note)
        aid = L.get(tname("activityId"))
        tpl = self.activity_template(note)
        summary = self._file(note, L, SUMMARY_FILE)
        if summary is None or summary is _MISSING:
            self.res.warnings.append(f"activity {aid}: no Garmin data attached - left as is (run with --pull-garmin)")
            return
        files = {SUMMARY_FILE: summary[0]}
        a = json.loads(summary[1])
        self.unknown_properties |= unknown_activity_properties(a)
        types = L.get(tname(ACTIVITY_TYPES)) or ""

        analysis, err, info = None, None, None
        original = self._file(note, L, ACTIVITY_FILE)
        if original is _MISSING:
            L.delete(tname(ACTIVITY_FILE))  # so the next pull downloads it again
            self.res.warnings.append(f"activity {aid}: its activity file is gone; rendered without file "
                                     "analysis (run with --pull-garmin to download it again)")
        elif original:
            files[ACTIVITY_FILE] = original[0]
            kind = activity_files.sniff(original[0].get("title", ""), original[1])
            if kind in activity_files.ANALYSABLE:
                try:
                    analysis = activity_files.analyse(original[1], kind)
                except Exception as e:  # malformed or unusual file: still render the summary
                    err = f"{kind.upper()} file could not be analysed: {type(e).__name__}: {e}"[:200]
                    self.res.warnings.append(f"activity {aid}: {err}")
            else:
                info = ("The original file is in a format that can't be analysed; detailed analysis (splits, "
                        "laps, zones) is available for FIT, TCX and GPX files.")

        corrected = None
        splits = self._file(note, L, SPLITS_FILE)
        if splits is _MISSING:
            L.delete(tname(SPLITS_FILE))
            self.res.warnings.append(f"activity {aid}: #{tname(SPLITS_FILE)} pointed at an attachment that's gone; removed it")
        elif splits:
            files[SPLITS_FILE] = splits[0]
            rows = list(csv.reader(io.StringIO(splits[1].decode("utf-8-sig", "replace"))))
            if rows:
                corrected = (splits[0].get("title", "file"), rows[0], [r for r in rows[1:] if any(c.strip() for c in r)])

        # The analysis is derived here (not in the pull), so a RENDER_VERSION bump refreshes it.
        old = self._file(note, L, ANALYSIS_FILE)
        if analysis is None:
            L.delete(tname(ANALYSIS_FILE))
        else:
            raw = as_json_bytes(analysis)
            if old and old is not _MISSING:
                meta = old[0]
                if old[1] != raw:
                    self.tri.put_attachment(note["noteId"], meta.get("title", ANALYSIS_TITLE), ANALYSIS_MIME, raw,
                                            attachment_id=meta["attachmentId"])
                    L.wrote = True
            else:
                meta = self.tri.put_attachment(note["noteId"], ANALYSIS_TITLE, ANALYSIS_MIME, raw)
                L.set(tname(ANALYSIS_FILE), meta["attachmentId"])
            files[ANALYSIS_FILE] = meta

        lbls = activity_labels(a, analysis)
        sets = corrected[2] if corrected else (analysis or {}).get("sets")
        if sets:
            lbls["sets"] = str(len(sets))
        wrote = self._write_body(note, tpl, activity_doc(a, {**lbls, "activityTypes": types}, analysis, err, info,
                                                         corrected), files, "activity")

        # Title: Garmin's name, unless the user renamed the note (title differs from what was last written).
        title = str(a.get("activityName") or (types.split(",")[0] or "activity").replace("_", " ").title())
        last, shown = L.get(tname(NAME)), note.get("title")
        if shown != title and (last is None or shown == last):
            self.tri.set_title(note["noteId"], title)
            shown, wrote = title, True
        L.set(tname(NAME), title)
        self._finish(note, L, tpl, lbls, ACTIVITY_LABELS, wrote, "activity", str(shown))
