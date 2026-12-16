"""Load the athlete profile from a Trilium shared note (or any URL), falling back to a local file.

The `athlete_profile` secret file holds the share URL on its first line, and optionally
`username:password` on the second line if the note uses Trilium's #shareCredentials.
Use the note's raw form (append ?raw, or add the #shareRaw label) so Trilium returns the note
content rather than a rendered page.
"""

from __future__ import annotations

import base64
import logging
import re
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

log = logging.getLogger(__name__)

CACHE_SECONDS = 300
_cache: dict[str, tuple[float, str]] = {}


def _read_secret(path: Path) -> tuple[str | None, str | None]:
    if not path.is_file():
        return None, None
    lines = [l.strip() for l in path.read_text().splitlines() if l.strip() and not l.strip().startswith("#")]
    if not lines:
        return None, None
    url = lines[0]
    creds = lines[1] if len(lines) > 1 and ":" in lines[1] else None
    return url, creds


class _TextExtractor(HTMLParser):
    """Rough HTML -> Markdown-ish text, in case the note is a Trilium rich-text (HTML) note."""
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


def _to_text(body: str, content_type: str) -> str:
    looks_html = "html" in content_type or re.match(r"\s*<(p|h[1-6]|div|ul|ol|table|figure|span)\b", body, re.I)
    if not looks_html:
        return body.strip()
    parser = _TextExtractor()
    parser.feed(body)
    return parser.text()


def _fetch(url: str, creds: str | None) -> str:
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    headers = {"User-Agent": "garmin-coach/1.0", "Accept": "text/plain, text/markdown, text/html;q=0.9, */*;q=0.5"}
    if creds:
        headers["Authorization"] = "Basic " + base64.b64encode(creds.encode()).decode()
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as resp:
        body = resp.read().decode("utf-8", "replace")
        ctype = resp.headers.get("Content-Type", "")
    if re.search(r"<html|<!doctype", body[:500], re.I):
        raise ValueError("got a rendered web page, not the note content - add ?raw to the share URL")
    text = _to_text(body, ctype)
    _cache[url] = (time.time(), text)
    return text


def load_profile(secret_path: Path, fallback_path: Path) -> dict:
    """Return {"text", "source", and "warning" if the remote source failed}."""
    url, creds = _read_secret(secret_path)
    warning = None
    if url:
        try:
            return {"text": _fetch(url, creds), "source": "trilium"}
        except (urllib.error.URLError, OSError, ValueError) as e:
            if isinstance(e, urllib.error.HTTPError):
                reason = f"HTTP {e.code} {e.reason}" + (
                    " - check the username:password line" if e.code in (401, 403) else "")
            else:
                reason = getattr(e, "reason", None) or e
            # Never echo the URL: the share id grants read access.
            warning = f"Could not load the athlete profile from Trilium ({type(e).__name__}: {reason})."
            log.warning(warning)
    try:
        text = fallback_path.read_text()
        out = {"text": text, "source": "local file"}
        if warning:
            out["warning"] = warning + " Using the local fallback file, which may be out of date."
        return out
    except OSError:
        return {"text": None, "source": None,
                "warning": (warning or "No athlete profile configured.") +
                           " Ask the user about their goals, diet and injuries."}
