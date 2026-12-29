"""Optional in-memory FIT summary parsing.

Requires the `fit` extra (`fitparse`). Downloads stay in memory: this module
never writes a FIT or ZIP file.
"""

from __future__ import annotations

import io
import zipfile
from typing import Any

from garmin_mcp.models import FitSummary
from garmin_mcp.normalizer import meters_to_km, pace_min_per_km, seconds_to_min
from garmin_mcp.providers.base import GarminProviderError

_MISSING_FIT = (
    "FIT parsing requires the optional package fitparse. "
    "Install it with: pip install 'garmin-connect-mcp[fit]'"
)


def _load_fitparse() -> Any:
    try:
        from fitparse import FitFile
    except ImportError as exc:
        raise GarminProviderError(_MISSING_FIT, code="missing_dependency") from exc
    return FitFile


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or isinstance(value, str):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None:
        return None
    return int(round(number))


def fit_bytes_from_download(payload: bytes) -> bytes:
    """Return the FIT member from a ZIP download, or the raw FIT bytes.

    The official endpoint returns a ZIP. Nothing is written to disk.
    """
    if not payload:
        raise GarminProviderError("Activity download was empty.", code="upstream_error")
    if payload[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                names = [
                    name
                    for name in archive.namelist()
                    if name.lower().endswith(".fit") and not name.endswith("/")
                ]
                if not names:
                    raise GarminProviderError(
                        "Activity download ZIP did not contain a FIT file.",
                        code="fit_empty",
                    )
                return archive.read(names[0])
        except GarminProviderError:
            raise
        except zipfile.BadZipFile as exc:
            raise GarminProviderError(
                "Activity download was not a valid ZIP archive.",
                code="upstream_error",
            ) from exc
    if len(payload) >= 12 and payload[8:12] == b".FIT":
        return payload
    raise GarminProviderError(
        "Activity download was neither a ZIP nor a FIT file.",
        code="upstream_error",
    )


def _sport_name(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"none", "invalid"}:
        return None
    return text


def _summary_from_session(values: dict[str, Any]) -> FitSummary:
    duration_sec = _num(values.get("total_timer_time"))
    if duration_sec is None:
        duration_sec = _num(values.get("total_elapsed_time"))
    distance_m = _num(values.get("total_distance"))
    effect = _num(values.get("total_training_effect"))
    return FitSummary(
        sport=_sport_name(values.get("sport")),
        duration_min=seconds_to_min(duration_sec) if duration_sec is not None else None,
        distance_km=meters_to_km(distance_m) if distance_m is not None else None,
        avg_hr=_int(values.get("avg_heart_rate")),
        max_hr=_int(values.get("max_heart_rate")),
        training_effect=round(effect, 1) if effect is not None else None,
    )


def parse_fit_summary(payload: bytes) -> dict[str, Any]:
    """Parse sport, duration, distance, heart rate, and training effect only."""
    fit_bytes = fit_bytes_from_download(payload)
    fit_file_cls = _load_fitparse()
    try:
        fit = fit_file_cls(io.BytesIO(fit_bytes))
        sessions = list(fit.get_messages("session"))
    except Exception as exc:
        raise GarminProviderError(
            "Could not read the activity FIT summary.",
            code="fit_parse_error",
        ) from exc
    if not sessions:
        raise GarminProviderError("FIT file has no session summary.", code="fit_empty")
    values = sessions[0].get_values()
    if not isinstance(values, dict):
        raise GarminProviderError("FIT session summary was empty.", code="fit_empty")
    return _summary_from_session(values).compact()


def apply_fit_to_workout(workout: dict[str, Any], fit: dict[str, Any]) -> dict[str, Any]:
    """Fill empty workout fields from a FIT summary. Existing JSON values stay."""
    if not isinstance(workout, dict) or not isinstance(fit, dict) or "error" in fit:
        return workout
    mapping = {
        "sport": "activity_type",
        "duration_min": "duration_min",
        "distance_km": "distance_km",
        "avg_hr": "avg_hr",
        "max_hr": "max_hr",
        "training_effect": "training_effect",
    }
    for source, dest in mapping.items():
        if workout.get(dest) is None and fit.get(source) is not None:
            workout[dest] = fit[source]
    duration = workout.get("duration_min")
    distance = workout.get("distance_km")
    if workout.get("avg_pace") is None and isinstance(duration, (int, float)) and isinstance(distance, (int, float)):
        pace = pace_min_per_km(float(duration) * 60.0, float(distance) * 1000.0)
        if pace:
            workout["avg_pace"] = pace
    return workout
