"""Synthetic TCX / GPX files for tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def run_tcx(start: datetime, minutes: int = 40, miles: float = 4.0) -> bytes:
    total = miles * 1609.344
    secs = minutes * 60
    pts = []
    for t in range(0, secs + 1, 10):
        frac = t / secs
        ts = (start + timedelta(seconds=t)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        pts.append(f"""<Trackpoint><Time>{ts}</Time><Position><LatitudeDegrees>45.5</LatitudeDegrees>
<LongitudeDegrees>-122.6</LongitudeDegrees></Position><AltitudeMeters>{30 + 5 * frac:.1f}</AltitudeMeters>
<DistanceMeters>{total * frac:.1f}</DistanceMeters><HeartRateBpm><Value>{int(130 + 25 * frac)}</Value></HeartRateBpm>
</Trackpoint>""")
    half = len(pts) // 2
    lap = lambda tp, n: f"""<Lap StartTime="{start.isoformat()}"><TotalTimeSeconds>{secs / 2}</TotalTimeSeconds>
<DistanceMeters>{total / 2:.1f}</DistanceMeters><Calories>{250 + n}</Calories>
<AverageHeartRateBpm><Value>{140 + 10 * n}</Value></AverageHeartRateBpm>
<MaximumHeartRateBpm><Value>{150 + 10 * n}</Value></MaximumHeartRateBpm><Track>{"".join(tp)}</Track></Lap>"""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
<Activities><Activity Sport="Running"><Id>{start.isoformat()}</Id>{lap(pts[:half], 0)}{lap(pts[half:], 1)}</Activity></Activities>
</TrainingCenterDatabase>""".encode()


def walk_gpx(start: datetime) -> bytes:
    return f"""<?xml version="1.0"?><gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
<trk><name>Walk</name><trkseg><trkpt lat="45.5" lon="-122.6"><time>{start.isoformat()}</time></trkpt></trkseg></trk></gpx>""".encode()


def run_gpx(start: datetime, minutes: int = 40) -> bytes:
    """A GPX track heading north at ~2.9 m/s, with Garmin's HR extension and elevation."""
    pts = []
    for t in range(0, minutes * 60 + 1, 10):
        frac = t / (minutes * 60)
        ts = (start + timedelta(seconds=t)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        pts.append(f"""<trkpt lat="{45.5 + 0.00026 * (t / 10):.6f}" lon="-122.6"><ele>{20 + 8 * frac:.1f}</ele>
<time>{ts}</time><extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>{int(120 + 30 * frac)}</gpxtpx:hr>
</gpxtpx:TrackPointExtension></extensions></trkpt>""")
    return f"""<?xml version="1.0"?><gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1"
xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1"><trk><name>Walk</name><trkseg>
{"".join(pts)}</trkseg></trk></gpx>""".encode()
