"""Build small synthetic FIT files with Garmin's FIT SDK, for tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from garmin_fit_sdk import Encoder, Profile

M = Profile["mesg_num"]


def run_fit(start: datetime, minutes: int = 40, miles: float = 4.5) -> bytes:
    """A steady run with HR drifting upward, GPS, laps every mile, and time-in-zone."""
    enc = Encoder()
    enc.write_mesg({"mesg_num": M["FILE_ID"], "type": "activity", "manufacturer": "garmin",
                    "product": 1, "time_created": start, "serial_number": 1234})
    total_m = miles * 1609.344
    secs = minutes * 60
    lap_start, lap_idx, lap_hr = start, 0, []
    for t in range(0, secs + 1, 5):
        frac = t / secs
        hr = int(135 + 20 * frac + (5 if (t // 60) % 7 == 0 else 0))
        dist = total_m * frac
        ts = start + timedelta(seconds=t)
        enc.write_mesg({"mesg_num": M["RECORD"], "timestamp": ts, "heart_rate": hr, "distance": dist,
                        "enhanced_speed": total_m / secs, "enhanced_altitude": 20 + 10 * frac,
                        "cadence": 85, "position_lat": 452000000, "position_long": -1460000000})
        lap_hr.append(hr)
        if dist >= (lap_idx + 1) * 1609.344 - 1e-6 or t == secs:
            lap_end = ts
            enc.write_mesg({"mesg_num": M["LAP"], "message_index": lap_idx, "timestamp": lap_end,
                            "start_time": lap_start,
                            "total_elapsed_time": (lap_end - lap_start).total_seconds(),
                            "total_timer_time": (lap_end - lap_start).total_seconds(),
                            "total_distance": min(1609.344, dist - lap_idx * 1609.344),
                            "avg_heart_rate": sum(lap_hr) // len(lap_hr), "max_heart_rate": max(lap_hr)})
            lap_idx, lap_start, lap_hr = lap_idx + 1, lap_end, []
    end = start + timedelta(seconds=secs)
    enc.write_mesg({"mesg_num": M["TIME_IN_ZONE"], "timestamp": end, "reference_mesg": "session",
                    "reference_index": 0, "time_in_hr_zone": [60, 300, 1200, 780, 60, 0],
                    "hr_zone_high_boundary": [100, 120, 140, 155, 170, 190]})
    enc.write_mesg({"mesg_num": M["SESSION"], "timestamp": end, "start_time": start, "sport": "running",
                    "total_elapsed_time": secs, "total_timer_time": secs, "total_distance": total_m,
                    "avg_heart_rate": 145, "max_heart_rate": 160, "total_ascent": 10, "total_calories": 520})
    enc.write_mesg({"mesg_num": M["ACTIVITY"], "timestamp": end, "num_sessions": 1,
                    "total_timer_time": secs, "type": "manual"})
    return enc.close()


def strength_fit(start: datetime) -> bytes:
    enc = Encoder()
    enc.write_mesg({"mesg_num": M["FILE_ID"], "type": "activity", "manufacturer": "garmin",
                    "product": 1, "time_created": start, "serial_number": 1234})
    t = start
    sets = [("bench_press", 8, 60.0), ("bench_press", 8, 60.0), ("squat", 5, 100.0)]
    for i, (cat, reps, kg) in enumerate(sets):
        enc.write_mesg({"mesg_num": M["SET"], "timestamp": t + timedelta(seconds=40), "start_time": t,
                        "message_index": i * 2, "set_type": "active", "duration": 40.0,
                        "repetitions": reps, "weight": kg, "category": [cat]})
        t += timedelta(seconds=40)
        enc.write_mesg({"mesg_num": M["SET"], "timestamp": t + timedelta(seconds=90), "start_time": t,
                        "message_index": i * 2 + 1, "set_type": "rest", "duration": 90.0})
        t += timedelta(seconds=90)
    enc.write_mesg({"mesg_num": M["SESSION"], "timestamp": t, "start_time": start, "sport": "training",
                    "sub_sport": "strength_training", "total_elapsed_time": (t - start).total_seconds(),
                    "total_timer_time": (t - start).total_seconds(), "avg_heart_rate": 110})
    enc.write_mesg({"mesg_num": M["ACTIVITY"], "timestamp": t, "num_sessions": 1,
                    "total_timer_time": (t - start).total_seconds(), "type": "manual"})
    return enc.close()


if __name__ == "__main__":
    from garmin_fit_sdk import Decoder, Stream
    data = run_fit(datetime(2026, 12, 12, 15, 2, tzinfo=timezone.utc))
    msgs, errs = Decoder(Stream.from_byte_array(bytearray(data))).read()
    print("errors", errs, {k: len(v) for k, v in msgs.items()})
    print("lap0", msgs["lap_mesgs"][0])
    print("tiz", msgs["time_in_zone_mesgs"][0])
    s = strength_fit(datetime(2026, 12, 12, 2, 10, tzinfo=timezone.utc))
    m2, e2 = Decoder(Stream.from_byte_array(bytearray(s))).read()
    print("errors", e2, m2["set_mesgs"][:2], m2["session_mesgs"][0].get("sub_sport"))
