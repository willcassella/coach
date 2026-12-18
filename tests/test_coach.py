"""Coach MCP tools reading the data the sync wrote to (fake) Trilium.  Run: python -m tests.test_coach"""

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

from tests import fake_trilium as ft
from tests import test_sync as tp


def main():
    gsrv = ThreadingHTTPServer(("127.0.0.1", 0), tp.Garmin)
    threading.Thread(target=gsrv.serve_forever, daemon=True).start()
    store = tp.build_world("text")
    store.add("profile", "Athlete profile", "root", "## Preferences\n- Units: imperial\n", ntype="code",
              mime="text/x-markdown")
    tsrv = ft.serve(store)
    turl = f"http://127.0.0.1:{tsrv.server_address[1]}"
    tmp = Path(tempfile.mkdtemp())
    s = tp.settings(tmp, f"http://127.0.0.1:{gsrv.server_address[1]}", turl, "fitness", None)
    from coach.sync import sync_activities
    r = sync_activities(s, days=21, pull_garmin=True)
    assert not r["errors"], r["errors"]
    today = date.today()

    # The user writes in a day note and an activity note.
    L = store.label
    d0 = next(n for n in store.notes.values() if L(n, "fitDay") == today.isoformat())
    d0["content"] += "<p>Slept badly, legs heavy.</p>"
    run = max((n for n in store.notes.values() if (L(n, "fitActivityTypes") or "").split(",")[0] == "running"),
              key=lambda n: L(n, "startDate"))
    run["content"] += "<p>Left calf tight after mile 3.</p>"
    strength = next(n for n in store.notes.values() if (L(n, "fitActivityTypes") or "").startswith("strength_training"))

    # Coach settings: read-only token file, Activities root, profile note, no calendars.
    from coach.config import Settings
    (tmp / "coach_token").write_text(ft.TOKEN)
    cs = Settings(trilium_url=turl, trilium_token_file=tmp / "coach_token", activities_id="fitness",
                  profile_note_id="profile", calendars_file=tmp / "no-calendars")
    import coach.mcp_server.server as M
    M.settings = cs
    writes_before = len(store.writes)

    async def call(name, args=None):
        res = await M.mcp.call_tool(name, args or {})
        blocks = res[0] if isinstance(res, tuple) else res
        text = blocks[0].text if isinstance(blocks, list) else blocks.content[0].text
        return json.loads(text)

    async def checks():
        names = sorted(t.name for t in await M.mcp.list_tools())
        print("tools:", names)
        assert "query_database" not in names and "sync_now" not in names
        assert {"get_activity_detail", "get_day_detail", "search_fitness_notes"} <= set(names)

        prof = await call("get_athlete_profile")
        assert "Units: imperial" in prof["athlete_profile"], prof

        ov = await call("get_overview")
        lw = ov["last_7_days"]
        assert lw["avg_steps"] and lw["avg_resting_hr"] and lw["avg_sleep_hours"] and lw["activities"], lw
        assert ov["weight"]["latest_kg"] and ov["weight"]["trend_last_28d_kg_per_week"] < 0, ov["weight"]
        assert ov["data_through"] == today.isoformat()

        dm = await call("get_daily_metrics", {"start_date": (today - timedelta(days=6)).isoformat()})
        assert len(dm["days"]) == 7 and all("restingHr" in d and "sleepScore" in d for d in dm["days"]), dm["days"][0]
        assert not any(k in dm["days"][0] for k in ("renderStamp", "summaryTitle", "calendar:title"))

        dd = await call("get_day_detail", {"date": today.isoformat()})
        assert dd["user_notes"].endswith("Slept badly, legs heavy."), dd["user_notes"]
        assert "How I felt" in dd["user_notes"]  # template prompt is part of the Notes section

        acts = await call("get_activities", {"start_date": (today - timedelta(days=20)).isoformat(),
                                             "activity_type": "run"})
        assert acts["count"] >= 3 and acts["activities"][0]["garmin_url"].startswith("https://connect.garmin.com/")
        a0 = acts["activities"][0]
        assert a0["startDate"] >= acts["activities"][-1]["startDate"], "newest first"
        assert a0["distanceKm"] and a0["avgHr"] and "zone2Min" in a0

        det = await call("get_activity_detail", {"activity_id": L(run, "garminActivityId")})
        assert det["splits"] and det["laps"] and det["hr_zones"], det.keys()
        assert det["user_notes"].endswith("Left calf tight after mile 3."), det["user_notes"]
        sd = await call("get_activity_detail", {"activity_id": L(strength, "garminActivityId")})
        assert sd["sets"][0]["exercise"] == "bench press" and sd["sets"][0]["reps"] == 8, sd.get("sets")
        assert "watch" in sd["sets_source"], sd.get("sets_source")

        wk = await call("get_weekly_training", {"weeks": 3})
        assert any(w["by_type"].get("running") for w in wk["weeks"]) and wk["weeks"][-1]["week_of"] <= today.isoformat()

        rec = await call("get_recovery_status")
        assert "restingHr" in rec["metrics"] and rec["latest_hrv_status"] == "BALANCED", rec

        srch = await call("search_fitness_notes", {"query": '#fitActivityTypes = "running"', "limit": 2})
        assert len(srch["results"]) == 2 and srch["truncated"] is True, srch
        assert srch["results"][0]["labels"]["fitActivityTypes"] == "running"
        assert "garminSyncHash" not in srch["results"][0]["labels"]

        st = await call("get_data_status")
        assert st["newest_day_note"] == today.isoformat() and st["activities_last_30_days"] > 0, st

    asyncio.run(checks())
    assert len(store.writes) == writes_before, f"coach tools must never write: {store.writes[writes_before:]}"
    tsrv.shutdown()
    gsrv.shutdown()
    print("\nCOACH CHECKS PASSED")


if __name__ == "__main__":
    main()
