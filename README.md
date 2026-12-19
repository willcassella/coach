# coach

A self-hosted AI fitness coach built on your own data:

```text
Garmin Connect ──(official Personal API)──▶ coach sync  ──ETAPI──▶ Trilium   (one note per day / activity)
                                                                      │ ETAPI, read-only
Google Calendar ──(secret iCal addresses, read-only)──▶ coach (MCP) ◀─┘ + your athlete-profile note
                                                           ▲
                                                    Claude Desktop / a local model
```

- **`coach sync-activities`** pulls from Garmin's official Personal API with a key you create, and keeps day and activity notes in Trilium up to date. It is the only part that talks to Garmin or writes to Trilium.
- **`coach mcp`** is the MCP server that the model calls. It reads those notes, your profile note and your calendars, and never writes. Its tools have no way to reach Garmin or to change notes.
- **One container.** Both run in the long-lived `coach` container with `docker exec`: Claude Desktop starts the MCP server there, and you (or a timer) start the sync there.
- **Your data stays with you.** Everything lives in your Trilium. The model only sees what its tool calls return during a conversation.
- **Locked-down containers.** One small `python:3.13-alpine` image runs as a non-root user, on a read-only filesystem, with no published ports.

## Setup

You need Docker (Docker Desktop, OrbStack or Colima), a Trilium server, and the Claude desktop app.

### 1. Garmin Personal API key
On the web, open Garmin Connect → **Settings → Personal API Key → Create Key**. Choose the longest expiry (1 year). Garmin shows the key **only once**. With it on your clipboard:
```bash
pbpaste > secrets/garmin_api_key && chmod 600 secrets/garmin_api_key
```

### 2. Trilium
Your Fitness calendar is a Calendar collection with two child notes:
- **Activities** (`FITNESS_ACTIVITIES_NOTE_ID`): the sync builds the year/month/day tree here.
- **Templates** (`FITNESS_TEMPLATES_NOTE_ID`): day and activity templates (see below).

Plus an **athlete profile** note anywhere (`FITNESS_PROFILE_NOTE_ID`) holding your preferences, nutrition and health notes.

Copy `.env.example` to `.env` and fill in `TRILIUM_URL` and the three note IDs (Note Info in Trilium shows a note's ID).

Create an ETAPI token (Options → ETAPI), named e.g. "coach", and with it on your clipboard:
```bash
pbpaste > secrets/trilium_token && chmod 600 secrets/trilium_token
```
Trilium tokens can't be limited to part of your notes, so the code enforces the limits instead: the sync only writes inside Activities, and the coach's tools only read.

### 3. Calendars (optional)
See [Calendars](#calendars). `secrets/calendars` must exist, but it can contain only comments.

### 4. Build, start and sync
```bash
docker compose up -d --build                                          # starts the coach
docker exec coach coach sync-check                                    # verify config (no writes)
docker exec coach coach sync-activities --pull-garmin --days 7        # first sync
docker exec coach coach profile                                       # what the coach sees as your profile
```

### 5. Connect Claude Desktop
Open Claude Desktop → **Settings → Developer → Edit Config**, add the following, then quit Claude with Cmd-Q and reopen it:

```json
{
  "mcpServers": {
    "coach": {
      "command": "/usr/local/bin/docker",
      "args": ["exec", "-i", "coach", "coach", "mcp"]
    }
  }
}
```

Use the path that `which docker` prints, since Claude Desktop doesn't use your shell's PATH. Each conversation starts its own MCP server process inside the running `coach` container.

## Syncing Garmin → Trilium

`coach sync-activities` writes your Garmin data into Trilium as a journal-style tree under your Activities note (`FITNESS_ACTIVITIES_NOTE_ID`):

```text
Activities
└── 2026
    └── 12 - December
        └── 15 - Tuesday        day note: sleep, recovery, activity and body metrics
            ├── Morning Run     activity note: summary, HR zones, km splits, laps; original .FIT attached
            └── Strength        activity note: sets / reps / weight from the FIT file
```

- **You can rename activity notes.** The sync remembers the Garmin name it last wrote (`#fitName`); if the note's title no longer matches it, the title is yours and is never changed. Otherwise a rename in Garmin Connect carries over on the next `--pull-garmin`. To hand a title back to the sync, rename the note to its `#fitName`.
- **Everything is metric**, close to what Garmin reports (it sends metres, seconds, grams and m/s): km, kg, min/km, km/h, metres, ml. Splits are per kilometre. The coach converts to your preferred units when it talks to you, following your profile note.
- **Labels hold the data, in two namespaces**, so they can never collide with Trilium's built-in attributes:
  - `#fit…` is general fitness data: `#fitDay`, `#fitSteps`, `#fitRestingHr`, `#fitHrvLastNight` (ms), `#fitSleepHours`, `#fitWeightKg`, `#fitVo2max`, `#fitActivityTypes` (the type and its parent types, e.g. `trail_running,running`), `#fitDistanceKm`, `#fitAvgPaceMinPerKm`, `#fitAvgHr`, `#fitZone2Min`, `#fitHrDecouplingPct`, `#fitStartLoc`, `#fitEndLoc` and so on.
  - `#garmin…` is Garmin IDs, Garmin-proprietary scores and sync bookkeeping: `#garminActivityId`, `#garminSleepScore`, `#garminBodyBattery…`, `#garminStressAvg`, `#garminHrvStatus`, `#garminFitnessAge`, `#garminTrainingLoad`, `#garminAerobicTe`/`#garminAnaerobicTe`.
  - Sync bookkeeping (which attachments are the sync's and what each note was rendered from) is described in [docs/sync-process.md](docs/sync-process.md).
  - You can search them, e.g. `#garminSleepScore < 60`, `#fitDistanceKm > 16` or `#fitActivityTypes *=* running`.
  - **Only listed properties become labels.** Each property of Garmin's activity summary is listed in `coach/trilium/content.py` as turned into a label (and under which name), used in some other way, or ignored. Label names come only from that list, never from Garmin's data, so nothing Garmin sends can create a label Trilium would act on (such as `#run` or `#widget`). A property that isn't listed is ignored, and the sync's output names it in a warning so you can add it to the list. Day-note labels are likewise built from fixed fields.
  - The only unprefixed labels are the Trilium built-ins used on purpose: `startDate`/`startTime`/`endDate`/`endTime` , `calendar:title` and `geolocation`.
- **Calendar.**
  - Activity notes are timed events. Day notes are all-day events titled with the day's numbers ("Sleep 82 · RHR 52 · HRV 45 · 8.4k steps"). In the tree, day notes stay "16 - Wednesday".
  - Times are local clock times where the activity happened (Trilium's calendar has no time zones), so they show the same wherever you open Trilium. Activity notes show the UTC offset next to the start time, and the exact instant is kept in the stored Garmin data and the activity file.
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
- **Attachments.** Garmin's data is stored exactly as received: `garmin-daily.json` on day notes (each endpoint's response for that day) and `garmin-activity.json` on activity notes, plus the original activity file (FIT, TCX or GPX, with the full GPS track). What the sync works out itself goes in `coach-analysis.json` or the note text, never into Garmin's files. Labels name each of these by attachment ID (`#garminSummaryFile`, `#fitActivityFile`, `#fitAnalysisFile`), and the **Files** table at the bottom of the generated part links them all (so Trilium doesn't erase them).
- **Corrected sets.** Garmin's watch guesses each strength exercise, and corrections you make in Garmin Connect aren't available through the Personal API. To use them, open the activity on the Garmin Connect website, click **Download Splits to CSV**, and upload it with the widget below (or attach it yourself, set `#fitSplitsFile` to its attachment ID and delete `#fitRenderStamp`). The next sync shows it verbatim under *Corrected sets* instead of the watch's sets and lists it in **Files**; the coach reads it verbatim too (weights in the units Garmin wrote). Removing the label goes back to the watch's sets.
- **Upload widget.** `trilium/strength-sets-widget.jsx` (Preact, Trilium v0.101+) shows a drop zone on notes with `#fitCorrectSetsWidget` (put it on any template you like; notes inherit it). Dropping a file (or **Upload CSV…**) attaches it, or replaces the one `#fitSplitsFile` points at, and deletes `#fitRenderStamp` so the next sync re-renders the note. It doesn't check the file or edit the note's text. To install, use Insert child note → Code → Widget (or a JSX code note with `#widget`), paste the file in, and reload Trilium.
- **Your own attachments are safe.** The sync's attachments are the ones its labels name; anything else on the note is yours, whatever its name or type, and the sync never reads, changes or lists it. Link your own files from your Notes section so Trilium doesn't erase them after 30 days. You can rename the sync's attachments. A copied note gets its own copies of the files on its next render.
- **Deleted attachments come back.** If the activity file is gone, a render says so and drops its label, and the next `--pull-garmin` downloads it again. A missing Garmin summary is reported; a pull doesn't recreate it unless Garmin's data has changed or you use `--force-pull`.
- **Only changed notes are re-rendered.** Each note's `#fitRenderStamp` is a hash of everything it's rendered from (render version, template, Garmin summary, file IDs); a note whose stamp still matches is skipped without reading anything, and a re-render writes only real differences, so Trilium doesn't pile up revisions. Notes are found by `#fitDay` and `#garminActivityId`, so re-running a range never creates duplicates. If duplicates already exist, the oldest is used and the others are listed as warnings.
- **Partial Garmin failures don't lose data.** If any Garmin request fails during a run, existing day notes are left as they are until the next run, so no metrics are removed.
- **Scoped writes.** Trilium ETAPI tokens can access everything. The sync client only writes to notes it has confirmed are inside `FITNESS_ACTIVITIES_NOTE_ID`, and refuses anything else. Your journal is never written to.

### Set up

1. Make sure `secrets/trilium_token` exists (see Setup).
2. Edit `.env` (created from `.env.example`): set `TRILIUM_URL`, `FITNESS_ACTIVITIES_NOTE_ID` and `FITNESS_TEMPLATES_NOTE_ID`. Start with a **test root note** inside your Fitness calendar.
3. Build and check. `sync-check` only reads, it never writes:

   ```bash
   docker compose up -d --build
   docker exec coach coach sync-check
   ```

   Make sure the Activities title is the one you expect, and that each template shows `"has_notes_heading": true`. `recent_activity_types_last_30_days` lists every Garmin type you've recorded recently and the template it will use. Anything marked `NO TEMPLATE` needs a `#fitTemplateFor` label somewhere, or a `default` template.
4. Sync the last week and review it in Trilium:
   `docker exec coach coach sync-activities --pull-garmin --days 7`

Each sync runs once and exits; the `coach` container must be up (`docker compose up -d`). Run it by hand, or on a schedule (see [Running on a server](#running-on-a-server)).

### Pull and render

`coach sync-activities` works on a range you give: `--days N` (the last N days, ending today or at `--end`) or `--start`/`--end`. Each run renders; `--pull-garmin` first brings in Garmin's data. The full process is in [docs/sync-process.md](docs/sync-process.md).

| Flag | Garmin | What it does |
|---|---|---|
| *(none)* | nothing at all | Re-renders the notes in the range whose `#fitRenderStamp` no longer matches (a code, template or file change). Unchanged notes cost nothing. |
| `--pull-garmin` | four range requests per 4 weeks (sleep, HRV, weight, VO₂ max) + one per 3 months for the daily summaries + the activity list (about 1 per 100 activities) + the file of each activity that doesn't have one yet | Stores Garmin's data on the notes, creating them as needed, then renders. A changed summary (rename, description, more data) re-renders that note; unchanged ones cost nothing beyond the bulk downloads. |
| `--force-pull` (with `--pull-garmin`) | as above, plus every activity file again | Re-downloads every activity file and rewrites any stored summary that differs from Garmin's. |
| `--force-render` | as for the other flags | Re-renders every note in the range, writing only real differences. |

Typical use:
- **After a code or template change:** `sync-activities --start 2019-01-01`. Only notes affected by the change are re-rendered.
- **On a schedule:** `sync-activities --pull-garmin --days 7`. Garmin's API can't say whether a day changed without fetching it, so every pull downloads the whole range, but in bulk: about 25 requests for a week.
- **When something looks wrong:** add `--force-render`, and `--pull-garmin --force-pull` if you also want fresh files from Garmin.

An original activity file never changes after upload. Edits in Garmin Connect (name, type, description) show up in the activity summary, which a pull compares on every run, so the stored data stays current without re-downloading files.

The report printed at the end includes `garmin_requests`, the number of requests made to Garmin's API.

New day notes resolve their year and month folders at the moment they're created, and create any that are missing. An activity resolves its day note the same way. If the day note is missing, it's created and a warning is reported.

**Backfilling more history:** `docker exec coach coach sync-activities --pull-garmin --start 2025-01-01 --end 2025-12-31`. You can safely re-run a range that's already been synced. A year makes roughly 65 Garmin requests (range requests in 4-week chunks, the daily summaries in 3-month chunks, the last week's fitness age), plus one per new activity's file, spaced about 0.7 s apart, so an up-to-date year takes about a minute plus the Trilium writes. Don't edit the Activities tree while a sync is running.

**Moving to the real Activities note:** first **delete the test note** in Trilium. If it sits inside the real root, the sync would find its day and activity notes and keep updating them in place. Then change `FITNESS_ACTIVITIES_NOTE_ID` in `.env` and run a `--pull-garmin` sync.

## Calendars

The coach can read Google calendars and plan training and meals around them. Access is read-only, through each calendar's **secret iCal address**. There's no Google Cloud project and no OAuth app, and only the calendars you list are visible.

| Role | Use it for | What the coach does with it |
|---|---|---|
| `schedule` | your main calendar: travel, dinners, work trips | fits workouts and meals around them (hotel-gym sessions, harder training earlier on dinner days, etc.) |
| `goals` | a dedicated "Training goals" calendar | treats events as races and goals; replaces a Goals section in your profile note |

**Set up:**

1. In Google Calendar on the web, go to **Settings → (pick the calendar) → Integrate calendar**, and copy **Secret address in iCal format**.
2. Add one line per calendar to `secrets/calendars`, in the form `label | role | url`:

   ```text
   Personal | schedule | https://calendar.google.com/calendar/ical/.../private-.../basic.ics
   Training goals | goals | https://calendar.google.com/calendar/ical/.../private-.../basic.ics
   ```

3. Changes are picked up immediately: the secret file is read on every request.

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

Useful keys: `Priority` (A = peak and taper for it, B/C = train through it), `Goal`, `Distance`, `Type`. After a race, add `Result: 1:43:52` so the coach can see how it went. Once your goals live in the calendar, remove any Goals section from your profile note and keep it for preferences, nutrition and health notes.

Feeds are fetched when the coach asks and cached for 10 minutes. Recurring events are expanded and cancelled ones are skipped. Event text is shown to the model as data. The server tells the model that invitations written by other people are information, not instructions.

## Coach tools

| Tool | What it returns |
|---|---|
| `get_athlete_profile` | your profile note, plus goals and races from the goals calendar |
| `get_overview` | last 7 days: averages, activities, weight trend, recovery vs. baseline, newest synced day, next 7 days of your schedule |
| `get_daily_metrics` | one row per day with data (up to 120 days) |
| `get_day_detail` | one day's metrics, what you wrote in its Notes, and its activities |
| `get_activities` | workouts in a range, filterable by type, with a Garmin Connect link |
| `get_activity_detail` | one workout's laps, splits, HR zones, strength sets, description and your Notes |
| `get_weekly_training` | weekly volume, load and type breakdown, plus weekly recovery averages |
| `get_weight_trend` | weigh-ins, 7-day average, rate per week |
| `get_recovery_status` | last 7 days vs. the 28-day baseline (RHR, HRV, sleep, stress, Body Battery) |
| `get_upcoming_schedule` | schedule-calendar events for the next 1–60 days, with travel/meal/race hints |
| `get_goals_and_races` | upcoming and recent races and goals, with parsed details |
| `search_fitness_notes` | Trilium search over the day/activity notes, e.g. `#garminSleepScore < 50` |
| `get_data_status` | newest synced day and counts for the last 30 days |

## Using a local model instead of Claude

The coach is a standard MCP server over stdio, so any MCP-capable client can launch it with `docker exec -i coach coach mcp`. Examples are LM Studio, or Open WebUI through `mcpo`, with a model from Ollama. The model needs to be good at tool calling and arithmetic to give useful advice; roughly 30B+ parameter models do noticeably better than small ones.

## Running on a server

- **Schedule the sync with a systemd timer (or cron).** Have it run `docker exec coach coach sync-activities --pull-garmin --days 3` every hour or so, and perhaps `--days 30` once a night. A timer with `Persistent=true` catches up on runs missed while the server was off, and failures show up in the journal.
- **Point `TRILIUM_URL` at Trilium directly.** If Trilium runs in Docker on the same host, put both on a shared Docker network and use e.g. `http://trilium:8080`.
- **Connect Claude Desktop over SSH.** In the Claude Desktop config, use `"command": "/usr/bin/ssh", "args": ["-T", "you@server", "docker", "exec", "-i", "coach", "coach", "mcp"]`. This needs key-based SSH without a password prompt, and a host key you've already accepted.

## Maintenance

- **Garmin key expiry:** Garmin emails you about a week before the key expires. Create a new key, replace `secrets/garmin_api_key`, and the next sync uses it.
- **After changing templates or upgrading:** run `coach sync-activities` without `--pull-garmin` over the affected range; notes whose inputs changed are re-rendered.

## Troubleshooting

- **`sync-check` says the Garmin key was rejected:** the key expired, was revoked, or was pasted with extra characters. Create a new one.
- **Garmin 5xx or gateway timeouts:** these are on Garmin's side. Token requests are retried a few times automatically; otherwise run the sync again later.
- **Permission denied reading a secret:** some Docker setups don't map bind-mount ownership. Run `chmod 644` on the file; it stays in your home folder.
- **Claude doesn't show the tools:** check the docker path in the config and that the `coach` container is running (`docker ps`). Claude's MCP logs are in `~/Library/Logs/Claude/`.

## Tests

The tests run without network access, using fake Garmin and Trilium servers and synthetic FIT/TCX/GPX files. Install the dependencies with `pip install .` (Python 3.10+).

- `python -m tests.test_sync`: the sync end to end. Covers the tree layout, labels, render stamps (what does and doesn't trigger a re-render), `--force-pull`/`--force-render`, file ownership by label (your own files, renamed, missing and copied ones), corrected sets, preserving your Notes section, titles, duplicates, deleted folders, partial Garmin failures, template matching, the write guard and Markdown templates.
- `python -m tests.test_sync_import`: imported history. Empty days and months are skipped, and TCX/GPX originals are handled.
- `python -m tests.test_coach`: every coach tool against data written by the sync, and that the coach never writes.
- `python -m tests.test_calendars` / `python -m tests.test_profile`: calendar parsing, and loading the profile over ETAPI.
