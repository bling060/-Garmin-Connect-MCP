"""Environment configuration and multi-account registry."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from garmin_mcp.models import GoalProfile
from garmin_mcp.providers.personal_api import BASE_URL_COM, resolve_personal_api_base_url

ACCOUNT_GLOBAL = "global"
ACCOUNT_CN = "cn"
KNOWN_ACCOUNTS = (ACCOUNT_GLOBAL, ACCOUNT_CN)


def _load_dotenv(path: Path) -> None:
    """Load KEY=VALUE pairs from a local .env without overriding real env vars."""
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = value


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class AccountConfig:
    name: str
    provider_type: str
    configured: bool
    detail: str


@dataclass
class Settings:
    personal_api_key: str | None = field(default=None, repr=False)
    personal_api_region: str = "com"
    personal_api_base_url: str = BASE_URL_COM
    cn_email: str | None = field(default=None, repr=False)
    cn_password: str | None = field(default=None, repr=False)
    cn_token_path: Path = Path("./garmin_cn_tokens.json")
    default_account: str = ACCOUNT_GLOBAL
    timezone: str = "Asia/Hong_Kong"
    cache_db: Path = Path("./garmin_cache.db")
    cache_ttl_seconds: int = 600
    profile_path: Path = Path("./profile.json")
    transport: str = "stdio"
    http_bearer_token: str | None = field(default=None, repr=False)
    http_host: str = "127.0.0.1"
    http_port: int = 8765

    def accounts(self) -> list[AccountConfig]:
        global_configured = bool(self.personal_api_key)
        cn_token_exists = self.cn_token_path.is_file()
        cn_configured = bool(self.cn_email and self.cn_password) or cn_token_exists
        return [
            AccountConfig(
                name=ACCOUNT_GLOBAL,
                provider_type="official_personal_api",
                configured=global_configured,
                detail=(
                    f"GARMIN_PERSONAL_API_KEY is set ({self.personal_api_base_url})"
                    if global_configured
                    else "GARMIN_PERSONAL_API_KEY is missing"
                ),
            ),
            AccountConfig(
                name=ACCOUNT_CN,
                provider_type="garminconnect_cn",
                configured=cn_configured,
                detail=(
                    "China credentials or saved token file present"
                    if cn_configured
                    else "GARMIN_CN_EMAIL/GARMIN_CN_PASSWORD and token file are missing"
                ),
            ),
        ]

    def resolve_account(self, account: str | None) -> str:
        name = (account or self.default_account or ACCOUNT_GLOBAL).strip().lower()
        aliases = {
            "global": ACCOUNT_GLOBAL,
            "intl": ACCOUNT_GLOBAL,
            "international": ACCOUNT_GLOBAL,
            "garmin.com": ACCOUNT_GLOBAL,
            "cn": ACCOUNT_CN,
            "china": ACCOUNT_CN,
            "garmin.cn": ACCOUNT_CN,
        }
        resolved = aliases.get(name)
        if resolved is None:
            raise ValueError(f"Unknown account '{account}'. Use 'global' or 'cn'.")
        return resolved


def load_settings(env_file: str | Path | None = ".env") -> Settings:
    if env_file is not None:
        _load_dotenv(Path(env_file))
    ttl_raw = _env("GARMIN_CACHE_TTL_SECONDS", "600")
    try:
        ttl = int(ttl_raw)
    except ValueError:
        ttl = 600
    port_raw = _env("MCP_HTTP_PORT", "8765")
    try:
        port = int(port_raw)
    except ValueError:
        port = 8765
    default_account = _env("GARMIN_DEFAULT_ACCOUNT", ACCOUNT_GLOBAL).lower() or ACCOUNT_GLOBAL
    if default_account not in KNOWN_ACCOUNTS:
        default_account = ACCOUNT_GLOBAL
    transport = _env("MCP_TRANSPORT", "stdio").lower() or "stdio"
    personal_api_region = _env("GARMIN_PERSONAL_API_REGION", "com").lower() or "com"
    explicit_base_url = _env("GARMIN_PERSONAL_API_BASE_URL") or None
    personal_api_base_url = resolve_personal_api_base_url(
        base_url=explicit_base_url,
        region=personal_api_region,
    )
    return Settings(
        personal_api_key=_env("GARMIN_PERSONAL_API_KEY") or None,
        personal_api_region=personal_api_region,
        personal_api_base_url=personal_api_base_url,
        cn_email=_env("GARMIN_CN_EMAIL") or None,
        cn_password=_env("GARMIN_CN_PASSWORD") or None,
        cn_token_path=Path(_env("GARMIN_CN_TOKEN_PATH", "./garmin_cn_tokens.json") or "./garmin_cn_tokens.json"),
        default_account=default_account,
        timezone=_env("GARMIN_TIMEZONE", "Asia/Hong_Kong") or "Asia/Hong_Kong",
        cache_db=Path(_env("GARMIN_CACHE_DB", "./garmin_cache.db") or "./garmin_cache.db"),
        cache_ttl_seconds=max(0, ttl),
        profile_path=Path(_env("GARMIN_PROFILE_PATH", "./profile.json") or "./profile.json"),
        transport=transport,
        http_bearer_token=_env("MCP_HTTP_BEARER_TOKEN") or None,
        http_host=_env("MCP_HTTP_HOST", "127.0.0.1") or "127.0.0.1",
        http_port=port,
    )


def load_goal_profile(path: str | Path | None) -> GoalProfile | None:
    """Load non-sensitive goal fields from an optional local profile.json."""
    if path is None:
        return None
    profile_file = Path(path)
    if not profile_file.is_file():
        return None
    try:
        raw = json.loads(profile_file.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None

    goal_val = raw.get("goal")
    goal = goal_val.strip() if isinstance(goal_val, str) and goal_val.strip() else None

    target_raw = raw.get("weekly_sessions_target")
    weekly_target: int | None = None
    if isinstance(target_raw, int) and not isinstance(target_raw, bool) and target_raw > 0:
        weekly_target = target_raw

    notes_val = raw.get("notes")
    notes = notes_val.strip() if isinstance(notes_val, str) and notes_val.strip() else None

    if goal is None and weekly_target is None and notes is None:
        return None
    return GoalProfile(goal=goal, weekly_sessions_target=weekly_target, notes=notes)
