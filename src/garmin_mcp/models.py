"""MCP 工具返回的归一化 Pydantic v2 模型定义。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CompactModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    def compact(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class DailySummary(CompactModel):
    date: str
    steps: int | None = None
    steps_goal: int | None = None
    floors_ascended: int | None = None
    resting_hr: int | None = None
    hr_min: int | None = None
    hr_max: int | None = None
    avg_stress: int | None = None
    max_stress: int | None = None
    stress_rest_pct: float | None = None
    stress_high_pct: float | None = None
    body_battery_high: int | None = None
    body_battery_low: int | None = None
    body_battery_latest: int | None = None
    body_battery_charged: int | None = None
    body_battery_drained: int | None = None
    distance_km: float | None = None
    active_kcal: float | None = None
    total_kcal: float | None = None
    moderate_intensity_min: int | None = None
    vigorous_intensity_min: int | None = None
    respiration_avg: float | None = None
    spo2_avg: float | None = None
    hrv_ms: float | None = None
    hrv_status: str | None = None


class SleepSummary(CompactModel):
    date: str
    duration_min: float | None = None
    deep_min: float | None = None
    light_min: float | None = None
    rem_min: float | None = None
    awake_min: float | None = None
    deep_pct: int | None = None
    rem_pct: int | None = None
    awake_count: int | None = None
    score: int | None = None
    avg_hr: float | None = None
    avg_stress: float | None = None
    avg_respiration: float | None = None
    sleep_need_min: int | None = None
    next_sleep_need_min: int | None = None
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
    """从活动 FIT 文件提取的会话摘要，不含逐秒明细流。"""

    sport: str | None = None
    duration_min: float | None = None
    distance_km: float | None = None
    avg_hr: int | None = None
    max_hr: int | None = None
    training_effect: float | None = None


class TrainingReview(CompactModel):
    """基于内存中已有训练记录计算的容量与训练负荷摘要。"""

    distance_km: float = 0.0
    duration_min: float = 0.0
    session_count: int = 0
    training_load: float | None = None
    strength_session_count: int | None = None
    strength_duration_min: float | None = None
    cardio_duration_min: float | None = None


class ReadinessSummary(CompactModel):
    """基于 14 天个人基线与生理底线计算的每日训练准备度评分。"""

    date: str | None = None
    level: Literal["green", "yellow", "red"]
    score: int
    recommended_intensity: Literal["push", "moderate", "recover"]
    baseline_days: int = 0
    baseline_deltas: dict[str, float] = Field(default_factory=dict)
    signals: list[str] = Field(default_factory=list)


class GoalProfile(CompactModel):
    """从本地 profile.json 读取的非敏感训练目标配置。"""

    goal: str | None = None
    weekly_sessions_target: int | None = None
    notes: str | None = None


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
    readiness: ReadinessSummary | None = None
    profile: GoalProfile | None = None
    warnings: list[str] = Field(default_factory=list)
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
    warnings: list[str] = Field(default_factory=list)


class AccountStatus(CompactModel):
    account: str
    provider_type: str
    configured: bool
    default: bool = False
    auth: str = "unknown"
    cache: str = "unknown"
    detail: str | None = None
