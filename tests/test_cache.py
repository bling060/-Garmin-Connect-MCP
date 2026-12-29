from datetime import datetime
from zoneinfo import ZoneInfo

from garmin_mcp.cache import SqliteCache


def _ts(day: str, hour: int = 12) -> float:
    dt = datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=ZoneInfo("Asia/Hong_Kong"))
    return dt.timestamp()


def test_today_expires_after_ttl(tmp_path):
    clock = {"now": _ts("2026-12-29")}
    cache = SqliteCache(tmp_path / "c.db", ttl_seconds=600, clock=lambda: clock["now"])
    cache.set("global", "daily:2026-12-29", {"steps": 1}, end_date="2026-12-29")
    assert cache.get("global", "daily:2026-12-29") == {"steps": 1}
    clock["now"] += 601
    assert cache.get("global", "daily:2026-12-29") is None
    cache.close()


def test_past_dates_are_permanent(tmp_path):
    clock = {"now": _ts("2026-12-29")}
    cache = SqliteCache(tmp_path / "c.db", ttl_seconds=600, clock=lambda: clock["now"])
    cache.set("global", "daily:2026-12-01", {"steps": 9}, end_date="2026-12-01")
    clock["now"] += 86400 * 30
    assert cache.get("global", "daily:2026-12-01") == {"steps": 9}
    cache.close()


def test_accounts_are_isolated(tmp_path):
    cache = SqliteCache(tmp_path / "c.db", clock=lambda: _ts("2026-12-29"))
    cache.set("global", "k", {"a": 1}, end_date="2026-12-01")
    cache.set("cn", "k", {"a": 2}, end_date="2026-12-01")
    assert cache.get("global", "k") == {"a": 1}
    assert cache.get("cn", "k") == {"a": 2}
    assert cache.health() == "ok"
    cache.close()
