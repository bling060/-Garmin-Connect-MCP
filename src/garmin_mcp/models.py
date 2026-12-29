"""Normalized Pydantic v2 models returned by MCP tools."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CompactModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    def compact(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class DailySummary(CompactModel):
    date: str
    steps: int | None = None
    resting_hr: int | None = None
    avg_stress: int | None = None
    max_stress: int | None = None
    body_battery_high: int | None = None
    body_battery_low: int | None = None
    body_battery_latest: int | None = None
    body_battery_charged: int | None = None
    body_battery_drained: int | None = None
    distance_km: float | None = None
    active_kcal: float | None = None
    total_kcal: float | None = None
    hrv_ms: float | None = None
    hrv_status: str | None = None


class SleepSummary(CompactModel):
    date: str
    duration_min: float | None = None
    deep_min: float | None = None
    light_min: float | None = None
    rem_min: float | None = None
    awake_min: float | None = None
    score: int | None = None
    start_time: str | None = None
    end_time: str | None = None


class WorkoutSummary(CompactModel):
    activity_id: str
    name: str | None = None
    activity_type: str | None = None
    start_time: str | None = None
    duration_min: float | None = None
    distance_km: float | None = None
    avg_pace: str | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    calories: float | None = None
    training_effect: float | None = None


class FitSummary(CompactModel):
    """Session fields read from an activity FIT file. No record streams."""

    sport: str | None = None
    duration_min: float | None = None
    distance_km: float | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    training_effect: float | None = None


class TrainingReview(CompactModel):
    """Volume and load derived from workouts already in memory."""

    distance_km: float = 0.0
    duration_min: float = 0.0
    session_count: int = 0
    training_load: float | None = None


class DayBundle(CompactModel):
    date: str
    daily: DailySummary | None = None
    sleep: SleepSummary | None = None


class HealthOverview(CompactModel):
    account: str
    days: int
    start_date: str
    end_date: str
    averages: dict[str, Any] = Field(default_factory=dict)
    daily: list[DayBundle] = Field(default_factory=list)


class MetricDelta(CompactModel):
    period_a: float | None = None
    period_b: float | None = None
    delta: float | None = None
    delta_pct: float | None = None


class PeriodComparison(CompactModel):
    account: str
    period_a: dict[str, str]
    period_b: dict[str, str]
    metrics: dict[str, MetricDelta] = Field(default_factory=dict)
    training: dict[str, TrainingReview] = Field(default_factory=dict)


class AccountStatus(CompactModel):
    account: str
    provider_type: str
    configured: bool
    default: bool = False
    auth: str = "unknown"
    cache: str = "unknown"
    detail: str | None = None
