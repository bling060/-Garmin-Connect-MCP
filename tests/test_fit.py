import sys
from pathlib import Path

import httpx
import pytest

from fit_fixture import build_session_fit, build_session_zip
from garmin_mcp.cache import SqliteCache
from garmin_mcp.config import Settings
from garmin_mcp.fit import apply_fit_to_workout, fit_bytes_from_download, parse_fit_summary
from garmin_mcp.providers.base import GarminProvider, GarminProviderError
from garmin_mcp.providers.personal_api import PATH_ACTIVITY_FILE, TOKEN_PATH, GlobalPersonalApiProvider
from garmin_mcp.server import GarminService

ROOT = Path(__file__).resolve().parents[1]


def test_fit_extra_is_optional():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'fit = ["fitparse' in text
    required = text.split("[project.optional-dependencies]", 1)[0]
    assert "fitparse" not in required


def test_zip_download_yields_fit_bytes_without_writing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    blob = build_session_zip()
    fit = fit_bytes_from_download(blob)
    assert fit[8:12] == b".FIT"
    assert fit == build_session_fit()
    assert list(tmp_path.iterdir()) == []


def test_rejects_zip_without_fit_and_non_fit_bytes():
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", "hello")
    with pytest.raises(GarminProviderError) as caught:
        fit_bytes_from_download(buffer.getvalue())
    assert caught.value.code == "fit_empty"

    with pytest.raises(GarminProviderError) as caught:
        fit_bytes_from_download(b"not-a-file")
    assert caught.value.code == "upstream_error"


def test_missing_fitparse_is_actionable(monkeypatch):
    monkeypatch.setitem(sys.modules, "fitparse", None)
    with pytest.raises(GarminProviderError) as caught:
        parse_fit_summary(build_session_zip())
    assert caught.value.code == "missing_dependency"
    assert "garmin-connect-mcp[fit]" in caught.value.message


def test_parse_synthetic_session_summary(tmp_path, monkeypatch):
    pytest.importorskip("fitparse")
    monkeypatch.chdir(tmp_path)
    expected = {
        "sport": "running",
        "duration_min": 30.0,
        "distance_km": 5.0,
        "avg_hr": 150,
        "max_hr": 172,
        "training_effect": 3.2,
    }
    assert parse_fit_summary(build_session_zip()) == expected
    assert parse_fit_summary(build_session_fit()) == expected
    assert list(tmp_path.iterdir()) == []


def test_apply_fit_fills_only_missing_workout_fields():
    workout = {"activity_id": "7", "activity_type": "trail_running", "duration_min": 40}
    fit = {
        "sport": "running",
        "duration_min": 30.0,
        "distance_km": 5.0,
        "avg_hr": 150,
        "max_hr": 172,
        "training_effect": 3.2,
    }
    apply_fit_to_workout(workout, fit)
    assert workout["activity_type"] == "trail_running"
    assert workout["duration_min"] == 40
    assert workout["distance_km"] == 5.0
    assert workout["avg_hr"] == 150
    assert workout["avg_pace"] == "8:00/km"


@pytest.mark.asyncio
async def test_download_endpoint_returns_zip_bytes_in_memory():
    blob = build_session_zip(timer_seconds=1200, distance_m=4000, avg_hr=148, max_hr=170, training_effect=2.5)
    token = "header.payload.sig"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": token, "expires_in": 3600})
        assert request.method == "GET"
        assert request.url.path == PATH_ACTIVITY_FILE.format(activity_id="99")
        assert request.headers["authorization"] == f"Bearer {token}"
        return httpx.Response(200, content=blob, headers={"content-type": "application/zip"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GlobalPersonalApiProvider("test-key", client=client)
    payload = await provider.download_activity_file("99")
    assert payload == blob
    assert payload.startswith(b"PK")
    with pytest.raises(GarminProviderError) as caught:
        await provider.download_activity_file("../99")
    assert caught.value.code == "invalid_argument"
    await client.aclose()


@pytest.mark.asyncio
async def test_download_retries_once_on_401_and_hides_the_key():
    blob = build_session_zip()
    state = {"gets": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "opaque-token", "expires_in": 3600})
        state["gets"] += 1
        if state["gets"] == 1:
            return httpx.Response(401, content=b"expired test-key")
        return httpx.Response(200, content=blob)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GlobalPersonalApiProvider("test-key", client=client)
    assert await provider.download_activity_file("15") == blob
    assert state["gets"] == 2
    await client.aclose()

    def limited(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "opaque-token", "expires_in": 3600})
        return httpx.Response(429, content=b"slow down test-key")

    client = httpx.AsyncClient(transport=httpx.MockTransport(limited))
    provider = GlobalPersonalApiProvider("test-key", client=client)
    with pytest.raises(GarminProviderError) as caught:
        await provider.download_activity_file("15")
    assert caught.value.code == "rate_limited"
    assert "test-key" not in caught.value.message
    await client.aclose()


class _FitProvider(GarminProvider):
    account = "global"
    provider_type = "fake"
    downloads = 0

    async def get_daily_summaries(self, start_date, end_date):
        return [{"calendarDate": start_date, "restingHeartRate": 50, "totalSteps": 1000}]

    async def get_sleep(self, calendar_date):
        return {}

    async def get_sleep_summaries(self, start_date, end_date):
        return []

    async def get_hrv(self, calendar_date):
        return {}

    async def get_hrv_summaries(self, start_date, end_date):
        return []

    async def get_stress(self, start_date, end_date):
        return {}

    async def get_body_battery(self, start_date, end_date):
        return []

    async def get_heart_rate(self, calendar_date):
        return {}

    async def search_activities(self, start_date, end_date, activity_type=None, limit=50):
        return [
            {
                "activityId": 99,
                "activityName": "Easy Run",
                "activityType": {"typeKey": "running"},
                "startTimeLocal": "2026-12-01 08:00:00",
                "duration": 1800,
                "distance": 5000,
                "averageHR": 150,
            }
        ]

    async def get_activity(self, activity_id):
        return {
            "activityId": int(activity_id),
            "activityName": "Easy Run",
            "startTimeLocal": "2026-12-01 08:00:00",
        }

    async def get_activity_splits(self, activity_id):
        return {"lapDTOs": []}

    async def download_activity_file(self, activity_id):
        self.downloads += 1
        assert activity_id == "99"
        return build_session_zip()

    async def probe_auth(self):
        return "ok"


def _service(tmp_path, provider) -> GarminService:
    settings = Settings(personal_api_key="secret-key-value", default_account="global", cache_db=tmp_path / "cache.db")
    return GarminService(settings, providers={"global": provider}, cache=SqliteCache(settings.cache_db))


@pytest.mark.asyncio
async def test_compare_periods_exposes_training_without_a_new_call(tmp_path):
    provider = _FitProvider()
    service = _service(tmp_path, provider)
    comparison = await service.compare("2026-12-01", "2026-12-07", "2026-12-08", "2026-12-14", "global")
    training = comparison["training"]["period_a"]
    assert training["distance_km"] == 5.0
    assert training["duration_min"] == 30.0
    assert training["session_count"] == 1
    # Resting HR 50 and avg HR 150 for 30 min → 90.
    assert training["training_load"] == 90.0
    assert comparison["metrics"]["training_load"]["delta"] == 0.0
    assert provider.downloads == 0
    assert "secret-key-value" not in str(comparison)


@pytest.mark.asyncio
async def test_workout_detail_fit_is_opt_in_and_cached(tmp_path, monkeypatch):
    pytest.importorskip("fitparse")
    monkeypatch.chdir(tmp_path)
    provider = _FitProvider()
    service = _service(tmp_path, provider)

    plain = await service.workout_detail("99", "global", include_splits=False, include_fit=False)
    assert "fit" not in plain
    assert provider.downloads == 0

    detail = await service.workout_detail("99", "global", include_splits=False, include_fit=True)
    assert detail["fit"]["sport"] == "running"
    assert detail["fit"]["duration_min"] == 30.0
    assert detail["fit"]["distance_km"] == 5.0
    assert detail["fit"]["avg_hr"] == 150
    assert detail["fit"]["max_hr"] == 172
    assert detail["fit"]["training_effect"] == 3.2
    assert set(detail["fit"]) <= {"sport", "duration_min", "distance_km", "avg_hr", "max_hr", "training_effect"}
    # JSON activity had no HR or distance; FIT fills the gaps and does not invent a new tool payload.
    assert detail["workout"]["distance_km"] == 5.0
    assert detail["workout"]["avg_hr"] == 150
    assert detail["workout"]["avg_pace"] == "6:00/km"
    assert provider.downloads == 1
    assert list(tmp_path.glob("*.fit")) == []
    assert list(tmp_path.glob("*.zip")) == []

    again = await service.workout_detail("99", "global", include_splits=False, include_fit=True)
    assert again["fit"] == detail["fit"]
    assert provider.downloads == 1


@pytest.mark.asyncio
async def test_include_fit_on_unsupported_account_keeps_the_workout(tmp_path):
    class NoFit(_FitProvider):
        async def download_activity_file(self, activity_id):
            raise GarminProviderError(
                "FIT download is available for the official Personal API (global account) only.",
                code="unsupported",
                account="cn",
            )

    service = _service(tmp_path, NoFit())
    detail = await service.workout_detail("99", "global", include_splits=False, include_fit=True)
    assert detail["workout"]["activity_id"] == "99"
    assert detail["fit"]["code"] == "unsupported"
