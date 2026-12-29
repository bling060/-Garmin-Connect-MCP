"""China-region adapter using garminconnect>=0.3 with is_cn=True."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable

from garmin_mcp.providers.base import GarminProvider, GarminProviderError

_MISSING_PACKAGE = (
    "China adapter requires the optional package garminconnect>=0.3. "
    "Install it with: pip install 'garmin-connect-mcp[china]'"
)


def _import_garmin() -> Any:
    try:
        import garminconnect
    except ImportError as exc:
        raise GarminProviderError(_MISSING_PACKAGE, code="missing_dependency", account="cn") from exc
    return garminconnect


class ChinaGarminProvider(GarminProvider):
    account = "cn"
    provider_type = "garminconnect_cn"

    def __init__(
        self,
        email: str | None,
        password: str | None,
        token_path: str | Path,
        *,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._email = email
        self._password = password
        self._token_path = Path(token_path)
        self._client_factory = client_factory
        self._client: Any | None = None
        self._lock = asyncio.Lock()

    def _map_error(self, exc: BaseException) -> GarminProviderError:
        name = type(exc).__name__
        text = str(exc).lower()
        if "TooManyRequests" in name or "429" in text or "rate" in text:
            return GarminProviderError(
                "China Garmin account is rate limited (HTTP 429). Wait a few minutes and retry.",
                code="rate_limited",
                account="cn",
            )
        if "Authentication" in name or "401" in text or "unauthorized" in text:
            return GarminProviderError(
                "China Garmin login expired or was rejected. Delete the saved token file and log in again with GARMIN_CN_EMAIL and GARMIN_CN_PASSWORD.",
                code="auth_expired",
                account="cn",
            )
        if isinstance(exc, GarminProviderError):
            return exc
        return GarminProviderError(
            "China Garmin request failed. Check network access to connect.garmin.cn and retry.",
            code="upstream_error",
            account="cn",
        )

    def _login_sync(self) -> Any:
        if self._client is not None:
            return self._client
        garminconnect = None if self._client_factory else _import_garmin()
        factory = self._client_factory or garminconnect.Garmin
        token_exists = self._token_path.is_file()
        if not token_exists and not (self._email and self._password):
            raise GarminProviderError(
                "China account is not configured. Set GARMIN_CN_EMAIL and GARMIN_CN_PASSWORD, or place a saved token at GARMIN_CN_TOKEN_PATH.",
                code="not_configured",
                account="cn",
            )
        client = factory(
            self._email,
            self._password,
            is_cn=True,
            return_on_mfa=True,
        )
        try:
            status, _state = client.login(str(self._token_path))
        except Exception as exc:  # noqa: BLE001 - mapped to semantic errors
            raise self._map_error(exc) from exc
        if status == "needs_mfa":
            raise GarminProviderError(
                "China Garmin login requires MFA. Complete one interactive login so tokens can be saved to GARMIN_CN_TOKEN_PATH.",
                code="mfa_required",
                account="cn",
            )
        self._client = client
        return client

    async def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        async with self._lock:
            client = await asyncio.to_thread(self._login_sync)
        func = getattr(client, method, None)
        if func is None:
            raise GarminProviderError(
                f"Installed garminconnect does not provide {method}. Upgrade to garminconnect>=0.3.",
                code="unsupported",
                account="cn",
            )
        try:
            return await asyncio.to_thread(func, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc

    async def get_daily_summaries(self, start_date: str, end_date: str) -> Any:
        # garminconnect exposes per-day summaries; collect the inclusive range.
        from datetime import date, timedelta

        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        rows = []
        cursor = start
        while cursor <= end:
            rows.append(await self._call("get_user_summary", cursor.isoformat()))
            cursor += timedelta(days=1)
        return rows

    async def get_sleep(self, calendar_date: str) -> Any:
        return await self._call("get_sleep_data", calendar_date)

    async def get_sleep_summaries(self, start_date: str, end_date: str) -> Any:
        from datetime import date, timedelta

        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        rows = []
        cursor = start
        while cursor <= end:
            rows.append(await self._call("get_sleep_data", cursor.isoformat()))
            cursor += timedelta(days=1)
        return rows

    async def get_hrv(self, calendar_date: str) -> Any:
        return await self._call("get_hrv_data", calendar_date)

    async def get_hrv_summaries(self, start_date: str, end_date: str) -> Any:
        return await self._call("get_hrv_data_range", start_date, end_date)

    async def get_stress(self, start_date: str, end_date: str) -> Any:
        from datetime import date, timedelta

        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        rows = []
        cursor = start
        while cursor <= end:
            rows.append(await self._call("get_all_day_stress", cursor.isoformat()))
            cursor += timedelta(days=1)
        return rows

    async def get_body_battery(self, start_date: str, end_date: str) -> Any:
        return await self._call("get_body_battery", start_date, end_date)

    async def get_heart_rate(self, calendar_date: str) -> Any:
        return await self._call("get_heart_rates", calendar_date)

    async def search_activities(
        self,
        start_date: str,
        end_date: str,
        activity_type: str | None = None,
        limit: int = 50,
    ) -> Any:
        kwargs: dict[str, Any] = {}
        if activity_type:
            kwargs["activitytype"] = activity_type
        rows = await self._call("get_activities_by_date", start_date, end_date, **kwargs)
        if isinstance(rows, list):
            return rows[:limit]
        return rows

    async def get_activity(self, activity_id: str) -> Any:
        return await self._call("get_activity", activity_id)

    async def get_activity_splits(self, activity_id: str) -> Any:
        return await self._call("get_activity_splits", activity_id)

    async def probe_auth(self) -> str:
        try:
            async with self._lock:
                await asyncio.to_thread(self._login_sync)
            return "ok"
        except GarminProviderError as exc:
            return exc.code
