# Garmin Connect Read-Only Dual-Region MCP Specification

## 1. Goal
Build a lightweight, strictly read-only MCP server connecting Garmin Connect health and activity data to external AI clients (Cursor/Grok, Claude, Antigravity, custom agents), supporting both **International (`garmin.com`)** and **China (`garmin.cn`)** accounts under one unified schema.

## 2. Upstream API & Open-Source References

### 2.1 Official Garmin Connect Personal API (Global — Primary)
- Opened by Garmin in October 2026 for individual developers (free, read-only).
- Key creation: Garmin Connect Web -> Settings -> Personal API Key (expiry: 30 / 90 / 180 / 365 days; shown once).
- Base URL: `https://personal.connectapi.garmin.com`
- Token exchange endpoint:
  - `POST https://personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token`
  - Header: `Authorization: ApiKey <GARMIN_PERSONAL_API_KEY>`
  - Returns short-lived `access_token` and `expires_in`. Refresh proactively 60s before expiry and retry once on HTTP 401.
- Scope: Activity data (JSON & `.FIT`), Health/Wellness data (JSON: dailies, sleep, heart rate, HRV, stress, Body Battery, respiration, body composition), Women's Health data (JSON).
- Docs: `https://developer.garmin.com/gc-developer-program/personal/personal-faq/`

### 2.2 China Account (`connect.garmin.cn` — Adapter Fallback)
- If the China web settings page does not expose Personal API Key yet, use `garminconnect>=0.3` with `is_cn=True`.
- Do **not** use `garth` (deprecated as of 2026). Persist refreshed tokens to `GARMIN_CN_TOKEN_PATH` (`garmin_cn_tokens.json`).
- Normalize auth/rate-limit errors (401/429) into short, actionable messages for the AI instead of raw tracebacks.

### 2.3 Open-Source Reference Projects
- `garmin-personal-mcp` (`https://pypi.org/project/garmin-personal-mcp/`): official Personal API endpoint mapping & filter conventions.
- `garminmcplocal` (`https://pypi.org/project/garminmcplocal/`): hardened read-only FastMCP + httpx design, stdio + Streamable HTTP transport with Bearer auth.

## 3. Four-Layer Architecture
```text
External AI (Cursor / Grok / Antigravity / Claude / Custom Agent)
        |  MCP (stdio locally, Streamable HTTP + Bearer auth remotely)
        v
[1. MCP Tool Layer]          FastMCP intent-driven read-only tools
        |
[2. Normalizer & Aggregator] Unified compact schema (UTC+8, km, min/km, bpm), strip nulls & raw per-second arrays
        |
[3. Cache & Client Layer]    SQLite local cache (today: 5-15m TTL; past dates: permanent) + async httpx
        |
[4. Provider Adapters]       GarminProvider ABC
                             |- GlobalPersonalApiProvider (official Personal API)
                             `- ChinaGarminProvider (garminconnect>=0.3, is_cn=True)
```

## 4. Target Directory Layout
```text
garmin-connect-mcp/
├── pyproject.toml
├── src/garmin_mcp/
│   ├── __init__.py
│   ├── config.py            # Env config & multi-account registry
│   ├── models.py            # Normalized Pydantic schemas (DailySummary, SleepSummary, WorkoutSummary)
│   ├── cache.py             # SQLite TTL + permanent historical cache
│   ├── providers/
│   │   ├── base.py          # Abstract GarminProvider interface
│   │   ├── personal_api.py  # Official Garmin Personal API (token manager + httpx)
│   │   └── china_api.py     # garminconnect>=0.3 (is_cn=True) adapter
│   ├── normalizer.py        # Field trimming, unit/timezone normalization, period comparison
│   └── server.py            # FastMCP server + 5-6 intent-based tools
└── tests/
    ├── test_cache.py
    ├── test_personal_api.py
    └── test_normalizer.py
```

## 5. Intent-Based MCP Tools (Keep Small & Token-Efficient)
1. `get_health_overview(days: int = 7, account: str | None = None)` — compact multi-day summary (sleep duration/stages, resting HR, HRV, stress, Body Battery, steps).
2. `get_daily_detail(date: str, account: str | None = None, include_raw: bool = False)` — single-day breakdown.
3. `list_workouts(days: int = 14, activity_type: str | None = None, account: str | None = None)` — compact workout list (time, type, duration, distance_km, avg_hr, calories, training_effect).
4. `get_workout_detail(activity_id: str, account: str | None = None, include_splits: bool = True)` — on-demand drill-down for one workout.
5. `compare_periods(start_a: str, end_a: str, start_b: str, end_b: str, account: str | None = None)` — trend deltas (sleep, HRV, resting HR, workout volume) computed locally from SQLite cache.
6. `list_accounts()` — reports configured accounts (`global`, `cn`), provider type, and auth/cache health without exposing secrets.

## 6. Hard Rules
- Strictly read-only: no write/push/delete endpoints.
- Default responses must be compact summaries (<10% of raw Garmin JSON size).
- All timestamps reported in `Asia/Hong_Kong` (UTC+8).
- Never log, print, or return API keys, passwords, or access tokens.
