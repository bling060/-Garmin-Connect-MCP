"""SQLite 本地缓存：今日短 TTL、近期滑动防延迟同步 TTL、历史非空永久缓存，支持单日粒度批量读写与并发安全。"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_EMPTY_ENVELOPE_KEYS = frozenset(
    {
        "data",
        "dailySummaries",
        "summaries",
        "sleepSummaries",
        "hrvSummaries",
        "activities",
        "activityList",
        "values",
    }
)


def _is_empty_payload(payload: Any) -> bool:
    """判断响应是否为空或空壳，避免将未同步完成的空数据写入永久缓存。"""
    if payload is None:
        return True
    if isinstance(payload, list):
        return len(payload) == 0
    if isinstance(payload, dict):
        if not payload:
            return True
        # 仅包含已知列表信封键且列表为空时视为空响应
        if all(
            (k in _EMPTY_ENVELOPE_KEYS and isinstance(v, list) and len(v) == 0)
            or v is None
            for k, v in payload.items()
        ):
            return True
    return False


def _resolve_tz(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return ZoneInfo("Asia/Hong_Kong")


class SqliteCache:
    def __init__(
        self,
        path: str | Path,
        *,
        ttl_seconds: int = 600,
        recent_days: int = 3,
        recent_ttl_seconds: int = 1800,
        timezone: str = "Asia/Hong_Kong",
        clock: Any = time.time,
    ) -> None:
        self.path = Path(path)
        self.ttl_seconds = max(0, int(ttl_seconds))
        self.recent_days = max(1, int(recent_days))
        self.recent_ttl_seconds = max(self.ttl_seconds, int(recent_ttl_seconds))
        self.timezone = timezone
        self._tz = _resolve_tz(timezone)
        self._clock = clock
        self._lock = threading.RLock()
        self._writes_since_purge = 0

        is_memory = str(path) == ":memory:"
        if not is_memory and self.path.parent and str(self.path.parent) not in ("", "."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, timeout=5.0, check_same_thread=False)
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout = 5000")
            if not is_memory:
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cache_entries (
                    account TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    stored_at REAL NOT NULL,
                    expires_at REAL,
                    PRIMARY KEY (account, cache_key)
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_cache_expires
                ON cache_entries (expires_at)
                WHERE expires_at IS NOT NULL
                """
            )
            self._conn.commit()
        if not is_memory and os.name == "posix" and self.path.is_file():
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def today(self) -> date:
        return datetime.fromtimestamp(float(self._clock()), self._tz).date()

    def covers_today(self, end_date: str | None) -> bool:
        if not end_date:
            return True
        try:
            end = date.fromisoformat(end_date[:10])
        except ValueError:
            return True
        return end >= self.today()

    def is_recent(self, end_date: str | None) -> bool:
        """判断日期是否落在近 N 天滑动窗口内（防止次日延迟同步被永久写死）。"""
        if not end_date:
            return True
        try:
            end = date.fromisoformat(end_date[:10])
        except ValueError:
            return True
        cutoff = self.today() - timedelta(days=self.recent_days - 1)
        return end >= cutoff

    def _compute_expires_at(self, end_date: str | None, payload: Any, now: float) -> float | None:
        if self.covers_today(end_date) or _is_empty_payload(payload):
            return now + self.ttl_seconds
        if self.is_recent(end_date):
            return now + self.recent_ttl_seconds
        return None

    def get(self, account: str, cache_key: str) -> Any | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload, expires_at FROM cache_entries WHERE account = ? AND cache_key = ?",
                (account, cache_key),
            ).fetchone()
            if row is None:
                return None
            payload, expires_at = row
            if expires_at is not None and float(self._clock()) >= float(expires_at):
                self._conn.execute(
                    "DELETE FROM cache_entries WHERE account = ? AND cache_key = ?",
                    (account, cache_key),
                )
                self._conn.commit()
                return None
            return json.loads(payload)

    def set(self, account: str, cache_key: str, payload: Any, *, end_date: str | None) -> None:
        now = float(self._clock())
        expires_at = self._compute_expires_at(end_date, payload, now)
        serialized = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cache_entries (account, cache_key, payload, stored_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account, cache_key) DO UPDATE SET
                    payload = excluded.payload,
                    stored_at = excluded.stored_at,
                    expires_at = excluded.expires_at
                """,
                (account, cache_key, serialized, now, expires_at),
            )
            self._writes_since_purge += 1
            if self._writes_since_purge >= 50:
                self._conn.execute(
                    "DELETE FROM cache_entries WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (now,),
                )
                self._writes_since_purge = 0
            self._conn.commit()

    @staticmethod
    def _day_key(namespace: str, day: str) -> str:
        return f"day:{namespace}:{day}"

    def get_day(self, account: str, namespace: str, day: str) -> Any | None:
        return self.get(account, self._day_key(namespace, day))

    def set_day(self, account: str, namespace: str, day: str, payload: Any) -> None:
        self.set(account, self._day_key(namespace, day), payload, end_date=day)

    def get_days(self, account: str, namespace: str, days: Iterable[str]) -> dict[str, Any]:
        """批量读取单日缓存并自动清理已过期项。"""
        day_list = list(dict.fromkeys(days))
        if not day_list:
            return {}
        key_to_day = {self._day_key(namespace, day): day for day in day_list}
        placeholders = ",".join("?" for _ in key_to_day)
        now = float(self._clock())
        found: dict[str, Any] = {}
        expired_keys: list[str] = []
        with self._lock:
            rows = self._conn.execute(
                f"SELECT cache_key, payload, expires_at FROM cache_entries "
                f"WHERE account = ? AND cache_key IN ({placeholders})",
                (account, *key_to_day.keys()),
            ).fetchall()
            for cache_key, payload, expires_at in rows:
                if expires_at is not None and now >= float(expires_at):
                    expired_keys.append(cache_key)
                else:
                    found[key_to_day[cache_key]] = json.loads(payload)
            if expired_keys:
                del_placeholders = ",".join("?" for _ in expired_keys)
                self._conn.execute(
                    f"DELETE FROM cache_entries WHERE account = ? AND cache_key IN ({del_placeholders})",
                    (account, *expired_keys),
                )
                self._conn.commit()
        return found

    def set_days(self, account: str, namespace: str, items: dict[str, Any]) -> None:
        """在单个事务中批量写入多日缓存，按各自日期独立计算滑动 TTL。"""
        if not items:
            return
        now = float(self._clock())
        rows = [
            (
                account,
                self._day_key(namespace, day),
                json.dumps(payload, ensure_ascii=False),
                now,
                self._compute_expires_at(day, payload, now),
            )
            for day, payload in items.items()
        ]
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO cache_entries (account, cache_key, payload, stored_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account, cache_key) DO UPDATE SET
                    payload = excluded.payload,
                    stored_at = excluded.stored_at,
                    expires_at = excluded.expires_at
                """,
                rows,
            )
            self._writes_since_purge += len(rows)
            if self._writes_since_purge >= 50:
                self._conn.execute(
                    "DELETE FROM cache_entries WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (now,),
                )
                self._writes_since_purge = 0
            self._conn.commit()

    def purge_expired(self) -> int:
        now = float(self._clock())
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM cache_entries WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (now,),
            )
            self._conn.commit()
            return int(cursor.rowcount or 0)

    def health(self) -> str:
        with self._lock:
            try:
                self._conn.execute("SELECT 1 FROM cache_entries LIMIT 1").fetchone()
                return "ok"
            except sqlite3.Error:
                return "error"

    def close(self) -> None:
        with self._lock:
            self._conn.close()
