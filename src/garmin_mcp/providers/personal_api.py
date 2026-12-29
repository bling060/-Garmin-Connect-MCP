"""Official Garmin Connect Personal API provider (read-only)."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import httpx

from garmin_mcp.providers.base import GarminProvider, GarminProviderError

BASE_URL_COM = "https://personal.connectapi.garmin.com"
BASE_URL_CN = "https://personal.connectapi.garmin.cn"
BASE_URL = BASE_URL_COM
REGION_BASE_URLS = {
    "com": BASE_URL_COM,
    "global": BASE_URL_COM,
    "intl": BASE_URL_COM,
    "international": BASE_URL_COM,
    "cn": BASE_URL_CN,
    "china": BASE_URL_CN,
}
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
REFRESH_SKEW_SECONDS = 60


def resolve_personal_api_base_url(
    base_url: str | None = None,
    region: str | None = None,
) -> str:
    """Resolve the Personal API base URL from an explicit URL or region (com|cn)."""
    if base_url and base_url.strip():
        return base_url.strip().rstrip("/")
    if region and region.strip():
        key = region.strip().lower()
        resolved = REGION_BASE_URLS.get(key)
        if resolved is None:
            raise ValueError(f"Unknown GARMIN_PERSONAL_API_REGION '{region}'. Use 'com' or 'cn'.")
        return resolved
    return BASE_URL_COM

# Paths verified against Garmin's official connect-personal-api-python client.
PATH_DAILY_SUMMARIES = "/usersummary-service/v2/dailysummaries"
PATH_SLEEP = "/sleep-service/sleep/dailySleep"
PATH_SLEEP_SUMMARIES = "/sleep-service/sleep/dailySleepSummariesByDate"
PATH_HRV = "/hrv-service/hrv/{date}"
PATH_HRV_SUMMARIES = "/hrv-service/hrv/daily/{start}/{end}"
PATH_STRESS = "/usersummary-service/stats/stress/daily/{start}/{end}"
PATH_BODY_BATTERY = "/wellness-service/wellness/bodyBattery/reports/daily"
PATH_HEART_RATE = "/wellness-service/wellness/dailyHeartRate"
PATH_ACTIVITIES = "/activitylist-service/activities/search/activities"
PATH_ACTIVITY = "/activity-service/activity/{activity_id}"
PATH_ACTIVITY_WORKOUTS = "/activity-service/activity/{activity_id}/workouts"
PATH_ACTIVITY_FILE = "/download-service/files/activity/{activity_id}"
PATH_PROFILE = "/userprofile-service/userprofile/settings"


def _jwt_exp(token: str) -> float | None:
    try:
        payload = token.split(".")[1]
        padded = payload + "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        return float(data["exp"])
    except (IndexError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _parse_token_response(response: httpx.Response) -> tuple[str, float]:
    """Official token endpoint returns a JWT as plain text; accept JSON as fallback."""
    text = response.text.strip()
    if not text:
        raise GarminProviderError(
            "Personal API token endpoint returned an empty response.",
            code="auth_failed",
            account="global",
        )
    if text.startswith("{"):
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise GarminProviderError(
                "Personal API token endpoint returned invalid JSON.",
                code="auth_failed",
                account="global",
            ) from exc
        token = str(data.get("access_token") or "").strip()
        if not token:
            raise GarminProviderError(
                "Personal API token response did not include an access token.",
                code="auth_failed",
                account="global",
            )
        if data.get("expires_in") is not None:
            return token, time.time() + float(data["expires_in"])
        exp = _jwt_exp(token)
        return token, exp if exp is not None else time.time() + 3600
    exp = _jwt_exp(text)
    if exp is None:
        # Opaque token: Garmin documents a 24-hour lifetime.
        return text, time.time() + 24 * 3600
    return text, exp


class GlobalPersonalApiProvider(GarminProvider):
    account = "global"
    provider_type = "official_personal_api"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str | None = None,
        region: str | None = None,
        clock: Any = time.time,
    ) -> None:
        if not api_key:
            raise GarminProviderError(
                "GARMIN_PERSONAL_API_KEY is not set. Create one in Garmin Connect Web under Settings → Personal API Key.",
                code="not_configured",
                account="global",
            )
        self._api_key = api_key
        self._base_url = resolve_personal_api_base_url(base_url=base_url, region=region)
        self._http = client or httpx.AsyncClient(timeout=20.0)
        self._owns_client = client is None
        self._clock = clock
        self._token: str | None = None
        self._expires_at = 0.0

    async def aclose(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    async def _ensure_token(self, *, force: bool = False) -> str:
        now = float(self._clock())
        if not force and self._token and now < self._expires_at - REFRESH_SKEW_SECONDS:
            return self._token
        try:
            response = await self._http.post(
                f"{self._base_url}{TOKEN_PATH}",
                headers={"Accept": "*/*", "Authorization": f"ApiKey {self._api_key}"},
            )
        except httpx.HTTPError as exc:
            raise GarminProviderError(
                "Could not reach the Garmin Personal API token endpoint.",
                code="network_error",
                account="global",
            ) from exc
        if response.status_code in (401, 403):
            raise GarminProviderError(
                "Garmin rejected the Personal API Key. Check GARMIN_PERSONAL_API_KEY or create a new key.",
                code="auth_failed",
                account="global",
            )
        if response.status_code == 429:
            raise GarminProviderError(
                "Garmin Personal API rate limit reached while requesting a token. Retry later.",
                code="rate_limited",
                account="global",
            )
        if response.status_code >= 400:
            raise GarminProviderError(
                f"Garmin Personal API token request failed with HTTP {response.status_code}.",
                code="upstream_error",
                account="global",
            )
        token, expires_at = _parse_token_response(response)
        self._token = token
        self._expires_at = expires_at
        return token

    async def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        token = await self._ensure_token()
        response = await self._get(path, params, token)
        if response.status_code == 401:
            token = await self._ensure_token(force=True)
            response = await self._get(path, params, token)
        return self._decode(response, path)

    async def _get(
        self,
        path: str,
        params: dict[str, Any] | None,
        token: str,
        accept: str = "application/json",
    ) -> httpx.Response:
        try:
            return await self._http.get(
                f"{self._base_url}{path}",
                params=params,
                headers={"Authorization": f"Bearer {token}", "Accept": accept},
            )
        except httpx.HTTPError as exc:
            raise GarminProviderError(
                "Could not reach the Garmin Personal API.",
                code="network_error",
                account="global",
            ) from exc

    def _decode(self, response: httpx.Response, path: str) -> Any:
        if response.status_code in (401, 403):
            raise GarminProviderError(
                "Garmin Personal API authorization failed after refreshing the token. Check the API key.",
                code="auth_failed",
                account="global",
            )
        if response.status_code == 429:
            raise GarminProviderError(
                "Garmin Personal API rate limit reached (HTTP 429). Retry later.",
                code="rate_limited",
                account="global",
            )
        if response.status_code == 404:
            raise GarminProviderError(
                f"Garmin Personal API has no data for {path}.",
                code="not_found",
                account="global",
            )
        if response.status_code >= 400:
            raise GarminProviderError(
                f"Garmin Personal API request failed with HTTP {response.status_code}.",
                code="upstream_error",
                account="global",
            )
        if not response.content:
            return None
        try:
            return response.json()
        except json.JSONDecodeError as exc:
            raise GarminProviderError(
                "Garmin Personal API returned a non-JSON response.",
                code="upstream_error",
                account="global",
            ) from exc

    async def get_daily_summaries(self, start_date: str, end_date: str) -> Any:
        return await self.get_json(PATH_DAILY_SUMMARIES, {"startDate": start_date, "endDate": end_date})

    async def get_sleep(self, calendar_date: str) -> Any:
        return await self.get_json(PATH_SLEEP, {"date": calendar_date})

    async def get_sleep_summaries(self, start_date: str, end_date: str) -> Any:
        return await self.get_json(PATH_SLEEP_SUMMARIES, {"startDate": start_date, "endDate": end_date})

    async def get_hrv(self, calendar_date: str) -> Any:
        return await self.get_json(PATH_HRV.format(date=calendar_date))

    async def get_hrv_summaries(self, start_date: str, end_date: str) -> Any:
        return await self.get_json(PATH_HRV_SUMMARIES.format(start=start_date, end=end_date))

    async def get_stress(self, start_date: str, end_date: str) -> Any:
        return await self.get_json(PATH_STRESS.format(start=start_date, end=end_date))

    async def get_body_battery(self, start_date: str, end_date: str) -> Any:
        return await self.get_json(PATH_BODY_BATTERY, {"startDate": start_date, "endDate": end_date})

    async def get_heart_rate(self, calendar_date: str) -> Any:
        return await self.get_json(PATH_HEART_RATE, {"date": calendar_date})

    async def search_activities(
        self,
        start_date: str,
        end_date: str,
        activity_type: str | None = None,
        limit: int = 50,
    ) -> Any:
        params: dict[str, Any] = {
            "start": 0,
            "limit": limit,
            "startDate": start_date,
            "endDate": end_date,
        }
        if activity_type:
            params["activityType"] = activity_type
        return await self.get_json(PATH_ACTIVITIES, params)

    async def get_activity(self, activity_id: str) -> Any:
        return await self.get_json(PATH_ACTIVITY.format(activity_id=activity_id))

    async def get_activity_splits(self, activity_id: str) -> Any:
        return await self.get_json(PATH_ACTIVITY_WORKOUTS.format(activity_id=activity_id))

    def _check_status(self, response: httpx.Response, path: str) -> None:
        if response.status_code in (401, 403):
            raise GarminProviderError(
                "Garmin Personal API authorization failed after refreshing the token. Check the API key.",
                code="auth_failed",
                account="global",
            )
        if response.status_code == 429:
            raise GarminProviderError(
                "Garmin Personal API rate limit reached (HTTP 429). Retry later.",
                code="rate_limited",
                account="global",
            )
        if response.status_code == 404:
            raise GarminProviderError(
                f"Garmin Personal API has no data for {path}.",
                code="not_found",
                account="global",
            )
        if response.status_code >= 400:
            raise GarminProviderError(
                f"Garmin Personal API request failed with HTTP {response.status_code}.",
                code="upstream_error",
                account="global",
            )

    async def get_bytes(self, path: str) -> bytes:
        """GET a binary body (activity ZIP/FIT). The bytes are not written to disk."""
        accept = "application/zip, application/octet-stream, */*"
        token = await self._ensure_token()
        response = await self._get(path, None, token, accept)
        if response.status_code == 401:
            token = await self._ensure_token(force=True)
            response = await self._get(path, None, token, accept)
        self._check_status(response, path)
        if not response.content:
            raise GarminProviderError(
                "Garmin activity download was empty.",
                code="upstream_error",
                account="global",
            )
        return bytes(response.content)

    async def download_activity_file(self, activity_id: str) -> bytes:
        activity_id = str(activity_id).strip()
        if not activity_id or any(char in activity_id for char in "/\\") or ".." in activity_id:
            raise GarminProviderError("activity_id is invalid.", code="invalid_argument", account="global")
        return await self.get_bytes(PATH_ACTIVITY_FILE.format(activity_id=activity_id))

    async def probe_auth(self) -> str:
        try:
            await self._ensure_token()
            await self.get_json(PATH_PROFILE)
            return "ok"
        except GarminProviderError as exc:
            return exc.code
