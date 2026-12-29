import pytest
from starlette.testclient import TestClient

from garmin_mcp.cache import SqliteCache
from garmin_mcp.config import Settings
from garmin_mcp.providers.base import GarminProvider
from garmin_mcp.server import BearerAuthMiddleware, GarminService, build_http_app, mcp


class FakeProvider(GarminProvider):
    account = "global"
    provider_type = "fake"

    def __init__(self):
        self.calls = 0

    async def get_daily_summaries(self, start_date, end_date):
        self.calls += 1
        return [
            {"calendarDate": start_date, "totalSteps": 7000, "restingHeartRate": 52, "averageStressLevel": 28},
        ]

    async def get_sleep(self, calendar_date):
        return {"dailySleepDTO": {"calendarDate": calendar_date, "sleepTimeSeconds": 27000}}

    async def get_sleep_summaries(self, start_date, end_date):
        return [{"dailySleepDTO": {"calendarDate": start_date, "sleepTimeSeconds": 27000}}]

    async def get_hrv(self, calendar_date):
        return {"hrvSummary": {"calendarDate": calendar_date, "lastNightAvg": 48, "status": "BALANCED"}}

    async def get_hrv_summaries(self, start_date, end_date):
        return [{"hrvSummary": {"calendarDate": start_date, "lastNightAvg": 48, "status": "BALANCED"}}]

    async def get_stress(self, start_date, end_date):
        return {"averageStressLevel": 28}

    async def get_body_battery(self, start_date, end_date):
        return [{"date": start_date, "bodyBatteryHighestValue": 90, "bodyBatteryLowestValue": 30}]

    async def get_heart_rate(self, calendar_date):
        return {"restingHeartRate": 52, "heartRateValues": [[1, 60]] * 40}

    async def search_activities(self, start_date, end_date, activity_type=None, limit=50):
        return [
            {
                "activityId": 99,
                "activityName": "Easy Run",
                "activityType": {"typeKey": "running"},
                "startTimeGMT": "2026-12-20T00:00:00.0",
                "duration": 1800,
                "distance": 5000,
                "averageHR": 140,
                "calories": 300,
            }
        ]

    async def get_activity(self, activity_id):
        return (await self.search_activities("2026-12-20", "2026-12-20"))[0]

    async def get_activity_splits(self, activity_id):
        return {"lapDTOs": [{"distance": 1000, "duration": 360}]}

    async def probe_auth(self):
        return "ok"


def _service(tmp_path) -> GarminService:
    settings = Settings(
        personal_api_key="secret-key-value",
        default_account="global",
        cache_db=tmp_path / "cache.db",
    )
    cache = SqliteCache(settings.cache_db)
    return GarminService(settings, providers={"global": FakeProvider()}, cache=cache)


@pytest.mark.asyncio
async def test_six_tools_are_registered():
    tools = await mcp.list_tools()
    names = {tool.name for tool in tools}
    assert names == {
        "get_health_overview",
        "get_daily_detail",
        "list_workouts",
        "get_workout_detail",
        "compare_periods",
        "list_accounts",
    }


@pytest.mark.asyncio
async def test_overview_workouts_and_compare(tmp_path):
    service = _service(tmp_path)
    overview = await service.health_overview(7, "global")
    assert overview["account"] == "global"
    assert overview["daily"]
    assert "heartRateValues" not in str(overview)

    workouts = await service.list_workouts(14, None, "global")
    assert workouts["count"] == 1
    assert workouts["workouts"][0]["distance_km"] == 5.0

    detail = await service.workout_detail("99", "global", True)
    assert detail["workout"]["activity_id"] == "99"
    assert "splits" in detail

    day = await service.daily_detail(overview["start_date"], "global", False)
    assert day["date"] == overview["start_date"]
    assert "raw" not in day

    comparison = await service.compare("2026-12-01", "2026-12-07", "2026-12-08", "2026-12-14", "global")
    assert "metrics" in comparison


@pytest.mark.asyncio
async def test_list_accounts_hides_secrets(tmp_path):
    service = _service(tmp_path)
    payload = await service.accounts()
    text = str(payload)
    assert "secret-key-value" not in text
    names = {item["account"] for item in payload["accounts"]}
    assert names == {"global", "cn"}


@pytest.mark.asyncio
async def test_unknown_account_is_semantic(tmp_path):
    service = _service(tmp_path)
    from garmin_mcp.server import _safe

    result = await _safe(service.health_overview(3, "mars"))
    assert result["code"] == "invalid_argument"


def test_http_bearer_rejects_missing_token():
    app = build_http_app("expected-token")
    with TestClient(app) as client:
        denied = client.post("/mcp", json={})
        assert denied.status_code == 401
        wrong = client.post("/mcp", headers={"Authorization": "Bearer wrong"}, json={})
        assert wrong.status_code == 401
        allowed = client.post(
            "/mcp",
            headers={
                "Authorization": "Bearer expected-token",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert allowed.status_code != 401
    assert isinstance(app, BearerAuthMiddleware)
