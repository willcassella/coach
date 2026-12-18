"""Creates and updates day and activity notes under the Activities note.

A note's content is [generated summary] + [the user's "Notes" section]; only the former is ever
rewritten. Unchanged notes are skipped (a #garminSyncHash label records what was written)."""

from __future__ import annotations

import calendar
import hashlib
import json
import logging
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .. import activity_files
from ..activity_files.sets_csv import parse_sets_csv
from ..config import Settings
from ..garmin import GarminApiError, GarminPersonalApi
from .client import Trilium, TriliumError, attachment_href, labels as note_labels
from .files import LEGACY_ACTIVITY_KEYS, ANALYSIS, ANALYSIS_MIME, ANALYSIS_TITLE, JSON_MIME, ORIGINAL, SUMMARY, AmbiguousFiles, NoteFiles, owned_files, sets_csvs
from .content import activity_doc, activity_labels, day_doc, day_labels, day_summary_title
from . import labels as _labels
from .labels import (ACTIVITY_LABELS, DAY_LABELS, RETIRED_ACTIVITY_LABELS, RETIRED_DAY_LABELS, _hash, tname,
                     to_trilium)
from .render import Doc, Format, Link, merge, user_section_from_template
from .templates import NO_TEMPLATE, Template, Templates

log = logging.getLogger(__name__)

@dataclass
class Result:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"created": self.created, "updated": self.updated, "unchanged": self.unchanged,
                "warnings": self.warnings, "errors": self.errors, **self.extra}


def _csv_fingerprint(atts: list[dict]) -> str | None:
    """Changes whenever a CSV attachment is added, removed or replaced."""
    csvs = sorted((a.get("attachmentId"), a.get("blobId"), a.get("utcDateModified"), a.get("contentLength"))
                  for a in atts if a.get("title", "").lower().endswith(".csv"))
    return _hash(csvs)[:12] if csvs else None


def _may_have_sets(note: dict) -> bool:
    have = note_labels(note)
    return tname("sets") in have or "strength" in have.get(tname("activityType"), {}).get("value", "")


class Publisher:
    def __init__(self, garmin: GarminPersonalApi, tri: Trilium, settings: Settings, force: bool = False):
        self.garmin, self.tri, self.s = garmin, tri, settings
        # force: ignore every "probably unchanged" shortcut (render stamps, sync/summary hashes) and
        # compare each note in depth; only differences are written.
        self.force = force
        self.res = Result()
        self._templates: dict[str, Template] = {}
        self.templates = Templates(tri, settings.templates_id, self.load_template, garmin)
        self.day_tpl = self.templates.day
        self.res.warnings += self.templates.conflicts
        self.raw_days: dict[str, dict] = {}
        self._files: dict[str, NoteFiles] = {}   # per note, while it's being published

    def load_template(self, note_id: str | None) -> Template:
        if not note_id:
            return NO_TEMPLATE
        if note_id not in self._templates:
            n = self.tri.note(note_id)
            fmt = Format(n.get("type", "text"), n.get("mime"))
            self._templates[note_id] = Template(note_id, fmt, user_section_from_template(
                fmt, self.tri.content(note_id)), n.get("title", note_id))
        return self._templates[note_id]

    # -------------------------------------------------------------- folders
    def _ensure_folder(self, key: str, parent: str, title: str, label: str, position: int) -> str:
        """Find (by exact lookup, now) or create a folder note - like `mkdir -p`, one level."""
        found = self._find_one(f'#{label}="{key}"', label, key, "folder")
        if found:
            return found["noteId"]
        note = self.tri.create_note(parent, title, "", "text", position=position)
        self.tri.add_attribute(note["noteId"], "label", label, key)
        self._fix_template_relation(note["noteId"], self.tri.note(note["noteId"]).get("attributes", []),
                                    NO_TEMPLATE)
        self.res.created.append(f"folder {title}")
        return note["noteId"]

    def _month_folder(self, d: date) -> str:
        """Resolved at the moment a day note is inserted, so folders deleted earlier are recreated."""
        year = self._ensure_folder(str(d.year), self.tri.root, str(d.year), tname("year"), d.year)
        return self._ensure_folder(f"{d:%Y-%m}", year, f"{d.month:02d} - {calendar.month_name[d.month]}",
                                   tname("month"), d.month * 10)

    # -------------------------------------------------------------- lookups
    def _remember(self, index: dict, key: str, note: dict, kind: str) -> None:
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

    def _day_note(self, d: str) -> dict | None:
        """The day note for a date, looked up now (no caching across the run)."""
        return self._find_one(f'#{tname("day")}="{d}"', tname("day"), d, "day")

    def note_files(self, note: dict, kind: str) -> NoteFiles:
        """The note's content, attachments, and which attachments are the sync's (see files.py).
        Cached while the note is being published; raises AmbiguousFiles if ownership is unclear."""
        nid = note["noteId"]
        if nid not in self._files:
            self._files[nid] = owned_files(self.tri.content(nid), self.tri.attachments(nid), kind)
        files = self._files[nid]
        if files.problem:
            self._files.pop(nid, None)
            raise AmbiguousFiles(f"left as is: can't tell which attachments are the sync's: {files.problem}")
        return files

    def sets_csv_changed(self, note: dict) -> bool:
        """For activities with sets: has a CSV been attached, removed or replaced since the last sync?
        (One attachment listing; other activities cost nothing.)"""
        if not _may_have_sets(note):
            return False
        have = note_labels(note).get(tname("setsCsv"), {}).get("value")
        return _csv_fingerprint(self.tri.attachments(note["noteId"])) != have

    def _edited_sets(self, existing: dict, aid: str) -> tuple[list[dict] | None, str | None, str | None]:
        """(sets, file name, fingerprint) from a Garmin Connect sets CSV the user attached to the note.
        Only read: the file stays the user's."""
        files = self.note_files(existing, "activity")
        found = [(att, parsed) for att in sets_csvs(files)
                 if (parsed := parse_sets_csv(self.tri.attachment_content(att["attachmentId"])))]
        fp = _csv_fingerprint(files.attachments)
        if not found:
            return None, None, fp
        att, sets = found[-1]
        if len(found) > 1:
            self.res.warnings.append(f"activity {aid}: {len(found)} sets CSVs attached; using the newest, "
                                     f"'{att.get('title')}'")
        if att["attachmentId"] not in files.content:
            self.res.warnings.append(f"activity {aid}: '{att.get('title')}' isn't linked from the note, so Trilium "
                                     "will erase it after its timeout (30 days by default); link it in your Notes")
        return sets, att.get("title"), fp

    def stored_json(self, note: dict, kind: str, role: str = SUMMARY) -> Any:
        """A JSON attachment of the sync's (Garmin's data by default), or None."""
        att = self.note_files(note, kind).owned.get(role)
        return json.loads(self.tri.attachment_content(att["attachmentId"])) if att else None

    def stored_activity(self, note: dict) -> tuple[dict | None, list[str] | None]:
        """(Garmin's activity summary, its type hierarchy) as stored on the note. Notes written before
        the split kept both inside garmin-activity.json ({"summary", "file_analysis", "type_chain"})."""
        stored = self.stored_json(note, "activity")
        if isinstance(stored, dict) and "summary" in stored and set(stored) <= LEGACY_ACTIVITY_KEYS:
            return stored.get("summary"), stored.get("type_chain")
        derived = self.stored_json(note, "activity", ANALYSIS) or {}
        return stored, derived.get("type_chain")

    def _find_one(self, query: str, label: str, key: str, kind: str) -> dict | None:
        """Exact lookup of an existing note by its key (date, month, year or Garmin activity ID).
        Each search hit is re-fetched by ID: Trilium's search has been seen returning notes that were
        just deleted, and a note that no longer exists must be treated as missing (and recreated)."""
        found: dict[str, dict] = {}
        for hit in self.tri.search(query):
            try:
                n = self.tri.note(hit["noteId"])
            except TriliumError as e:
                if e.status == 404:
                    log.info("Ignoring search hit %s for %s: note no longer exists", hit["noteId"], key)
                    continue
                raise
            if note_labels(n).get(label, {}).get("value") == key:
                self._remember(found, key, n, kind)
        return found.get(key)

    # -------------------------------------------------------------- template relation
    def _fix_template_relation(self, nid: str, attributes: list[dict], tpl: "Template") -> bool:
        """Ensure the note's own ~template relations are exactly [tpl]. Trilium can add others by
        itself (e.g. a ~child:template on a parent). Returns True if anything changed."""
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

    # -------------------------------------------------------------- attachments
    _ROLE_ORDER = {JSON_MIME: 0, ANALYSIS_MIME: 2}

    @staticmethod
    def _describe(att: dict) -> str:
        return {JSON_MIME: "Garmin Summary", ANALYSIS_MIME: "Analysis"}.get(att.get("mime"), "Activity File")

    def _with_files(self, doc: Doc, nid: str, atts, kind: str) -> Doc:
        """Append a table of the sync's attachments. Trilium erases attachments that aren't referenced
        from their note's text after a timeout (eraseUnusedAttachmentsAfterSeconds, 30 days by default),
        and these links are also how later syncs know which attachments are theirs (files.py)."""
        ours = sorted(atts, key=lambda a: (self._ROLE_ORDER.get(a.get("mime"), 1), a.get("title", "")))
        if not ours:
            return doc
        out = Doc(list(doc.blocks))
        return out.h(2, "Files").table(["Contents", "Attachment"], [
            [self._describe(a), Link(attachment_href(nid, a["attachmentId"]), a.get("title", ""))]
            for a in ours])

    # -------------------------------------------------------------- generic note upsert
    def _upsert(self, *, kind: str, existing: dict | None, parent: str | None, title: str, position: int,
                tpl: Template, doc: Doc, lbls: dict[str, str], managed: tuple[str, ...],
                attachments: list[tuple[str, str, str, bytes]],
                always_attach: list[tuple[str, str, str, bytes]] = (), keep_renamed: bool = False) -> dict:
        """lbls/managed use internal names; they're prefixed here. Attachments are (role, title, mime,
        bytes); an existing attachment of the sync's with that role is replaced in place.

        keep_renamed: `title` is also stored in #garminName. A note whose title no longer matches that
        label was renamed by the user, so its title is left alone; otherwise it follows `title`."""
        generated = tpl.fmt.render(doc)
        tl = to_trilium({**lbls, "renderStamp": _labels.render_stamp(tpl.note_id)})
        digest = _hash(generated, tl, title, tpl.note_id, _labels.RENDER_VERSION,
                       [(r, t, m, hashlib.sha256(b).hexdigest()) for r, t, m, b in attachments])
        tl[tname("syncHash")] = digest
        have_labels = note_labels(existing) if existing else {}
        labels_intact = all(have_labels.get(k, {}).get("value") == v for k, v in tl.items())
        if existing and labels_intact and not self.force:
            if self._fix_template_relation(existing["noteId"], existing.get("attributes", []), tpl):
                self.res.updated.append(f"{kind} {title} (template link)")
            else:
                self.res.unchanged += 1
            return existing

        if existing is None:
            # Create, upload attachments, then write the content (which links the attachments).
            note = self.tri.create_note(parent, title, merge(tpl.fmt, generated, None, tpl.user_section),
                                        tpl.fmt.note_type, tpl.fmt.mime, position)
            nid = note["noteId"]
            for name, value in tl.items():
                self.tri.add_attribute(nid, "label", name, value)
            # Re-read: Trilium may already have attached a template (e.g. from a parent's ~child:template).
            self._fix_template_relation(nid, self.tri.note(nid).get("attributes", []), tpl)
            atts = [self.tri.put_attachment(nid, t, m, b) for _, t, m, b in [*attachments, *always_attach]]
            if atts:
                self.tri.set_content(nid, merge(tpl.fmt, tpl.fmt.render(self._with_files(doc, nid, atts, kind)),
                                                None, tpl.user_section))
            self.res.created.append(f"{kind} {title}")
            return note

        nid = existing["noteId"]
        wrote = False
        if existing.get("title") != title:
            last = note_labels(existing).get(tname("name"), {}).get("value") if keep_renamed else None
            if keep_renamed and existing.get("title") != (last or title):
                if last is None:  # written before #garminName existed: can't tell, so keep it and say so
                    self.res.warnings.append(f"{kind} '{existing.get('title')}': title differs from the Garmin "
                                             f"name '{title}'; kept it as a rename of yours")
            else:
                self.tri.set_title(nid, title)
                wrote = True
        # Attachments first, so the content saved below links every one of them. An attachment whose
        # bytes are already identical isn't rewritten; the user's own attachments are never touched.
        files = self.note_files(existing, kind)
        owned = dict(files.owned)
        for role, t, m, b in attachments:
            have = owned.get(role)
            if have and self.tri.attachment_content(have["attachmentId"]) == b:
                continue
            att = self.tri.put_attachment(nid, t, m, b, attachment_id=have["attachmentId"] if have else None)
            owned[role] = have or att
            wrote = True
        current = files.content
        new = merge(tpl.fmt, tpl.fmt.render(self._with_files(doc, nid, owned.values(), kind)), current, tpl.user_section)
        if new is None:
            self.res.warnings.append(f"{kind} '{existing.get('title')}' has no 'Notes' heading - left its content "
                                     "unchanged (labels still updated). Add the heading to resume updates; until "
                                     "then Trilium may erase this note's attachments after its timeout.")
        elif new != current:
            self.tri.set_content(nid, new)
            wrote = True
        have = note_labels(existing)
        for name, value in tl.items():
            if name not in have:
                self.tri.add_attribute(nid, "label", name, value)
                wrote = True
            elif have[name].get("value") != value:
                self.tri.set_attribute_value(nid, have[name]["attributeId"], value)
                wrote = True
        for name in {tname(m) for m in managed}:
            if name in have and name not in tl:
                self.tri.delete_attribute(nid, have[name]["attributeId"])
                wrote = True
        # Point ~template at the right template (it changes if the type->template mapping changes).
        wrote |= self._fix_template_relation(nid, existing.get("attributes", []), tpl)
        self._files.pop(nid, None)
        if wrote:
            self.res.updated.append(f"{kind} {title}")
        else:
            self.res.unchanged += 1
        return existing

    # -------------------------------------------------------------- days
    def publish_day(self, d: str, raw: dict, existing: dict | None = None) -> dict:
        try:
            return self._publish_day(d, raw, existing)
        finally:
            if existing:
                self._files.pop(existing["noteId"], None)

    def _publish_day(self, d: str, raw: dict, existing: dict | None) -> dict:
        day = date.fromisoformat(d)
        lbls = day_labels(d, raw)
        # All-day calendar event, titled with the day's key numbers (the tree keeps "16 - Wednesday").
        lbls.update({"startDate": d, "summaryTitle": day_summary_title(lbls),
                     "calendar:title": tname("summaryTitle")})
        title = f"{day.day:02d} - {calendar.day_name[day.weekday()]}"
        existing = existing or self._day_note(d)
        parent = None if existing else self._month_folder(day)
        attach = [(SUMMARY, "garmin-daily.json", "application/json",
                   json.dumps(raw, indent=1, sort_keys=True, default=str).encode())] if raw else []
        note = self._upsert(kind="day", existing=existing, parent=parent, title=title, position=day.day * 10,
                            tpl=self.day_tpl, doc=day_doc(lbls), lbls=lbls, managed=DAY_LABELS + RETIRED_DAY_LABELS,
                            attachments=attach)
        return note

    # -------------------------------------------------------------- activities
    def _original_for(self, a: dict, existing: dict | None, download: bool = True, fresh: bool = False
                      ) -> tuple[str | None, bytes | None, str, str | None, bool]:
        """(filename, bytes, kind, error, already_attached). Re-uses the sync's original-file attachment
        if the note has one, otherwise (if `download`) downloads the original file (FIT, TCX, GPX, ...)
        from Garmin. With `fresh` (pull + force) it always downloads; a differing file then replaces
        the stored one in place."""
        stored = self.note_files(existing, "activity").owned.get(ORIGINAL) if existing else None
        if stored and not (fresh and download):
            data = self.tri.attachment_content(stored["attachmentId"])
            return stored.get("title"), data, activity_files.sniff(stored.get("title", ""), data), None, True
        if not download:
            return None, None, "other", None, False
        try:
            blob = self.garmin.request(f"/download-service/files/activity/{a['activityId']}", raw=True)
            if not blob:
                return None, None, "other", "Garmin returned no file", False
            name, data, kind = activity_files.extract_original(blob, str(a["activityId"]))
            return name, data, kind, None, False
        except (GarminApiError, ValueError, OSError, zipfile.BadZipFile) as e:
            return None, None, "other", str(e)[:200], False

    def publish_activity(self, a: dict, existing: dict | None, download: bool = True,
                         stored_chain: list[str] | None = None) -> None:
        try:
            self._publish_activity(a, existing, download, stored_chain)
        finally:
            if existing:
                self._files.pop(existing["noteId"], None)

    def _publish_activity(self, a: dict, existing: dict | None, download: bool,
                          stored_chain: list[str] | None) -> None:
        aid = str(a["activityId"])
        tpl, _ = self.templates.resolve(a, stored_chain)
        summary_hash = _hash(a, activity_files.PARSER_VERSION, _labels.RENDER_VERSION, tpl.note_id)
        # Cheap check first: unchanged Garmin summary + same template + correct calendar placement ->
        # skip without downloading anything.
        have = note_labels(existing) if existing else {}
        expected = activity_labels(a, None)
        # Every label that comes from Garmin's summary must still be as written (catches hand edits,
        # e.g. an activity dragged on the calendar). File-derived labels (zones, decoupling) aren't
        # re-checked here.
        placed = all(have.get(tname(k), {}).get("value") == v for k, v in expected.items())
        if (not self.force and existing and placed and have.get(tname("summaryHash"), {}).get("value") == summary_hash
                and not self.sets_csv_changed(existing)):
            if self._fix_template_relation(existing["noteId"], existing.get("attributes", []), tpl):
                self.res.updated.append(f"activity {existing.get('title')} (template link)")
            else:
                self.res.unchanged += 1
            return
        name, data, kind, err, attached = self._original_for(a, existing, download, fresh=self.force)
        missing = bool(existing and data is None and not download)
        if missing:  # marked for retry below, so the next --pull-garmin downloads it
            self.res.warnings.append(f"activity {aid}: no original file attached (run with --pull-garmin to "
                                     "download it again); rendered without file analysis")
        analysis, note = None, None
        if data and kind in activity_files.ANALYSABLE:
            try:
                analysis = activity_files.analyse(data, kind)
            except Exception as e:  # malformed or unusual file: still publish the summary
                err = f"{kind.upper()} file could not be analysed: {type(e).__name__}: {e}"[:200]
        elif data:
            note = ("The original file is in a format that can't be analysed; detailed analysis (splits, "
                    "laps, zones) is available for FIT, TCX and GPX files.")
        if err:
            self.res.warnings.append(f"activity {aid}: {err}")
        lbls = activity_labels(a, analysis)
        edited, edited_file, csv_fp = self._edited_sets(existing, aid) if existing else (None, None, None)
        sets_used = edited or (analysis or {}).get("sets")
        if sets_used:
            lbls["sets"] = str(len(sets_used))
        if csv_fp:
            lbls["setsCsv"] = csv_fp
        start = datetime.fromisoformat(str(a.get("startTimeLocal"))[:19].replace(" ", "T"))
        day_key = start.date().isoformat()
        parent = None
        if existing is None:
            day = self._day_note(day_key)  # resolved at insertion time
            if day is None:
                self.res.warnings.append(f"activity {aid}: its day note {day_key} didn't exist; created it")
                day = self.publish_day(day_key, self.raw_days.get(day_key, {}))
            parent = day["noteId"]
        title = str(a.get("activityName") or lbls.get("activityType", "Activity").replace("_", " ").title())
        # Garmin's data exactly as received; everything derived goes in a separate attachment.
        attach = [(SUMMARY, "garmin-activity.json", JSON_MIME,
                   json.dumps(a, indent=1, sort_keys=True, default=str).encode()),
                  (ANALYSIS, ANALYSIS_TITLE, ANALYSIS_MIME,
                   json.dumps({"file_analysis": analysis, "type_chain": self.templates.chain(a) or stored_chain},
                              indent=1, sort_keys=True, default=str).encode())]
        original = [(ORIGINAL, name, activity_files.MIMES.get(kind, activity_files.MIMES["other"]), data)] if data and not attached else []
        lbls["summaryHash"] = summary_hash if not (err or missing) else "retry"
        lbls["name"] = title  # the Garmin name last written: tells a rename in Trilium from one in Garmin
        self._upsert(kind="activity", existing=existing, parent=parent, title=title,
                     position=start.hour * 100 + start.minute, tpl=tpl,
                     doc=activity_doc(a, lbls, analysis, err, note, edited, edited_file), lbls=lbls,
                     managed=ACTIVITY_LABELS + RETIRED_ACTIVITY_LABELS, attachments=attach + (original if existing else []),
                     always_attach=original if existing is None else [], keep_renamed=True)
