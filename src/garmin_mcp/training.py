"""基于内存中已有训练与生理数据计算的训练负荷与每日准备度模型。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from garmin_mcp.models import (
    DayBundle,
    HealthOverview,
    ReadinessSummary,
    TrainingReview,
    WorkoutSummary,
)

_STRENGTH_TYPE_HINTS = (
    "strength",
    "weight",
    "resistance",
    "crossfit",
    "hiit",
    "bootcamp",
)


def _positive(value: float | int | str | None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def _is_strength_workout(workout: WorkoutSummary) -> bool:
    activity_type = (workout.activity_type or "").lower()
    return any(hint in activity_type for hint in _STRENGTH_TYPE_HINTS)


def _workout_day(workout: WorkoutSummary) -> str | None:
    start = workout.start_time or ""
    day = start[:10]
    if len(day) == 10 and day[4] == "-" and day[7] == "-":
        return day
    return None


def _resting_for(
    workout: WorkoutSummary,
    resting_hr: float | None,
    resting_hr_by_date: dict[str, float] | None,
) -> float | None:
    day = _workout_day(workout)
    if resting_hr_by_date and day and day in resting_hr_by_date:
        day_hr = _positive(resting_hr_by_date[day])
        if day_hr is not None:
            return day_hr
    return _positive(resting_hr)


def session_training_load(
    duration_min: float | None,
    avg_hr: float | None,
    resting_hr: float | None,
) -> float | None:
    """duration_min * (avg_hr / resting_hr)（需同时具备时长、均心率与静息心率）。"""
    duration = None if duration_min is None else float(duration_min)
    heart = _positive(avg_hr)
    resting = _positive(resting_hr)
    if duration is None or heart is None or resting is None:
        return None
    return duration * (heart / resting)


def training_review(
    workouts: list[WorkoutSummary],
    *,
    resting_hr: float | None = None,
    resting_hr_by_date: dict[str, float] | None = None,
) -> TrainingReview:
    """统计任意周期的运动容量、心率负荷，并在存在力量训练时拆分力量/有氧时长。"""
    distance = 0.0
    duration = 0.0
    load = 0.0
    loaded = False
    strength_sessions = 0
    strength_duration = 0.0

    for workout in workouts:
        w_dur = workout.duration_min or 0.0
        distance += workout.distance_km or 0.0
        duration += w_dur
        if _is_strength_workout(workout):
            strength_sessions += 1
            strength_duration += w_dur
        part = session_training_load(
            workout.duration_min,
            workout.avg_hr,
            _resting_for(workout, resting_hr, resting_hr_by_date),
        )
        if part is not None:
            load += part
            loaded = True

    return TrainingReview(
        distance_km=round(distance, 3),
        duration_min=round(duration, 1),
        session_count=len(workouts),
        training_load=round(load, 1) if loaded else None,
        strength_session_count=strength_sessions if strength_sessions > 0 else None,
        strength_duration_min=round(strength_duration, 1) if strength_sessions > 0 else None,
        cardio_duration_min=round(max(0.0, duration - strength_duration), 1) if strength_sessions > 0 else None,
    )


def resting_hr_by_date(overview: HealthOverview) -> dict[str, float]:
    found: dict[str, float] = {}
    for bundle in overview.daily:
        daily = bundle.daily
        if daily is not None and daily.resting_hr is not None and daily.resting_hr > 0:
            found[bundle.date] = float(daily.resting_hr)
    return found


def training_review_for_period(overview: HealthOverview, workouts: list[WorkoutSummary]) -> TrainingReview:
    """结合概览中的逐日静息心率与运动记录生成周期训练复盘。"""
    average = overview.averages.get("resting_hr")
    resting = float(average) if isinstance(average, (int, float)) and not isinstance(average, bool) else None
    return training_review(
        workouts,
        resting_hr=resting,
        resting_hr_by_date=resting_hr_by_date(overview),
    )


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _body_battery_metric(bundle: DayBundle) -> float | None:
    daily = bundle.daily
    if daily is None:
        return None
    if daily.body_battery_high is not None:
        return float(daily.body_battery_high)
    if daily.body_battery_latest is not None:
        return float(daily.body_battery_latest)
    return None


def _has_readiness_metrics(bundle: DayBundle) -> bool:
    daily = bundle.daily
    sleep = bundle.sleep
    if daily is not None and any(
        value is not None
        for value in (
            daily.resting_hr,
            daily.hrv_ms,
            daily.avg_stress,
            _body_battery_metric(bundle),
        )
    ):
        return True
    return sleep is not None and sleep.duration_min is not None


def _baseline_bundles(today: DayBundle | None, history_14d: Sequence[DayBundle]) -> list[DayBundle]:
    today_date = today.date if today is not None else ""
    eligible = [
        bundle
        for bundle in history_14d
        if _has_readiness_metrics(bundle) and (not today_date or bundle.date < today_date)
    ]
    eligible.sort(key=lambda item: item.date)
    return eligible[-14:]


def _recent_48h_workouts(
    today: DayBundle,
    recent_workouts: Sequence[WorkoutSummary] | None,
) -> list[WorkoutSummary]:
    if not recent_workouts:
        return []
    try:
        anchor = date.fromisoformat(today.date)
    except ValueError:
        return list(recent_workouts)
    cutoff = (anchor - timedelta(days=2)).isoformat()
    matched: list[WorkoutSummary] = []
    for workout in recent_workouts:
        day = _workout_day(workout)
        if day is None or (cutoff <= day <= today.date):
            matched.append(workout)
    return matched


def _consecutive_short_sleep_nights(today: DayBundle, baseline: Sequence[DayBundle], threshold_min: float = 420.0) -> int:
    """计算截至今日（含）最近连续低于阈值时长（默认 7h）的睡眠天数。"""
    chain = [b for b in baseline if b.sleep is not None and b.sleep.duration_min is not None]
    if today.sleep is not None and today.sleep.duration_min is not None:
        chain.append(today)
    chain.sort(key=lambda item: item.date)
    streak = 0
    for bundle in reversed(chain):
        assert bundle.sleep is not None and bundle.sleep.duration_min is not None
        if float(bundle.sleep.duration_min) < threshold_min:
            streak += 1
        else:
            break
    return streak


def compute_readiness(
    today: DayBundle | None,
    history_14d: Sequence[DayBundle],
    recent_workouts: Sequence[WorkoutSummary] | None = None,
) -> ReadinessSummary:
    """结合 14 天个人基线与生理底线评估今日训练准备度（0-100）。

    综合评估静息心率、可选 HRV、睡眠时长与慢性睡眠债、峰值 Body Battery、
    日间/夜间压力及近 48 小时有氧与抗阻训练负荷。缺失指标静默跳过。
    """
    baseline = _baseline_bundles(today, history_14d)
    baseline_days = len(baseline)

    if today is None or not _has_readiness_metrics(today):
        return ReadinessSummary(
            date=today.date if today is not None else None,
            level="yellow",
            score=50,
            recommended_intensity="moderate",
            baseline_days=baseline_days,
            signals=["Insufficient biometric data for today; treat as moderate until synced."],
        )

    base_rhr = _mean(
        [float(b.daily.resting_hr) for b in baseline if b.daily and b.daily.resting_hr is not None]
    )
    base_hrv = _mean(
        [float(b.daily.hrv_ms) for b in baseline if b.daily and b.daily.hrv_ms is not None]
    )
    base_sleep = _mean(
        [float(b.sleep.duration_min) for b in baseline if b.sleep and b.sleep.duration_min is not None]
    )
    base_bb = _mean([bb for b in baseline if (bb := _body_battery_metric(b)) is not None])
    base_stress = _mean(
        [float(b.daily.avg_stress) for b in baseline if b.daily and b.daily.avg_stress is not None]
    )

    score = 80.0
    deltas: dict[str, float] = {}
    signals: list[str] = []

    daily = today.daily
    sleep = today.sleep

    # 1. 静息心率（相对基线越低越佳；无基线时对明显偏高的绝对值兜底）
    if daily is not None and daily.resting_hr is not None:
        rhr = float(daily.resting_hr)
        if base_rhr is not None:
            delta_rhr = round(rhr - base_rhr, 1)
            deltas["resting_hr_delta_bpm"] = delta_rhr
            if delta_rhr >= 5.0:
                score -= 22
                signals.append(f"Resting HR +{delta_rhr:.1f} bpm above 14d baseline")
            elif delta_rhr >= 3.0:
                score -= 10
                signals.append(f"Resting HR slightly elevated (+{delta_rhr:.1f} bpm vs baseline)")
            elif delta_rhr >= 1.5:
                score -= 4
            elif delta_rhr <= -2.0:
                score += 6
                signals.append(f"Resting HR {delta_rhr:.1f} bpm below 14d baseline")
        elif rhr >= 85.0:
            score -= 12
            signals.append(f"Elevated resting HR ({rhr:.0f} bpm, no baseline yet)")

    # 2. HRV（可选指标，缺失时静默跳过）
    if daily is not None and daily.hrv_ms is not None:
        hrv = float(daily.hrv_ms)
        if base_hrv is not None and base_hrv > 0:
            delta_hrv = round(hrv - base_hrv, 1)
            pct_hrv = (hrv - base_hrv) / base_hrv
            deltas["hrv_delta_ms"] = delta_hrv
            if pct_hrv <= -0.15:
                score -= 20
                signals.append(f"HRV {delta_hrv:.1f} ms ({abs(pct_hrv) * 100:.0f}% below 14d baseline)")
            elif pct_hrv <= -0.08:
                score -= 10
                signals.append(f"HRV moderately below 14d baseline ({delta_hrv:.1f} ms)")
            elif pct_hrv >= 0.08:
                score += 8
                signals.append(f"HRV +{delta_hrv:.1f} ms above 14d baseline")
        elif daily.hrv_status:
            status_upper = daily.hrv_status.upper()
            if status_upper in {"LOW", "POOR", "UNBALANCED"}:
                score -= 10
                signals.append(f"HRV status is {status_upper.lower()}")
            elif status_upper == "BALANCED":
                score += 3

    # 3. 睡眠时长 + 慢性睡眠债 + Garmin 官方 sleepNeed 缺口
    if sleep is not None and sleep.duration_min is not None:
        sleep_min = float(sleep.duration_min)
        delta_sleep: float | None = None
        if base_sleep is not None:
            delta_sleep = round(sleep_min - base_sleep, 1)
            deltas["sleep_delta_min"] = delta_sleep
        severe_short = False
        if sleep_min < 360:
            score -= 18
            severe_short = True
            signals.append(f"Short sleep ({sleep_min / 60:.1f}h)")
        elif delta_sleep is not None and delta_sleep <= -60:
            score -= 10
            signals.append(f"Sleep {abs(delta_sleep):.0f} min below 14d baseline")
        elif delta_sleep is not None and delta_sleep <= -30:
            score -= 4
        elif sleep_min >= 450 or (delta_sleep is not None and delta_sleep >= 30):
            score += 8
            signals.append(f"Solid sleep duration ({sleep_min / 60:.1f}h)")

        # 防止长期慢性缺觉被自身偏低基线“洗白”
        short_streak = _consecutive_short_sleep_nights(today, baseline, threshold_min=420.0)
        if short_streak >= 3:
            score -= 8
            signals.append(f"Chronic sleep deficit ({short_streak} consecutive nights under 7h)")

        if sleep.sleep_need_min is not None and not severe_short:
            need_deficit = float(sleep.sleep_need_min) - sleep_min
            if need_deficit >= 90.0:
                score -= 8
                signals.append(
                    f"Sleep {need_deficit:.0f} min below Garmin sleep need ({sleep.sleep_need_min / 60:.1f}h)"
                )

    # 4. 清晨 / 峰值 Body Battery
    today_bb = _body_battery_metric(today)
    if today_bb is not None:
        delta_bb: float | None = None
        if base_bb is not None:
            delta_bb = round(today_bb - base_bb, 1)
            deltas["body_battery_delta"] = delta_bb
        if today_bb < 45 or (delta_bb is not None and delta_bb <= -20):
            score -= 18
            if delta_bb is not None:
                signals.append(f"Body Battery {delta_bb:.0f} below 14d baseline")
            else:
                signals.append(f"Low Body Battery ({today_bb:.0f})")
        elif today_bb < 65 or (delta_bb is not None and delta_bb <= -10):
            score -= 8
            signals.append("Body Battery moderately below baseline")
        elif today_bb >= 85 or (delta_bb is not None and delta_bb >= 10):
            score += 8
            signals.append(f"High Body Battery ({today_bb:.0f})")

    # 5. 日间压力与夜间睡眠压力（防止早间短采样低压力掩盖夜间高压恢复不佳）
    overnight_stress = sleep.avg_stress if sleep is not None and sleep.avg_stress is not None else None
    if overnight_stress is not None and overnight_stress >= 25.0:
        score -= 6
        signals.append(f"Elevated overnight sleep stress ({overnight_stress:.0f})")

    if daily is not None and daily.avg_stress is not None:
        stress = float(daily.avg_stress)
        delta_stress: float | None = None
        if base_stress is not None:
            delta_stress = round(stress - base_stress, 1)
            deltas["stress_delta"] = delta_stress
        if stress >= 55 or (delta_stress is not None and delta_stress >= 15):
            score -= 15
            if delta_stress is not None:
                signals.append(f"Daily stress +{delta_stress:.0f} above 14d baseline")
            else:
                signals.append(f"High daily stress ({stress:.0f})")
        elif stress >= 42 or (delta_stress is not None and delta_stress >= 8):
            score -= 6
            signals.append("Stress slightly above baseline")
        elif (stress <= 25 or (delta_stress is not None and delta_stress <= -8)) and (
            overnight_stress is None or overnight_stress < 22.0
        ):
            score += 5
            signals.append("Low daily stress")

    # 6. 近 48 小时训练负荷检查（同时覆盖有氧负荷与抗阻/力量训练容量）
    recent = _recent_48h_workouts(today, recent_workouts)
    if recent:
        recent_min = sum(w.duration_min or 0.0 for w in recent)
        max_te = max((w.training_effect or 0.0 for w in recent), default=0.0)
        strength_recent = [w for w in recent if _is_strength_workout(w)]
        strength_min = sum(w.duration_min or 0.0 for w in strength_recent)
        if recent_min >= 150 or len(recent) >= 3 or (max_te >= 4.0 and recent_min >= 45):
            score -= 7
            signals.append(
                f"Heavy recent training load ({len(recent)} sessions, {recent_min:.0f} min in last 48h)"
            )
        elif strength_min >= 120 or (len(strength_recent) >= 2 and strength_min >= 100):
            score -= 6
            signals.append(
                f"Heavy recent strength load ({len(strength_recent)} sessions, {strength_min:.0f} min in last 48h)"
            )

    final_score = max(0, min(100, int(round(score))))
    if final_score >= 75:
        level = "green"
        intensity = "push"
    elif final_score >= 50:
        level = "yellow"
        intensity = "moderate"
    else:
        level = "red"
        intensity = "recover"

    if not signals:
        signals.append("All tracked metrics are within your 14-day baseline.")

    return ReadinessSummary(
        date=today.date,
        level=level,
        score=final_score,
        recommended_intensity=intensity,
        baseline_days=baseline_days,
        baseline_deltas=deltas,
        signals=signals,
    )
