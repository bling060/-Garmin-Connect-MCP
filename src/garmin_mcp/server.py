"""FastMCP 只读健康数据服务：提供 6 个意图驱动工具、并发拉取、单日缓存与 404 容错降级。"""

from __future__ import annotations

import asyncio
import atexit
import hmac
import inspect
import logging
import sys
import time
from collections import deque
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastmcp import FastMCP

from garmin_mcp import __version__
from garmin_mcp.cache import SqliteCache
from garmin_mcp.config import ACCOUNT_CN, ACCOUNT_GLOBAL, Settings, load_goal_profile, load_settings
from garmin_mcp.fit import apply_fit_to_workout, parse_fit_summary
from garmin_mcp.models import AccountStatus, DayBundle, GoalProfile, WorkoutSummary
from garmin_mcp.normalizer import (
    as_record_list,
    build_overview,
    compact_payload,
    compare_period_summaries,
    dump_model,
    extract_date_from_raw,
    normalize_daily,
    normalize_sleep,
    normalize_workout,
    sanitize_raw_payload,
    summarize_period,
)
from garmin_mcp.providers.base import GarminProvider, GarminProviderError
from garmin_mcp.providers.china_api import ChinaGarminProvider
from garmin_mcp.providers.personal_api import GlobalPersonalApiProvider
from garmin_mcp.training import compute_readiness, training_review_for_period

# 日志输出到 stderr，绝不干扰 stdio MCP 协议流，且严禁记录凭证
logger = logging.getLogger("garmin_mcp")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.WARNING)

mcp = FastMCP("garmin-connect-mcp")

_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}


def _parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise GarminProviderError(
            f"{field} must be YYYY-MM-DD.",
            code="invalid_argument",
        ) from exc


def _today(tz_name: str) -> date:
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("Asia/Hong_Kong")
    return datetime.now(tz).date()


def _date_list(start: date, end: date) -> list[str]:
    days: list[str] = []
    cursor = start
    while cursor <= end:
        days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return days


def _merge_date_ranges(missing_days: list[str]) -> list[tuple[str, str]]:
    """将有序缺失日期列表合并为最少的连续闭区间，降低上游请求次数。"""
    if not missing_days:
        return []
    ordered = sorted(date.fromisoformat(d) for d in set(missing_days))
    ranges: list[tuple[str, str]] = []
    seg_start = ordered[0]
    seg_end = ordered[0]
    for cur in ordered[1:]:
        if cur == seg_end + timedelta(days=1):
            seg_end = cur
        else:
            ranges.append((seg_start.isoformat(), seg_end.isoformat()))
            seg_start = seg_end = cur
    ranges.append((seg_start.isoformat(), seg_end.isoformat()))
    return ranges


def _supports_start_offset(provider: GarminProvider) -> bool:
    try:
        sig = inspect.signature(provider.search_activities)
    except (TypeError, ValueError):
        return False
    return "start" in sig.parameters


class GarminService:
    def __init__(
        self,
        settings: Settings,
        *,
        providers: dict[str, GarminProvider] | None = None,
        cache: SqliteCache | None = None,
    ) -> None:
        self.settings = settings
        self.cache = cache or SqliteCache(
            settings.cache_db,
            ttl_seconds=settings.cache_ttl_seconds,
            recent_days=settings.cache_recent_days,
            recent_ttl_seconds=settings.cache_recent_ttl_seconds,
            timezone=settings.timezone,
        )
        self._providers = providers if providers is not None else self._build_providers()

    def _build_providers(self) -> dict[str, GarminProvider]:
        providers: dict[str, GarminProvider] = {}
        if self.settings.personal_api_key:
            providers[ACCOUNT_GLOBAL] = GlobalPersonalApiProvider(
                self.settings.personal_api_key,
                base_url=self.settings.personal_api_base_url,
                account=ACCOUNT_GLOBAL,
            )
        if self.settings.cn_personal_api_key:
            providers[ACCOUNT_CN] = GlobalPersonalApiProvider(
                self.settings.cn_personal_api_key,
                region="cn",
                account=ACCOUNT_CN,
            )
        else:
            providers[ACCOUNT_CN] = ChinaGarminProvider(
                self.settings.cn_email,
                self.settings.cn_password,
                self.settings.cn_token_path,
            )
        return providers

    def _cn_is_usable(self) -> bool:
        return bool(
            self.settings.cn_personal_api_key
            or self.settings.cn_token_path.is_file()
            or (self.settings.cn_email and self.settings.cn_password)
        )

    def provider_for(self, account: str | None) -> tuple[str, GarminProvider]:
        try:
            name = self.settings.resolve_account(account)
        except ValueError as exc:
            raise GarminProviderError(str(exc), code="invalid_argument") from exc
        provider = self._providers.get(name)
        if provider is None:
            # 当未显式指定账号且默认 global 未配置时，若 cn 可用则平滑回退
            if account is None and name == ACCOUNT_GLOBAL:
                cn = self._providers.get(ACCOUNT_CN)
                if cn is not None and self._cn_is_usable():
                    return ACCOUNT_CN, cn
            raise GarminProviderError(
                f"Account '{name}' is not configured.",
                code="not_configured",
                account=name,
            )
        return name, provider

    async def aclose(self) -> None:
        """优雅释放 HTTP 客户端与 SQLite 连接。"""
        for provider in self._providers.values():
            try:
                await provider.aclose()
            except Exception:  # noqa: BLE001
                logger.warning("Failed to close provider %s cleanly.", getattr(provider, "account", "unknown"))
        try:
            self.cache.close()
        except Exception:  # noqa: BLE001
            logger.warning("Failed to close SQLite cache cleanly.")

    async def _cached(
        self,
        account: str,
        key: str,
        end_date: str | None,
        loader,
        *,
        refresh: bool = False,
        allow_not_found: bool = False,
        label: str | None = None,
    ) -> tuple[Any, str | None]:
        if not refresh:
            hit = self.cache.get(account, key)
            if hit is not None:
                return hit, None
        try:
            value = await loader()
        except GarminProviderError as exc:
            if allow_not_found and exc.code == "not_found":
                return None, f"{label or key}: no data available (404)"
            raise
        self.cache.set(account, key, value, end_date=end_date)
        return value, None

    async def _fetch_daily_range(
        self,
        account: str,
        namespace: str,
        start: date,
        end: date,
        fetcher,
        *,
        refresh: bool = False,
        allow_not_found: bool = False,
    ) -> tuple[list[Any], list[str]]:
        """按单日粒度读写缓存，将缺失日期合并成最小连续子区间并发回源拉取。"""
        days = _date_list(start, end)
        cached_map: dict[str, Any] = {} if refresh else self.cache.get_days(account, namespace, days)
        missing = [day for day in days if day not in cached_map]
        warnings: list[str] = []

        if missing:
            segments = _merge_date_ranges(missing)

            async def _load_segment(seg_s: str, seg_e: str) -> tuple[str, str, Any, str | None]:
                try:
                    raw = await fetcher(seg_s, seg_e)
                    return seg_s, seg_e, raw, None
                except GarminProviderError as exc:
                    if allow_not_found and exc.code == "not_found":
                        return seg_s, seg_e, None, f"{namespace}: no data for {seg_s}..{seg_e} (404)"
                    raise

            results = await asyncio.gather(*(_load_segment(seg_s, seg_e) for seg_s, seg_e in segments))
            fetched_by_day: dict[str, Any] = {}
            unindexed_rows: list[Any] = []
            for _seg_s, _seg_e, raw, warning in results:
                if warning:
                    warnings.append(warning)
                    continue
                for row in as_record_list(raw):
                    row_day = extract_date_from_raw(row)
                    if row_day:
                        fetched_by_day[row_day] = row
                    else:
                        unindexed_rows.append(row)
            if fetched_by_day:
                self.cache.set_days(account, namespace, fetched_by_day)
                cached_map.update(fetched_by_day)
            if unindexed_rows:
                ordered = [cached_map[d] for d in days if d in cached_map]
                return ordered + unindexed_rows, warnings

        ordered_rows = [cached_map[d] for d in days if d in cached_map]
        return ordered_rows, warnings

    def _resolve_date_range(
        self,
        *,
        days: int,
        start_date: str | None,
        end_date: str | None,
        max_days: int,
    ) -> tuple[date, date]:
        today = _today(self.settings.timezone)
        clamped_days = max(1, min(int(days), max_days))
        if start_date and end_date:
            start = _parse_date(start_date, "start_date")
            end = _parse_date(end_date, "end_date")
        elif start_date:
            start = _parse_date(start_date, "start_date")
            end = min(today, start + timedelta(days=clamped_days - 1))
        elif end_date:
            end = _parse_date(end_date, "end_date")
            start = end - timedelta(days=clamped_days - 1)
        else:
            end = today
            start = end - timedelta(days=clamped_days - 1)
        if start > end:
            raise GarminProviderError("start_date must be on or before end_date.", code="invalid_argument")
        if (end - start).days + 1 > max_days:
            raise GarminProviderError(f"Date range cannot exceed {max_days} days.", code="invalid_argument")
        return start, end

    async def _fetch_workouts_range(
        self,
        account: str,
        provider: GarminProvider,
        start_s: str,
        end_s: str,
        activity_type: str | None = None,
        *,
        limit: int = 50,
        refresh: bool = False,
    ) -> tuple[list[WorkoutSummary], bool]:
        """拉取指定区间的训练列表，支持自动翻页、缓存与截断检测。"""
        limit = max(1, min(int(limit), 200))
        key = f"workouts:{start_s}:{end_s}:{activity_type or ''}:{limit}"
        # 兼容默认 limit=50 的旧缓存 Key
        legacy_key = f"workouts:{start_s}:{end_s}:{activity_type or ''}"
        if not refresh:
            cached = self.cache.get(account, key)
            if cached is None and limit == 50:
                cached = self.cache.get(account, legacy_key)
            if isinstance(cached, dict) and isinstance(cached.get("rows"), list):
                workouts = [normalize_workout(row, timezone_name=self.settings.timezone) for row in cached["rows"]]
                return workouts, bool(cached.get("truncated", False))
            if isinstance(cached, list):
                workouts = [normalize_workout(row, timezone_name=self.settings.timezone) for row in cached]
                return workouts, len(workouts) >= limit

        supports_offset = _supports_start_offset(provider)
        collected: list[Any] = []
        offset = 0
        truncated = False

        while len(collected) < limit:
            page_size = min(50, limit - len(collected))
            if offset == 0:
                raw = await provider.search_activities(start_s, end_s, activity_type, limit=page_size)
            elif supports_offset:
                raw = await provider.search_activities(start_s, end_s, activity_type, limit=page_size, start=offset)  # type: ignore[call-arg]
            else:
                truncated = True
                break
            rows = raw if isinstance(raw, list) else (raw.get("activities") if isinstance(raw, dict) else [])
            if not isinstance(rows, list) or not rows:
                break
            collected.extend(rows)
            if len(rows) < page_size:
                break
            offset += len(rows)
            if len(collected) >= limit:
                truncated = True
                break
            if not supports_offset:
                truncated = True
                break

        collected = collected[:limit]
        self.cache.set(account, key, {"rows": collected, "truncated": truncated}, end_date=end_s)
        workouts = [normalize_workout(row, timezone_name=self.settings.timezone) for row in collected]
        return workouts, truncated

    async def _recent_workouts_for_readiness(
        self,
        account: str,
        provider: GarminProvider,
        end: date,
        *,
        refresh: bool = False,
    ) -> list[WorkoutSummary]:
        """获取近 3 天训练记录供 readiness 48h 负荷评估，优先命中缓存并容错降级。"""
        start_3d = (end - timedelta(days=2)).isoformat()
        end_s = end.isoformat()
        if not refresh:
            for window in (3, 7, 14):
                w_start = (end - timedelta(days=window - 1)).isoformat()
                for candidate_key in (f"workouts:{w_start}:{end_s}::50", f"workouts:{w_start}:{end_s}:"):
                    cached = self.cache.get(account, candidate_key)
                    rows = (
                        cached["rows"]
                        if isinstance(cached, dict) and isinstance(cached.get("rows"), list)
                        else (cached if isinstance(cached, list) else None)
                    )
                    if rows is not None:
                        return [normalize_workout(row, timezone_name=self.settings.timezone) for row in rows]
        try:
            workouts, _ = await self._fetch_workouts_range(
                account,
                provider,
                start_3d,
                end_s,
                None,
                limit=20,
                refresh=refresh,
            )
            return workouts
        except Exception:  # noqa: BLE001 - 近期活动查询失败不影响健康概览主流程
            logger.warning("Failed to fetch recent 48h workouts for readiness calculation.", exc_info=True)
            return []

    async def health_overview(
        self,
        days: int = 7,
        account: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        start, end = self._resolve_date_range(days=days, start_date=start_date, end_date=end_date, max_days=90)
        start_s, end_s = start.isoformat(), end.isoformat()
        span_days = (end - start).days + 1
        name, provider = self.provider_for(account)

        # 将请求窗口与 14 天基线前段放入同一轮并发拉取，兼顾单轮延迟与缓存复用
        baseline_start = min(start, end - timedelta(days=13))
        need_prior = baseline_start < start
        prior_end = start - timedelta(days=1)

        async def _empty_range() -> tuple[list[Any], list[str]]:
            return [], []

        async def _safe_prior(namespace: str, fetcher) -> tuple[list[Any], list[str]]:
            try:
                # 基线历史前段优先复用单日缓存，且异常时优雅降级不阻断主查询
                return await self._fetch_daily_range(
                    name,
                    namespace,
                    baseline_start,
                    prior_end,
                    fetcher,
                    refresh=False,
                    allow_not_found=True,
                )
            except Exception:  # noqa: BLE001
                logger.warning("Failed to fetch prior baseline %s for %s..%s.", namespace, baseline_start, prior_end)
                return [], []

        (
            (req_dailies, w_daily),
            (req_sleeps, w_sleep),
            (req_hrvs, w_hrv),
            (prior_dailies, _),
            (prior_sleeps, _),
            (prior_hrvs, _),
            recent_workouts,
        ) = await asyncio.gather(
            self._fetch_daily_range(
                name,
                "daily",
                start,
                end,
                provider.get_daily_summaries,
                refresh=refresh,
                allow_not_found=False,
            ),
            self._fetch_daily_range(
                name,
                "sleep",
                start,
                end,
                provider.get_sleep_summaries,
                refresh=refresh,
                allow_not_found=True,
            ),
            self._fetch_daily_range(
                name,
                "hrv",
                start,
                end,
                provider.get_hrv_summaries,
                refresh=refresh,
                allow_not_found=True,
            ),
            _safe_prior("daily", provider.get_daily_summaries) if need_prior else _empty_range(),
            _safe_prior("sleep", provider.get_sleep_summaries) if need_prior else _empty_range(),
            _safe_prior("hrv", provider.get_hrv_summaries) if need_prior else _empty_range(),
            self._recent_workouts_for_readiness(name, provider, end, refresh=refresh),
        )

        overview = build_overview(
            account=name,
            days=span_days,
            start_date=start_s,
            end_date=end_s,
            dailies=req_dailies,
            sleeps=req_sleeps,
            hrvs=req_hrvs,
            timezone_name=self.settings.timezone,
        )

        if need_prior:
            prior_overview = build_overview(
                account=name,
                days=(prior_end - baseline_start).days + 1,
                start_date=baseline_start.isoformat(),
                end_date=prior_end.isoformat(),
                dailies=prior_dailies,
                sleeps=prior_sleeps,
                hrvs=prior_hrvs,
                timezone_name=self.settings.timezone,
            )
            by_date = {bundle.date: bundle for bundle in prior_overview.daily}
            for bundle in overview.daily:
                by_date[bundle.date] = bundle
            history_14d = [by_date[d] for d in sorted(by_date)]
        else:
            history_14d = list(overview.daily)

        today_bundle: DayBundle | None = None
        for candidate in reversed(overview.daily):
            has_daily = candidate.daily is not None and any(
                v is not None
                for v in (
                    candidate.daily.resting_hr,
                    candidate.daily.hrv_ms,
                    candidate.daily.avg_stress,
                    candidate.daily.body_battery_high,
                    candidate.daily.body_battery_latest,
                )
            )
            has_sleep = candidate.sleep is not None and candidate.sleep.duration_min is not None
            if has_daily or has_sleep:
                today_bundle = candidate
                break

        overview.readiness = compute_readiness(today_bundle, history_14d, recent_workouts)
        overview.profile = load_goal_profile(self.settings.profile_path)
        overview.warnings = [*w_daily, *w_sleep, *w_hrv]
        return dump_model(overview)

    async def daily_detail(
        self,
        day: str,
        account: str | None = None,
        include_raw: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        _parse_date(day, "date")
        name, provider = self.provider_for(account)

        # 6 路并发拉取；非核心子接口遇到 404 时降级为空并附加 warnings
        (
            (daily_raw, w_daily),
            (sleep_raw, w_sleep),
            (hrv_raw, w_hrv),
            (stress_raw, w_stress),
            (bb_raw, w_bb),
            (hr_raw, w_hr),
        ) = await asyncio.gather(
            self._cached(
                name,
                f"day:daily:{day}",
                day,
                lambda: provider.get_daily_summaries(day, day),
                refresh=refresh,
                allow_not_found=False,
                label="daily",
            ),
            self._cached(
                name,
                f"sleep:{day}",
                day,
                lambda: provider.get_sleep(day),
                refresh=refresh,
                allow_not_found=True,
                label="sleep",
            ),
            self._cached(
                name,
                f"hrvday:{day}",
                day,
                lambda: provider.get_hrv(day),
                refresh=refresh,
                allow_not_found=True,
                label="hrv",
            ),
            self._cached(
                name,
                f"stress:{day}",
                day,
                lambda: provider.get_stress(day, day),
                refresh=refresh,
                allow_not_found=True,
                label="stress",
            ),
            self._cached(
                name,
                f"bb:{day}",
                day,
                lambda: provider.get_body_battery(day, day),
                refresh=refresh,
                allow_not_found=True,
                label="body_battery",
            ),
            self._cached(
                name,
                f"hr:{day}",
                day,
                lambda: provider.get_heart_rate(day),
                refresh=refresh,
                allow_not_found=True,
                label="heart_rate",
            ),
        )

        daily = normalize_daily(daily_raw, day)

        if hrv_raw is not None:
            hrv_daily = normalize_daily(hrv_raw, day)
            if daily.hrv_ms is None:
                daily.hrv_ms = hrv_daily.hrv_ms
            if daily.hrv_status is None:
                daily.hrv_status = hrv_daily.hrv_status

        if stress_raw is not None:
            stress_daily = normalize_daily(stress_raw, day)
            if daily.avg_stress is None:
                daily.avg_stress = stress_daily.avg_stress
            if daily.max_stress is None:
                daily.max_stress = stress_daily.max_stress

        # 逐字段用 is None 判断回填，防止合法 0 值（如 body_battery_charged=0）被错误覆盖
        if bb_raw is not None:
            bb = normalize_daily(bb_raw, day)
            if daily.body_battery_high is None:
                daily.body_battery_high = bb.body_battery_high
            if daily.body_battery_low is None:
                daily.body_battery_low = bb.body_battery_low
            if daily.body_battery_latest is None:
                daily.body_battery_latest = bb.body_battery_latest
            if daily.body_battery_charged is None:
                daily.body_battery_charged = bb.body_battery_charged
            if daily.body_battery_drained is None:
                daily.body_battery_drained = bb.body_battery_drained

        resting_hr_from_hr = normalize_daily(hr_raw, day).resting_hr if hr_raw is not None else None
        if daily.resting_hr is None and resting_hr_from_hr is not None:
            daily.resting_hr = resting_hr_from_hr

        sleep = normalize_sleep(sleep_raw, day, timezone_name=self.settings.timezone)
        warnings = [w for w in (w_daily, w_sleep, w_hrv, w_stress, w_bb, w_hr) if w]

        result: dict[str, Any] = {
            "account": name,
            "date": day,
            "daily": dump_model(daily),
            "sleep": dump_model(sleep),
            "resting_hr_from_hr": resting_hr_from_hr,
        }
        if warnings:
            result["warnings"] = warnings
        if include_raw:
            result["raw"] = sanitize_raw_payload(
                {
                    "daily": daily_raw,
                    "sleep": sleep_raw,
                    "hrv": hrv_raw,
                    "stress": stress_raw,
                    "body_battery": bb_raw,
                    "heart_rate": hr_raw,
                }
            )
        return compact_payload(result)

    async def list_workouts(
        self,
        days: int = 14,
        activity_type: str | None = None,
        account: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 50,
        refresh: bool = False,
    ) -> dict[str, Any]:
        start, end = self._resolve_date_range(days=days, start_date=start_date, end_date=end_date, max_days=180)
        start_s, end_s = start.isoformat(), end.isoformat()
        name, provider = self.provider_for(account)
        workouts, truncated = await self._fetch_workouts_range(
            name,
            provider,
            start_s,
            end_s,
            activity_type,
            limit=limit,
            refresh=refresh,
        )
        payload: dict[str, Any] = {
            "account": name,
            "start_date": start_s,
            "end_date": end_s,
            "count": len(workouts),
            "workouts": [dump_model(item) for item in workouts],
        }
        if truncated:
            payload["truncated"] = True
        return payload

    async def workout_detail(
        self,
        activity_id: str,
        account: str | None = None,
        include_splits: bool = True,
        include_fit: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        if not str(activity_id).strip():
            raise GarminProviderError("activity_id is required.", code="invalid_argument")
        aid = str(activity_id).strip()
        name, provider = self.provider_for(account)
        raw, _ = await self._cached(
            name,
            f"activity:{aid}",
            None,
            lambda: provider.get_activity(aid),
            refresh=refresh,
        )
        workout = normalize_workout(raw, timezone_name=self.settings.timezone)
        start_day = (workout.start_time or "")[:10] or None
        if start_day:
            self.cache.set(name, f"activity:{aid}", raw, end_date=start_day)

        result: dict[str, Any] = {"account": name, "workout": dump_model(workout)}
        warnings: list[str] = []

        tasks: list[Any] = []
        if include_splits:
            tasks.append(
                self._cached(
                    name,
                    f"splits:{aid}",
                    start_day,
                    lambda: provider.get_activity_splits(aid),
                    refresh=refresh,
                    allow_not_found=True,
                    label="splits",
                )
            )
        if include_fit:
            tasks.append(self._fit_summary_safe(name, provider, aid, start_day, refresh=refresh))

        if tasks:
            done = await asyncio.gather(*tasks)
            idx = 0
            if include_splits:
                splits, w_splits = done[idx]
                idx += 1
                if w_splits:
                    warnings.append(w_splits)
                elif splits is not None:
                    result["splits"] = sanitize_raw_payload(splits)
            if include_fit:
                fit_res = done[idx]
                result["fit"] = fit_res
                if isinstance(fit_res, dict) and "error" not in fit_res:
                    apply_fit_to_workout(result["workout"], fit_res)

        if warnings:
            result["warnings"] = warnings
        return compact_payload(result)

    async def _fit_summary_safe(
        self,
        account: str,
        provider: GarminProvider,
        activity_id: str,
        end_date: str | None,
        *,
        refresh: bool = False,
    ) -> dict[str, Any]:
        try:
            return await self._fit_summary(account, provider, activity_id, end_date, refresh=refresh)
        except GarminProviderError as exc:
            return exc.as_dict()

    async def _fit_summary(
        self,
        account: str,
        provider: GarminProvider,
        activity_id: str,
        end_date: str | None,
        *,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """下载并在内存中解析 FIT 摘要后仅缓存紧凑字段。"""
        key = f"fit:{activity_id}"
        if not refresh:
            cached = self.cache.get(account, key)
            if isinstance(cached, dict):
                return cached
        payload = await provider.download_activity_file(activity_id)
        if not isinstance(payload, (bytes, bytearray)):
            raise GarminProviderError(
                "Activity download did not return file bytes.",
                code="upstream_error",
                account=account,
            )
        summary = parse_fit_summary(bytes(payload))
        self.cache.set(account, key, summary, end_date=end_date)
        return summary

    async def _period_bundle(
        self,
        name: str,
        provider: GarminProvider,
        start_s: str,
        end_s: str,
        *,
        refresh: bool = False,
    ):
        start = _parse_date(start_s, "start")
        end = _parse_date(end_s, "end")
        days = (end - start).days + 1
        (dailies, w_daily), (sleeps, w_sleep), (hrvs, w_hrv), (workouts, _truncated) = await asyncio.gather(
            self._fetch_daily_range(
                name,
                "daily",
                start,
                end,
                provider.get_daily_summaries,
                refresh=refresh,
                allow_not_found=False,
            ),
            self._fetch_daily_range(
                name,
                "sleep",
                start,
                end,
                provider.get_sleep_summaries,
                refresh=refresh,
                allow_not_found=True,
            ),
            self._fetch_daily_range(
                name,
                "hrv",
                start,
                end,
                provider.get_hrv_summaries,
                refresh=refresh,
                allow_not_found=True,
            ),
            self._fetch_workouts_range(name, provider, start_s, end_s, None, limit=100, refresh=refresh),
        )
        overview = build_overview(
            account=name,
            days=days,
            start_date=start_s,
            end_date=end_s,
            dailies=dailies,
            sleeps=sleeps,
            hrvs=hrvs,
            timezone_name=self.settings.timezone,
        )
        review = training_review_for_period(overview, workouts)
        warnings = [*w_daily, *w_sleep, *w_hrv]
        return summarize_period(overview, workouts), review, warnings

    async def compare(
        self,
        start_a: str,
        end_a: str,
        start_b: str,
        end_b: str,
        account: str | None = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        for label, value in (("start_a", start_a), ("end_a", end_a), ("start_b", start_b), ("end_b", end_b)):
            _parse_date(value, label)
        if start_a > end_a or start_b > end_b:
            raise GarminProviderError("Each period start must be on or before its end.", code="invalid_argument")
        name, provider = self.provider_for(account)
        (summary_a, training_a, w_a), (summary_b, training_b, w_b) = await asyncio.gather(
            self._period_bundle(name, provider, start_a, end_a, refresh=refresh),
            self._period_bundle(name, provider, start_b, end_b, refresh=refresh),
        )
        comparison = compare_period_summaries(
            account=name,
            start_a=start_a,
            end_a=end_a,
            start_b=start_b,
            end_b=end_b,
            summary_a=summary_a,
            summary_b=summary_b,
            training_a=training_a,
            training_b=training_b,
            warnings=[*w_a, *w_b],
        )
        return dump_model(comparison)

    async def accounts(self, *, probe: bool = False) -> dict[str, Any]:
        configs = self.settings.accounts()
        probe_results: dict[str, str] = {}
        if probe:
            targets = [item for item in configs if item.configured and item.name in self._providers]
            if targets:
                outcomes = await asyncio.gather(
                    *(self._providers[item.name].probe_auth() for item in targets),
                    return_exceptions=True,
                )
                for item, outcome in zip(targets, outcomes, strict=True):
                    probe_results[item.name] = outcome if isinstance(outcome, str) else "error"

        statuses: list[dict[str, Any]] = []
        for item in configs:
            if not item.configured:
                auth = "not_configured"
            elif probe and item.name in probe_results:
                auth = probe_results[item.name]
            else:
                auth = "configured"
            status = AccountStatus(
                account=item.name,
                provider_type=item.provider_type,
                configured=item.configured,
                default=item.name == self.settings.default_account,
                auth=auth,
                cache=self.cache.health(),
                detail=item.detail,
            )
            statuses.append(dump_model(status))
        return {
            "server_version": __version__,
            "default_account": self.settings.default_account,
            "accounts": statuses,
        }


_service: GarminService | None = None


def get_service() -> GarminService:
    global _service
    if _service is None:
        _service = GarminService(load_settings())
    return _service


def set_service(service: GarminService | None) -> None:
    global _service
    _service = service


def _shutdown_service() -> None:
    if _service is None:
        return
    try:
        _service.cache.close()
    except Exception:  # noqa: BLE001
        pass


atexit.register(_shutdown_service)


async def _safe(coro) -> dict[str, Any]:
    try:
        return await coro
    except GarminProviderError as exc:
        return exc.as_dict()
    except Exception:
        logger.exception("Unhandled error while reading Garmin data.")
        return {"error": "Unexpected server error while reading Garmin data.", "code": "internal_error"}


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
async def get_health_overview(
    days: int = 7,
    account: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """Compact multi-day health summary with 14-day baseline readiness, sleep need, resting HR, HRV, stress, Body Battery, steps."""
    return await _safe(get_service().health_overview(days, account, start_date, end_date, refresh))


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
async def get_daily_detail(
    date: str,
    account: str | None = None,
    include_raw: bool = False,
    refresh: bool = False,
) -> dict[str, Any]:
    """Single-day breakdown (sleep stages/need, respiration, intensity minutes, stress, Body Battery, HR, HRV). Set include_raw=true only when needed."""
    return await _safe(get_service().daily_detail(date, account, include_raw, refresh))


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
async def list_workouts(
    days: int = 14,
    activity_type: str | None = None,
    account: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 50,
    refresh: bool = False,
) -> dict[str, Any]:
    """Compact workout list: local time, type, duration, distance_km, pace, avg HR, calories. Supports custom date range, pagination up to limit=200, and refresh."""
    return await _safe(get_service().list_workouts(days, activity_type, account, start_date, end_date, limit, refresh))


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
async def get_workout_detail(
    activity_id: str,
    account: str | None = None,
    include_splits: bool = True,
    include_fit: bool = False,
    refresh: bool = False,
) -> dict[str, Any]:
    """On-demand detail for one workout. include_fit adds an in-memory FIT summary."""
    return await _safe(get_service().workout_detail(activity_id, account, include_splits, include_fit, refresh))


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
async def compare_periods(
    start_a: str,
    end_a: str,
    start_b: str,
    end_b: str,
    account: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """Compare two date ranges for sleep, HRV, resting HR, steps, workout volume, and training load."""
    return await _safe(get_service().compare(start_a, end_a, start_b, end_b, account, refresh))


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
async def list_accounts(probe: bool = False) -> dict[str, Any]:
    """List configured accounts (global, cn), server version, and cache health without exposing secrets. Set probe=true to live-check auth."""
    return await _safe(get_service().accounts(probe=probe))


def _profile_prompt_context() -> str:
    profile: GoalProfile | None = load_goal_profile(get_service().settings.profile_path)
    if profile is None:
        return ""
    parts: list[str] = []
    if profile.goal:
        parts.append(f"goal={profile.goal}")
    if profile.weekly_sessions_target is not None:
        parts.append(f"weekly_sessions_target={profile.weekly_sessions_target}")
    if profile.notes:
        parts.append(f"notes={profile.notes}")
    if not parts:
        return ""
    return "\nUser goal profile (from local profile.json): " + "; ".join(parts) + "."


def _account_clause(account: str | None) -> str:
    return f', account="{account}"' if account else ""


@mcp.prompt()
def daily_readiness(account: str | None = None) -> str:
    """Assess today's training readiness against the user's 14-day Garmin baseline."""
    acct = _account_clause(account)
    profile_ctx = _profile_prompt_context()
    return (
        "Run a strictly read-only daily readiness assessment using the Garmin Connect MCP tools:\n"
        f"1. Call get_health_overview(days=14{acct}) and list_workouts(days=7{acct}).\n"
        "2. Inspect the computed `readiness` object (level: green/yellow/red, score 0-100, "
        "baseline_deltas, signals, recommended_intensity) against the user's own 14-day baseline.\n"
        "3. Factor in recent 7-day workouts and any user goal profile present.\n"
        "4. Deliver a concise, actionable report with:\n"
        "   - Readiness status (Green Push / Yellow Moderate / Red Recover) & key baseline deltas\n"
        "   - Today's recommended training intensity, volume, and RPE\n"
        "   - Recovery & sleep advice\n"
        "   - 7-day trend summary"
        f"{profile_ctx}"
    )


@mcp.prompt()
def weekly_training_review(account: str | None = None) -> str:
    """Review the past 7 days of training volume, load, and recovery vs the prior week."""
    acct = _account_clause(account)
    profile_ctx = _profile_prompt_context()
    return (
        "Perform a weekly training review using the read-only Garmin Connect MCP tools:\n"
        f"1. Call get_health_overview(days=14{acct}) and list_workouts(days=14{acct}).\n"
        f"2. Call compare_periods(start_a, end_a, start_b, end_b{acct}) comparing the previous 7-day block "
        "(period A) against the most recent 7-day block (period B).\n"
        "3. Summarize weekly session count, total duration, distance, training_load delta, "
        "and recovery shifts (sleep duration, resting HR, HRV if available, stress).\n"
        "4. Give 2-3 concrete adjustments for next week's training volume and recovery."
        f"{profile_ctx}"
    )


@mcp.prompt()
def recovery_check(days: int = 7, account: str | None = None) -> str:
    """Deep-dive into sleep, stress, Body Battery, resting HR, and HRV recovery signals."""
    window = max(14, int(days))
    acct = _account_clause(account)
    profile_ctx = _profile_prompt_context()
    return (
        "Run a focused recovery check using the read-only Garmin Connect MCP tools:\n"
        f"1. Call get_health_overview(days={window}{acct}) and list_workouts(days={days}{acct}).\n"
        f"2. If `readiness.level` is yellow or red, also call get_daily_detail(date=readiness.date{acct}) "
        "to inspect sleep stages (deep/light/REM/awake), Body Battery charge/drain, and max stress.\n"
        "3. Identify primary fatigue drivers compared to the 14-day personal baseline (do not fabricate missing metrics like HRV).\n"
        "4. Provide a concise 24-48h recovery plan covering sleep timing, nutrition/hydration focus, and deload guidance."
        f"{profile_ctx}"
    )


class BearerAuthMiddleware:
    """保护 streamable-http 端点：校验 Bearer Token、提供 /healthz 探针与基础速率限制。"""

    def __init__(
        self,
        app: Any,
        token: str,
        *,
        rate_limit_per_minute: int = 120,
        clock: Any = time.monotonic,
    ) -> None:
        self.app = app
        self.token = token
        self.rate_limit_per_minute = max(1, int(rate_limit_per_minute))
        self._clock = clock
        self._buckets: dict[str, deque[float]] = {}

    async def _send_json(self, send: Any, status: int, body: bytes) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    def _check_rate_limit(self, client_key: str) -> bool:
        now = float(self._clock())
        window = self._buckets.setdefault(client_key, deque())
        cutoff = now - 60.0
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= self.rate_limit_per_minute:
            return False
        window.append(now)
        return True

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = str(scope.get("method", "GET")).upper()
        if path == "/healthz" and method == "GET":
            body = f'{{"status":"ok","version":"{__version__}"}}'.encode()
            await self._send_json(send, 200, body)
            return

        client_info = scope.get("client")
        client_ip = str(client_info[0]) if client_info else "unknown"
        if not self._check_rate_limit(client_ip):
            await self._send_json(send, 429, b'{"error":"rate_limited"}')
            return

        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        presented = headers.get("authorization", "")
        expected = f"Bearer {self.token}"
        if not hmac.compare_digest(presented, expected):
            await self._send_json(send, 401, b'{"error":"unauthorized"}')
            return
        await self.app(scope, receive, send)


def build_http_app(token: str, *, rate_limit_per_minute: int = 120) -> Any:
    app = mcp.http_app(transport="streamable-http")
    return BearerAuthMiddleware(app, token, rate_limit_per_minute=rate_limit_per_minute)


def main() -> None:
    settings = load_settings()
    transport = settings.transport
    if transport == "stdio":
        mcp.run(transport="stdio")
        return
    if transport in {"streamable-http", "http"}:
        if not settings.http_bearer_token:
            raise SystemExit("MCP_HTTP_BEARER_TOKEN must be set before starting streamable-http.")
        import uvicorn

        uvicorn.run(build_http_app(settings.http_bearer_token), host=settings.http_host, port=settings.http_port)
        return
    raise SystemExit(f"Unsupported MCP_TRANSPORT '{transport}'. Use stdio or streamable-http.")


if __name__ == "__main__":
    main()
