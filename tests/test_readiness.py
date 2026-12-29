"""Offline unit tests for 14-day baseline readiness, goal profile, and MCP prompts."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from garmin_mcp.cache import SqliteCache
from garmin_mcp.config import Settings, load_goal_profile
from garmin_mcp.models import DailySummary, DayBundle, SleepSummary, WorkoutSummary
from garmin_mcp.providers.base import GarminProvider
from garmin_mcp.server import GarminService, mcp, set_service
from garmin_mcp.training import compute_readiness


def _day_bundle(
    day: str,
    *,
    resting_hr: int | None = 52,
    hrv_ms: float | None = 60.0,
    sleep_min: float | None = 450.0,
    bb_high: int | None = 85,
    avg_stress: int | None = 28,
) -> DayBundle:
    return DayBundle(
        date=day,
        daily=DailySummary(
            date=day,
            resting_hr=resting_hr,
            hrv_ms=hrv_ms,
            body_battery_high=bb_high,
            avg_stress=avg_stress,
        ),
        sleep=SleepSummary(date=day, duration_min=sleep_min) if sleep_min is not None else None,
    )


def _baseline_history(
    end_before: str = "2026-12-29",
    days: int = 14,
    *,
    resting_hr: int | None = 52,
    hrv_ms: float | None = 60.0,
    sleep_min: float | None = 450.0,
    bb_high: int | None = 84,
    avg_stress: int | None = 28,
) -> list[DayBundle]:
    anchor = date.fromisoformat(end_before)
    return [
        _day_bundle(
            (anchor - timedelta(days=offset)).isoformat(),
            resting_hr=resting_hr,
            hrv_ms=hrv_ms,
            sleep_min=sleep_min,
            bb_high=bb_high,
            avg_stress=avg_stress,
        )
        for offset in range(days, 0, -1)
    ]


def test_readiness_green_push_with_positive_baseline_deltas():
    history = _baseline_history()
    today = _day_bundle(
        "2026-12-29",
        resting_hr=50,
        hrv_ms=66.0,
        sleep_min=480.0,
        bb_high=92,
        avg_stress=22,
    )
    result = compute_readiness(today, history, [])
    assert result.level == "green"
    assert result.recommended_intensity == "push"
    assert result.score >= 85
    assert result.baseline_days == 14
    assert result.baseline_deltas == {
        "resting_hr_delta_bpm": -2.0,
        "hrv_delta_ms": 6.0,
        "sleep_delta_min": 30.0,
        "body_battery_delta": 8.0,
        "stress_delta": -6.0,
    }
    assert any("Resting HR" in sig for sig in result.signals)


def test_readiness_yellow_moderate_on_mild_fatigue_and_recent_load():
    history = _baseline_history()
    today = _day_bundle(
        "2026-12-29",
        resting_hr=55,   # +3 bpm (-11)
        hrv_ms=58.0,     # within normal range
        sleep_min=420.0, # -30 min (-4)
        bb_high=72,      # -12 (-8)
        avg_stress=34,   # +6 (0)
    )
    workouts = [
        WorkoutSummary(
            activity_id="w1",
            activity_type="running",
            start_time="2026-12-28T08:00:00+08:00",
            duration_min=90.0,
            training_effect=4.2,
        )
    ]
    result = compute_readiness(today, history, workouts)
    assert result.level == "yellow"
    assert result.recommended_intensity == "moderate"
    assert 50 <= result.score < 75
    assert result.baseline_deltas["resting_hr_delta_bpm"] == 3.0
    assert result.baseline_deltas["body_battery_delta"] == -12.0
    assert any("training load" in sig.lower() for sig in result.signals)


def test_readiness_red_recover_on_multi_metric_drop():
    history = _baseline_history()
    today = _day_bundle(
        "2026-12-29",
        resting_hr=59,   # +7 bpm (-22)
        hrv_ms=46.0,     # -23% (-20)
        sleep_min=310.0, # <6h (-18)
        bb_high=42,      # <45 (-18)
        avg_stress=58,   # >=55 (-15)
    )
    result = compute_readiness(today, history, [])
    assert result.level == "red"
    assert result.recommended_intensity == "recover"
    assert result.score < 50
    assert result.baseline_deltas["resting_hr_delta_bpm"] == 7.0
    assert result.baseline_deltas["hrv_delta_ms"] == -14.0
    assert result.baseline_deltas["stress_delta"] == 30.0
    assert len(result.signals) >= 4


def test_readiness_handles_missing_optional_hrv_gracefully():
    history = _baseline_history(hrv_ms=None)
    today = _day_bundle(
        "2026-12-29",
        resting_hr=52,
        hrv_ms=None,
        sleep_min=460.0,
        bb_high=88,
        avg_stress=25,
    )
    result = compute_readiness(today, history)
    assert result.level == "green"
    assert result.recommended_intensity == "push"
    assert "hrv_delta_ms" not in result.baseline_deltas
    assert result.baseline_deltas["resting_hr_delta_bpm"] == 0.0


def test_readiness_handles_empty_today():
    history = _baseline_history()
    result = compute_readiness(None, history)
    assert result.level == "yellow"
    assert result.score == 50
    assert result.recommended_intensity == "moderate"
    assert result.baseline_days == 14


def test_goal_profile_loads_only_non_sensitive_fields(tmp_path: Path):
    profile_file = tmp_path / "profile.json"
    profile_file.write_text(
        json.dumps(
            {
                "goal": "bulking",
                "weekly_sessions_target": 4,
                "notes": "prioritize recovery",
                "email": "private@example.com",
                "api_key": "must-not-leak",
            }
        ),
        encoding="utf-8",
    )
    profile = load_goal_profile(profile_file)
    assert profile is not None
    dumped = profile.compact()
    assert dumped == {
        "goal": "bulking",
        "weekly_sessions_target": 4,
        "notes": "prioritize recovery",
    }
    assert "private@example.com" not in str(dumped)
    assert "must-not-leak" not in str(dumped)
    assert load_goal_profile(tmp_path / "missing.json") is None


class _BaselineProvider(GarminProvider):
    account = "global"
    provider_type = "synthetic"

    async def get_daily_summaries(self, start_date: str, end_date: str):
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        rows = []
        cursor = start
        while cursor <= end:
            is_last = cursor == end
            rows.append(
                {
                    "calendarDate": cursor.isoformat(),
                    "movement": {"steps": {"value": 8500, "distanceInMeters": 6500}},
                    "heartRate": {"restingValue": 50 if is_last else 53},
                    "stress": {"avgLevel": 24 if is_last else 30, "maxLevel": 65},
                    "bodyBattery": {"maxValue": 90 if is_last else 82, "minValue": 30, "latestValue": 60},
                }
            )
            cursor += timedelta(days=1)
        return {"data": rows}

    async def get_sleep(self, calendar_date: str):
        return {"calendarDate": calendar_date, "sleepTimeSeconds": 27600}

    async def get_sleep_summaries(self, start_date: str, end_date: str):
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        rows = []
        cursor = start
        while cursor <= end:
            rows.append({"calendarDate": cursor.isoformat(), "sleepTimeSeconds": 27600})
            cursor += timedelta(days=1)
        return rows

    async def get_hrv(self, calendar_date: str):
        return {"hrvSummary": {"calendarDate": calendar_date, "lastNightAvg": 62, "status": "BALANCED"}}

    async def get_hrv_summaries(self, start_date: str, end_date: str):
        return {"hrvSummaries": []}

    async def get_stress(self, start_date: str, end_date: str):
        return []

    async def get_body_battery(self, start_date: str, end_date: str):
        return []

    async def get_heart_rate(self, calendar_date: str):
        return {}

    async def search_activities(self, start_date: str, end_date: str, activity_type=None, limit=50):
        return []

    async def get_activity(self, activity_id: str):
        return {}

    async def get_activity_splits(self, activity_id: str):
        return {}

    async def probe_auth(self):
        return "ok"


@pytest.mark.asyncio
async def test_health_overview_exposes_readiness_profile_and_prompts_registered(tmp_path: Path):
    profile_file = tmp_path / "profile.json"
    profile_file.write_text(
        json.dumps({"goal": "bulking", "weekly_sessions_target": 4, "notes": "focus on hypertrophy"}),
        encoding="utf-8",
    )
    settings = Settings(
        personal_api_key="synthetic-key",
        default_account="global",
        cache_db=tmp_path / "cache.db",
        profile_path=profile_file,
    )
    service = GarminService(
        settings,
        providers={"global": _BaselineProvider()},
        cache=SqliteCache(settings.cache_db),
    )

    overview = await service.health_overview(days=14, account="global")
    assert overview["readiness"]["level"] == "green"
    assert overview["readiness"]["recommended_intensity"] == "push"
    assert overview["readiness"]["baseline_days"] >= 13
    assert overview["readiness"]["baseline_deltas"]["resting_hr_delta_bpm"] == -3.0
    assert overview["profile"] == {
        "goal": "bulking",
        "weekly_sessions_target": 4,
        "notes": "focus on hypertrophy",
    }

    prompts = await mcp.list_prompts()
    prompt_names = {p.name for p in prompts}
    assert {"daily_readiness", "weekly_training_review", "recovery_check"}.issubset(prompt_names)

    set_service(service)
    try:
        rendered = await mcp.render_prompt("daily_readiness", {"account": "global"})
        text = str(rendered)
        assert "get_health_overview" in text
        assert "goal=bulking" in text
    finally:
        set_service(None)
