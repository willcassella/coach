# garmin-coach

A self-hosted bridge between your Garmin data and an AI coach.

```
Garmin Connect ──(official Personal API, your key)──▶ sync service ──▶ SQLite (Docker volume, on your Mac)
                                                                          │ read-only
                                          Claude Desktop / local model ◀──┘ MCP server (stdio, docker exec)
```

- **Your key.** Data comes from Garmin's official Personal API using a key you create. No unofficial logins, and no third-party services.
- **Your machine.** Everything is stored in a Docker volume on your Mac. The container publishes no ports.
- **The model sees only what it asks for.** Your full history stays local. Claude (or a local model) only receives the results of the tool calls it makes during a conversation.
- **Small and easy to audit.** It uses the standard library plus the `mcp` package, runs on `python:3.13-alpine` as a non-root user, and the container is read-only.

## What gets synced

| Data | Endpoint | Notes |
|---|---|---|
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

### 3. Fill in your athlete profile
Edit `config/athlete_profile.md` with your goals, preferences and injuries. The coach reads it at the start of every conversation. Changes take effect immediately, with no restart.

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

## Tools the model gets

| Tool | Purpose |
|---|---|
| `get_athlete_profile` | your profile file, Garmin settings and HR zones |
| `get_overview` | last 7 days at a glance, plus weight trend, recovery and sync status |
| `get_daily_metrics` | per-day table (up to 120 days) |
| `get_activities` | workouts, filterable by type, with pace for runs |
| `get_weekly_training` | weekly volume, load and type breakdown, plus weekly recovery averages |
| `get_weight_trend` | 7-day average and lb/kg-per-week rate |
| `get_recovery_status` | last 7 days vs. the 28-day baseline (RHR, HRV, sleep, stress) |
| `get_data_status` | record counts, date ranges, sync errors, stored JSON keys |
| `query_database` | one read-only `SELECT` for anything else |
| `sync_now` | pull the last 1–14 days immediately |

Every tool except `sync_now` opens the database read-only (SQLite `mode=ro` + `query_only`).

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

`python -m tests.test_end_to_end` runs the full sync and every tool against a fake Garmin API, with no network or real data. You need Python 3.12+ and `pip install "mcp>=2.3,<3"`.
