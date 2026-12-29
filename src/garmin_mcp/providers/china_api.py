"""中国区 Garmin Connect 回退适配器（基于 garminconnect>=0.3 is_cn=True，带并发限流与 429 退避）。"""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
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
        max_concurrency: int = 2,
        rate_limit_backoff_seconds: float = 1.0,
    ) -> None:
        self._email = email
        self._password = password
        self._token_path = Path(token_path)
        self._client_factory = client_factory
        self._client: Any | None = None
        self._lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(max(1, int(max_concurrency)))
        self._backoff = max(0.0, float(rate_limit_backoff_seconds))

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
        if "404" in text or "not found" in text:
            return GarminProviderError(
                "China Garmin account returned no data for the requested date.",
                code="not_found",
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
        except Exception as exc:  # noqa: BLE001 - 映射为语义错误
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
        for attempt in range(2):
            try:
                async with self._sem:
                    return await asyncio.to_thread(func, *args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                mapped = self._map_error(exc)
                if mapped.code == "rate_limited" and attempt == 0 and self._backoff > 0:
                    await asyncio.sleep(self._backoff)
                    continue
                raise mapped from exc
        raise GarminProviderError("China Garmin request failed.", code="upstream_error", account="cn")

    async def _collect_by_day(self, method: str, start_date: str, end_date: str) -> list[Any]:
        """受限并发按天拉取区间数据（配合外层单日缓存显著降低 N+1 限流风险）。"""
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        days: list[str] = []
        cursor = start
        while cursor <= end:
            days.append(cursor.isoformat())
            cursor += timedelta(days=1)
        if not days:
            return []
        return list(await asyncio.gather(*(self._call(method, day) for day in days)))

    async def get_daily_summaries(self, start_date: str, end_date: str) -> Any:
        return await self._collect_by_day("get_user_summary", start_date, end_date)

    async def get_sleep(self, calendar_date: str) -> Any:
        return await self._call("get_sleep_data", calendar_date)

    async def get_sleep_summaries(self, start_date: str, end_date: str) -> Any:
        return await self._collect_by_day("get_sleep_data", start_date, end_date)

    async def get_hrv(self, calendar_date: str) -> Any:
        return await self._call("get_hrv_data", calendar_date)

    async def get_hrv_summaries(self, start_date: str, end_date: str) -> Any:
        return await self._call("get_hrv_data_range", start_date, end_date)

    async def get_stress(self, start_date: str, end_date: str) -> Any:
        return await self._collect_by_day("get_all_day_stress", start_date, end_date)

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
