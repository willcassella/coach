"""Original activity files (FIT, TCX, GPX): format detection and analysis.

Produces coaching-relevant aggregates (laps, splits, zones, decoupling, sets) plus start/end
positions; the full track stays in the attached original file."""

from __future__ import annotations

import io
import zipfile

from .common import SPLIT_M
from .fit import decode, summarise
from .gpx import summarise_gpx
from .tcx import summarise_tcx
from .version import PARSER_VERSION

__all__ = ["ANALYSABLE", "SPLIT_M", "MIMES", "PARSER_VERSION", "analyse", "decode", "extract_original",
           "sniff", "summarise", "summarise_gpx", "summarise_tcx"]

MIMES = {"fit": "application/vnd.ant.fit", "tcx": "application/vnd.garmin.tcx+xml",
         "gpx": "application/gpx+xml", "other": "application/octet-stream"}


ANALYSABLE = ("fit", "tcx", "gpx")


def sniff(name: str, data: bytes) -> str:
    """'fit' | 'tcx' | 'gpx' | 'other', by content first, then extension."""
    if len(data) >= 12 and data[8:12] == b".FIT":
        return "fit"
    head = data[:4096].lower()
    if b"trainingcenterdatabase" in head:
        return "tcx"
    if b"<gpx" in head:
        return "gpx"
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    return ext if ext in MIMES else "other"


def extract_original(blob: bytes, activity_id: str) -> tuple[str, bytes, str]:
    """Garmin's download endpoint returns a ZIP holding the originally uploaded file (FIT for watch
    recordings; TCX/GPX/... for imports). Returns (filename, bytes, kind)."""
    if blob[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            # Prefer a file we can analyse if the ZIP holds several.
            names.sort(key=lambda n: (sniff(n, b"") not in ANALYSABLE, n))
            if not names:
                raise ValueError("empty activity archive")
            name, data = names[0].rsplit("/", 1)[-1], zf.read(names[0])
    else:
        name, data = f"{activity_id}", blob
    kind = sniff(name, data)
    if "." not in name:
        name = f"{name}.{kind if kind != 'other' else 'bin'}"
    return name, data, kind


def analyse(data: bytes, kind: str) -> dict | None:
    """Summary for FIT/TCX/GPX (None for formats we don't analyse). HR zones are only reported when
    the file itself carries time-in-zone data (FIT from a Garmin watch)."""
    if kind == "fit":
        return {**summarise(data), "source_format": "fit"}
    if kind == "tcx":
        return summarise_tcx(data)
    if kind == "gpx":
        return summarise_gpx(data)
    return None
