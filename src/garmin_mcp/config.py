"""环境变量配置加载与多账号注册表。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from garmin_mcp.models import GoalProfile
from garmin_mcp.providers.personal_api import BASE_URL_CN, BASE_URL_COM, resolve_personal_api_base_url

ACCOUNT_GLOBAL = "global"
ACCOUNT_CN = "cn"
KNOWN_ACCOUNTS = (ACCOUNT_GLOBAL, ACCOUNT_CN)


def _project_root() -> Path:
    """返回源码包对应的项目根目录。"""
    return Path(__file__).resolve().parents[2]


def _parse_env_value(raw: str) -> str:
    """解析 .env 值：支持引号包裹与非引号内 # 行内注释剥离。"""
    text = raw.strip()
    if not text:
        return ""
    if text[0] in ("'", '"'):
        quote = text[0]
        chars: list[str] = []
        escaped = False
        for ch in text[1:]:
            if escaped:
                chars.append(ch)
                escaped = False
                continue
            if quote == '"' and ch == "\\":
                escaped = True
                continue
            if ch == quote:
                return "".join(chars)
            chars.append(ch)
        return "".join(chars)
    # 非引号值：剥离行内注释（保留 URL 或无空格前置的字符，仅处理前导空白 + # 或首字符 #）
    for idx, ch in enumerate(text):
        if ch == "#" and (idx == 0 or text[idx - 1].isspace()):
            return text[:idx].strip()
    return text


def _load_dotenv(path: Path) -> None:
    """从本地 .env 加载 KEY=VALUE，不覆盖已存在的进程环境变量。"""
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export ") and "=" in line[7:]:
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        parsed = _parse_env_value(value)
        if key and key not in os.environ:
            os.environ[key] = parsed


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _resolve_path(raw: str, base_dir: Path | None) -> Path:
    """将默认相对路径锚定到配置基目录，避免因启动 CWD 不同导致静默失配。"""
    path = Path(raw)
    if path.is_absolute() or base_dir is None:
        return path
    return base_dir / path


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
    cn_personal_api_key: str | None = field(default=None, repr=False)
    cn_email: str | None = field(default=None, repr=False)
    cn_password: str | None = field(default=None, repr=False)
    cn_token_path: Path = Path("./garmin_cn_tokens.json")
    default_account: str = ACCOUNT_GLOBAL
    timezone: str = "Asia/Hong_Kong"
    cache_db: Path = Path("./garmin_cache.db")
    cache_ttl_seconds: int = 600
    cache_recent_days: int = 3
    cache_recent_ttl_seconds: int = 1800
    profile_path: Path = Path("./profile.json")
    transport: str = "stdio"
    http_bearer_token: str | None = field(default=None, repr=False)
    http_host: str = "127.0.0.1"
    http_port: int = 8765

    def accounts(self) -> list[AccountConfig]:
        global_configured = bool(self.personal_api_key)
        cn_official_configured = bool(self.cn_personal_api_key)
        cn_token_exists = self.cn_token_path.is_file()
        cn_fallback_configured = bool(self.cn_email and self.cn_password) or cn_token_exists
        if cn_official_configured:
            cn_account = AccountConfig(
                name=ACCOUNT_CN,
                provider_type="official_personal_api",
                configured=True,
                detail=f"GARMIN_CN_PERSONAL_API_KEY is set ({BASE_URL_CN})",
            )
        else:
            cn_account = AccountConfig(
                name=ACCOUNT_CN,
                provider_type="garminconnect_cn",
                configured=cn_fallback_configured,
                detail=(
                    "China credentials or saved token file present"
                    if cn_fallback_configured
                    else "GARMIN_CN_PERSONAL_API_KEY, GARMIN_CN_EMAIL/GARMIN_CN_PASSWORD, and token file are missing"
                ),
            )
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
            cn_account,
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
    base_dir: Path | None = None
    if env_file is not None:
        candidate = Path(env_file)
        if candidate.is_file():
            _load_dotenv(candidate)
            base_dir = candidate.resolve().parent
        elif str(env_file) == ".env":
            # 若当前工作目录未找到 .env，回退查找项目根目录下的 .env
            root_env = _project_root() / ".env"
            if root_env.is_file():
                _load_dotenv(root_env)
                base_dir = root_env.parent

    def _int_env(name: str, default: int, minimum: int = 0) -> int:
        raw = _env(name, str(default))
        try:
            return max(minimum, int(raw))
        except ValueError:
            return default

    ttl = _int_env("GARMIN_CACHE_TTL_SECONDS", 600, minimum=0)
    recent_days = _int_env("GARMIN_CACHE_RECENT_DAYS", 3, minimum=1)
    recent_ttl = _int_env("GARMIN_CACHE_RECENT_TTL_SECONDS", 1800, minimum=0)
    port = _int_env("MCP_HTTP_PORT", 8765, minimum=1)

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
        cn_personal_api_key=_env("GARMIN_CN_PERSONAL_API_KEY") or None,
        cn_email=_env("GARMIN_CN_EMAIL") or None,
        cn_password=_env("GARMIN_CN_PASSWORD") or None,
        cn_token_path=_resolve_path(_env("GARMIN_CN_TOKEN_PATH", "./garmin_cn_tokens.json") or "./garmin_cn_tokens.json", base_dir),
        default_account=default_account,
        timezone=_env("GARMIN_TIMEZONE", "Asia/Hong_Kong") or "Asia/Hong_Kong",
        cache_db=_resolve_path(_env("GARMIN_CACHE_DB", "./garmin_cache.db") or "./garmin_cache.db", base_dir),
        cache_ttl_seconds=ttl,
        cache_recent_days=recent_days,
        cache_recent_ttl_seconds=recent_ttl,
        profile_path=_resolve_path(_env("GARMIN_PROFILE_PATH", "./profile.json") or "./profile.json", base_dir),
        transport=transport,
        http_bearer_token=_env("MCP_HTTP_BEARER_TOKEN") or None,
        http_host=_env("MCP_HTTP_HOST", "127.0.0.1") or "127.0.0.1",
        http_port=port,
    )


def load_goal_profile(path: str | Path | None) -> GoalProfile | None:
    """从可选本地 profile.json 读取非敏感训练目标配置。"""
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
