"""Derived training-load metrics from workouts already in memory.

No network calls. Resting heart rate is supplied by the caller from cached dailies.
"""

from __future__ import annotations

from garmin_mcp.models import HealthOverview, TrainingReview, WorkoutSummary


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
    """duration_min * (avg_hr / resting_hr) when both heart rates exist."""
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
    """Weekly (or any period) volume plus training load from cached workouts.

    training_load sums duration_min * (avg_hr / resting_hr) over sessions where
    duration and both heart rates exist. A day's resting HR wins over the
    period average. Sessions missing either heart rate still count toward
    distance, duration, and session_count.
    """
    distance = 0.0
    duration = 0.0
    load = 0.0
    loaded = False
    for workout in workouts:
        distance += workout.distance_km or 0.0
        duration += workout.duration_min or 0.0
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
    )


def resting_hr_by_date(overview: HealthOverview) -> dict[str, float]:
    found: dict[str, float] = {}
    for bundle in overview.daily:
        daily = bundle.daily
        if daily is not None and daily.resting_hr is not None and daily.resting_hr > 0:
            found[bundle.date] = float(daily.resting_hr)
    return found


def training_review_for_period(overview: HealthOverview, workouts: list[WorkoutSummary]) -> TrainingReview:
    """Review a period from an overview and the workouts already loaded for it."""
    average = overview.averages.get("resting_hr")
    resting = float(average) if isinstance(average, (int, float)) and not isinstance(average, bool) else None
    return training_review(
        workouts,
        resting_hr=resting,
        resting_hr_by_date=resting_hr_by_date(overview),
    )
