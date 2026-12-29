"""FastMCP server exposing six read-only intent tools."""

from __future__ import annotations

import hmac
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastmcp import FastMCP

from garmin_mcp.cache import SqliteCache
from garmin_mcp.config import ACCOUNT_CN, ACCOUNT_GLOBAL, Settings, load_goal_profile, load_settings
from garmin_mcp.fit import apply_fit_to_workout, parse_fit_summary
from garmin_mcp.models import AccountStatus, DayBundle, GoalProfile, WorkoutSummary
from garmin_mcp.normalizer import (
    build_overview,
    compare_period_summaries,
    compact_payload,
    dump_model,
    normalize_sleep,
    normalize_workout,
    summarize_period,
    normalize_daily,
)
from garmin_mcp.training import compute_readiness, training_review_for_period
from garmin_mcp.providers.base import GarminProvider, GarminProviderError
from garmin_mcp.providers.china_api import ChinaGarminProvider
from garmin_mcp.providers.personal_api import GlobalPersonalApiProvider

mcp = FastMCP("garmin-connect-mcp")


def _parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise GarminProviderError(
            f"{field} must be YYYY-MM-DD.",
            code="invalid_argument",
        ) from exc


def _today(tz_name: str) -> date:
    return datetime.now(ZoneInfo(tz_name)).date()


class GarminService:
    def __init__(
        self,
        settings: Settings,
        *,
        providers: dict[str, GarminProvider] | None = None,
        cache: SqliteCache | None = None,
    ) -> None:
        self.settings = settings
        self.cache = cache or SqliteCache(
            settings.cache_db,
            ttl_seconds=settings.cache_ttl_seconds,
            timezone=settings.timezone,
        )
        self._providers = providers if providers is not None else self._build_providers()

    def _build_providers(self) -> dict[str, GarminProvider]:
        providers: dict[str, GarminProvider] = {}
        if self.settings.personal_api_key:
            providers[ACCOUNT_GLOBAL] = GlobalPersonalApiProvider(
                self.settings.personal_api_key,
                base_url=self.settings.personal_api_base_url,
            )
        providers[ACCOUNT_CN] = ChinaGarminProvider(
            self.settings.cn_email,
            self.settings.cn_password,
            self.settings.cn_token_path,
        )
        return providers

    def provider_for(self, account: str | None) -> tuple[str, GarminProvider]:
        try:
            name = self.settings.resolve_account(account)
        except ValueError as exc:
            raise GarminProviderError(str(exc), code="invalid_argument") from exc
        provider = self._providers.get(name)
        if provider is None:
            raise GarminProviderError(
                f"Account '{name}' is not configured.",
                code="not_configured",
                account=name,
            )
        if name == ACCOUNT_GLOBAL and not self.settings.personal_api_key and account is None:
            # Default global is missing; fall back to cn only when cn can be used.
            cn = self._providers.get(ACCOUNT_CN)
            if cn is not None and (self.settings.cn_token_path.is_file() or (self.settings.cn_email and self.settings.cn_password)):
                return ACCOUNT_CN, cn
        if name == ACCOUNT_GLOBAL and not self.settings.personal_api_key and ACCOUNT_GLOBAL in self._providers:
            pass
        return name, provider

    async def _cached(self, account: str, key: str, end_date: str | None, loader) -> Any:
        hit = self.cache.get(account, key)
        if hit is not None:
            return hit
        value = await loader()
        self.cache.set(account, key, value, end_date=end_date)
        return value

    def _cached_recent_workouts(self, account: str, end: date) -> list[WorkoutSummary]:
        """Read cached workouts from memory/SQLite without making an extra Garmin request."""
        for window in (7, 14):
            start_s = (end - timedelta(days=window - 1)).isoformat()
            end_s = end.isoformat()
            cached = self.cache.get(account, f"workouts:{start_s}:{end_s}:")
            if isinstance(cached, list):
                return [normalize_workout(row) for row in cached]
            if isinstance(cached, dict) and isinstance(cached.get("activities"), list):
                return [normalize_workout(row) for row in cached["activities"]]
        return []

    async def _baseline_history(
        self,
        name: str,
        provider: GarminProvider,
        start: date,
        end: date,
        current_bundles: list[DayBundle],
    ) -> list[DayBundle]:
        """Build a 14-day window of history without extra requests when days >= 14."""
        target_start = end - timedelta(days=13)
        if target_start >= start:
            return list(current_bundles)
        prior_end = start - timedelta(days=1)
        prior_start_s = target_start.isoformat()
        prior_end_s = prior_end.isoformat()
        try:
            prior_dailies = await self._cached(
                name,
                f"dailies:{prior_start_s}:{prior_end_s}",
                prior_end_s,
                lambda: provider.get_daily_summaries(prior_start_s, prior_end_s),
            )
            prior_sleeps = await self._cached(
                name,
                f"sleeps:{prior_start_s}:{prior_end_s}",
                prior_end_s,
                lambda: provider.get_sleep_summaries(prior_start_s, prior_end_s),
            )
            prior_hrvs = await self._cached(
                name,
                f"hrv:{prior_start_s}:{prior_end_s}",
                prior_end_s,
                lambda: provider.get_hrv_summaries(prior_start_s, prior_end_s),
            )
        except Exception:
            return list(current_bundles)
        prior_overview = build_overview(
            account=name,
            days=(prior_end - target_start).days + 1,
            start_date=prior_start_s,
            end_date=prior_end_s,
            dailies=prior_dailies,
            sleeps=prior_sleeps,
            hrvs=prior_hrvs,
        )
        by_date = {bundle.date: bundle for bundle in prior_overview.daily}
        for bundle in current_bundles:
            by_date[bundle.date] = bundle
        return [by_date[d] for d in sorted(by_date)]

    async def health_overview(self, days: int = 7, account: str | None = None) -> dict[str, Any]:
        days = max(1, min(int(days), 90))
        name, provider = self.provider_for(account)
        end = _today(self.settings.timezone)
        start = end - timedelta(days=days - 1)
        start_s, end_s = start.isoformat(), end.isoformat()
        dailies = await self._cached(name, f"dailies:{start_s}:{end_s}", end_s, lambda: provider.get_daily_summaries(start_s, end_s))
        sleeps = await self._cached(name, f"sleeps:{start_s}:{end_s}", end_s, lambda: provider.get_sleep_summaries(start_s, end_s))
        hrvs = await self._cached(name, f"hrv:{start_s}:{end_s}", end_s, lambda: provider.get_hrv_summaries(start_s, end_s))
        overview = build_overview(
            account=name,
            days=days,
            start_date=start_s,
            end_date=end_s,
            dailies=dailies,
            sleeps=sleeps,
            hrvs=hrvs,
        )
        history_14d = await self._baseline_history(name, provider, start, end, overview.daily)
        today_bundle: DayBundle | None = None
        for candidate in reversed(overview.daily):
            has_daily = candidate.daily is not None and any(
                v is not None
                for v in (
                    candidate.daily.resting_hr,
                    candidate.daily.hrv_ms,
                    candidate.daily.avg_stress,
                    candidate.daily.body_battery_high,
                    candidate.daily.body_battery_latest,
                )
            )
            has_sleep = candidate.sleep is not None and candidate.sleep.duration_min is not None
            if has_daily or has_sleep:
                today_bundle = candidate
                break
        recent_workouts = self._cached_recent_workouts(name, end)
        overview.readiness = compute_readiness(today_bundle, history_14d, recent_workouts)
        overview.profile = load_goal_profile(self.settings.profile_path)
        return dump_model(overview)

    async def daily_detail(self, day: str, account: str | None = None, include_raw: bool = False) -> dict[str, Any]:
        _parse_date(day, "date")
        name, provider = self.provider_for(account)
        daily_raw = await self._cached(name, f"daily:{day}", day, lambda: provider.get_daily_summaries(day, day))
        sleep_raw = await self._cached(name, f"sleep:{day}", day, lambda: provider.get_sleep(day))
        hrv_raw = await self._cached(name, f"hrvday:{day}", day, lambda: provider.get_hrv(day))
        stress_raw = await self._cached(name, f"stress:{day}", day, lambda: provider.get_stress(day, day))
        bb_raw = await self._cached(name, f"bb:{day}", day, lambda: provider.get_body_battery(day, day))
        hr_raw = await self._cached(name, f"hr:{day}", day, lambda: provider.get_heart_rate(day))
        daily = normalize_daily(daily_raw, day)
        if daily.hrv_ms is None:
            hrv_daily = normalize_daily(hrv_raw, day)
            daily.hrv_ms = hrv_daily.hrv_ms
            daily.hrv_status = daily.hrv_status or hrv_daily.hrv_status
        if daily.avg_stress is None or daily.max_stress is None:
            stress_daily = normalize_daily(stress_raw, day)
            if daily.avg_stress is None:
                daily.avg_stress = stress_daily.avg_stress
            if daily.max_stress is None:
                daily.max_stress = stress_daily.max_stress
        if daily.body_battery_high is None:
            bb = normalize_daily(bb_raw, day)
            daily.body_battery_high = bb.body_battery_high
            daily.body_battery_low = daily.body_battery_low or bb.body_battery_low
            daily.body_battery_latest = daily.body_battery_latest or bb.body_battery_latest
            daily.body_battery_charged = daily.body_battery_charged or bb.body_battery_charged
            daily.body_battery_drained = daily.body_battery_drained or bb.body_battery_drained
        sleep = normalize_sleep(sleep_raw, day)
        result: dict[str, Any] = {
            "account": name,
            "date": day,
            "daily": dump_model(daily),
            "sleep": dump_model(sleep),
            "resting_hr_from_hr": normalize_daily(hr_raw, day).resting_hr,
        }
        if include_raw:
            result["raw"] = compact_payload(
                {
                    "daily": daily_raw,
                    "sleep": sleep_raw,
                    "hrv": hrv_raw,
                    "stress": stress_raw,
                    "body_battery": bb_raw,
                    "heart_rate": hr_raw,
                }
            )
        return compact_payload(result)

    async def list_workouts(
        self,
        days: int = 14,
        activity_type: str | None = None,
        account: str | None = None,
    ) -> dict[str, Any]:
        days = max(1, min(int(days), 180))
        name, provider = self.provider_for(account)
        end = _today(self.settings.timezone)
        start = end - timedelta(days=days - 1)
        start_s, end_s = start.isoformat(), end.isoformat()
        key = f"workouts:{start_s}:{end_s}:{activity_type or ''}"
        raw = await self._cached(
            name,
            key,
            end_s,
            lambda: provider.search_activities(start_s, end_s, activity_type),
        )
        rows = raw if isinstance(raw, list) else (raw.get("activities") if isinstance(raw, dict) else [])
        if not isinstance(rows, list):
            rows = []
        workouts = [dump_model(normalize_workout(row)) for row in rows]
        return {"account": name, "start_date": start_s, "end_date": end_s, "count": len(workouts), "workouts": workouts}

    async def workout_detail(
        self,
        activity_id: str,
        account: str | None = None,
        include_splits: bool = True,
        include_fit: bool = False,
    ) -> dict[str, Any]:
        if not str(activity_id).strip():
            raise GarminProviderError("activity_id is required.", code="invalid_argument")
        name, provider = self.provider_for(account)
        raw = await self._cached(name, f"activity:{activity_id}", None, lambda: provider.get_activity(str(activity_id)))
        workout = normalize_workout(raw)
        # Past activities are stable; if the workout started before today, keep it permanently.
        start_day = (workout.start_time or "")[:10] or None
        if start_day:
            self.cache.set(name, f"activity:{activity_id}", raw, end_date=start_day)
        result: dict[str, Any] = {"account": name, "workout": dump_model(workout)}
        if include_splits:
            splits = await self._cached(
                name,
                f"splits:{activity_id}",
                start_day,
                lambda: provider.get_activity_splits(str(activity_id)),
            )
            result["splits"] = compact_payload(splits)
        if include_fit:
            try:
                fit_summary = await self._fit_summary(name, provider, str(activity_id), start_day)
            except GarminProviderError as exc:
                result["fit"] = exc.as_dict()
            else:
                result["fit"] = fit_summary
                apply_fit_to_workout(result["workout"], fit_summary)
        return compact_payload(result)

    async def _fit_summary(
        self,
        account: str,
        provider: GarminProvider,
        activity_id: str,
        end_date: str | None,
    ) -> dict[str, Any]:
        """Download and parse a FIT summary once, then keep only the compact fields."""
        key = f"fit:{activity_id}"
        cached = self.cache.get(account, key)
        if isinstance(cached, dict):
            return cached
        payload = await provider.download_activity_file(activity_id)
        if not isinstance(payload, (bytes, bytearray)):
            raise GarminProviderError(
                "Activity download did not return file bytes.",
                code="upstream_error",
                account=account,
            )
        summary = parse_fit_summary(bytes(payload))
        self.cache.set(account, key, summary, end_date=end_date)
        return summary

    async def _period_bundle(self, name: str, provider: GarminProvider, start_s: str, end_s: str):
        dailies = await self._cached(name, f"dailies:{start_s}:{end_s}", end_s, lambda: provider.get_daily_summaries(start_s, end_s))
        sleeps = await self._cached(name, f"sleeps:{start_s}:{end_s}", end_s, lambda: provider.get_sleep_summaries(start_s, end_s))
        hrvs = await self._cached(name, f"hrv:{start_s}:{end_s}", end_s, lambda: provider.get_hrv_summaries(start_s, end_s))
        workouts_raw = await self._cached(
            name,
            f"workouts:{start_s}:{end_s}:",
            end_s,
            lambda: provider.search_activities(start_s, end_s, None),
        )
        start = _parse_date(start_s, "start")
        end = _parse_date(end_s, "end")
        days = (end - start).days + 1
        overview = build_overview(
            account=name,
            days=days,
            start_date=start_s,
            end_date=end_s,
            dailies=dailies,
            sleeps=sleeps,
            hrvs=hrvs,
        )
        rows = workouts_raw if isinstance(workouts_raw, list) else []
        workouts = [normalize_workout(row) for row in rows]
        review = training_review_for_period(overview, workouts)
        return summarize_period(overview, workouts), review

    async def compare(
        self,
        start_a: str,
        end_a: str,
        start_b: str,
        end_b: str,
        account: str | None = None,
    ) -> dict[str, Any]:
        for label, value in (("start_a", start_a), ("end_a", end_a), ("start_b", start_b), ("end_b", end_b)):
            _parse_date(value, label)
        if start_a > end_a or start_b > end_b:
            raise GarminProviderError("Each period start must be on or before its end.", code="invalid_argument")
        name, provider = self.provider_for(account)
        summary_a, training_a = await self._period_bundle(name, provider, start_a, end_a)
        summary_b, training_b = await self._period_bundle(name, provider, start_b, end_b)
        comparison = compare_period_summaries(
            account=name,
            start_a=start_a,
            end_a=end_a,
            start_b=start_b,
            end_b=end_b,
            summary_a=summary_a,
            summary_b=summary_b,
            training_a=training_a,
            training_b=training_b,
        )
        return dump_model(comparison)

    async def accounts(self) -> dict[str, Any]:
        statuses: list[dict[str, Any]] = []
        for item in self.settings.accounts():
            provider = self._providers.get(item.name)
            auth = "not_configured"
            if item.configured and provider is not None:
                auth = "configured"
            elif item.configured:
                auth = "configured"
            status = AccountStatus(
                account=item.name,
                provider_type=item.provider_type,
                configured=item.configured,
                default=item.name == self.settings.default_account,
                auth=auth,
                cache=self.cache.health(),
                detail=item.detail,
            )
            statuses.append(dump_model(status))
        return {"default_account": self.settings.default_account, "accounts": statuses}


_service: GarminService | None = None


def get_service() -> GarminService:
    global _service
    if _service is None:
        _service = GarminService(load_settings())
    return _service


def set_service(service: GarminService | None) -> None:
    global _service
    _service = service


async def _safe(coro) -> dict[str, Any]:
    try:
        return await coro
    except GarminProviderError as exc:
        return exc.as_dict()
    except Exception:
        return {"error": "Unexpected server error while reading Garmin data.", "code": "internal_error"}


@mcp.tool()
async def get_health_overview(days: int = 7, account: str | None = None) -> dict[str, Any]:
    """Compact multi-day health summary: sleep, resting HR, HRV, stress, Body Battery, steps."""
    return await _safe(get_service().health_overview(days, account))


@mcp.tool()
async def get_daily_detail(date: str, account: str | None = None, include_raw: bool = False) -> dict[str, Any]:
    """Single-day breakdown. Set include_raw=true only when a sanitized raw payload is needed."""
    return await _safe(get_service().daily_detail(date, account, include_raw))


@mcp.tool()
async def list_workouts(
    days: int = 14,
    activity_type: str | None = None,
    account: str | None = None,
) -> dict[str, Any]:
    """Compact workout list: time (UTC+8), type, duration, distance_km, pace, avg HR, calories."""
    return await _safe(get_service().list_workouts(days, activity_type, account))


@mcp.tool()
async def get_workout_detail(
    activity_id: str,
    account: str | None = None,
    include_splits: bool = True,
    include_fit: bool = False,
) -> dict[str, Any]:
    """On-demand detail for one workout. include_fit adds an in-memory FIT summary."""
    return await _safe(get_service().workout_detail(activity_id, account, include_splits, include_fit))


@mcp.tool()
async def compare_periods(
    start_a: str,
    end_a: str,
    start_b: str,
    end_b: str,
    account: str | None = None,
) -> dict[str, Any]:
    """Compare two date ranges for sleep, HRV, resting HR, steps, workout volume, and training load."""
    return await _safe(get_service().compare(start_a, end_a, start_b, end_b, account))


@mcp.tool()
async def list_accounts() -> dict[str, Any]:
    """List configured accounts (global, cn) and cache health without exposing secrets."""
    return await _safe(get_service().accounts())


def _profile_prompt_context() -> str:
    profile: GoalProfile | None = load_goal_profile(get_service().settings.profile_path)
    if profile is None:
        return ""
    parts: list[str] = []
    if profile.goal:
        parts.append(f"goal={profile.goal}")
    if profile.weekly_sessions_target is not None:
        parts.append(f"weekly_sessions_target={profile.weekly_sessions_target}")
    if profile.notes:
        parts.append(f"notes={profile.notes}")
    if not parts:
        return ""
    return "\nUser goal profile (from local profile.json): " + "; ".join(parts) + "."


def _account_clause(account: str | None) -> str:
    return f', account="{account}"' if account else ""


@mcp.prompt()
def daily_readiness(account: str | None = None) -> str:
    """Assess today's training readiness against the user's 14-day Garmin baseline."""
    acct = _account_clause(account)
    profile_ctx = _profile_prompt_context()
    return (
        "Run a strictly read-only daily readiness assessment using the Garmin Connect MCP tools:\n"
        f"1. Call get_health_overview(days=14{acct}) and list_workouts(days=7{acct}).\n"
        "2. Inspect the computed `readiness` object (level: green/yellow/red, score 0-100, "
        "baseline_deltas, signals, recommended_intensity) against the user's own 14-day baseline.\n"
        "3. Factor in recent 7-day workouts and any user goal profile present.\n"
        "4. Deliver a concise, actionable report with:\n"
        "   - Readiness status (Green Push / Yellow Moderate / Red Recover) & key baseline deltas\n"
        "   - Today's recommended training intensity, volume, and RPE\n"
        "   - Recovery & sleep advice\n"
        "   - 7-day trend summary"
        f"{profile_ctx}"
    )


@mcp.prompt()
def weekly_training_review(account: str | None = None) -> str:
    """Review the past 7 days of training volume, load, and recovery vs the prior week."""
    acct = _account_clause(account)
    profile_ctx = _profile_prompt_context()
    return (
        "Perform a weekly training review using the read-only Garmin Connect MCP tools:\n"
        f"1. Call get_health_overview(days=14{acct}) and list_workouts(days=14{acct}).\n"
        f"2. Call compare_periods(start_a, end_a, start_b, end_b{acct}) comparing the previous 7-day block "
        "(period A) against the most recent 7-day block (period B).\n"
        "3. Summarize weekly session count, total duration, distance, training_load delta, "
        "and recovery shifts (sleep duration, resting HR, HRV if available, stress).\n"
        "4. Give 2-3 concrete adjustments for next week's training volume and recovery."
        f"{profile_ctx}"
    )


@mcp.prompt()
def recovery_check(days: int = 7, account: str | None = None) -> str:
    """Deep-dive into sleep, stress, Body Battery, resting HR, and HRV recovery signals."""
    window = max(14, int(days))
    acct = _account_clause(account)
    profile_ctx = _profile_prompt_context()
    return (
        "Run a focused recovery check using the read-only Garmin Connect MCP tools:\n"
        f"1. Call get_health_overview(days={window}{acct}) and list_workouts(days={days}{acct}).\n"
        f"2. If `readiness.level` is yellow or red, also call get_daily_detail(date=readiness.date{acct}) "
        "to inspect sleep stages (deep/light/REM/awake), Body Battery charge/drain, and max stress.\n"
        "3. Identify primary fatigue drivers compared to the 14-day personal baseline (do not fabricate missing metrics like HRV).\n"
        "4. Provide a concise 24-48h recovery plan covering sleep timing, nutrition/hydration focus, and deload guidance."
        f"{profile_ctx}"
    )


class BearerAuthMiddleware:
    """Reject streamable-http requests that do not present the configured Bearer token."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        presented = headers.get("authorization", "")
        expected = f"Bearer {self.token}"
        if not hmac.compare_digest(presented, expected):
            body = b'{"error":"unauthorized"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def build_http_app(token: str) -> Any:
    app = mcp.http_app(transport="streamable-http")
    return BearerAuthMiddleware(app, token)


def main() -> None:
    settings = load_settings()
    transport = settings.transport
    if transport == "stdio":
        mcp.run(transport="stdio")
        return
    if transport in {"streamable-http", "http"}:
        if not settings.http_bearer_token:
            raise SystemExit("MCP_HTTP_BEARER_TOKEN must be set before starting streamable-http.")
        import uvicorn

        uvicorn.run(build_http_app(settings.http_bearer_token), host=settings.http_host, port=settings.http_port)
        return
    raise SystemExit(f"Unsupported MCP_TRANSPORT '{transport}'. Use stdio or streamable-http.")


if __name__ == "__main__":
    main()
