from garmin_mcp.models import DailySummary, DayBundle, HealthOverview, WorkoutSummary
from garmin_mcp.normalizer import compare_period_summaries, dump_model, summarize_period
from garmin_mcp.training import training_review, training_review_for_period


def _run(day: str, minutes: float, km: float, avg_hr: int | None) -> WorkoutSummary:
    return WorkoutSummary(
        activity_id=day,
        activity_type="running",
        start_time=f"{day}T08:00:00+08:00",
        duration_min=minutes,
        distance_km=km,
        avg_hr=avg_hr,
    )


def test_training_load_uses_duration_and_both_heart_rates():
    workouts = [
        _run("2026-12-01", 30, 5, 150),
        _run("2026-12-03", 20, 8, 140),
        _run("2026-12-04", 45, 12, None),
    ]
    review = training_review(workouts, resting_hr=50)
    # 30 * (150/50) + 20 * (140/50) = 90 + 56. The session without avg HR is excluded from load.
    assert review.training_load == 146.0
    assert review.distance_km == 25.0
    assert review.duration_min == 95.0
    assert review.session_count == 3


def test_day_resting_hr_wins_over_period_average():
    workouts = [_run("2026-12-01", 30, 5, 150)]
    review = training_review(
        workouts,
        resting_hr=50,
        resting_hr_by_date={"2026-12-01": 60},
    )
    assert review.training_load == 75.0

    fallback = training_review(workouts, resting_hr=50, resting_hr_by_date={"2026-12-02": 60})
    assert fallback.training_load == 90.0


def test_training_load_omitted_when_a_heart_rate_is_missing():
    no_avg = training_review([_run("2026-12-01", 30, 5, None)], resting_hr=50)
    assert no_avg.training_load is None
    assert no_avg.session_count == 1
    assert no_avg.distance_km == 5.0

    no_rest = training_review([_run("2026-12-01", 30, 5, 150)], resting_hr=None)
    assert no_rest.training_load is None

    zero_rest = training_review([_run("2026-12-01", 30, 5, 150)], resting_hr=0)
    assert zero_rest.training_load is None


def test_compare_periods_includes_training_review_from_cached_workouts():
    def overview(resting: int) -> HealthOverview:
        day = "2026-12-01" if resting == 60 else "2026-12-08"
        return HealthOverview(
            account="global",
            days=1,
            start_date=day,
            end_date=day,
            averages={"resting_hr": 50, "sleep_min": 400},
            daily=[DayBundle(date=day, daily=DailySummary(date=day, resting_hr=resting))],
        )

    workouts_a = [_run("2026-12-01", 30, 5, 150)]
    workouts_b = [_run("2026-12-08", 30, 6, 150)]
    overview_a = overview(60)
    overview_b = overview(50)
    summary_a = summarize_period(overview_a, workouts_a)
    summary_b = summarize_period(overview_b, workouts_b)
    assert summary_a["training_load"] == 75.0
    assert summary_b["training_load"] == 90.0
    assert summary_a["workout_distance_km"] == 5.0
    assert summary_a["workout_duration_min"] == 30.0
    assert summary_a["workout_count"] == 1.0

    result = compare_period_summaries(
        account="global",
        start_a="2026-12-01",
        end_a="2026-12-07",
        start_b="2026-12-08",
        end_b="2026-12-14",
        summary_a=summary_a,
        summary_b=summary_b,
        training_a=training_review_for_period(overview_a, workouts_a),
        training_b=training_review_for_period(overview_b, workouts_b),
    )
    assert result.metrics["training_load"].delta == 15.0
    dumped = dump_model(result)
    assert dumped["training"]["period_a"] == {
        "distance_km": 5.0,
        "duration_min": 30.0,
        "session_count": 1,
        "training_load": 75.0,
    }
    assert dumped["training"]["period_b"]["distance_km"] == 6.0
    assert dumped["training"]["period_b"]["session_count"] == 1
