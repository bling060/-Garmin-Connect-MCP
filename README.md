# Garmin Connect MCP (v0.2)

Strictly read-only MCP server that exposes Garmin Connect health and activity data to local AI clients. It supports the official **Garmin Connect Personal API** (both `.com` and `.cn`), plus a China account fallback (`connect.garmin.cn`) through `garminconnect>=0.3` with `is_cn=True`.

## Setup

Python 3.12+ is required.

```powershell
cd C:\Users\卢本伟\orca\workspaces\garmin-connect-mcp
uv venv
uv pip install -e ".[dev,china]"
copy .env.example .env
```

FIT summaries are optional and are not required to run the server:

```powershell
uv pip install -e ".[fit]"
```

If `uv` is not installed, use Python 3.12+:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev,china]"
```

## .env

| Variable | Purpose |
| --- | --- |
| `GARMIN_PERSONAL_API_KEY` | Official Personal API key for `global` (or `.cn` via `GARMIN_PERSONAL_API_REGION=cn`). Create it in Garmin Connect Web → Settings → Personal API Key. |
| `GARMIN_CN_PERSONAL_API_KEY` | Optional dedicated China official Personal API key (`personal.connectapi.garmin.cn`), allowing `global` (`.com`) and `cn` (`.cn`) official keys simultaneously. |
| `GARMIN_CN_EMAIL` / `GARMIN_CN_PASSWORD` | China account fallback when `GARMIN_CN_PERSONAL_API_KEY` is unset. |
| `GARMIN_CN_TOKEN_PATH` | Saved China tokens, default `./garmin_cn_tokens.json`. |
| `GARMIN_DEFAULT_ACCOUNT` | `global` or `cn`. |
| `GARMIN_TIMEZONE` | Default `Asia/Hong_Kong` (applied to date boundaries and normalized timestamps). |
| `GARMIN_CACHE_DB` | SQLite cache path (WAL mode, per-day indexing). |
| `GARMIN_CACHE_TTL_SECONDS` | TTL for today and empty responses. Default `600`. |
| `GARMIN_CACHE_RECENT_DAYS` | Sliding window (days, default `3`) kept on short TTL so late watch syncs are never frozen permanently. |
| `GARMIN_CACHE_RECENT_TTL_SECONDS` | TTL for recent past days inside the sliding window. Default `1800`. |
| `MCP_TRANSPORT` | `stdio` (default) or `streamable-http`. |
| `MCP_HTTP_BEARER_TOKEN` | Required when transport is `streamable-http`. |

Never commit `.env`, `profile.json`, token files, `*.db`, or `*.fit`.

## Run

```powershell
uv run garmin-mcp
```

Tools (all read-only, annotated with MCP `readOnlyHint=True`):

- `get_health_overview(days=7, account=None, start_date=None, end_date=None, refresh=False)` — concurrent fetch with per-day cache reuse, 14-day personal baseline `readiness` (`green` / `yellow` / `red`, chronic sleep deficit & strength load aware), sleep need / respiration / intensity fields, and optional local `profile` goals
- `get_daily_detail(date, account=None, include_raw=False, refresh=False)` — concurrent single-day breakdown with 404 degradation warnings
- `list_workouts(days=14, activity_type=None, account=None, start_date=None, end_date=None, limit=50, refresh=False)` — supports custom date ranges, auto-pagination up to `limit=200`, and `truncated` flag
- `get_workout_detail(activity_id, account=None, include_splits=True, include_fit=False, refresh=False)`
- `compare_periods(start_a, end_a, start_b, end_b, account=None, refresh=False)`
- `list_accounts(probe=False)` — reports accounts, `server_version`, cache health, and optional live auth probe (`probe=True`)

Native MCP Prompts (`@mcp.prompt()`):

- `daily_readiness` — today's green/yellow/red readiness & recommended intensity
- `weekly_training_review` — 7-day volume, training load, and recovery trend vs prior week
- `recovery_check` — focused sleep, stress, Body Battery, resting HR, and HRV fatigue check

## Bundled Health Coach Skill & Goal Profile

- **Optional goal profile**: copy `profile.example.json` to `profile.json` (git-ignored) to share non-sensitive training goals (`goal`, `weekly_sessions_target`, `notes`) with `get_health_overview` and the MCP prompts.
- **Bundled Skill**: `skills/garmin-health-coach/SKILL.md` provides a ready-to-use coaching workflow for Antigravity (triggers include `"检查我的健康状态"`, `"今天能练多狠"`, `"复盘本周训练"`, `"check my health status"`, `"training readiness"`).
- **One-command install (MCP + Skill)**:

```powershell
python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill --dry-run
python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill
```

The installer backs up any existing `mcp_config.json` and `SKILL.md` with timestamped `.bak` files and preserves all other configured MCP servers.

## Optional FIT extra

Install `fitparse` only when you want FIT session summaries:

```powershell
uv pip install -e ".[fit]"
```

`get_workout_detail(..., include_fit=True)` downloads `GET /download-service/files/activity/{activity_id}` into memory. That endpoint returns a ZIP. The server reads the session summary and keeps sport, duration, distance, average heart rate, max heart rate, and training effect. It does not write the FIT or ZIP file to disk, and the default call (`include_fit=False`) does not download one. Without the extra, the JSON workout is still returned and the `fit` field says `missing_dependency`.

`compare_periods` fetches both ranges concurrently, reusing per-day cached daily/sleep/HRV data and cached workout ranges (fetching from Garmin only on cache miss or `refresh=True`). Each period includes:

- `distance_km`
- `duration_min`
- `session_count`
- `training_load`, the sum of `duration_min * (avg_hr / resting_hr)` for sessions where duration and both heart rates exist
- `strength_session_count`, `strength_duration_min`, `cardio_duration_min` (included when strength/resistance sessions are present)

Resting heart rate is that day's cached daily value when it exists, otherwise the period average. Pass a 7-day range for a weekly bulking or training review. `training_load` is also included in the period deltas.

`account` is `global` or `cn`.

## Official Personal API paths used

Base URL: `https://personal.connectapi.garmin.com` (or `https://personal.connectapi.garmin.cn` for China Personal API)

Token: `POST /personalapitoken-service/personal-api/personal-api-key/token` with `Authorization: ApiKey <key>`. The official Python client receives a JWT as plain text; expiry is the JWT `exp` claim. This server refreshes 60 seconds before expiry (under an async lock) and retries once after HTTP 401.

- `GET /usersummary-service/v2/dailysummaries?startDate=&endDate=`
- `GET /sleep-service/sleep/dailySleep?date=`
- `GET /sleep-service/sleep/dailySleepSummariesByDate?startDate=&endDate=`
- `GET /hrv-service/hrv/{date}`
- `GET /hrv-service/hrv/daily/{start}/{end}`
- `GET /usersummary-service/stats/stress/daily/{start}/{end}`
- `GET /wellness-service/wellness/bodyBattery/reports/daily?startDate=&endDate=`
- `GET /wellness-service/wellness/dailyHeartRate?date=`
- `GET /activitylist-service/activities/search/activities`
- `GET /activity-service/activity/{activity_id}`
- `GET /activity-service/activity/{activity_id}/workouts`
- `GET /download-service/files/activity/{activity_id}` (optional FIT ZIP; in memory only)
- `GET /userprofile-service/userprofile/settings` (auth probe)

## MCP client config

Cursor / Grok:

```json
{
  "mcpServers": {
    "garmin-connect": {
      "command": "uv",
      "args": ["run", "--directory", "C:/Users/卢本伟/orca/workspaces/garmin-connect-mcp", "garmin-mcp"]
    }
  }
}
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "garmin-connect": {
      "command": "uv",
      "args": ["run", "--directory", "C:/Users/卢本伟/orca/workspaces/garmin-connect-mcp", "garmin-mcp"]
    }
  }
}
```

Antigravity (`mcp_config.json`):

```json
{
  "mcpServers": {
    "garmin-connect": {
      "command": "uv",
      "args": ["run", "--directory", "C:/Users/卢本伟/orca/workspaces/garmin-connect-mcp", "garmin-mcp"]
    }
  }
}
```

Remote Streamable HTTP: set `MCP_TRANSPORT=streamable-http` and `MCP_HTTP_BEARER_TOKEN`, then send `Authorization: Bearer <token>`. Requests without that header receive HTTP 401; `GET /healthz` returns `200 {"status":"ok","version":...}` for liveness probes, and per-IP sliding rate limiting returns HTTP 429 when exceeded.

## Tests

```powershell
uv run pytest
```

Tests mock HTTP and providers. They do not call Garmin.
