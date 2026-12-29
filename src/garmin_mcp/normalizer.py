"""将 Garmin 原始载荷归一化为紧凑结构（支持动态时区、高价值字段提取与安全裁剪）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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

DEFAULT_TIMEZONE = "Asia/Hong_Kong"
HK = ZoneInfo(DEFAULT_TIMEZONE)
_MAX_STRUCTURED_LIST_ITEMS = 24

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

# 原始载荷中需要剔除的账号/设备 PII 标识符（全部按小写比对）
_PII_KEY_NAMES = frozenset(
    {
        "userprofilepk",
        "user_profile_pk",
        "deviceid",
        "device_id",
        "uuid",
        "ownerid",
        "ownerfullname",
        "ownerdisplayname",
        "ownerprofileimageurl",
        "ownerprofileimageurlsmall",
        "ownerprofileimageurlmedium",
        "ownerprofileimageurllarge",
        "email",
        "emailaddress",
        "username",
        "displayname",
        "fullname",
    }
)


def _zone(timezone_name: str | None = None) -> ZoneInfo:
    if not timezone_name:
        return HK
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return HK


def strip_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {k: strip_nulls(v) for k, v in value.items() if v is not None}
        return {k: v for k, v in cleaned.items() if v != {} and v != []}
    if isinstance(value, list):
        return [strip_nulls(v) for v in value if v is not None]
    return value


def _is_numeric_series(value: list[Any]) -> bool:
    """判断列表是否为未命名的高频数值/时间戳采样数组（例如 [[ts, val], ...]）。"""
    sample = value[:5]
    if not sample:
        return False
    for item in sample:
        if isinstance(item, (int, float)):
            continue
        if isinstance(item, list) and item and all(isinstance(x, (int, float)) or x is None for x in item):
            continue
        return False
    return True


def _looks_like_raw_series(key: str, value: Any) -> bool:
    lowered = key.lower()
    if any(hint in lowered for hint in _RAW_ARRAY_HINTS):
        return True
    if isinstance(value, list) and len(value) > _MAX_STRUCTURED_LIST_ITEMS and _is_numeric_series(value):
        return True
    return False


def strip_raw_arrays(value: Any) -> Any:
    """移除高频原始采样数组；对超过 24 项的业务对象列表（如分段 splits）保留前 24 项并记录截断数。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_s = str(key)
            if _looks_like_raw_series(key_s, item):
                continue
            if isinstance(item, list) and len(item) > _MAX_STRUCTURED_LIST_ITEMS:
                out[key_s] = [strip_raw_arrays(elem) for elem in item[:_MAX_STRUCTURED_LIST_ITEMS]]
                out[f"{key_s}_truncated_from"] = len(item)
                continue
            out[key_s] = strip_raw_arrays(item)
        return out
    if isinstance(value, list):
        return [strip_raw_arrays(item) for item in value]
    return value


def strip_pii_fields(value: Any) -> Any:
    """递归移除原始 Garmin 载荷中的账号 ID、设备 ID、UUID 与邮箱等个人识别字段。"""
    if isinstance(value, dict):
        return {
            key: strip_pii_fields(item)
            for key, item in value.items()
            if str(key).lower() not in _PII_KEY_NAMES
        }
    if isinstance(value, list):
        return [strip_pii_fields(item) for item in value]
    return value


def compact_payload(value: Any) -> Any:
    return strip_nulls(strip_raw_arrays(value))


def sanitize_raw_payload(value: Any) -> Any:
    """对 include_raw 等原始透传载荷执行 PII 脱敏、采样数组裁剪与空值清理。"""
    return strip_nulls(strip_raw_arrays(strip_pii_fields(value)))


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


def as_record_list(data: Any) -> list[Any]:
    """将 Garmin 返回的列表或信封对象展开为条目列表。"""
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


# 保持内部名称兼容
_as_list = as_record_list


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


def _pct_from_ratio(value: Any) -> float | None:
    number = _num(value)
    if number is None:
        return None
    if 0.0 <= number <= 1.0:
        return round(number * 100.0, 1)
    return round(number, 1)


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


def to_local_iso(
    value: Any,
    timezone_name: str = DEFAULT_TIMEZONE,
    *,
    assume_utc: bool = True,
) -> str | None:
    """将 epoch 秒/毫秒或 ISO 时间戳转换为指定目标时区的 ISO-8601 字符串。

    assume_utc=True 表示输入为 GMT/UTC 时间；
    assume_utc=False 表示输入已是本地墙钟时间（如 Garmin *TimestampLocal / startTimeLocal），
    此时仅附加目标时区偏移而不重复加减时差。
    """
    if value is None or value == "":
        return None
    tz = _zone(timezone_name)
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        number = float(value)
        if number > 10_000_000_000:
            number /= 1000.0
        dt_utc = datetime.fromtimestamp(number, tz=timezone.utc)
        if assume_utc:
            return dt_utc.astimezone(tz).isoformat(timespec="seconds")
        # Garmin 的 *TimestampLocal 数值本质为“本地墙钟对应的伪 epoch”，直接替换为目标时区即可还原墙钟
        return dt_utc.replace(tzinfo=tz).isoformat(timespec="seconds")
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        dt: datetime | None = None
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
            if assume_utc:
                dt = dt.replace(tzinfo=timezone.utc).astimezone(tz)
            else:
                dt = dt.replace(tzinfo=tz)
        else:
            dt = dt.astimezone(tz)
        return dt.isoformat(timespec="seconds")
    return None


def to_hk_iso(value: Any) -> str | None:
    """兼容旧导出：按 UTC 输入转换为 Asia/Hong_Kong ISO-8601。"""
    return to_local_iso(value, DEFAULT_TIMEZONE, assume_utc=True)


def extract_date_from_raw(data: Any, fallback: str | None = None) -> str | None:
    """提取单条原始记录对应的 YYYY-MM-DD 日期，优先取顶层字段避免被 nextSleepNeed 干扰。"""
    value = _first(data, "calendarDate", "calendar_date", "date", "summaryDate")
    if not isinstance(value, str) or len(value) < 10:
        if isinstance(data, dict):
            for wrapper in ("dailySleepDTO", "hrvSummary"):
                sub = data.get(wrapper)
                if isinstance(sub, dict):
                    candidate = _first(sub, "calendarDate", "calendar_date", "date", "summaryDate")
                    if isinstance(candidate, str) and len(candidate) >= 10:
                        return candidate[:10]
        value = _find(data, "calendarDate", "calendar_date", "date", "summaryDate")
    if isinstance(value, str) and len(value) >= 10:
        return value[:10]
    return fallback


_date_of = extract_date_from_raw


def _unwrap_single(raw: Any) -> Any:
    if isinstance(raw, dict):
        nested = raw.get("data")
        if isinstance(nested, list):
            return nested[0] if nested else {}
        return raw
    if isinstance(raw, list):
        return raw[0] if raw else {}
    return raw


def _section(data: Any, key: str) -> dict[str, Any]:
    if isinstance(data, dict):
        value = data.get(key)
        if isinstance(value, dict):
            return value
    return {}


def has_daily_metrics(daily: DailySummary | None) -> bool:
    """判断 DailySummary 是否至少包含一项除 date 之外的有效生理指标。"""
    if daily is None:
        return False
    dumped = daily.compact()
    return any(k != "date" for k in dumped)


def has_sleep_metrics(sleep: SleepSummary | None) -> bool:
    """判断 SleepSummary 是否至少包含一项除 date 之外的有效睡眠指标。"""
    if sleep is None:
        return False
    dumped = sleep.compact()
    return any(k != "date" for k in dumped)


def normalize_daily(raw: Any, fallback_date: str | None = None) -> DailySummary:
    item = _unwrap_single(raw)
    hrv_summary = _section(item, "hrvSummary")
    day = _date_of(item, None) or _date_of(hrv_summary, fallback_date) or ""

    movement = _section(item, "movement")
    steps_block = _section(movement, "steps")
    floors_block = _section(movement, "floorsAscended")
    calories = _section(item, "calories")
    heart_rate = _section(item, "heartRate")
    stress = _section(item, "stress")
    body_battery = _section(item, "bodyBattery")
    intensity_minutes = _section(item, "intensityMinutes")
    respiration = _section(item, "respiration")
    pulse_ox = _section(item, "pulseOx")

    # 优先读取 movement.steps.distanceInMeters，避免误取 floorsAscended.distanceInMeters
    distance = _first(steps_block, "distanceInMeters")
    if distance is None:
        distance = _first(item, "totalDistanceMeters", "distanceInMeters", "wellnessDistanceMeters", "totalDistance")
    if distance is None:
        distance = _find(item, "totalDistanceMeters", "wellnessDistanceMeters", "totalDistance")

    steps_raw = _first(steps_block, "value")
    if steps_raw is None:
        raw_movement_steps = movement.get("steps")
        if not isinstance(raw_movement_steps, dict):
            steps_raw = raw_movement_steps
    if steps_raw is None:
        steps_raw = _first(item, "totalSteps", "steps")
    if steps_raw is None:
        steps_raw = _find(item, "totalSteps")

    steps_goal = _first(steps_block, "goal")
    if steps_goal is None:
        steps_goal = _find(item, "dailyStepGoal")

    floors_raw = _first(floors_block, "value")
    if floors_raw is None:
        raw_floors = _first(item, "floorsAscended")
        if not isinstance(raw_floors, dict):
            floors_raw = raw_floors

    resting_hr = _first(heart_rate, "restingValue")
    if resting_hr is None:
        resting_hr = _find(item, "restingHeartRate", "restingHR")

    hr_min = _first(heart_rate, "minValue")
    if hr_min is None:
        hr_min = _find(item, "minHeartRate")

    hr_max = _first(heart_rate, "maxValue")
    if hr_max is None:
        hr_max = _find(item, "maxHeartRate")

    avg_stress = _first(stress, "avgLevel")
    if avg_stress is None:
        avg_stress = _find(item, "averageStressLevel", "avgStressLevel", "overallStressLevel")

    max_stress = _first(stress, "maxLevel")
    if max_stress is None:
        max_stress = _find(item, "maxStressLevel")

    stress_rest_pct = _pct_from_ratio(_first(stress, "restProportion"))
    stress_high_pct = _pct_from_ratio(_first(stress, "highStressProportion"))

    bb_high = _first(body_battery, "maxValue")
    if bb_high is None:
        bb_high = _find(item, "bodyBatteryHighestValue", "bodyBatteryHigh")

    bb_low = _first(body_battery, "minValue")
    if bb_low is None:
        bb_low = _find(item, "bodyBatteryLowestValue", "bodyBatteryLow")

    bb_latest = _first(body_battery, "latestValue")
    if bb_latest is None:
        candidate = _find(item, "bodyBatteryMostRecentValue", "bodyBattery")
        if not isinstance(candidate, dict):
            bb_latest = candidate

    bb_charged = _first(body_battery, "chargedValue")
    if bb_charged is None:
        bb_charged = _find(item, "bodyBatteryChargedValue", "charged")

    bb_drained = _first(body_battery, "drainedValue")
    if bb_drained is None:
        bb_drained = _find(item, "bodyBatteryDrainedValue", "drained")

    active_kcal = _first(calories, "burnedActive")
    if active_kcal is None:
        active_kcal = _find(item, "activeKilocalories", "activeCalories")

    total_kcal = _first(calories, "burnedTotal")
    if total_kcal is None:
        total_kcal = _find(item, "totalKilocalories", "totalCalories")

    moderate_min = _first(intensity_minutes, "moderate")
    if moderate_min is None:
        moderate_min = _find(item, "moderateIntensityMinutes")

    vigorous_min = _first(intensity_minutes, "vigorous")
    if vigorous_min is None:
        vigorous_min = _find(item, "vigorousIntensityMinutes")

    respiration_avg = _first(respiration, "avgValue")
    if respiration_avg is None:
        respiration_avg = _find(item, "avgWakingRespirationValue")

    spo2_avg = _first(pulse_ox, "averageSpo2", "avgSpo2", "avgValue")
    if spo2_avg is None:
        spo2_avg = _find(item, "averageSpo2")

    # 优先读取 hrvSummary 字段，防止 hrvReadings[0].hrvValue 覆盖整夜均值
    hrv_ms = _first(hrv_summary, "lastNightAvg", "weeklyAvg")
    if hrv_ms is None:
        hrv_ms = _first(item, "lastNightAvg", "weeklyAvg", "hrvValue")
    if hrv_ms is None:
        hrv_ms = _find(item, "lastNightAvg", "weeklyAvg", "hrvValue")

    hrv_status_raw = _first(hrv_summary, "status", "hrvStatus")
    if hrv_status_raw is None:
        hrv_status_raw = _first(item, "hrvStatus", "status")
    if hrv_status_raw is None:
        hrv_status_raw = _find(item, "hrvStatus", "status")
    hrv_status = hrv_status_raw if isinstance(hrv_status_raw, str) else None

    return DailySummary(
        date=day,
        steps=_int(steps_raw),
        steps_goal=_int(steps_goal),
        floors_ascended=_int(floors_raw),
        resting_hr=_int(resting_hr),
        hr_min=_int(hr_min),
        hr_max=_int(hr_max),
        avg_stress=_int(avg_stress),
        max_stress=_int(max_stress),
        stress_rest_pct=stress_rest_pct,
        stress_high_pct=stress_high_pct,
        body_battery_high=_int(bb_high),
        body_battery_low=_int(bb_low),
        body_battery_latest=_int(bb_latest),
        body_battery_charged=_int(bb_charged),
        body_battery_drained=_int(bb_drained),
        distance_km=meters_to_km(distance),
        active_kcal=_num(active_kcal),
        total_kcal=_num(total_kcal),
        moderate_intensity_min=_int(moderate_min),
        vigorous_intensity_min=_int(vigorous_min),
        respiration_avg=_num(respiration_avg),
        spo2_avg=_num(spo2_avg),
        hrv_ms=_num(hrv_ms),
        hrv_status=hrv_status,
    )


def normalize_sleep(
    raw: Any,
    fallback_date: str | None = None,
    *,
    timezone_name: str = DEFAULT_TIMEZONE,
) -> SleepSummary:
    item = _unwrap_single(raw)
    dto = item.get("dailySleepDTO") if isinstance(item, dict) and isinstance(item.get("dailySleepDTO"), dict) else item
    score = _first(dto, "overallScore", "sleepScore", "score")
    if isinstance(score, dict):
        score = score.get("value")
    scores = _first(dto, "sleepScores") or _find(dto, "sleepScores")
    if not isinstance(scores, dict):
        scores = {}
    if score is None:
        overall = scores.get("overall")
        score = overall.get("value") if isinstance(overall, dict) else overall
    if score is None:
        score = _find(dto, "overallScore", "sleepScore", "score")
        if isinstance(score, dict):
            score = score.get("value")

    deep_pct_raw = scores.get("deepPercentage")
    deep_pct = deep_pct_raw.get("value") if isinstance(deep_pct_raw, dict) else deep_pct_raw
    rem_pct_raw = scores.get("remPercentage")
    rem_pct = rem_pct_raw.get("value") if isinstance(rem_pct_raw, dict) else rem_pct_raw

    # 显式区分 GMT 与 Local 字段，防止仅存在 Local 时被误当成 UTC 再叠加偏移
    start_gmt = _first(dto, "sleepStartTimestampGMT") or _find(dto, "sleepStartTimestampGMT")
    start_local = _first(dto, "sleepStartTimestampLocal") or _find(dto, "sleepStartTimestampLocal")
    start_iso = (
        to_local_iso(start_gmt, timezone_name, assume_utc=True)
        if start_gmt is not None
        else to_local_iso(start_local, timezone_name, assume_utc=False)
    )

    end_gmt = _first(dto, "sleepEndTimestampGMT") or _find(dto, "sleepEndTimestampGMT")
    end_local = _first(dto, "sleepEndTimestampLocal") or _find(dto, "sleepEndTimestampLocal")
    end_iso = (
        to_local_iso(end_gmt, timezone_name, assume_utc=True)
        if end_gmt is not None
        else to_local_iso(end_local, timezone_name, assume_utc=False)
    )

    def _sleep_sec(*keys: str) -> Any:
        val = _first(dto, *keys)
        return val if val is not None else _find(dto, *keys)

    sleep_need = _section(dto, "sleepNeed")
    next_sleep_need = _section(dto, "nextSleepNeed")

    return SleepSummary(
        date=_date_of(dto, fallback_date) or "",
        duration_min=seconds_to_min(_sleep_sec("sleepTimeSeconds", "durationInSeconds")),
        deep_min=seconds_to_min(_sleep_sec("deepSleepSeconds")),
        light_min=seconds_to_min(_sleep_sec("lightSleepSeconds")),
        rem_min=seconds_to_min(_sleep_sec("remSleepSeconds")),
        awake_min=seconds_to_min(_sleep_sec("awakeSleepSeconds")),
        deep_pct=_int(deep_pct),
        rem_pct=_int(rem_pct),
        awake_count=_int(_first(dto, "awakeCount")),
        score=_int(score),
        avg_hr=_num(_first(dto, "avgHeartRate")),
        avg_stress=_num(_first(dto, "avgSleepStress")),
        avg_respiration=_num(_first(dto, "averageRespirationValue")),
        sleep_need_min=_int(_first(sleep_need, "actual")),
        next_sleep_need_min=_int(_first(next_sleep_need, "actual")),
        start_time=start_iso,
        end_time=end_iso,
    )


def _activity_type(raw: Any) -> str | None:
    value = _first(raw, "activityType", "activityTypeDTO", "typeKey")
    if value is None:
        value = _find(raw, "activityType", "activityTypeDTO", "typeKey")
    if isinstance(value, dict):
        value = value.get("typeKey") or value.get("typeId")
    if isinstance(value, str):
        return value
    return None


def normalize_workout(raw: Any, *, timezone_name: str = DEFAULT_TIMEZONE) -> WorkoutSummary:
    activity_id = _first(raw, "activityId", "activity_id", "id")
    if activity_id is None:
        activity_id = _find(raw, "activityId", "activity_id", "id")
    start_gmt = _first(raw, "startTimeGMT", "beginTimestamp")
    if start_gmt is None:
        start_gmt = _find(raw, "startTimeGMT", "beginTimestamp")
    start_local = _first(raw, "startTimeLocal")
    if start_local is None:
        start_local = _find(raw, "startTimeLocal")
    start = (
        to_local_iso(start_gmt, timezone_name, assume_utc=True)
        if start_gmt is not None
        else to_local_iso(start_local, timezone_name, assume_utc=False)
    )
    duration = _first(raw, "duration", "elapsedDuration", "movingDuration")
    if duration is None:
        duration = _find(raw, "duration", "elapsedDuration", "movingDuration")
    distance = _first(raw, "distance")
    if distance is None:
        distance = _find(raw, "distance")
    name = _first(raw, "activityName", "name")
    if name is None:
        name = _find(raw, "activityName", "name")
    avg_hr = _first(raw, "averageHR", "avgHr", "averageHeartRate")
    if avg_hr is None:
        avg_hr = _find(raw, "averageHR", "avgHr", "averageHeartRate")
    max_hr = _first(raw, "maxHR", "maxHeartRate")
    if max_hr is None:
        max_hr = _find(raw, "maxHR", "maxHeartRate")
    calories = _first(raw, "calories")
    if calories is None:
        calories = _find(raw, "calories")
    training_effect = _first(raw, "aerobicTrainingEffect", "trainingEffect")
    if training_effect is None:
        training_effect = _find(raw, "aerobicTrainingEffect", "trainingEffect")
    return WorkoutSummary(
        activity_id=str(activity_id) if activity_id is not None else "",
        name=name if isinstance(name, str) else None,
        activity_type=_activity_type(raw),
        start_time=start,
        duration_min=seconds_to_min(duration),
        distance_km=meters_to_km(distance),
        avg_pace=pace_min_per_km(duration, distance),
        avg_hr=_int(avg_hr),
        max_hr=_int(max_hr),
        calories=_num(calories),
        training_effect=_num(training_effect),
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
    timezone_name: str = DEFAULT_TIMEZONE,
) -> HealthOverview:
    daily_map = index_by_date(dailies, normalize_daily)
    sleep_map = index_by_date(sleeps, lambda row: normalize_sleep(row, timezone_name=timezone_name))
    hrv_map = index_by_date(hrvs, lambda row: normalize_daily(row))
    dates = sorted(set(daily_map) | set(sleep_map) | set(hrv_map))
    bundles: list[DayBundle] = []
    for day in dates:
        daily = daily_map.get(day) or DailySummary(date=day)
        hrv_item = hrv_map.get(day)
        if hrv_item is not None:
            if daily.hrv_ms is None:
                daily.hrv_ms = hrv_item.hrv_ms
            if daily.hrv_status is None:
                daily.hrv_status = hrv_item.hrv_status
        sleep_item = sleep_map.get(day)
        daily_valid = has_daily_metrics(daily)
        sleep_valid = has_sleep_metrics(sleep_item)
        # 丢弃既无日间指标也无睡眠指标的空壳幽灵日期
        if not daily_valid and not sleep_valid:
            continue
        bundles.append(
            DayBundle(
                date=day,
                daily=daily if daily_valid else None,
                sleep=sleep_item if sleep_valid else None,
            )
        )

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
    warnings: list[str] | None = None,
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
        warnings=list(warnings or []),
    )


def dump_model(model: Any) -> Any:
    if hasattr(model, "compact"):
        return compact_payload(model.compact())
    if isinstance(model, list):
        return [dump_model(item) for item in model]
    return compact_payload(model)
