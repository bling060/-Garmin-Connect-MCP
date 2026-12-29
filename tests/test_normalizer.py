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


def test_real_v2_nested_daily_summary_sleep_hrv_and_workout_fixtures():
    """Verify real v2 nested shapes using anonymized synthetic numbers."""
    daily_payload = {
        "data": [
            {
                "calendarDate": "2026-12-28",
                "movement": {
                    "floorsAscended": {"distanceInMeters": 30.0, "goal": 10, "value": 10},
                    "floorsDescended": {"distanceInMeters": 24.0, "value": 8},
                    "steps": {"distanceInMeters": 6421.0, "goal": 10000, "value": 8250},
                },
                "calories": {
                    "burnedActive": 540,
                    "burnedResting": 1680,
                    "burnedTotal": 2220,
                },
                "heartRate": {
                    "maxValue": 148,
                    "minValue": 48,
                    "restingValue": 52,
                },
                "stress": {
                    "avgLevel": 31,
                    "maxLevel": 84,
                    "qualifier": "BALANCED",
                },
                "bodyBattery": {
                    "chargedValue": 65,
                    "drainedValue": 58,
                    "latestValue": 42,
                    "maxValue": 91,
                    "minValue": 26,
                },
            }
        ]
    }
    daily = normalize_daily(daily_payload)
    assert daily.date == "2026-12-28"
    assert daily.steps == 8250
    assert daily.distance_km == 6.421
    assert daily.resting_hr == 52
    assert daily.active_kcal == 540.0
    assert daily.total_kcal == 2220.0
    assert daily.avg_stress == 31
    assert daily.max_stress == 84
    assert daily.body_battery_high == 91
    assert daily.body_battery_low == 26
    assert daily.body_battery_latest == 42
    assert daily.body_battery_charged == 65
    assert daily.body_battery_drained == 58

    # Flat top-level dailySleep payload with nextSleepNeed date distractor & epoch ms timestamps.
    sleep_payload = {
        "calendarDate": "2026-12-28",
        "sleepTimeSeconds": 27000,
        "deepSleepSeconds": 5400,
        "lightSleepSeconds": 15600,
        "remSleepSeconds": 6000,
        "awakeSleepSeconds": 900,
        "sleepStartTimestampGMT": 1798383600000,  # 2026-12-27T15:00:00Z -> 2026-12-27T23:00:00+08:00
        "sleepEndTimestampGMT": 1798410600000,    # 2026-12-27T22:30:00Z -> 2026-12-28T06:30:00+08:00
        "nextSleepNeed": {"calendarDate": "2026-12-29", "actual": 480},
        "sleepScores": {
            "overall": {"qualifierKey": "GOOD", "value": 81},
            "deepPercentage": {"value": 20},
        },
    }
    sleep = normalize_sleep(sleep_payload)
    assert sleep.date == "2026-12-28"
    assert sleep.duration_min == 450.0
    assert sleep.deep_min == 90.0
    assert sleep.light_min == 260.0
    assert sleep.rem_min == 100.0
    assert sleep.awake_min == 15.0
    assert sleep.score == 81
    assert sleep.start_time == "2026-12-27T23:00:00+08:00"
    assert sleep.end_time == "2026-12-28T06:30:00+08:00"

    # HRV payload where hrvReadings precedes hrvSummary; must prefer hrvSummary.lastNightAvg.
    hrv_payload = {
        "hrvReadings": [
            {"hrvValue": 99, "readingTimeGMT": "2026-12-27T16:00:00.0"},
        ],
        "hrvSummary": {
            "calendarDate": "2026-12-28",
            "lastNightAvg": 58,
            "weeklyAvg": 55,
            "status": "BALANCED",
        },
    }
    hrv_daily = normalize_daily(hrv_payload)
    assert hrv_daily.date == "2026-12-28"
    assert hrv_daily.hrv_ms == 58.0
    assert hrv_daily.hrv_status == "BALANCED"

    # Multi-day overview with v2 nested dailies + flat sleepSummaries + hrvSummaries.
    overview = build_overview(
        account="global",
        days=1,
        start_date="2026-12-28",
        end_date="2026-12-28",
        dailies=daily_payload,
        sleeps=[sleep_payload],
        hrvs={"hrvSummaries": [hrv_payload["hrvSummary"]]},
    )
    assert overview.averages == {
        "steps": 8250.0,
        "resting_hr": 52.0,
        "hrv_ms": 58.0,
        "sleep_min": 450.0,
        "avg_stress": 31.0,
    }

    # Real activity search payload with nested sets & privacy typeKey distractors.
    activity_payload = {
        "activityId": 987654321,
        "activityName": "Strength Session",
        "activityType": {"parentTypeId": 29, "typeId": 13, "typeKey": "strength_training"},
        "privacy": {"typeId": 2, "typeKey": "private"},
        "startTimeGMT": "2026-12-28 02:00:00",
        "duration": 3600.0,
        "distance": 0.0,
        "averageHR": 124.4,
        "maxHR": 156.2,
        "calories": 410.5,
        "aerobicTrainingEffect": 2.4,
        "summarizedExerciseSets": [{"category": "BENCH_PRESS", "duration": 180.0, "reps": 30}],
    }
    workout = normalize_workout(activity_payload)
    assert workout.activity_id == "987654321"
    assert workout.name == "Strength Session"
    assert workout.activity_type == "strength_training"
    assert workout.start_time == "2026-12-28T10:00:00+08:00"
    assert workout.duration_min == 60.0
    assert workout.distance_km == 0.0
    assert workout.avg_pace is None
    assert workout.avg_hr == 124
    assert workout.max_hr == 156
    assert workout.calories == 410.5
    assert workout.training_effect == 2.4
