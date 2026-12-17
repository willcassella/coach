"""Load the athlete profile note from Trilium over ETAPI (read-only).

The note is identified by FITNESS_PROFILE_NOTE_ID. Markdown/code notes are returned as-is; Trilium
rich-text (HTML) notes are converted to Markdown-style text for the model.
"""

from __future__ import annotations

import logging
import re
from html.parser import HTMLParser

from .config import Settings
from .trilium import Trilium, TriliumError

log = logging.getLogger(__name__)


class _TextExtractor(HTMLParser):
    """Rough HTML -> Markdown-ish text for Trilium rich-text notes."""
    BLOCK = {"p", "div", "br", "tr", "table", "ul", "ol", "blockquote", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("ul", "ol"):
            self.depth += 1
        if re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n" + "  " * max(0, self.depth - 1) + "- ")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("ul", "ol"):
            self.depth = max(0, self.depth - 1)
        if tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("p", "div", "tr", "table") or re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n")

    def handle_data(self, data):
        self.out.append(data)

    def text(self) -> str:
        return re.sub(r"\n{3,}", "\n\n", "".join(self.out)).strip()


def html_to_text(body: str) -> str:
    parser = _TextExtractor()
    parser.feed(body)
    return parser.text()


def load_profile(settings: Settings) -> dict:
    """{"text", "title", "source"} or {"text": None, "warning": ...}."""
    note_id = settings.profile_note_id
    if not note_id:
        return {"text": None, "source": None,
                "warning": "No athlete profile configured (FITNESS_PROFILE_NOTE_ID). "
                           "Ask the user about their goals, diet and injuries."}
    try:
        tri = Trilium(settings.trilium_url, settings.trilium_token(settings.trilium_coach_token_file),
                      note_id, read_only=True)
        note = tri.note(note_id)
        content = tri.content(note_id)
    except (TriliumError, RuntimeError) as e:
        log.warning("Could not load athlete profile: %s", e)
        return {"text": None, "source": None,
                "warning": f"Could not load the athlete profile from Trilium ({e}). "
                           "Ask the user about their goals, diet and injuries."}
    text = html_to_text(content) if note.get("type") == "text" else content.strip()
    return {"text": text, "title": note.get("title"), "source": "trilium"}
