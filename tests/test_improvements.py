"""针对缓存滑动窗口、单日拆存、并发锁、404 降级、时区/字段提取、准备度修正与双区解耦的回归测试。"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from garmin_mcp import __version__
from garmin_mcp.cache import SqliteCache
from garmin_mcp.config import Settings, load_settings
from garmin_mcp.models import DailySummary, DayBundle, SleepSummary, WorkoutSummary
from garmin_mcp.normalizer import (
    build_overview,
    normalize_daily,
    normalize_sleep,
    normalize_workout,
    strip_raw_arrays,
    to_local_iso,
)
from garmin_mcp.providers.base import GarminProvider, GarminProviderError
from garmin_mcp.providers.china_api import ChinaGarminProvider
from garmin_mcp.providers.personal_api import BASE_URL_CN, TOKEN_PATH, GlobalPersonalApiProvider
from garmin_mcp.server import GarminService, build_http_app
from garmin_mcp.training import compute_readiness, training_review


def _ts(day: str, hour: int = 12) -> float:
    dt = datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=ZoneInfo("Asia/Hong_Kong"))
    return dt.timestamp()


def _jwt(exp: float) -> str:
    def enc(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{enc({'alg': 'none'})}.{enc({'exp': exp})}.sig"


def test_cache_recent_sliding_ttl_and_empty_payload_not_permanent(tmp_path: Path):
    clock = {"now": _ts("2026-12-29")}
    cache = SqliteCache(
        tmp_path / "c.db",
        ttl_seconds=600,
        recent_days=3,
        recent_ttl_seconds=1800,
        clock=lambda: clock["now"],
    )
    # 昨天落在近 3 天滑动窗口，走 1800s TTL，不被永久写死
    cache.set_day("global", "daily", "2026-12-28", {"calendarDate": "2026-12-28", "steps": 5000})
    # 很久以前的空响应，绝不永久缓存
    cache.set("global", "empty-old", {"data": []}, end_date="2026-12-01")
    # 4 天前的有效历史数据永久缓存
    cache.set_day("global", "daily", "2026-12-25", {"calendarDate": "2026-12-25", "steps": 9000})

    clock["now"] += 700
    assert cache.get("global", "empty-old") is None
    assert cache.get_day("global", "daily", "2026-12-28") is not None

    clock["now"] += 1200  # 累计 1900s > 1800s
    assert cache.get_day("global", "daily", "2026-12-28") is None
    assert cache.get_day("global", "daily", "2026-12-25") == {"calendarDate": "2026-12-25", "steps": 9000}
    cache.close()


def test_dotenv_strips_inline_comments_and_preserves_quoted_values(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        '\n'.join(
            [
                "GARMIN_TIMEZONE=Asia/Tokyo # 行内注释应被剥离",
                'GARMIN_CN_PASSWORD="abc#123=def" # 引号后注释应剥离',
                "GARMIN_CN_PERSONAL_API_KEY=cn-official-key",
                "GARMIN_PERSONAL_API_KEY=global-official-key",
            ]
        ),
        encoding="utf-8",
    )
    for var in (
        "GARMIN_TIMEZONE",
        "GARMIN_CN_PASSWORD",
        "GARMIN_CN_PERSONAL_API_KEY",
        "GARMIN_PERSONAL_API_KEY",
        "GARMIN_PERSONAL_API_REGION",
        "GARMIN_PERSONAL_API_BASE_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    settings = load_settings(env_file)
    assert settings.timezone == "Asia/Tokyo"
    assert settings.cn_password == "abc#123=def"
    accounts = {a.name: a for a in settings.accounts()}
    assert accounts["global"].provider_type == "official_personal_api"
    assert accounts["cn"].provider_type == "official_personal_api"
    assert BASE_URL_CN in accounts["cn"].detail


def test_dynamic_timezone_and_local_timestamp_without_double_offset():
    # GMT 时间转东京时间（+09:00）
    assert to_local_iso("2026-12-28T16:00:00Z", "Asia/Tokyo", assume_utc=True) == "2026-12-29T01:00:00+09:00"
    # 仅有 Local 字符串时不再误叠加时差
    sleep_local_only = normalize_sleep(
        {
            "calendarDate": "2026-12-29",
            "sleepTimeSeconds": 25200,
            "sleepStartTimestampLocal": "2026-12-29T01:00:00",
            "sleepEndTimestampLocal": "2026-12-29T08:00:00",
        },
        timezone_name="Asia/Hong_Kong",
    )
    assert sleep_local_only.start_time == "2026-12-29T01:00:00+08:00"
    assert sleep_local_only.end_time == "2026-12-29T08:00:00+08:00"

    # Garmin 伪 epoch Local 毫秒值（与 GMT 相差 8 小时，合成时间 2026-12-29T00:00:00+08:00）
    sleep_local_ms = normalize_sleep(
        {
            "calendarDate": "2026-12-29",
            "sleepTimeSeconds": 25200,
            "sleepStartTimestampLocal": 1798502400000,
        },
        timezone_name="Asia/Hong_Kong",
    )
    assert sleep_local_ms.start_time == "2026-12-29T00:00:00+08:00"

    # 运动 Local 时间按目标时区标记，不写死 +08:00
    workout = normalize_workout(
        {"activityId": 1, "startTimeLocal": "2026-12-29 07:30:00", "duration": 1800},
        timezone_name="Asia/Tokyo",
    )
    assert workout.start_time == "2026-12-29T07:30:00+09:00"


def test_extended_fields_empty_date_filtering_and_safe_list_truncation():
    daily = normalize_daily(
        {
            "calendarDate": "2026-12-29",
            "movement": {
                "steps": {"value": 8000, "goal": 10000, "distanceInMeters": 6400.0},
                "floorsAscended": {"value": 10},
            },
            "heartRate": {"minValue": 50, "maxValue": 140, "restingValue": 55},
            "intensityMinutes": {"moderate": 30, "vigorous": 15},
            "stress": {"avgLevel": 28, "maxLevel": 80, "restProportion": 0.55, "highStressProportion": 0.02},
            "respiration": {"avgValue": 14},
        }
    )
    assert daily.steps_goal == 10000
    assert daily.floors_ascended == 10
    assert daily.hr_min == 50
    assert daily.hr_max == 140
    assert daily.moderate_intensity_min == 30
    assert daily.vigorous_intensity_min == 15
    assert daily.respiration_avg == 14.0
    assert daily.stress_rest_pct == 55.0
    assert daily.stress_high_pct == 2.0

    sleep = normalize_sleep(
        {
            "calendarDate": "2026-12-29",
            "sleepTimeSeconds": 25200,
            "awakeCount": 1,
            "avgHeartRate": 58.0,
            "avgSleepStress": 12.0,
            "averageRespirationValue": 14.0,
            "sleepScores": {
                "overall": {"value": 80},
                "deepPercentage": {"value": 25},
                "remPercentage": {"value": 20},
            },
            "sleepNeed": {"actual": 480},
            "nextSleepNeed": {"actual": 490},
        }
    )
    assert sleep.deep_pct == 25
    assert sleep.rem_pct == 20
    assert sleep.awake_count == 1
    assert sleep.avg_hr == 58.0
    assert sleep.avg_stress == 12.0
    assert sleep.avg_respiration == 14.0
    assert sleep.sleep_need_min == 480
    assert sleep.next_sleep_need_min == 490

    # 空壳日期 2026-12-16 应被过滤
    overview = build_overview(
        account="global",
        days=2,
        start_date="2026-12-16",
        end_date="2026-12-29",
        dailies=[{"calendarDate": "2026-12-16"}, {"calendarDate": "2026-12-29", "totalSteps": 8000}],
        sleeps=[{"calendarDate": "2026-12-16"}],
        hrvs=[],
    )
    assert [b.date for b in overview.daily] == ["2026-12-29"]

    # 超过 24 项的业务对象列表（如 30 个分段）应保留前 24 项并标注截断，而非整段抹掉
    cleaned = strip_raw_arrays(
        {
            "lapDTOs": [{"lap": i} for i in range(30)],
            "unnamedSeries": [[i, 60 + i] for i in range(40)],
        }
    )
    assert len(cleaned["lapDTOs"]) == 24
    assert cleaned["lapDTOs_truncated_from"] == 30
    assert "unnamedSeries" not in cleaned


class _SmartProvider(GarminProvider):
    account = "global"
    provider_type = "mock"

    def __init__(self, *, missing_hrv: bool = False, total_workouts: int = 60):
        self.daily_calls: list[tuple[str, str]] = []
        self.missing_hrv = missing_hrv
        self.total_workouts = total_workouts
        self.probed = False

    async def get_daily_summaries(self, start_date: str, end_date: str):
        self.daily_calls.append((start_date, end_date))
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        rows = []
        cur = start
        while cur <= end:
            rows.append(
                {
                    "calendarDate": cur.isoformat(),
                    "movement": {"steps": {"value": 8000}},
                    "heartRate": {"restingValue": 55},
                    "stress": {"avgLevel": 30},
                    "bodyBattery": {"maxValue": 85, "chargedValue": 0, "drainedValue": 40},
                }
            )
            cur += timedelta(days=1)
        return {"data": rows}

    async def get_sleep(self, calendar_date: str):
        return {"calendarDate": calendar_date, "sleepTimeSeconds": 27000}

    async def get_sleep_summaries(self, start_date: str, end_date: str):
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        rows = []
        cur = start
        while cur <= end:
            rows.append({"calendarDate": cur.isoformat(), "sleepTimeSeconds": 27000})
            cur += timedelta(days=1)
        return rows

    async def get_hrv(self, calendar_date: str):
        if self.missing_hrv:
            raise GarminProviderError("no hrv", code="not_found", account="global")
        return {"hrvSummary": {"calendarDate": calendar_date, "lastNightAvg": 50}}

    async def get_hrv_summaries(self, start_date: str, end_date: str):
        if self.missing_hrv:
            raise GarminProviderError("no hrv", code="not_found", account="global")
        return {"hrvSummaries": []}

    async def get_stress(self, start_date: str, end_date: str):
        return {}

    async def get_body_battery(self, start_date: str, end_date: str):
        return [{"date": start_date, "bodyBatteryChargedValue": 77, "bodyBatteryLowestValue": 20}]

    async def get_heart_rate(self, calendar_date: str):
        return {"restingHeartRate": 55}

    async def search_activities(self, start_date: str, end_date: str, activity_type=None, limit=50, start=0):
        all_rows = [
            {
                "activityId": str(i + 1),
                "activityName": f"Run {i + 1}",
                "activityType": {"typeKey": "running"},
                "startTimeGMT": f"{end_date}T01:00:00.0",
                "duration": 1800,
                "distance": 5000,
                "averageHR": 140,
            }
            for i in range(self.total_workouts)
        ]
        return all_rows[start : start + limit]

    async def get_activity(self, activity_id: str):
        return {"activityId": activity_id, "duration": 1800}

    async def get_activity_splits(self, activity_id: str):
        return {}

    async def probe_auth(self):
        self.probed = True
        return "ok"


@pytest.mark.asyncio
async def test_per_day_cache_reuse_custom_range_404_degradation_and_zero_preservation(tmp_path: Path):
    provider = _SmartProvider(missing_hrv=True)
    settings = Settings(personal_api_key="k", default_account="global", cache_db=tmp_path / "cache.db")
    service = GarminService(settings, providers={"global": provider}, cache=SqliteCache(settings.cache_db))

    # 1. 拉取 14 天概览：HRV 404 应降级进 warnings 而不抛错
    ov14 = await service.health_overview(days=14, account="global")
    assert len(provider.daily_calls) == 1
    assert any("hrv" in w for w in ov14.get("warnings", []))

    # 2. 紧接着查近 7 天子区间：单日缓存应完全命中，0 增量请求！
    ov7 = await service.health_overview(days=7, account="global")
    assert len(provider.daily_calls) == 1
    assert len(ov7["daily"]) == 7

    # 3. 支持自定义历史起止日期与 refresh=True 强制刷新
    ov_custom = await service.health_overview(
        account="global",
        start_date="2026-12-01",
        end_date="2026-12-03",
    )
    assert ov_custom["start_date"] == "2026-12-01"
    assert ov_custom["end_date"] == "2026-12-03"
    assert len(ov_custom["daily"]) == 3

    calls_before_refresh = len(provider.daily_calls)
    await service.health_overview(account="global", start_date="2026-12-01", end_date="2026-12-03", refresh=True)
    assert len(provider.daily_calls) == calls_before_refresh + 1

    # 4. daily_detail：HRV 404 降级，且 body_battery_charged=0 不被 bb_raw 的 77 覆盖，缺失的 low 被回填为 20
    detail = await service.daily_detail("2026-12-28", account="global")
    assert detail["daily"]["body_battery_charged"] == 0
    assert detail["daily"]["body_battery_low"] == 20
    assert any("hrv" in w for w in detail.get("warnings", []))

    # 5. list_workouts 自动翻页与 truncated 标记
    page_limited = await service.list_workouts(days=14, account="global", limit=55)
    assert page_limited["count"] == 55
    assert page_limited.get("truncated") is True

    all_workouts = await service.list_workouts(days=14, account="global", limit=100)
    assert all_workouts["count"] == 60
    assert "truncated" not in all_workouts

    # 6. list_accounts(probe=True) 触发真实 probe_auth 并附带版本号
    accounts = await service.accounts(probe=True)
    assert provider.probed is True
    assert accounts["server_version"] == __version__
    global_status = next(a for a in accounts["accounts"] if a["account"] == "global")
    assert global_status["auth"] == "ok"

    await service.aclose()


@pytest.mark.asyncio
async def test_provider_for_falls_back_to_cn_when_global_unconfigured(tmp_path: Path):
    settings = Settings(
        personal_api_key=None,
        cn_personal_api_key="cn-key",
        default_account="global",
        cache_db=tmp_path / "cache.db",
    )
    service = GarminService(settings)
    name, provider = service.provider_for(None)
    assert name == "cn"
    assert isinstance(provider, GlobalPersonalApiProvider)
    assert provider.account == "cn"
    await service.aclose()


@pytest.mark.asyncio
async def test_concurrent_token_exchange_executes_only_once():
    now = time.time()
    token = _jwt(now + 3600)
    token_posts = {"n": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            token_posts["n"] += 1
            await asyncio.sleep(0.05)
            return httpx.Response(200, text=token)
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GlobalPersonalApiProvider("key", client=client, clock=lambda: now)
    await asyncio.gather(*(provider.get_json("/usersummary-service/v2/dailysummaries") for _ in range(5)))
    assert token_posts["n"] == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_china_provider_rate_limit_backoff_and_retry(tmp_path: Path):
    attempts = {"n": 0}

    class _FakeCnClient:
        def __init__(self, *args, **kwargs):
            pass

        def login(self, token_path: str):
            return ("ok", None)

        def get_user_summary(self, day: str):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("429 TooManyRequests")
            return {"calendarDate": day, "totalSteps": 5000}

    provider = ChinaGarminProvider(
        "u@example.com",
        "pw",
        tmp_path / "tok.json",
        client_factory=_FakeCnClient,
        max_concurrency=2,
        rate_limit_backoff_seconds=0.01,
    )
    rows = await provider.get_daily_summaries("2026-12-28", "2026-12-28")
    assert rows == [{"calendarDate": "2026-12-28", "totalSteps": 5000}]
    assert attempts["n"] == 2


def test_readiness_detects_chronic_sleep_deficit_sleep_need_and_strength_load():
    # 连续 5 晚只睡 6.2h：即使个人基线也是 6.2h，也不再被洗白成高分绿灯
    history = [
        DayBundle(
            date=(date(2026, 12, 29) - timedelta(days=i)).isoformat(),
            daily=DailySummary(date=(date(2026, 12, 29) - timedelta(days=i)).isoformat(), resting_hr=62, avg_stress=30, body_battery_high=78),
            sleep=SleepSummary(date=(date(2026, 12, 29) - timedelta(days=i)).isoformat(), duration_min=375.0),
        )
        for i in range(5, 0, -1)
    ]
    today = DayBundle(
        date="2026-12-29",
        daily=DailySummary(date="2026-12-29", resting_hr=62, avg_stress=20, body_battery_high=78),
        sleep=SleepSummary(date="2026-12-29", duration_min=380.0, sleep_need_min=530, avg_stress=26.0),
    )
    strength_workouts = [
        WorkoutSummary(
            activity_id="s1",
            activity_type="strength_training",
            start_time="2026-12-27T19:00:00+08:00",
            duration_min=65.0,
            avg_hr=102,
            training_effect=0.6,
        ),
        WorkoutSummary(
            activity_id="s2",
            activity_type="strength_training",
            start_time="2026-12-28T19:00:00+08:00",
            duration_min=75.0,
            avg_hr=105,
            training_effect=0.7,
        ),
    ]
    readiness = compute_readiness(today, history, strength_workouts)
    assert readiness.level != "green"
    assert any("Chronic sleep deficit" in s for s in readiness.signals)
    assert any("Garmin sleep need" in s for s in readiness.signals)
    assert any("overnight sleep stress" in s for s in readiness.signals)
    assert any("strength load" in s.lower() for s in readiness.signals)

    review = training_review(strength_workouts, resting_hr=62)
    assert review.strength_session_count == 2
    assert review.strength_duration_min == 140.0
    assert review.cardio_duration_min == 0.0


def test_http_healthz_and_rate_limit():
    app = build_http_app("expected-token", rate_limit_per_minute=2)
    with TestClient(app) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "version": __version__}

        assert client.post("/mcp", json={}).status_code == 401
        assert client.post("/mcp", json={}).status_code == 401
        limited = client.post("/mcp", json={})
        assert limited.status_code == 429


@pytest.mark.asyncio
async def test_include_raw_strips_pii_identifiers(tmp_path: Path):
    class _PiiProvider(_SmartProvider):
        async def get_daily_summaries(self, start_date: str, end_date: str):
            return {
                "data": [
                    {
                        "uuid": "00000000-0000-0000-0000-000000000001",
                        "userProfilePk": 12345678,
                        "calendarDate": start_date,
                        "movement": {"steps": {"value": 8000}},
                        "bodyBattery": {
                            "maxValue": 85,
                            "activityEvents": [{"eventType": "SLEEP", "deviceId": 99887766}],
                        },
                    }
                ]
            }

        async def get_sleep(self, calendar_date: str):
            return {
                "userProfilePK": 12345678,
                "calendarDate": calendar_date,
                "sleepTimeSeconds": 27000,
                "sleepNeed": {"userProfilePk": 12345678, "deviceId": 99887766, "actual": 480},
            }

        async def get_activity_splits(self, activity_id: str):
            return {"ownerFullName": "Test User", "email": "u@example.com", "lapDTOs": [{"lap": 1}]}

    settings = Settings(personal_api_key="k", default_account="global", cache_db=tmp_path / "cache.db")
    service = GarminService(settings, providers={"global": _PiiProvider()}, cache=SqliteCache(settings.cache_db))

    detail = await service.daily_detail("2026-12-28", account="global", include_raw=True)
    raw_text = json.dumps(detail["raw"])
    for forbidden in ("userProfilePk", "userProfilePK", "deviceId", "uuid", "12345678", "99887766"):
        assert forbidden not in raw_text
    assert detail["raw"]["sleep"]["sleepNeed"]["actual"] == 480

    workout = await service.workout_detail("1", account="global", include_splits=True)
    splits_text = json.dumps(workout["splits"])
    assert "ownerFullName" not in splits_text
    assert "u@example.com" not in splits_text
    assert workout["splits"]["lapDTOs"] == [{"lap": 1}]
    await service.aclose()
