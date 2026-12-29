# garmin-connect-mcp

[中文文档](README.zh-CN.md) · English

**garmin-connect-mcp** is a self-hosted, strictly read-only [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server for Garmin Connect. It turns your Garmin health and workout data into compact summaries that an AI assistant can use to review your training and recovery, and it includes a coaching Skill for day-to-day analysis.

By default, it uses the **official Garmin Connect Personal API** for both **International (`connect.garmin.com`)** and **China (`connect.garmin.cn`)** accounts. You only need a Personal API key; the default setup does not require your Garmin password. An optional fallback using `garminconnect>=0.3` is available for China accounts without a Personal API key.

The server never creates, uploads, or changes Garmin activities, workouts, or account data. The only POST request it makes to Garmin is the exchange of your Personal API key for a short-lived access token.

This is an independent project and is not affiliated with or endorsed by Garmin.

## Contents

- [Features](#features)
- [MCP tools](#mcp-tools)
- [Quickstart](#quickstart)
- [Connect an AI client](#connect-an-ai-client)
- [Training goals](#training-goals)
- [Customize the Skill and prompts](#customize-the-skill-and-prompts)
- [Security and privacy](#security-and-privacy)
- [Development](#development)
- [License](#license)

## Features

- **Official dual-region access**: The same Personal API integration works with `https://personal.connectapi.garmin.com` and `https://personal.connectapi.garmin.cn`. Access tokens are kept in memory, refreshed 60 seconds before expiry, and renewed once after an HTTP 401.
- **Six compact, intent-based MCP tools**: Overview, daily details, workout lists, workout details, period comparisons, and account status, without exposing a separate tool for every API endpoint.
- **Local SQLite cache**: Data for today expires after 600 seconds by default (`GARMIN_CACHE_TTL_SECONDS`). Past dates are cached permanently. The cache reduces repeated requests to Garmin.
- **Optional in-memory FIT parsing**: With the `fit` extra, `get_workout_detail(..., include_fit=True)` downloads the activity ZIP into memory and extracts sport, duration, distance, average and maximum heart rate, and training effect. Neither the ZIP nor the FIT file is written to disk; only the compact summary is cached. The default (`include_fit=False`) does not download a FIT file. If the extra is missing, the normal workout data is still returned and `fit` reports `missing_dependency`.
- **Training-load metrics**: `compare_periods` compares `distance_km`, `duration_min`, `session_count`, and `training_load` across two periods. This project's training load is the sum of `duration_min * (avg_hr / resting_hr)` for sessions with the required data. It is a simple, transparent estimate, distinct from Garmin's own training-load metric.
- **Personal readiness score**: `readiness` compares the latest available day with your own values over a 14-day window: resting heart rate, HRV (when available), sleep duration, Body Battery, and stress. It returns a 0–100 score, baseline differences, signals, and a recommended intensity.

  | Level | Score | Recommendation |
  | --- | --- | --- |
  | 🟢 Green | 75–100 | `push`: train as planned or progress moderately |
  | 🟡 Yellow | 50–74 | `moderate`: reduce intensity or volume |
  | 🔴 Red | 0–49 | `recover`: prioritize recovery |

- **Built-in coaching Skill**: [`garmin-health-coach`](skills/garmin-health-coach/SKILL.md) produces a structured report in Chinese or English, tailored to bulking, cutting, or traditional strength training.
- **Three native MCP prompts**: Available in clients that support MCP prompts.

  | Prompt | Purpose |
  | --- | --- |
  | `daily_readiness(account=None)` | Assess today's readiness and suggest intensity, volume, and RPE. |
  | `weekly_training_review(account=None)` | Review the last 7 days of training volume, load, and recovery against the previous 7 days. |
  | `recovery_check(days=7, account=None)` | Examine sleep, stress, Body Battery, resting heart rate, and HRV, and suggest a recovery plan. |

## MCP tools

| Tool | Description |
| --- | --- |
| `get_health_overview(days=7, account=None)` | Multi-day summary of sleep, resting heart rate, HRV, stress, Body Battery, and steps, plus `readiness` and the local goal `profile` if present. |
| `get_daily_detail(date, account=None, include_raw=False)` | Detailed data for one day. `include_raw=True` additionally returns sanitized raw data. |
| `list_workouts(days=14, activity_type=None, account=None)` | Workout list with time, type, duration, distance, pace, average heart rate, and calories; optionally filter by activity type. |
| `get_workout_detail(activity_id, account=None, include_splits=True, include_fit=False)` | Details for one workout, with optional splits and FIT summary. |
| `compare_periods(start_a, end_a, start_b, end_b, account=None)` | Compare health, recovery, and training across two date ranges. |
| `list_accounts()` | Show configured accounts and cache status without revealing credentials. |

Dates use `YYYY-MM-DD`. `account` selects `global` (the official Personal API, for either region) or `cn` (the optional `garminconnect` China fallback). If omitted, the default account is used.

## Quickstart

Requires **Python 3.12 or later** and [uv](https://docs.astral.sh/uv/). Clone or download this repository, then open a terminal in its root directory.

### 1. Install

```powershell
uv venv
uv pip install -e ".[dev]"
```

Optional extras can be installed separately or together:

```powershell
# Optional China fallback (garminconnect)
uv pip install -e ".[dev,china]"

# Optional in-memory FIT parsing (fitparse)
uv pip install -e ".[dev,fit]"

# Everything
uv pip install -e ".[dev,china,fit]"
```

To use `pip` without uv, see the [alternative installation](#alternative-installation-with-pip).

### 2. Configure Garmin access

Create a copy of the example configuration:

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

Create a **Personal API Key** in the settings of Garmin Connect Web for your region, and enter it in `.env`.

**International account**

```dotenv
GARMIN_PERSONAL_API_KEY=<YOUR_PERSONAL_API_KEY>
GARMIN_PERSONAL_API_BASE_URL=https://personal.connectapi.garmin.com
GARMIN_DEFAULT_ACCOUNT=global
```

**China account (official Personal API, recommended)**

```dotenv
GARMIN_PERSONAL_API_KEY=<YOUR_CHINA_PERSONAL_API_KEY>
GARMIN_PERSONAL_API_BASE_URL=https://personal.connectapi.garmin.cn
GARMIN_DEFAULT_ACCOUNT=global
```

> **Account naming:** The account named `global` represents the official Personal API in **both** regions. Keep `GARMIN_DEFAULT_ACCOUNT=global` when using a China Personal API key. The `cn` account is reserved for the separate `garminconnect` fallback. You can also set `GARMIN_PERSONAL_API_REGION=cn` instead of the base URL; an explicit `GARMIN_PERSONAL_API_BASE_URL` takes precedence.

**Optional China fallback**

Install the `china` extra, then configure:

```dotenv
GARMIN_CN_EMAIL=<YOUR_GARMIN_CN_EMAIL>
GARMIN_CN_PASSWORD=<YOUR_GARMIN_CN_PASSWORD>
GARMIN_DEFAULT_ACCOUNT=cn
```

This adapter signs in to `connect.garmin.cn` through the third-party `garminconnect>=0.3` library with `is_cn=True` and saves its tokens locally. If no Personal API key is configured and the default account is left unchanged, the server also uses this fallback automatically when its credentials or saved tokens are available.

### Configuration reference

| Variable | Default | Description |
| --- | --- | --- |
| `GARMIN_PERSONAL_API_KEY` | empty | Official Personal API key. |
| `GARMIN_PERSONAL_API_REGION` | `com` | `com` or `cn`. |
| `GARMIN_PERSONAL_API_BASE_URL` | derived from region | Explicit Personal API base URL; overrides the region setting. |
| `GARMIN_CN_EMAIL`, `GARMIN_CN_PASSWORD` | empty | Credentials for the optional China fallback only. |
| `GARMIN_CN_TOKEN_PATH` | `./garmin_cn_tokens.json` | Token file for the China fallback. |
| `GARMIN_DEFAULT_ACCOUNT` | `global` | `global` for the official Personal API, `cn` for the China fallback. |
| `GARMIN_TIMEZONE` | `Asia/Hong_Kong` | Time zone used to determine the current date. |
| `GARMIN_CACHE_DB` | `./garmin_cache.db` | Local SQLite cache file. |
| `GARMIN_CACHE_TTL_SECONDS` | `600` | Cache lifetime for data that includes today. |
| `GARMIN_PROFILE_PATH` | `./profile.json` | Optional local training-goal profile. |
| `MCP_TRANSPORT` | `stdio` | `stdio` or `streamable-http`. |
| `MCP_HTTP_BEARER_TOKEN` | empty | Required for `streamable-http`. |
| `MCP_HTTP_HOST`, `MCP_HTTP_PORT` | `127.0.0.1`, `8765` | HTTP listening address and port. |

Restart the MCP server or client after changing `.env`.

### 3. Test and run

```powershell
uv run pytest
uv run garmin-mcp
```

The tests run offline and do not need Garmin credentials. Some FIT tests are skipped if the optional `fit` extra is not installed. With the default `stdio` transport, `uv run garmin-mcp` waits for an MCP client on standard input; normally your AI client starts it automatically.

### Alternative installation with pip

```powershell
# Windows
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```

```bash
# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest
```

## Connect an AI client

Keep `MCP_TRANSPORT=stdio` for local stdio clients. The configuration examples use an absolute path to the repository because the server reads `.env` and `profile.json` from its working directory; `uv run --directory` starts it in the repository root. On Windows, use forward slashes in JSON paths, for example `C:/Users/you/garmin-connect-mcp`. If a desktop client cannot find `uv`, set `command` to the absolute path of the `uv` executable.

### Antigravity: install MCP and the Skill together

From the repository root, optionally preview the changes, then install:

```powershell
uv run python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill --dry-run
uv run python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill
```

Replace `<REPO_PATH>` with your local repository path. For example, use `(Get-Location).Path` without quotes in PowerShell, or `"$PWD"` in macOS/Linux shells when you are in the repository root.

The installer:

- Adds `garmin-connect` to `~/.gemini/config/mcp_config.json` (Windows: `%USERPROFILE%\.gemini\config\mcp_config.json`) and preserves other MCP servers.
- With `--with-skill`, copies the Skill to `~/.gemini/config/skills/garmin-health-coach/SKILL.md`.
- Saves timestamped `.bak` backups before overwriting existing files.

`--config` and `--skill-path` can override the destination paths. Restart Antigravity, then ask it to call `list_accounts` or analyze your health. See also [integrations/antigravity/README.md](integrations/antigravity/README.md).

### Cursor / Grok / Claude Desktop

Merge this `stdio` configuration into your client's MCP settings, replacing the path with your own:

```json
{
  "mcpServers": {
    "garmin-connect": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/garmin-connect-mcp", "garmin-mcp"]
    }
  }
}
```

- **Cursor**: `~/.cursor/mcp.json`, or `.cursor/mcp.json` in a project.
- **Grok**: Use the same JSON in a Grok client that accepts the `mcpServers` format. For Grok Bot, which connects to remote MCP servers, use the [remote HTTPS setup](#remote-https).
- **Claude Desktop**: Open the developer settings and edit `claude_desktop_config.json`.

Do not put API keys in the client configuration; the server reads them from `.env`. For clients other than Antigravity, copy [skills/garmin-health-coach/SKILL.md](skills/garmin-health-coach/SKILL.md) into that client's skills location if it supports Skills, or use the built-in MCP prompts.

### Gemini Web

Use [integrations/gemini-web/mcp-superassistant.template.json](integrations/gemini-web/mcp-superassistant.template.json) with the **MCP-SuperAssistant-G** browser extension:

1. Copy the template to a local configuration file and replace `<REPO_PATH>`.
2. Start the extension's local proxy (`mcp-superassistant-proxy`) with that configuration.
3. Enable MCP-SuperAssistant-G in your browser, connect it to the local proxy, and call `list_accounts` from Gemini Web.

### Remote HTTPS

Set the following in `.env`. `MCP_HTTP_BEARER_TOKEN` is required; the HTTP server will not start without it.

```dotenv
MCP_TRANSPORT=streamable-http
MCP_HTTP_HOST=127.0.0.1
MCP_HTTP_PORT=8765
MCP_HTTP_BEARER_TOKEN=<LONG_RANDOM_TOKEN>
```

Generate a token with:

```powershell
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Run `uv run garmin-mcp` and put the server behind an HTTPS tunnel or reverse proxy. Clients connect to `https://<YOUR_PUBLIC_HOST>/mcp` with the header `Authorization: Bearer <LONG_RANDOM_TOKEN>`. Requests without a valid token receive HTTP 401. See [integrations/remote-http/README.md](integrations/remote-http/README.md) for Cloudflare Tunnel, Caddy, and Nginx instructions.

## Training goals

The Skill supports three selectable modes through `goal`:

| `goal` | Focus | How the advice changes |
| --- | --- | --- |
| `bulking` | Build muscle | Progressive overload and hypertrophy sets; reduce accessory volume on yellow or red days and avoid excessive cardio. |
| `cutting` | Lose fat while preserving muscle | Maintain lifting weights while controlling volume, add Zone 2 cardio or daily steps, and replace HIIT with easier activity when recovery is poor. |
| `strength` | Traditional strength training | Heavy main lifts of 3–5 reps with full rests; switch to technique or speed work on yellow days and avoid heavy attempts on red days. |

### Set a default in profile.json

Copy the example profile:

```powershell
# Windows PowerShell
Copy-Item profile.example.json profile.json
```

```bash
# macOS / Linux
cp profile.example.json profile.json
```

Edit `profile.json`:

```json
{
  "goal": "bulking",
  "weekly_sessions_target": 4,
  "notes": "Focus on hypertrophy and recovery; avoid excessive cardio."
}
```

- `goal`: `"bulking"`, `"cutting"`, or `"strength"`.
- `weekly_sessions_target`: A positive integer for your weekly number of training sessions.
- `notes`: Training preferences, such as target muscle groups, equipment, or exercises to avoid.

`profile.json` is optional and ignored by Git. The server reads it whenever `get_health_overview` or an MCP prompt is called, and passes only these three fields to the AI. You can edit it without restarting. The `available_goals` field in the example is informational and is not sent to the AI. Keep personal or medical information out of `notes`.

### Switch temporarily in chat

State the goal in your message:

- "Check my health status using the cutting mode."
- "How hard can I train today? Use traditional strength training."
- "按增肌模式检查我的健康状态，今天能练多狠？"

A goal stated in chat takes priority for that request and does not change `profile.json`. To change the default permanently, edit the file. If neither the chat nor the profile specifies a goal, the Skill gives general advice and tells you which modes are available.

### Add or change a mode

Edit section 3 of [skills/garmin-health-coach/SKILL.md](skills/garmin-health-coach/SKILL.md). Adjust the green, yellow, and red guidance for an existing mode, or add a new subsection such as `endurance` with its own instructions. Then set that value as `goal` in `profile.json`, and re-sync the Skill as described below. The `goal` field accepts any non-empty string; the actual coaching rules are defined in the Skill.

## Customize the Skill and prompts

### The garmin-health-coach Skill

The Skill is a plain Markdown file: [skills/garmin-health-coach/SKILL.md](skills/garmin-health-coach/SKILL.md).

- **Trigger words**: Edit the `description` in the YAML frontmatter at the top. Add phrases such as "今天恢复得怎么样" or "should I rest today". Keep `name: garmin-health-coach` unless you also update the installer.
- **Analysis steps**: Edit sections 1–3 to change which tools are called, the date ranges, or how data is interpreted. For example, increase the workout window.
- **Output format**: Edit section 4 to change the report sections, length, language, or level of detail.

To apply your changes to Antigravity, copy the updated file again:

```powershell
uv run python scripts/install_connectors.py --client antigravity --repo "<REPO_PATH>" --with-skill
```

The installer backs up the previously installed Skill. Start a new client session if the old instructions are still used. Edit the copy in the repository so your changes remain versioned.

### Native MCP prompts

The prompt templates are the functions decorated with `@mcp.prompt()` in [src/garmin_mcp/server.py](src/garmin_mcp/server.py): `daily_readiness`, `weekly_training_review`, and `recovery_check`. Edit the returned text to change their instructions or report format. Each one appends the local profile through `_profile_prompt_context()`.

To add a prompt, define another `@mcp.prompt()` function with a unique name, typed arguments, and a docstring. Restart the MCP client or server afterward, and run `uv run pytest` to check your changes.

### Readiness and training calculations

`compute_readiness()` and the training-load calculations are in [src/garmin_mcp/training.py](src/garmin_mcp/training.py). If you change scoring thresholds or behavior, update [tests/test_readiness.py](tests/test_readiness.py) or [tests/test_training.py](tests/test_training.py) and keep the Skill consistent with the new thresholds.

## Security and privacy

- **Read-only Garmin access**: The server reads health and activity data and does not upload workouts or modify your Garmin account.
- **Local private files**: [.gitignore](.gitignore) excludes `.env`, `profile.json`, SQLite databases (`*.db`, `*.db-wal`, `*.db-shm`, `*.sqlite`), token files (`*tokens*.json`), and `.fit` files. Never commit these files or put real credentials in client configurations.
- **Credential handling**: The server does not log or return API keys, passwords, or tokens. Only the example files, `.env.example` and `profile.example.json`, are tracked; keep them free of real personal data.
- **Local storage is not encrypted**: The SQLite cache contains personal health data. Keep your computer secure, and stop the server before deleting the cache if you want to clear it.
- **AI clients receive requested data**: Data returned by MCP tools is sent to the AI client you connect. Use clients and models you trust, and enable `include_raw` only when you need it.
- **Secure remote access**: Remote HTTP requires `MCP_HTTP_BEARER_TOKEN`. Keep the server bound to `127.0.0.1` and expose it only through HTTPS. Rotate the key or token if it is exposed.

The readiness score and coaching reports provide general fitness guidance and are not a substitute for medical advice.

## Development

```powershell
uv run pytest
```

GitHub Actions runs the offline test suite on Python 3.12 and 3.13 ([.github/workflows/ci.yml](.github/workflows/ci.yml)). Tests use mocked responses and synthetic data.

| Path | Contents |
| --- | --- |
| `src/garmin_mcp/server.py` | MCP tools, prompts, and transports |
| `src/garmin_mcp/config.py` | Environment configuration and local profile |
| `src/garmin_mcp/providers/` | Official Personal API and optional China adapter |
| `src/garmin_mcp/cache.py` | SQLite cache |
| `src/garmin_mcp/normalizer.py` | Garmin data normalization |
| `src/garmin_mcp/fit.py`, `src/garmin_mcp/training.py` | FIT parsing, training load, and readiness |
| `skills/garmin-health-coach/SKILL.md` | Bundled coaching Skill |

See [SPEC.md](SPEC.md) for the project specification and [VERIFICATION.md](VERIFICATION.md) for the verified official API endpoints.

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 Qibin Yang.
