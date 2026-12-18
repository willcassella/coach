"""Which of a note's attachments belong to the sync.

The sync links every attachment it manages from the generated part of the note (the "Files" list
above "Notes"); it has to anyway, or Trilium erases them after eraseUnusedAttachmentsAfterSeconds.
That list is the record of ownership: an attachment is the sync's if it is attached to this note
and linked from the generated part. Anything else - whatever it's called, and even if it's linked
from your Notes section - is yours and is never read, analysed, replaced or listed by the sync.

Roles, told apart by MIME type (so renaming an attachment doesn't matter):
- "summary": Garmin's data exactly as received (garmin-daily.json / garmin-activity.json)
- "original": the activity file downloaded from Garmin (FIT, TCX, GPX, ...)
- "analysis": what the sync derived from them (coach-analysis.json: file analysis, type hierarchy)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .render import _HTML_NOTES, _MD_NOTES

SUMMARY, ORIGINAL, ANALYSIS = "summary", "original", "analysis"
SUMMARY_TITLE = {"day": "garmin-daily.json", "activity": "garmin-activity.json"}
ANALYSIS_TITLE = "coach-analysis.json"
JSON_MIME = "application/json"
ANALYSIS_MIME = "application/vnd.coach-analysis+json"
# garmin-activity.json used to wrap Garmin's data with derived data under these keys.
LEGACY_ACTIVITY_KEYS = {"summary", "file_analysis", "type_chain", "edited_sets", "edited_sets_file"}
# Only used to take over attachments on notes that link none (see owned_files).
LEGACY_ORIGINAL_EXTS = (".fit", ".tcx", ".gpx", ".bin")

_LINK = re.compile(r"attachmentId=([A-Za-z0-9_]+)")
_FILES_HTML = re.compile(r"<h2\b[^>]*>\s*(?:<[^>]+>\s*)*Files\s*(?:<[^>]+>\s*)*</h2>", re.I)
_FILES_MD = re.compile(r"^##\s+Files\s*$", re.M)
_ANY_H2 = re.compile(r"<h2\b|^##\s", re.I | re.M)


class AmbiguousFiles(ValueError):
    """The sync can't tell which attachments are its own; the note is left alone."""


@dataclass
class NoteFiles:
    content: str
    attachments: list[dict]
    owned: dict[str, dict] = field(default_factory=dict)   # role -> attachment record
    problem: str | None = None


def generated_part(content: str) -> str:
    """The part of a note the sync writes: everything before the Notes heading. A note without that
    heading isn't updated by the sync, so there only its "Files" list (if any) is trusted."""
    starts = [m.start() for r in (_HTML_NOTES, _MD_NOTES) if (m := r.search(content))]
    if starts:
        return content[:min(starts)]
    m = _FILES_HTML.search(content) or _FILES_MD.search(content)
    if not m:
        return ""
    nxt = _ANY_H2.search(content, m.end())
    return content[m.start():nxt.start() if nxt else len(content)]


def _role(att: dict) -> str:
    mime = att.get("mime")
    return SUMMARY if mime == JSON_MIME else ANALYSIS if mime == ANALYSIS_MIME else ORIGINAL


def owned_files(content: str | None, attachments: list[dict], kind: str) -> NoteFiles:
    """kind: "day" or "activity"."""
    content = content or ""
    ids = set(_LINK.findall(generated_part(content)))
    files = NoteFiles(content, attachments)
    linked = [a for a in attachments if a.get("attachmentId") in ids]
    if linked:
        for att in linked:
            role = _role(att)
            if role in files.owned or (role != SUMMARY and kind != "activity"):
                files.problem = f"its Files list links more than one {role} attachment"
                return files
            files.owned[role] = att
        return files
    # Nothing linked: a note written before ownership came from the links (or a copy of another note,
    # whose links point at the other note's attachments), or a sync interrupted between uploading an
    # attachment and linking it. Take over by name, but only if there's no doubt which ones.
    summaries = [a for a in attachments if a.get("title") == SUMMARY_TITLE[kind]]
    originals = [a for a in attachments if kind == "activity"
                 and a.get("title", "").lower().endswith(LEGACY_ORIGINAL_EXTS)]
    analyses = [a for a in attachments if kind == "activity" and a.get("mime") == ANALYSIS_MIME]
    for role, found in ((SUMMARY, summaries), (ORIGINAL, originals), (ANALYSIS, analyses)):
        if len(found) > 1:
            names = ", ".join(sorted(a.get("title", "?") for a in found))
            files.problem = (f"it links no attachments and has several that could be the {role} ({names}); "
                             "link the sync's own one under a 'Files' heading above 'Notes', or remove the extra ones")
            return files
        if found:
            files.owned[role] = found[0]
    return files


def sets_csvs(files: NoteFiles) -> list[dict]:
    """The user's CSV attachments (candidates for Garmin Connect's sets export), oldest first."""
    ours = {a["attachmentId"] for a in files.owned.values()}
    return sorted((a for a in files.attachments
                   if a.get("title", "").lower().endswith(".csv") and a["attachmentId"] not in ours),
                  key=lambda a: a.get("utcDateModified") or "")
