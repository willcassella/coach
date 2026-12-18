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
ANALYSIS_TITLE = "coach-analysis.json"
JSON_MIME = "application/json"
ANALYSIS_MIME = "application/vnd.coach-analysis+json"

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
    # Only links to attachments that are on this note count: a copied note's links point at the other
    # note's attachments, so it gets its own. If a sync is interrupted between uploading an attachment
    # and linking it, that attachment is never owned (and Trilium erases it, unlinked, later).
    for att in (a for a in attachments if a.get("attachmentId") in ids):
        role = _role(att)
        if role in files.owned or (role != SUMMARY and kind != "activity"):
            files.problem = f"its Files list links more than one {role} attachment"
            return files
        files.owned[role] = att
    return files

def sets_csvs(files: NoteFiles) -> list[dict]:
    """The user's CSV attachments (candidates for Garmin Connect's sets export), oldest first."""
    ours = {a["attachmentId"] for a in files.owned.values()}
    return sorted((a for a in files.attachments
                   if a.get("title", "").lower().endswith(".csv") and a["attachmentId"] not in ours),
                  key=lambda a: a.get("utcDateModified") or "")
