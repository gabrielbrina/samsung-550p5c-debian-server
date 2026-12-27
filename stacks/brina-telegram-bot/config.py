"""Configuration loader with strict fail-closed validation (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

DEFAULT_HEALTH_STATUS_PATH = "/run/brina-health/public/status.json"
DEFAULT_HEALTH_MAX_AGE_SECONDS = 900
DEFAULT_HEALTH_MAX_BYTES = 16384
DEFAULT_STATE_DB_PATH = "/var/lib/brina-telegram-bot/state.db"
DEFAULT_OPENCODE_BASE_URL = "https://opencode.ai/inference/go/openai/v1/chat/completions"
DEFAULT_OPENCODE_MODEL = "glm-5.3-flash"
ALLOWED_OPENCODE_HOST = "opencode.ai"
ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks4", "socks5", "socks5h"})
DEFAULT_SILVERBULLET_SPACE_DIR = "/srv/local/silverbullet/space"


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


def _parse_bool(raw: str | None, default: bool, name: str) -> bool:
    if raw is None or raw.strip() == "":
        return default
    val = raw.strip().lower()
    if val in ("true", "1", "yes", "on"):
        return True
    if val in ("false", "0", "no", "off"):
        return False
    raise ConfigError(f"{name} must be a boolean (true/false), got {raw!r}")


def _parse_pos_int(raw: str | None, default: int, name: str, minimum: int = 1, maximum: int = 10_000_000) -> int:
    if raw is None or raw.strip() == "":
        return default
    text = raw.strip()
    if not text.isascii() or not text.isdigit():
        raise ConfigError(f"{name} must be a positive integer, got {raw!r}")
    value = int(text)
    if value < minimum or value > maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def parse_allowed_chat_id(raw: str | None) -> int:
    """Strictly parse a single positive numeric Telegram private chat/user ID."""
    if raw is None or raw.strip() == "":
        raise ConfigError("ALLOWED_TELEGRAM_CHAT_ID is required")
    text = raw.strip()
    if not text.isascii() or not text.isdigit():
        raise ConfigError("ALLOWED_TELEGRAM_CHAT_ID must be a single positive numeric ID")
    chat_id = int(text)
    if chat_id <= 0:
        raise ConfigError("ALLOWED_TELEGRAM_CHAT_ID must be strictly positive")
    return chat_id


def validate_opencode_url(url: str) -> str:
    """Ensure OpenCode Go endpoint uses HTTPS on the expected host."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https":
        raise ConfigError("OPENCODE_BASE_URL must use https://")
    if parts.hostname != ALLOWED_OPENCODE_HOST:
        raise ConfigError(f"OPENCODE_BASE_URL host must be {ALLOWED_OPENCODE_HOST!r}")
    if parts.username or parts.password:
        raise ConfigError("OPENCODE_BASE_URL must not contain credentials")
    if not parts.path.startswith("/inference/go/"):
        raise ConfigError("OPENCODE_BASE_URL path must start with /inference/go/")
    return url.strip()


def validate_proxy_url(raw: str | None) -> str:
    """Validate optional proxy URL (e.g. YT_PROXY); empty string means disabled."""
    if raw is None or not raw.strip():
        return ""
    url = raw.strip()
    if url.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ConfigError("YT_PROXY must not start with '-' or contain whitespace")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ConfigError(f"YT_PROXY is not a valid URL: {exc}") from None
    if parts.scheme.lower() not in ALLOWED_PROXY_SCHEMES:
        raise ConfigError(f"YT_PROXY scheme must be one of {sorted(ALLOWED_PROXY_SCHEMES)}")
    if not parts.hostname:
        raise ConfigError("YT_PROXY must include a hostname")
    return url


def read_secret_file(path: Path, label: str, required: bool = True) -> str:
    """Read a secret from a credential file, rejecting empty values."""
    if not path.is_file():
        if required:
            raise ConfigError(f"Missing secret file for {label}: {path}")
        return ""
    try:
        secret = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"Cannot read secret file for {label}: {exc}") from exc
    if required and not secret:
        raise ConfigError(f"Empty secret file for {label}: {path}")
    if any(ch in secret for ch in ("\r", "\n")):
        raise ConfigError(f"Secret file for {label} must be a single line")
    return secret


def resolve_credential_path(
    env: Mapping[str, str],
    file_env_key: str,
    credential_name: str,
    fallback_path: str,
) -> Path:
    explicit = env.get(file_env_key, "").strip()
    if explicit:
        return Path(explicit)
    cred_dir = env.get("CREDENTIALS_DIRECTORY", "").strip()
    if cred_dir:
        candidate = Path(cred_dir) / credential_name
        if candidate.exists():
            return candidate
    return Path(fallback_path)


@dataclass(frozen=True)
class Config:
    allowed_chat_id: int
    telegram_token: str
    health_status_path: Path
    health_max_age_seconds: int
    health_max_bytes: int
    state_db_path: Path
    opencode_enabled: bool
    opencode_api_key: str
    opencode_base_url: str
    opencode_model: str
    opencode_max_input_bytes: int
    opencode_max_output_tokens: int
    opencode_rate_limit_rpm: int
    opencode_daily_max_requests: int
    opencode_daily_max_tokens: int
    opencode_daily_max_microusd: int
    opencode_input_microusd_per_mtok: int
    opencode_output_microusd_per_mtok: int
    telegram_poll_timeout_seconds: int
    alert_dedup_seconds: int
    http_timeout_seconds: int
    local_probe_timeout_seconds: int
    state_retention_days: int
    jellyfin_api_key: str = ""
    yt_proxy: str = ""
    silverbullet_space_dir: Path = Path(DEFAULT_SILVERBULLET_SPACE_DIR)
    readeck_api_token: str = ""
    ezbookkeeping_token: str = ""

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        require_telegram_token: bool = True,
        require_opencode_key_when_enabled: bool = True,
    ) -> "Config":
        source = os.environ if env is None else env
        allowed_chat_id = parse_allowed_chat_id(source.get("ALLOWED_TELEGRAM_CHAT_ID"))

        token_path = resolve_credential_path(
            source,
            "TELEGRAM_TOKEN_FILE",
            "telegram.token",
            "/etc/brina-telegram-bot/telegram.token",
        )
        telegram_token = read_secret_file(token_path, "telegram.token", required=require_telegram_token)

        opencode_enabled = _parse_bool(source.get("OPENCODE_ENABLED"), False, "OPENCODE_ENABLED")
        opencode_base_url = validate_opencode_url(
            source.get("OPENCODE_BASE_URL", DEFAULT_OPENCODE_BASE_URL)
        )
        opencode_model = source.get("OPENCODE_MODEL", DEFAULT_OPENCODE_MODEL).strip()
        if not opencode_model or any(ch.isspace() for ch in opencode_model):
            raise ConfigError("OPENCODE_MODEL must be a non-empty identifier without spaces")

        key_path = resolve_credential_path(
            source,
            "OPENCODE_API_KEY_FILE",
            "opencode.key",
            "/etc/brina-telegram-bot/opencode.key",
        )
        opencode_api_key = ""
        if opencode_enabled:
            opencode_api_key = read_secret_file(
                key_path,
                "opencode.key",
                required=require_opencode_key_when_enabled,
            )

        jellyfin_key_path = resolve_credential_path(
            source,
            "JELLYFIN_API_KEY_FILE",
            "jellyfin.key",
            "/etc/brina-telegram-bot/jellyfin.key",
        )
        jellyfin_api_key = source.get("JELLYFIN_API_KEY", "").strip()
        if not jellyfin_api_key:
            jellyfin_api_key = read_secret_file(jellyfin_key_path, "jellyfin.key", required=False)

        yt_proxy = validate_proxy_url(source.get("YT_PROXY"))

        silverbullet_space_dir = Path(
            source.get("SILVERBULLET_SPACE_DIR", DEFAULT_SILVERBULLET_SPACE_DIR).strip()
            or DEFAULT_SILVERBULLET_SPACE_DIR
        )

        readeck_token_path = resolve_credential_path(
            source,
            "READECK_API_TOKEN_FILE",
            "readeck.token",
            "/etc/brina-telegram-bot/readeck.token",
        )
        readeck_api_token = source.get("READECK_API_TOKEN", "").strip()
        if not readeck_api_token:
            readeck_api_token = read_secret_file(readeck_token_path, "readeck.token", required=False)

        ezbookkeeping_token_path = resolve_credential_path(
            source,
            "EZBOOKKEEPING_TOKEN_FILE",
            "ezbookkeeping.token",
            "/etc/brina-telegram-bot/ezbookkeeping.token",
        )
        ezbookkeeping_token = source.get("EZBOOKKEEPING_TOKEN", "").strip()
        if not ezbookkeeping_token:
            ezbookkeeping_token = read_secret_file(
                ezbookkeeping_token_path, "ezbookkeeping.token", required=False
            )

        return cls(
            allowed_chat_id=allowed_chat_id,
            telegram_token=telegram_token,
            health_status_path=Path(source.get("HEALTH_STATUS_PATH", DEFAULT_HEALTH_STATUS_PATH).strip()),
            health_max_age_seconds=_parse_pos_int(
                source.get("HEALTH_MAX_AGE_SECONDS"), DEFAULT_HEALTH_MAX_AGE_SECONDS, "HEALTH_MAX_AGE_SECONDS", 60, 86400
            ),
            health_max_bytes=DEFAULT_HEALTH_MAX_BYTES,
            state_db_path=Path(source.get("STATE_DB_PATH", DEFAULT_STATE_DB_PATH).strip()),
            opencode_enabled=opencode_enabled,
            opencode_api_key=opencode_api_key,
            opencode_base_url=opencode_base_url,
            opencode_model=opencode_model,
            opencode_max_input_bytes=_parse_pos_int(
                source.get("OPENCODE_MAX_INPUT_BYTES"), 1536, "OPENCODE_MAX_INPUT_BYTES", 64, 4096
            ),
            opencode_max_output_tokens=_parse_pos_int(
                source.get("OPENCODE_MAX_OUTPUT_TOKENS"), 512, "OPENCODE_MAX_OUTPUT_TOKENS", 16, 2048
            ),
            opencode_rate_limit_rpm=_parse_pos_int(
                source.get("OPENCODE_RATE_LIMIT_RPM"), 2, "OPENCODE_RATE_LIMIT_RPM", 1, 60
            ),
            opencode_daily_max_requests=_parse_pos_int(
                source.get("OPENCODE_DAILY_MAX_REQUESTS"), 20, "OPENCODE_DAILY_MAX_REQUESTS", 1, 500
            ),
            opencode_daily_max_tokens=_parse_pos_int(
                source.get("OPENCODE_DAILY_MAX_TOKENS"), 30000, "OPENCODE_DAILY_MAX_TOKENS", 100, 1_000_000
            ),
            opencode_daily_max_microusd=_parse_pos_int(
                source.get("OPENCODE_DAILY_MAX_MICROUSD"), 100000, "OPENCODE_DAILY_MAX_MICROUSD", 1000, 5_000_000
            ),
            opencode_input_microusd_per_mtok=_parse_pos_int(
                source.get("OPENCODE_INPUT_MICROUSD_PER_MTOK"), 200000, "OPENCODE_INPUT_MICROUSD_PER_MTOK", 1, 100_000_000
            ),
            opencode_output_microusd_per_mtok=_parse_pos_int(
                source.get("OPENCODE_OUTPUT_MICROUSD_PER_MTOK"), 800000, "OPENCODE_OUTPUT_MICROUSD_PER_MTOK", 1, 100_000_000
            ),
            telegram_poll_timeout_seconds=_parse_pos_int(
                source.get("TELEGRAM_POLL_TIMEOUT_SECONDS"), 25, "TELEGRAM_POLL_TIMEOUT_SECONDS", 1, 50
            ),
            alert_dedup_seconds=_parse_pos_int(
                source.get("ALERT_DEDUP_SECONDS"), 1800, "ALERT_DEDUP_SECONDS", 0, 86400
            ),
            http_timeout_seconds=_parse_pos_int(
                source.get("HTTP_TIMEOUT_SECONDS"), 15, "HTTP_TIMEOUT_SECONDS", 2, 60
            ),
            local_probe_timeout_seconds=_parse_pos_int(
                source.get("LOCAL_PROBE_TIMEOUT_SECONDS"), 2, "LOCAL_PROBE_TIMEOUT_SECONDS", 1, 10
            ),
            state_retention_days=_parse_pos_int(
                source.get("STATE_RETENTION_DAYS"), 14, "STATE_RETENTION_DAYS", 1, 365
            ),
            jellyfin_api_key=jellyfin_api_key,
            yt_proxy=yt_proxy,
            silverbullet_space_dir=silverbullet_space_dir,
            readeck_api_token=readeck_api_token,
            ezbookkeeping_token=ezbookkeeping_token,
        )
