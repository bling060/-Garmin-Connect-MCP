# Garmin Connect MCP (v0.1)

Strictly read-only MCP server that exposes Garmin Connect health and activity data to local AI clients. It supports the international account through the official **Garmin Connect Personal API**, and a China account (`connect.garmin.cn`) through `garminconnect>=0.3` with `is_cn=True`.

## Setup

Python 3.12+ is required.

```powershell
cd C:\Users\卢本伟\orca\workspaces\garmin-connect-mcp
uv venv
uv pip install -e ".[dev,china]"
copy .env.example .env
```

If `uv` is not installed, use Python 3.12+:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev,china]"
```

## .env

| Variable | Purpose |
| --- | --- |
| `GARMIN_PERSONAL_API_KEY` | International account. Create it in Garmin Connect Web → Settings → Personal API Key. |
| `GARMIN_CN_EMAIL` / `GARMIN_CN_PASSWORD` | China account fallback. |
| `GARMIN_CN_TOKEN_PATH` | Saved China tokens, default `./garmin_cn_tokens.json`. |
| `GARMIN_DEFAULT_ACCOUNT` | `global` or `cn`. |
| `GARMIN_TIMEZONE` | Default `Asia/Hong_Kong`. |
| `GARMIN_CACHE_DB` | SQLite cache path. |
| `GARMIN_CACHE_TTL_SECONDS` | TTL for ranges that include today. Default `600`. Past dates are cached permanently. |
| `MCP_TRANSPORT` | `stdio` (default) or `streamable-http`. |
| `MCP_HTTP_BEARER_TOKEN` | Required when transport is `streamable-http`. |

Never commit `.env`, token files, or `*.db`.

## Run

```powershell
uv run garmin-mcp
```

Tools (all read-only):

- `get_health_overview(days=7, account=None)`
- `get_daily_detail(date, account=None, include_raw=False)`
- `list_workouts(days=14, activity_type=None, account=None)`
- `get_workout_detail(activity_id, account=None, include_splits=True)`
- `compare_periods(start_a, end_a, start_b, end_b, account=None)`
- `list_accounts()`

`account` is `global` or `cn`.

## Official Personal API paths used

Base URL: `https://personal.connectapi.garmin.com`

Token: `POST /personalapitoken-service/personal-api/personal-api-key/token` with `Authorization: ApiKey <key>`. The official Python client receives a JWT as plain text; expiry is the JWT `exp` claim. This server refreshes 60 seconds before expiry and retries once after HTTP 401.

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

Remote Streamable HTTP: set `MCP_TRANSPORT=streamable-http` and `MCP_HTTP_BEARER_TOKEN`, then send `Authorization: Bearer <token>`. Requests without that header receive HTTP 401.

## Tests

```powershell
uv run pytest
```

Tests mock HTTP and providers. They do not call Garmin.
