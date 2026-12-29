from garmin_mcp.models import DailySummary, HealthOverview
from garmin_mcp.normalizer import (
    build_overview,
    compare_period_summaries,
    meters_to_km,
    normalize_daily,
    normalize_sleep,
    normalize_workout,
    pace_min_per_km,
    strip_nulls,
    strip_raw_arrays,
    summarize_period,
    to_hk_iso,
)


def test_timestamp_converts_to_hong_kong():
    # 2026-12-28 16:00:00 UTC == 2026-12-29 00:00:00 UTC+8
    assert to_hk_iso("2026-12-28T16:00:00Z") == "2026-12-29T00:00:00+08:00"
    assert to_hk_iso(1798473600)  # smoke: epoch seconds produce an offset timestamp
    assert to_hk_iso(1798473600).endswith("+08:00")


def test_distance_and_pace():
    assert meters_to_km(5000) == 5.0
    assert pace_min_per_km(1500, 5000) == "5:00/km"


def test_strip_nulls_and_raw_arrays():
    payload = {
        "steps": 10,
        "empty": None,
        "heartRateValues": [[1, 60], [2, 61]],
        "nested": {"sleepLevels": [1, 2, 3], "score": 80, "gone": None},
    }
    cleaned = strip_nulls(strip_raw_arrays(payload))
    assert cleaned == {"steps": 10, "nested": {"score": 80}}


def test_sleep_and_workout_normalization():
    sleep = normalize_sleep(
        {
            "dailySleepDTO": {
                "calendarDate": "2026-12-28",
                "sleepTimeSeconds": 28800,
                "deepSleepSeconds": 3600,
                "lightSleepSeconds": 14400,
                "remSleepSeconds": 7200,
                "awakeSleepSeconds": 1800,
                "sleepScores": {"overall": {"value": 82}},
                "sleepStartTimestampGMT": "2026-12-27T15:00:00.0",
            }
        }
    )
    assert sleep.duration_min == 480.0
    assert sleep.score == 82
    assert sleep.start_time == "2026-12-27T23:00:00+08:00"

    workout = normalize_workout(
        {
            "activityId": 42,
            "activityName": "Morning Run",
            "activityType": {"typeKey": "running"},
            "startTimeGMT": "2026-12-28T23:30:00.0",
            "duration": 1800,
            "distance": 5000,
            "averageHR": 150,
            "calories": 320,
            "aerobicTrainingEffect": 3.2,
        }
    )
    assert workout.activity_id == "42"
    assert workout.distance_km == 5.0
    assert workout.avg_pace == "6:00/km"
    assert workout.start_time == "2026-12-29T07:30:00+08:00"


def test_compare_periods_deltas():
    a = summarize_period(
        HealthOverview(account="global", days=1, start_date="2026-12-01", end_date="2026-12-01", averages={"sleep_min": 400, "hrv_ms": 50, "resting_hr": 55}),
        [],
    )
    b = dict(a)
    b["hrv_ms"] = 45
    b["sleep_min"] = 420
    result = compare_period_summaries(
        account="global",
        start_a="2026-12-01",
        end_a="2026-12-07",
        start_b="2026-12-08",
        end_b="2026-12-14",
        summary_a=a,
        summary_b=b,
    )
    assert result.metrics["hrv_ms"].delta == -5
    assert result.metrics["hrv_ms"].delta_pct == -10.0
    assert result.metrics["sleep_min"].delta == 20
    assert DailySummary(date="2026-12-01").compact() == {"date": "2026-12-01"}


def test_v2_daily_summaries_data_envelope_fixture():
    """Official /usersummary-service/v2/dailysummaries returns {'data': [...]}."""
    payload = {
        "data": [
            {
                "calendarDate": "2026-12-27",
                "movement": {"steps": 7500},
                "restingHeartRate": 54,
            },
            {
                "calendarDate": "2026-12-28",
                "movement": {"steps": 9500},
                "restingHeartRate": 52,
            },
        ]
    }
    overview = build_overview(
        account="global",
        days=2,
        start_date="2026-12-27",
        end_date="2026-12-28",
        dailies=payload,
        sleeps=[],
        hrvs=[],
    )
    assert [bundle.date for bundle in overview.daily] == ["2026-12-27", "2026-12-28"]
    assert [bundle.daily.steps for bundle in overview.daily if bundle.daily] == [7500, 9500]
    assert overview.averages["steps"] == 8500.0
    assert overview.averages["resting_hr"] == 53.0

    single_day = normalize_daily({"data": [{"calendarDate": "2026-12-28", "movement": {"steps": 123}}]})
    assert single_day.date == "2026-12-28"
    assert single_day.steps == 123
