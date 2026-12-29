"""SQLite cache: short TTL for ranges that include today, permanent for past dates."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


class SqliteCache:
    def __init__(
        self,
        path: str | Path,
        *,
        ttl_seconds: int = 600,
        timezone: str = "Asia/Hong_Kong",
        clock: Any = time.time,
    ) -> None:
        self.path = Path(path)
        self.ttl_seconds = ttl_seconds
        self.timezone = timezone
        self._clock = clock
        if self.path.parent and str(self.path.parent) not in ("", "."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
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
        self._conn.commit()

    def today(self) -> date:
        return datetime.fromtimestamp(float(self._clock()), ZoneInfo(self.timezone)).date()

    def covers_today(self, end_date: str | None) -> bool:
        if not end_date:
            return True
        try:
            end = date.fromisoformat(end_date[:10])
        except ValueError:
            return True
        return end >= self.today()

    def get(self, account: str, cache_key: str) -> Any | None:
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
        expires_at = None if not self.covers_today(end_date) else now + self.ttl_seconds
        self._conn.execute(
            """
            INSERT INTO cache_entries (account, cache_key, payload, stored_at, expires_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account, cache_key) DO UPDATE SET
                payload = excluded.payload,
                stored_at = excluded.stored_at,
                expires_at = excluded.expires_at
            """,
            (account, cache_key, json.dumps(payload, ensure_ascii=False), now, expires_at),
        )
        self._conn.commit()

    def health(self) -> str:
        try:
            self._conn.execute("SELECT 1 FROM cache_entries LIMIT 1").fetchone()
            return "ok"
        except sqlite3.Error:
            return "error"

    def close(self) -> None:
        self._conn.close()
