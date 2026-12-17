# garmin-coach

A self-hosted bridge between your Garmin data and an AI coach.

```text
Garmin Connect ──(official Personal API, your key)──▶ sync service ──▶ SQLite (Docker volume, on your Mac)
                                                                          │ read-only
                                          Claude Desktop / local model ◀──┘ MCP server (stdio, docker exec)
Google Calendar ──(secret iCal addresses you choose, read-only)──────────────────▲
```

- **Your key.** Data comes from Garmin's official Personal API using a key you create. No unofficial logins, and no third-party services.
- **Your machine.** Everything is stored in a Docker volume on your Mac. The container publishes no ports.
- **The model sees only what it asks for.** Your full history stays local. Claude (or a local model) only receives the results of the tool calls it makes during a conversation.
- **Small and easy to audit.** It uses the standard library plus the `mcp` package, runs on `python:3.13-alpine` as a non-root user, and the container is read-only.

## What gets synced

| Data | Endpoint | Notes |
| --- | --- | --- |
| Daily summary (steps, calories) | `usersummary/daily`, `v2/dailysummaries` | v2 adds stress and intensity minutes |
| Resting / min / max HR | `wellness/dailyHeartRate` | intraday samples dropped |
| Sleep (duration, stages, score) | `sleep/dailySleepSummariesByDate` | |
| HRV (last-night avg, status) | `hrv/daily` | |
| Body Battery (charged/drained) | `bodyBattery/reports/daily` | |
| Weight & body composition | `weight/range` | |
| VO2 max | `metrics/maxmet/daily` | |
| Activities (summaries) | `activities/search/activities` | |
| Profile settings & HR zones | `userprofile/settings`, `heartRateZones/v2` | |

The first run backfills 365 days. That's about 800 API calls and takes roughly 10 minutes, because requests are spaced out to stay well under Garmin's rate limits. After that, the service syncs every 6 hours and re-fetches the last 7 days each time, since Garmin revises recent days as your watch syncs. Raw JSON is stored as-is, so a field Garmin adds later is already in your database.

The Personal API is **read-only**, so the coach can suggest workouts but can't put them on your watch. That feature (the Training API) is only in Garmin's business tier.

## Setup (macOS)

You need Docker Desktop, OrbStack or Colima, plus the Claude desktop app.

### 1. Create your Garmin Personal API key

On the web, open Garmin Connect → **Settings → Personal API Key → Create Key**. Choose the longest expiry (1 year). Garmin shows the key **only once**.

### 2. Add your API key

Copy the key to your clipboard, then run the following in the project folder. Using `pbpaste` keeps the key out of your shell history:

```bash
pbpaste > secrets/garmin_api_key && chmod 600 secrets/garmin_api_key
```

### 3. Point it at your athlete profile

The profile holds your preferences, nutrition and health notes; goals come from the goals calendar. It's read from a **Trilium shared note**, so you can edit it in Trilium:

1. Share the note in Trilium and copy its share URL. Use the raw form (append `?raw`, or add the `#shareRaw` label) so Trilium returns the note content instead of a web page.
2. Put the URL on the first line of `secrets/athlete_profile`. If the note has `#shareCredentials="user:pass"`, put `user:pass` on the second line.
3. Check what the coach will see: `docker exec garmin-coach garmin-coach profile`

Markdown and Trilium rich-text (HTML) notes both work; HTML is converted to Markdown-style text. Edits show up within 5 minutes. If Trilium can't be reached (e.g. you're off your tailnet), the coach falls back to `config/athlete_profile.md` and is told the fallback may be stale.

### 3b. Connect your calendars (optional)

See [Calendars](#calendars). Skip for now if you like, but `secrets/calendars` must exist. It can be all comments.

### 4. Build and start

```bash
docker compose up -d --build
docker exec garmin-coach garmin-coach check      # "OK - Garmin accepted the API key."
docker compose logs -f garmin-coach              # watch the first backfill
docker exec garmin-coach garmin-coach status     # what's in the database
```

### 5. Connect Claude Desktop
Open Claude Desktop → **Settings → Developer → Edit Config**, add the following, then quit and reopen Claude:

```json
{
  "mcpServers": {
    "garmin-coach": {
      "command": "/usr/local/bin/docker",
      "args": ["exec", "-i", "garmin-coach", "garmin-coach", "mcp"]
    }
  }
}
```

Run `which docker` and use the full path it prints. Claude Desktop doesn't use your shell's PATH. With Colima/Homebrew the path is often `/opt/homebrew/bin/docker`.

To try it, start a chat with *"Use garmin-coach: look at my last 4 weeks and plan next week's training and meals."*

For best results, create a Claude **Project** for coaching so your conversations stay in one place.

## garmin-sync: publishing to Trilium

A second container, `garmin-sync`, publishes your Garmin data into Trilium as a journal-style tree under a note you choose, such as your Fitness Calendar collection:

```text
Fitness
└── 2026
    └── 12 - December
        └── 15 - Tuesday        day note: sleep, recovery, activity and body metrics
            ├── Morning Run     activity note: summary, HR zones, splits, laps; original .FIT attached
            └── Strength        activity note: sets / reps / weight from the FIT file
```

- **Labels hold the data, in two namespaces**, so they can never collide with Trilium's built-in attributes:
  - `#fit…` is general fitness data: `#fitDay`, `#fitSteps`, `#fitRestingHr`, `#fitHrvLastNight` (ms), `#fitSleepHours`, `#fitWeightLb`, `#fitVo2max`, `#fitActivityType`, `#fitDistanceMi`, `#fitAvgHr`, `#fitZone2Min`, `#fitHrDecouplingPct`, `#fitStartLoc`, `#fitEndLoc` and so on.
  - `#garmin…` is Garmin IDs, Garmin-proprietary scores and sync bookkeeping: `#garminActivityId`, `#garminSleepScore`, `#garminBodyBattery…`, `#garminStressAvg`, `#garminHrvStatus`, `#garminFitnessAge`, `#garminTrainingLoad`, `#garminAerobicTe`/`#garminAnaerobicTe`, `#garminSyncHash`.
  - You can search them, e.g. `#garminSleepScore < 60` or `#fitDistanceMi > 10`.
  - The only unprefixed labels are the Trilium built-ins used on purpose: `startDate`/`startTime`/`endDate`/`endTime` and `calendar:title`.
- **Calendar.**
  - Activity notes are timed events. Day notes are all-day events titled with the day's numbers ("Sleep 82 · RHR 52 · HRV 45 · 8.4k steps"). In the tree, day notes stay "16 - Wednesday".
  - The Calendar collection searches nested notes, so everything shows up under the year/month/day folders.
- **Templates set colors and icons.** Trilium passes every attribute of a template note on to the notes that use it, so `#color`, `#iconClass` and promoted-attribute definitions all come from your templates, not from this code.
  - All templates live in one folder, `FITNESS_TEMPLATES_NOTE_ID`, and are matched by `#fitTemplateFor` labels:
    - `day` for day notes
    - a Garmin activity type (`running`, `trail_running`, `strength_training`, `walking`, `yoga` …) for those activities
    - `default` for any activity with no other match
  - A template can carry several labels, or list several types in one label, comma-separated.
  - Matching for activities: exact type, then Garmin's parent type (so `running` also covers trail and treadmill runs), then `default`, then **no template**. Day notes with no `day` template also get none.
  - Matching ignores case, and spaces count as underscores (`Strength Training` = `strength_training`).
  - Only notes inside the folder count. Notes elsewhere inherit the label from their template and are never mistaken for templates.
  - Changing the mapping relinks existing notes on the next sync, and your Notes section is kept. Each note is kept linked to exactly one template, even if Trilium adds one itself, e.g. from a `~child:template` on your calendar.
  - A template's Notes section, everything from its "Notes" heading down, is copied into each new note exactly as written, so put any prompts or placeholder text there. If a note has no template, or the template has no Notes heading, the note gets a bare "Notes" heading.
  - Making the templates folder a **Table** collection gives you an editable overview of types, colors and icons.
  - Keep activity templates free of child notes: Trilium copies a template's children into notes that use it.
- **Your `## Notes` section is never touched.** Everything above the "Notes" heading is regenerated on each sync. Everything from the heading down is yours and is never changed. New notes copy that section from your template, and are linked to it with `~template`. If a note has lost its Notes heading, the sync leaves its content alone, updates only the labels, and logs a warning.
- **Garmin Connect link.** Each activity note's summary starts with a link to the activity on Garmin Connect.
- **Empty days are skipped.** A day gets a note only if something was recorded or logged (steps, sleep, heart rate, HRV, weight…) or it has an activity. Values Garmin fills in regardless (baseline calories, fitness age) don't count. Months and years without any such day get no folder.
- **Original files in any format.** Activities recorded on a watch come with their FIT file. Imported activities keep whatever was uploaded:
  - TCX and GPX files are analysed too: splits, HR decoupling, and laps for TCX. For GPX, distance is computed from the track coordinates. HR zone times only appear when the file records them, which watch-recorded FIT files do.
  - Other formats are attached as-is, with a note that detailed analysis isn't available.
- **Start and end locations.** `#fitStartLoc` and `#fitEndLoc` hold `"lat,lon"` in decimal degrees, from Garmin's activity summary or, failing that, the original file.
- **Attachments.** Each note gets the raw Garmin data (`garmin-daily.json` / `garmin-activity.json`). Activity notes also get the original file (FIT, TCX or GPX), including the full GPS track.
- **Only changed notes are rewritten.** Unchanged notes are skipped using a `#garminSyncHash` label, so Trilium doesn't pile up note revisions. Notes are matched by `#fitnessDay` / `#garminActivityId`, so re-running never creates duplicates.
- **Partial Garmin failures don't lose data.** If any Garmin request fails during a run, existing day notes are left as they are until the next run, so no metrics are removed.
- **Scoped writes.** Trilium ETAPI tokens can access everything. The sync client only writes to notes it has confirmed are inside `FITNESS_ACTIVITIES_NOTE_ID`, and refuses anything else. Your journal is never written to.

### Set up

1. Create an ETAPI token in Trilium (Options → ETAPI), named e.g. "garmin-sync". With the token on your clipboard:
   `pbpaste > secrets/trilium_sync_token && chmod 600 secrets/trilium_sync_token`
2. Edit `.env` (created from `.env.example`): set `TRILIUM_URL`, `FITNESS_ACTIVITIES_NOTE_ID` and `FITNESS_TEMPLATES_NOTE_ID`. Start with a **test root note** inside your Fitness calendar.
3. Build and check. `publish-check` only reads, it never writes:

   ```bash
   docker compose build
   docker compose run --rm garmin-sync garmin-coach publish-check
   ```

   Make sure the root title is the one you expect, and that each template shows `"has_notes_heading": true`. `recent_activity_types_last_30_days` lists every Garmin type you've recorded recently and the template it will use. Anything marked `NO TEMPLATE` needs a `#fitTemplateFor` label somewhere, or a `default` template.
4. Publish the last week once and review it in Trilium:
   `docker compose run --rm garmin-sync garmin-coach publish --days 7`
5. Start the service. It syncs every hour, re-checking the last 3 days:
   `docker compose up -d garmin-sync`

**Backfilling more history:** run `docker compose run --rm garmin-sync garmin-coach publish --start 2026-01-01`. Because notes are matched by date and activity ID, you can safely re-run it over a range that's already been published. A year takes roughly 20–30 minutes, mostly from Garmin rate-limit spacing.

**Moving to the real Activities note:** first **delete the test note** in Trilium. If it sits inside the real root, the sync would find its day and activity notes and keep updating them in place. Then change `FITNESS_ACTIVITIES_NOTE_ID` in `.env` and run `docker compose up -d garmin-sync` (or `publish --days 7` first).

## Calendars

The coach can read Google calendars and plan training and meals around them. Access is read-only, through each calendar's **secret iCal address**. There's no Google Cloud project and no OAuth app, and only the calendars you list are visible.

| Role | Use it for | What the coach does with it |
|---|---|---|
| `schedule` | your main calendar: travel, dinners, work trips | fits workouts and meals around them (hotel-gym sessions, harder training earlier on dinner days, etc.) |
| `goals` | a dedicated "Training goals" calendar | treats events as races and goals; replaces the Goals section of `athlete_profile.md` |

**Set up:**

1. In Google Calendar on the web, go to **Settings → (pick the calendar) → Integrate calendar**, and copy **Secret address in iCal format**.
2. Add one line per calendar to `secrets/calendars`, in the form `label | role | url`:

   ```text
   Personal | schedule | https://calendar.google.com/calendar/ical/.../private-.../basic.ics
   Training goals | goals | https://calendar.google.com/calendar/ical/.../private-.../basic.ics
   ```

3. Restart the container: `docker compose up -d` (or `--build` after a code update).

The secret address works like a read-only password for that calendar. Keep it in `secrets/`, which is git-ignored. If it ever leaks, click **Reset** next to it in Google Calendar. Work (Google Workspace) calendars may have the secret address disabled by your admin.

**Writing goal and race events:** put the event on the race or target date and use the title as its name. Add `Key: value` lines to the description and the coach reads them as structured details. Any other text is passed along as notes:

```text
Title:        SF Half Marathon            (all-day, on race day)
Description:  Priority: A
              Goal: sub 1:45
              Distance: half marathon
              First race since knee rehab.

Title:        Reach 175 lb                (all-day, on the target date)
Description:  Goal: 175 lb
              Type: weight
```

Useful keys: `Priority` (A = peak and taper for it, B/C = train through it), `Goal`, `Distance`, `Type`. After a race, add `Result: 1:43:52` so the coach can see how it went. Once your goals live in the calendar, delete the Goals section from `athlete_profile.md` and keep that file for preferences, nutrition and health notes.

Feeds are fetched when the coach asks and cached for 10 minutes. Recurring events are expanded and cancelled ones are skipped. Event text is shown to the model as data. The server tells the model that invitations written by other people are information, not instructions.

## Tools the model gets

| Tool | Purpose |
| --- | --- |
| `get_athlete_profile` | goals and races (goals calendar), your profile file, Garmin settings and HR zones |
| `get_overview` | last 7 days at a glance, plus weight trend, recovery, sync status and the next 7 days of your schedule |
| `get_upcoming_schedule` | schedule-calendar events for the next 1–60 days, with travel/meal/race hints |
| `get_goals_and_races` | upcoming and recent races and goals, with parsed details |
| `get_daily_metrics` | per-day table (up to 120 days) |
| `get_activities` | workouts, filterable by type, with pace for runs |
| `get_weekly_training` | weekly volume, load and type breakdown, plus weekly recovery averages |
| `get_weight_trend` | 7-day average and lb/kg-per-week rate |
| `get_recovery_status` | last 7 days vs. the 28-day baseline (RHR, HRV, sleep, stress) |
| `get_data_status` | record counts, date ranges, sync errors, stored JSON keys |
| `query_database` | one read-only `SELECT` for anything else |
| `sync_now` | pull the last 1–14 days immediately |

Every tool except `sync_now` opens the database read-only; calendar tools only read the feeds (SQLite `mode=ro` + `query_only`).

## Using a local model instead of Claude

The server is standard MCP over stdio, so any MCP-capable client can launch it with the same `docker exec -i garmin-coach garmin-coach mcp` command. Examples are LM Studio, or Open WebUI through `mcpo`, with a model from Ollama. Local models need to be good at tool calling and arithmetic to give useful advice. Expect roughly 30B+ parameter models to do noticeably better than small ones.

## Maintenance

- **Key expiry:** Garmin emails you about a week before the key expires. When it does, create a new key, repeat step 2 and run `docker compose restart`.
- **Resync history:** `docker exec garmin-coach garmin-coach sync --days 60`
- **Backup:** `docker run --rm -v garmin-coach_garmin-data:/data -v "$PWD":/out alpine cp /data/garmin.db /out/`
- **Change history depth / interval:** edit the environment values in `compose.yaml`, then run `docker compose up -d`.

## Troubleshooting

- **`check` says the key was rejected:** the key expired, was revoked, or was pasted with extra characters. Recreate it (step 1–2).
- **`Permission denied` reading `/run/secrets/garmin_api_key`:** some Docker setups don't map bind-mount ownership. Run `chmod 644 secrets/garmin_api_key`. The file is still only in your home folder.
- **Claude doesn't show the tools:** check the docker path in the config. Also make sure the container is running (`docker ps`), and look at Claude's MCP logs in `~/Library/Logs/Claude/`.
- **A data type is empty:** run `garmin-coach status` and look at `last_errors`. Not every device records every metric. HRV, for example, needs a compatible watch worn overnight.

## Room to grow

- **Food logging:** add a `meals` table to the same database, with a `log_meal` tool and a `get_nutrition` tool, so Claude can log meals from plain descriptions and compare intake with Garmin's calorie burn. All of it stays private, with no subscription.
- **Weekly check-in:** a scheduled job that asks the model for a Sunday review.
- **Activity detail:** pull per-lap splits or FIT files (`/download-service/files/activity/{id}`) for deeper workout analysis.

## Tests

- `python -m tests.test_end_to_end` runs the full sync and every tool against a fake Garmin API, with no network or real data.
- `python -m tests.test_publish` runs garmin-sync end to end against fake Garmin and Trilium servers. It covers the tree layout, labels, FIT attachments, preserving your Notes section, skipping unchanged notes, partial Garmin failures, the write guard, and Markdown templates.
- `python -m tests.test_profile_source` checks profile loading against a fake Trilium share (Markdown, HTML, credentials, fallback).
- `python -m tests.test_calendars` checks calendar parsing with synthetic feeds: recurring events, multi-day trips, time zones, cancelled events and goal details.

Install the dependencies with `pip install .` (Python 3.10+).
