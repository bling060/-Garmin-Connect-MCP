# Orca prompts for the next iteration

v0.1 is already on `main`. Use these prompts in separate Orca worktrees so Antigravity and Grok/Cursor do not edit the same files.

## Antigravity — live Personal API verification

```text
You are working in the garmin-connect-mcp repo on a new worktree branched from main.
Read SPEC.md, AGENTS.md, README.md, and src/garmin_mcp/providers/personal_api.py.

Goal: verify the official Garmin Connect Personal API against a real key WITHOUT committing secrets.

Constraints:
- Strictly read-only. Do not add write, upload, delete, or workout-push calls.
- Do not print, log, or commit GARMIN_PERSONAL_API_KEY, access tokens, .env, or *.db.
- Keep unit tests offline.

Tasks:
1. Confirm these paths still match Garmin's official client garmin/connect-personal-api-python:
   POST /personalapitoken-service/personal-api/personal-api-key/token (Authorization: ApiKey ...)
   GET /usersummary-service/v2/dailysummaries
   GET /sleep-service/sleep/dailySleep
   GET /sleep-service/sleep/dailySleepSummariesByDate
   GET /hrv-service/hrv/{date}
   GET /hrv-service/hrv/daily/{start}/{end}
   GET /usersummary-service/stats/stress/daily/{start}/{end}
   GET /wellness-service/wellness/bodyBattery/reports/daily
   GET /wellness-service/wellness/dailyHeartRate
   GET /activitylist-service/activities/search/activities
   GET /activity-service/activity/{activity_id}
   GET /activity-service/activity/{activity_id}/workouts
2. Note that the official token endpoint returns a JWT as plain text, and expiry comes from the JWT exp claim. Keep the 60s pre-expiry refresh and the single 401 retry.
3. If a local .env exists, run one live read of yesterday's daily summary and record only field names and HTTP status, never values that identify the user and never the token.
4. If response shapes differ from normalizer.py, adjust field aliases in normalizer.py only when the change is required, and add a mocked fixture test.
5. Run pytest and leave git status free of secrets.

Deliverable: a short VERIFICATION.md with endpoint status codes and any normalizer alias changes.
```

## Grok / Cursor — FIT parsing and training-load metrics

```text
You are working in the garmin-connect-mcp repo on a new worktree branched from main.
Read SPEC.md and the current v0.1 code before editing.

Goal: add optional read-only FIT parsing and compact training-load metrics for a personal bulking / training review.

Constraints:
- Strictly read-only.
- Do not commit .env, API keys, tokens, FIT files, or SQLite databases.
- Do not expand the MCP surface into one tool per Garmin endpoint. Keep intent tools.
- Default tool responses must stay compact.

Tasks:
1. Add an optional dependency group fit = ["fitparse"] or equivalent, without making it required.
2. The official download endpoint is GET /download-service/files/activity/{activity_id} and returns ZIP bytes. If you add FIT support, download in memory, parse summary fields only (sport, duration, distance, avg/max HR, training effect), and never write the FIT file into the repo.
3. Add a derived metric helper, not a new network call, that computes from cached workouts:
   - weekly distance_km and duration_min
   - session count
   - a simple training load = duration_min * (avg_hr / resting_hr) when both heart rates exist
4. Expose the derived metrics inside get_workout_detail or compare_periods, not as a pile of new tools.
5. Add offline tests with a tiny synthetic fixture. Do not require network access.
6. Run pytest.

Deliverable: code + tests, and a note in README.md describing the optional FIT extra.
```

## Merge order

1. Merge the Antigravity verification branch first if it changes endpoint paths or normalizer aliases.
2. Then merge the Grok/Cursor metrics branch.
3. Re-run pytest on main after each merge.
```
