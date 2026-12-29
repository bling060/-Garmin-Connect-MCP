"""Normalize Garmin payloads into compact UTC+8 summaries."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from garmin_mcp.models import (
    DailySummary,
    DayBundle,
    HealthOverview,
    MetricDelta,
    PeriodComparison,
    SleepSummary,
    TrainingReview,
    WorkoutSummary,
)
from garmin_mcp.training import training_review_for_period

HK = ZoneInfo("Asia/Hong_Kong")

_RAW_ARRAY_HINTS = (
    "sample",
    "samples",
    "valuesarray",
    "heartratevalues",
    "sleeplevels",
    "sleepmovement",
    "bodybatteryvalues",
    "stressvalues",
    "hrvreadings",
    "timeseries",
    "chart",
    "polyline",
    "geo",
)


def strip_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {k: strip_nulls(v) for k, v in value.items() if v is not None}
        return {k: v for k, v in cleaned.items() if v != {} and v != []}
    if isinstance(value, list):
        return [strip_nulls(v) for v in value if v is not None]
    return value


def _looks_like_series(key: str, value: Any) -> bool:
    lowered = key.lower()
    if any(hint in lowered for hint in _RAW_ARRAY_HINTS):
        return True
    if isinstance(value, list) and len(value) > 24:
        return True
    return False


def strip_raw_arrays(value: Any) -> Any:
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if _looks_like_series(str(key), item):
                continue
            out[key] = strip_raw_arrays(item)
        return out
    if isinstance(value, list):
        return [strip_raw_arrays(item) for item in value]
    return value


def compact_payload(value: Any) -> Any:
    return strip_nulls(strip_raw_arrays(value))


def _first(data: Any, *keys: str) -> Any:
    if not isinstance(data, dict):
        return None
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _walk_dicts(value: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        found.append(value)
        for item in value.values():
            found.extend(_walk_dicts(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_walk_dicts(item))
    return found


def _find(data: Any, *keys: str) -> Any:
    for item in _walk_dicts(data):
        value = _first(item, *keys)
        if value is not None:
            return value
    return None


def _as_list(data: Any) -> list[Any]:
    if data is None:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in (
            "data",
            "dailySummaries",
            "summaries",
            "sleepSummaries",
            "hrvSummaries",
            "activities",
            "activityList",
            "values",
        ):
            nested = data.get(key)
            if isinstance(nested, list):
                return nested
        return [data]
    return []


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None:
        return None
    return int(round(number))


def meters_to_km(meters: Any) -> float | None:
    number = _num(meters)
    if number is None:
        return None
    return round(number / 1000.0, 3)


def seconds_to_min(seconds: Any) -> float | None:
    number = _num(seconds)
    if number is None:
        return None
    return round(number / 60.0, 1)


def pace_min_per_km(duration_seconds: Any, distance_meters: Any) -> str | None:
    duration = _num(duration_seconds)
    distance = _num(distance_meters)
    if duration is None or distance is None or distance <= 0 or duration <= 0:
        return None
    pace_seconds = duration / (distance / 1000.0)
    minutes = int(pace_seconds // 60)
    seconds = int(round(pace_seconds % 60))
    if seconds == 60:
        minutes += 1
        seconds = 0
    return f"{minutes}:{seconds:02d}/km"


def to_hk_iso(value: Any) -> str | None:
    """Convert epoch seconds/ms or ISO timestamps to Asia/Hong_Kong ISO-8601."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        number = float(value)
        if number > 10_000_000_000:
            number /= 1000.0
        dt = datetime.fromtimestamp(number, tz=timezone.utc)
        return dt.astimezone(HK).isoformat(timespec="seconds")
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
                try:
                    dt = datetime.strptime(value.strip()[:19], fmt)
                    break
                except ValueError:
                    dt = None
            if dt is None:
                return None
        if dt.tzinfo is None:
            # Garmin local timestamps are already wall-clock; label them as UTC+8
            # only when the field is a GMT timestamp. Callers pass GMT fields first.
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(HK).isoformat(timespec="seconds")
    return None


def _date_of(data: Any, fallback: str | None = None) -> str | None:
    value = _find(data, "calendarDate", "calendar_date", "date", "summaryDate")
    if isinstance(value, str) and len(value) >= 10:
        return value[:10]
    return fallback


def normalize_daily(raw: Any, fallback_date: str | None = None) -> DailySummary:
    day = _date_of(raw, fallback_date) or ""
    distance = _find(raw, "totalDistanceMeters", "distanceInMeters", "wellnessDistanceMeters")
    if distance is None:
        distance = _find(raw, "totalDistance")
    return DailySummary(
        date=day,
        steps=_int(_find(raw, "totalSteps", "steps")),
        resting_hr=_int(_find(raw, "restingHeartRate", "restingHR")),
        avg_stress=_int(_find(raw, "averageStressLevel", "avgStressLevel", "overallStressLevel")),
        body_battery_high=_int(_find(raw, "bodyBatteryHighestValue", "bodyBatteryHigh")),
        body_battery_low=_int(_find(raw, "bodyBatteryLowestValue", "bodyBatteryLow")),
        body_battery_latest=_int(_find(raw, "bodyBatteryMostRecentValue", "bodyBattery")),
        distance_km=meters_to_km(distance),
        active_kcal=_num(_find(raw, "activeKilocalories", "activeCalories")),
        hrv_ms=_num(_find(raw, "lastNightAvg", "hrvValue", "weeklyAvg")),
        hrv_status=_find(raw, "hrvStatus", "status") if isinstance(_find(raw, "hrvStatus", "status"), str) else None,
    )


def normalize_sleep(raw: Any, fallback_date: str | None = None) -> SleepSummary:
    dto = raw.get("dailySleepDTO") if isinstance(raw, dict) and isinstance(raw.get("dailySleepDTO"), dict) else raw
    score = _find(dto, "overallScore", "sleepScore", "score")
    if isinstance(score, dict):
        score = score.get("value")
    scores = _find(dto, "sleepScores")
    if score is None and isinstance(scores, dict):
        overall = scores.get("overall")
        score = overall.get("value") if isinstance(overall, dict) else overall
    start = _find(dto, "sleepStartTimestampGMT", "sleepStartTimestampLocal")
    end = _find(dto, "sleepEndTimestampGMT", "sleepEndTimestampLocal")
    return SleepSummary(
        date=_date_of(dto, fallback_date) or "",
        duration_min=seconds_to_min(_find(dto, "sleepTimeSeconds", "durationInSeconds")),
        deep_min=seconds_to_min(_find(dto, "deepSleepSeconds")),
        light_min=seconds_to_min(_find(dto, "lightSleepSeconds")),
        rem_min=seconds_to_min(_find(dto, "remSleepSeconds")),
        awake_min=seconds_to_min(_find(dto, "awakeSleepSeconds")),
        score=_int(score),
        start_time=to_hk_iso(start),
        end_time=to_hk_iso(end),
    )


def _activity_type(raw: Any) -> str | None:
    value = _find(raw, "activityType", "activityTypeDTO", "typeKey")
    if isinstance(value, dict):
        value = value.get("typeKey") or value.get("typeId")
    if isinstance(value, str):
        return value
    return None


def normalize_workout(raw: Any) -> WorkoutSummary:
    activity_id = _find(raw, "activityId", "activity_id", "id")
    start_gmt = _find(raw, "startTimeGMT", "beginTimestamp")
    start_local = _find(raw, "startTimeLocal")
    start = to_hk_iso(start_gmt) if start_gmt is not None else None
    if start is None and isinstance(start_local, str):
        # Local wall time: keep the clock and mark UTC+8.
        text = start_local.strip().replace(" ", "T")
        start = text[:19] + "+08:00" if len(text) >= 19 else text
    duration = _find(raw, "duration", "elapsedDuration", "movingDuration")
    distance = _find(raw, "distance")
    return WorkoutSummary(
        activity_id=str(activity_id) if activity_id is not None else "",
        name=_find(raw, "activityName", "name") if isinstance(_find(raw, "activityName", "name"), str) else None,
        activity_type=_activity_type(raw),
        start_time=start,
        duration_min=seconds_to_min(duration),
        distance_km=meters_to_km(distance),
        avg_pace=pace_min_per_km(duration, distance),
        avg_hr=_int(_find(raw, "averageHR", "avgHr", "averageHeartRate")),
        max_hr=_int(_find(raw, "maxHR", "maxHeartRate")),
        calories=_num(_find(raw, "calories")),
        training_effect=_num(_find(raw, "aerobicTrainingEffect", "trainingEffect")),
    )


def index_by_date(rows: Any, normalizer) -> dict[str, Any]:
    indexed: dict[str, Any] = {}
    for row in _as_list(rows):
        item = normalizer(row)
        if getattr(item, "date", None):
            indexed[item.date] = item
    return indexed


def merge_hrv(daily: DailySummary, hrv_raw: Any) -> DailySummary:
    if hrv_raw is None:
        return daily
    hrv = normalize_daily(hrv_raw, daily.date)
    if daily.hrv_ms is None:
        daily.hrv_ms = hrv.hrv_ms
    if daily.hrv_status is None:
        daily.hrv_status = hrv.hrv_status
    return daily


def build_overview(
    *,
    account: str,
    days: int,
    start_date: str,
    end_date: str,
    dailies: Any,
    sleeps: Any,
    hrvs: Any,
) -> HealthOverview:
    daily_map = index_by_date(dailies, normalize_daily)
    sleep_map = index_by_date(sleeps, normalize_sleep)
    hrv_map = index_by_date(hrvs, lambda row: normalize_daily(row))
    dates = sorted(set(daily_map) | set(sleep_map) | set(hrv_map))
    bundles: list[DayBundle] = []
    for day in dates:
        daily = daily_map.get(day) or DailySummary(date=day)
        hrv_item = hrv_map.get(day)
        if hrv_item is not None:
            daily = merge_hrv(daily, hrv_item.model_dump())
            if daily.hrv_ms is None:
                daily.hrv_ms = hrv_item.hrv_ms
        bundles.append(DayBundle(date=day, daily=daily, sleep=sleep_map.get(day)))

    def avg(values: list[float]) -> float | None:
        if not values:
            return None
        return round(sum(values) / len(values), 1)

    averages = {
        "steps": avg([b.daily.steps for b in bundles if b.daily and b.daily.steps is not None]),
        "resting_hr": avg([b.daily.resting_hr for b in bundles if b.daily and b.daily.resting_hr is not None]),
        "hrv_ms": avg([b.daily.hrv_ms for b in bundles if b.daily and b.daily.hrv_ms is not None]),
        "sleep_min": avg([b.sleep.duration_min for b in bundles if b.sleep and b.sleep.duration_min is not None]),
        "avg_stress": avg([b.daily.avg_stress for b in bundles if b.daily and b.daily.avg_stress is not None]),
    }
    averages = {k: v for k, v in averages.items() if v is not None}
    return HealthOverview(
        account=account,
        days=days,
        start_date=start_date,
        end_date=end_date,
        averages=averages,
        daily=bundles,
    )


def _delta(a: float | None, b: float | None) -> MetricDelta:
    delta = None if a is None or b is None else round(b - a, 2)
    pct = None
    if delta is not None and a not in (None, 0):
        pct = round(delta / a * 100.0, 1)
    return MetricDelta(period_a=a, period_b=b, delta=delta, delta_pct=pct)


def summarize_period(overview: HealthOverview, workouts: list[WorkoutSummary]) -> dict[str, float | None]:
    review = training_review_for_period(overview, workouts)
    summary: dict[str, float | None] = {
        "sleep_min": overview.averages.get("sleep_min"),
        "hrv_ms": overview.averages.get("hrv_ms"),
        "resting_hr": overview.averages.get("resting_hr"),
        "steps": overview.averages.get("steps"),
        "workout_count": float(review.session_count),
        "workout_distance_km": review.distance_km,
        "workout_duration_min": review.duration_min,
    }
    if review.training_load is not None:
        summary["training_load"] = review.training_load
    return summary


def compare_period_summaries(
    *,
    account: str,
    start_a: str,
    end_a: str,
    start_b: str,
    end_b: str,
    summary_a: dict[str, float | None],
    summary_b: dict[str, float | None],
    training_a: TrainingReview | None = None,
    training_b: TrainingReview | None = None,
) -> PeriodComparison:
    keys = sorted(set(summary_a) | set(summary_b))
    metrics = {key: _delta(summary_a.get(key), summary_b.get(key)) for key in keys}
    training: dict[str, TrainingReview] = {}
    if training_a is not None:
        training["period_a"] = training_a
    if training_b is not None:
        training["period_b"] = training_b
    return PeriodComparison(
        account=account,
        period_a={"start": start_a, "end": end_a},
        period_b={"start": start_b, "end": end_b},
        metrics=metrics,
        training=training,
    )


def dump_model(model: Any) -> Any:
    if hasattr(model, "compact"):
        return compact_payload(model.compact())
    if isinstance(model, list):
        return [dump_model(item) for item in model]
    return compact_payload(model)
