"""Load the athlete profile note from Trilium over ETAPI (read-only).

The note is identified by FITNESS_PROFILE_NOTE_ID. Markdown/code notes are returned as-is; Trilium
rich-text (HTML) notes are converted to Markdown for the model.
"""

from __future__ import annotations

import logging
import re
from html.parser import HTMLParser

from ..config import Settings
from .client import Trilium, TriliumError

log = logging.getLogger(__name__)


class _Markdown(HTMLParser):
    """Trilium rich text (CKEditor HTML) -> Markdown.

    Source whitespace is collapsed the way a browser would, so pretty-printed and compact HTML give
    the same result. Breaks are requested as "at least N newlines" so nested blocks never stack up
    into stray blank lines: list items are separated by one newline, other blocks by a blank line.
    """

    HEADING = re.compile(r"h([1-6])")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.buf = ""
        self.lists: list[list] = []   # [tag, item count, indent, current item's content column]
        self.pre = 0
        self.item_start = False       # just wrote a list marker; swallow the next block break
        self.hrefs: list[str | None] = []
        self.fresh = True             # at the start of a line or just after a prefix ("## ", "- ", "> ")

    # -- output helpers
    def _break(self, n: int) -> None:
        if self.item_start or not self.buf:
            return
        self.buf = self.buf.rstrip(" ")
        have = len(self.buf) - len(self.buf.rstrip("\n"))
        self.buf += "\n" * max(0, n - have)
        self.fresh = True

    def _block(self) -> None:
        self._break(1 if self.lists else 2)

    def _write(self, text: str, prefix: bool = False) -> None:
        self.buf += text
        self.fresh = prefix or text.endswith("\n")

    # -- parser callbacks
    def handle_starttag(self, tag, attrs):
        h = self.HEADING.fullmatch(tag)
        if h:
            self._block()
            self._write("#" * int(h.group(1)) + " ", prefix=True)
        elif tag in ("p", "div"):
            self._block()
        elif tag in ("ul", "ol"):
            self._block()
            indent = self.lists[-1][3] if self.lists else 0
            self.lists.append([tag, 0, indent, indent])
        elif tag == "li" and self.lists:
            self.item_start = False
            self._break(1)
            lst = self.lists[-1]
            lst[1] += 1
            marker = f"{lst[1]}. " if lst[0] == "ol" else "- "
            lst[3] = lst[2] + len(marker)   # nested lists line up under this item's text
            self._write(" " * lst[2] + marker, prefix=True)
            self.item_start = True
        elif tag == "br":
            self.item_start = False
            self._break(1)
        elif tag in ("strong", "b"):
            self._write("**")
        elif tag in ("em", "i"):
            self._write("*")
        elif tag == "code" and not self.pre:
            self._write("`")
        elif tag == "a":
            href = dict(attrs).get("href")
            self.hrefs.append(href if href and not href.startswith("#") else None)
            if self.hrefs[-1]:
                self._write("[")
        elif tag == "pre":
            self._block()
            self._write("```\n")
            self.pre += 1
        elif tag == "blockquote":
            self._block()
            self._write("> ", prefix=True)
        elif tag == "tr":
            self._break(1)
            self._write("|")
        elif tag in ("td", "th"):
            self._write(" ")
        elif tag == "table":
            self._block()
        elif tag == "hr":
            self._block()
            self._write("---")
            self._block()

    def handle_endtag(self, tag):
        if self.HEADING.fullmatch(tag) or tag in ("p", "div", "blockquote", "table"):
            self._block()
        elif tag in ("ul", "ol") and self.lists:
            self.lists.pop()
            self.item_start = False
            self._block()
        elif tag == "li":
            self.item_start = False
        elif tag in ("strong", "b"):
            self._write("**")
        elif tag in ("em", "i"):
            self._write("*")
        elif tag == "code" and not self.pre:
            self._write("`")
        elif tag == "a" and self.hrefs:
            href = self.hrefs.pop()
            if href:
                self._write(f"]({href})")
        elif tag == "pre" and self.pre:
            self.pre -= 1
            self.buf = self.buf.rstrip("\n") + "\n```"
            self._block()
        elif tag in ("td", "th"):
            self._write(" |")

    def handle_data(self, data):
        if self.pre:
            self._write(data)
            return
        text = re.sub(r"\s+", " ", data)
        if self.fresh:
            text = text.lstrip()
        if text:
            self.item_start = False
            self._write(text)

    def text(self) -> str:
        lines = [line.rstrip() for line in self.buf.split("\n")]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(body: str) -> str:
    parser = _Markdown()
    parser.feed(body)
    parser.close()
    return parser.text()


def load_profile(settings: Settings) -> dict:
    """{"text", "title", "source"} or {"text": None, "warning": ...}."""
    note_id = settings.profile_note_id
    if not note_id:
        return {"text": None, "source": None,
                "warning": "No athlete profile configured (FITNESS_PROFILE_NOTE_ID). "
                           "Ask the user about their goals, diet and injuries."}
    try:
        tri = Trilium(settings.trilium_url, settings.trilium_token(),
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
