"""Gofile, Google Drive, X/Twitter, YouTube, and Telegram (tdl) downloader inbox."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

DATA_MOUNT = Path("/srv/dados")
COPYPARTY_BASE_URL = "https://files.home.gabrielbrina.com.br"
COPYPARTY_ROOT_MAP: tuple[tuple[str, str], ...] = (
    ("midia/filmes", "filmes"),
    ("midia/series", "series"),
    ("midia/cursos", "cursos"),
    ("compartilhado/telegram/x", "telegram/x"),
    ("compartilhado/telegram/yt", "telegram/yt"),
)
DEFAULT_GDOWN_BIN = Path("/opt/samsung-homelab-bot/.venv/bin/gdown")
DEFAULT_YTDLP_BIN = Path("/usr/local/bin/yt-dlp")
DEFAULT_TDL_BIN = Path("/usr/local/bin/tdl")
DEFAULT_TDL_STORAGE_PATH = Path("/var/lib/brina-telegram-bot/tdl")
DEFAULT_7Z_BIN = Path("/usr/bin/7z")
CURSOS_SUBDIR = "midia/cursos"
MIN_FREE_BYTES_AFTER_EXTRACT = 20 * 1024 * 1024 * 1024  # 20 GiB
ARCHIVE_SINGLE_EXTS = frozenset({".zip", ".7z", ".rar"})
ARCHIVE_SPLIT_EXTS = (".zip.001", ".7z.001")
ARCHIVE_EXTRACT_TIMEOUT_SECONDS = 3600
ARCHIVE_LIST_TIMEOUT_SECONDS = 120
TDL_DOWNLOAD_TIMEOUT_SECONDS = 3600
TDL_TOPIC_EXPORT_TIMEOUT_SECONDS = 300
TDL_TOPIC_DOWNLOAD_TIMEOUT_SECONDS = 6 * 3600
TDL_CHAT_LS_TIMEOUT_SECONDS = 120
TDL_UPLOAD_TIMEOUT_SECONDS = 3600
FLOODWAIT_DEFAULT_SECONDS = 600
CATALOG_REFRESH_COOLDOWN_SECONDS = 86400
MAX_TDL_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
ALLOWED_UPLOAD_ROOTS: tuple[str, ...] = (
    "midia/filmes",
    "midia/series",
    "midia/cursos",
    "compartilhado/telegram",
)
COURSE_CHECKLIST_EXTS = frozenset(
    {
        ".mp4",
        ".mkv",
        ".webm",
        ".avi",
        ".mov",
        ".m4v",
        ".pdf",
        ".epub",
        ".zip",
        ".7z",
        ".rar",
    }
)
TDL_ALLOWED_HOSTS = frozenset({"t.me", "www.t.me"})
_TG_PRIVATE_PATH_RE = re.compile(r"^/c/([0-9]+)/([0-9]+)(?:/([0-9]+))?/?$")
_TG_PRIVATE_TOPIC_PATH_RE = re.compile(r"^/c/([0-9]+)/([0-9]+)/?$")
_TG_PUBLIC_PATH_RE = re.compile(r"^/([A-Za-z][A-Za-z0-9_]{3,31})/([0-9]+)/?$")
_FLOODWAIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"flood_?wait[_\s:(]+([0-9]{1,6})", re.IGNORECASE),
    re.compile(r"flood\s*wait[^0-9]{0,24}([0-9]{1,6})\s*s", re.IGNORECASE),
    re.compile(r"retry\s*after[^0-9]{0,12}([0-9]{1,6})", re.IGNORECASE),
    re.compile(r"wait\s+of\s+([0-9]{1,6})\s+seconds?", re.IGNORECASE),
)
_CHECKLIST_ITEM_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s+(.+?)\s*$")
_TG_RESERVED_PATHS = frozenset(
    {
        "joinchat",
        "addstickers",
        "addemoji",
        "addtheme",
        "share",
        "proxy",
        "socks",
        "login",
        "confirmphone",
        "setlanguage",
    }
)
_TDL_NOT_LOGGED_IN_MARKERS = (
    "not logged in",
    "login required",
    "please login",
    "unauthorized",
    "auth_key_unregistered",
    "session_revoked",
    "session_expired",
    "no session",
    "namespace",
    "cannot open storage",
    "no such file",
)
X_DOWNLOAD_SUBDIR = "compartilhado/telegram/x"
X_VIDEO_FORMAT = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/bestvideo[ext=mp4]/best"
X_MAX_TELEGRAM_VIDEO_BYTES = 45 * 1024 * 1024
X_ALLOWED_HOSTS = frozenset(
    {
        "x.com",
        "www.x.com",
        "twitter.com",
        "www.twitter.com",
        "mobile.twitter.com",
        "fxtwitter.com",
        "www.fxtwitter.com",
        "vxtwitter.com",
        "www.vxtwitter.com",
    }
)
X_DOWNLOAD_TIMEOUT_SECONDS = 300
FXTWITTER_API_BASE = "https://api.fxtwitter.com"
YT_DOWNLOAD_SUBDIR = "compartilhado/telegram/yt"
YT_VIDEO_FORMAT = (
    "bestvideo[vcodec^=avc1][height<=1080][ext=mp4]+bestaudio[ext=m4a]/"
    "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/"
    "best[ext=mp4][height<=1080]/best[height<=1080]/best"
)
YT_MAX_TELEGRAM_VIDEO_BYTES = 45 * 1024 * 1024
YT_DOWNLOAD_TIMEOUT_SECONDS = 900
YT_ALLOWED_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
        "www.youtu.be",
    }
)
_YT_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_SHORTS_PATH_RE = re.compile(r"^/shorts/([A-Za-z0-9_-]{11})(?:/.*)?$", re.IGNORECASE)
_GEO_BLOCK_MARKERS = (
    "not available in your country",
    "unavailable in your country",
    "made this video available in your country",
    "blocked it in your country",
    "geo-restricted",
    "georestricted",
    "geo restriction",
    "geo-block",
    "geoblock",
)
GOFILE_API_BASE = "https://api.gofile.io"
GOFILE_FALLBACK_WT = "4fd6sg89d7s6"
GOFILE_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CHUNK_SIZE = 256 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 1800
MAX_CONCURRENT_DOWNLOADS = 1
MAX_QUEUED_JOBS = 50
ACTIVE_COURSE_TTL_SECONDS = 3600.0
PROGRESS_EDIT_INTERVAL_SECONDS = 12.0

_GOFILE_URL_RE = re.compile(r"https?://(?:www\.)?gofile\.io/d/([A-Za-z0-9]+)", re.IGNORECASE)
_URL_CANDIDATE_RE = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)
_SERIES_KEYWORD_RE = re.compile(r"\bs[eé]rie", re.IGNORECASE)
_X_STATUS_PATH_RE = re.compile(
    r"^/(i/web|[A-Za-z0-9_]{1,32})/status/([0-9]+)(?:/.*)?$",
    re.IGNORECASE,
)
_TRAILING_PUNCT = ".,;:!?)]}>"
_SAFE_CONTENT_ID_RE = re.compile(r"^[A-Za-z0-9]{1,64}$")


class DownloadError(RuntimeError):
    """Raised when a download fails validation or transfer."""


class FloodWaitError(DownloadError):
    """Raised when MTProto FloodWait cooldown is active or triggered."""

    def __init__(self, wait_seconds: int, message: str = "") -> None:
        self.wait_seconds = max(1, int(wait_seconds))
        super().__init__(
            message
            or (
                f"⏳ FloodWait do Telegram ativo por {self.wait_seconds}s. "
                "Novos comandos tdl foram pausados para proteger a conta."
            )
        )


class TopicConfirmationRequired(DownloadError):
    """Raised when a t.me/c/<chat>/<topic> link resolves to multiple files."""

    def __init__(
        self,
        *,
        chat_id: str,
        topic_id: str,
        url: str,
        dest: Path,
        file_count: int,
        inventory: dict[str, int] | None = None,
        requested_limit: int | None = None,
        selected_count: int | None = None,
    ) -> None:
        self.chat_id = chat_id
        self.topic_id = topic_id
        self.url = url
        self.dest = dest
        self.file_count = file_count
        self.inventory = inventory or {
            "videos": 0,
            "zips": 0,
            "others": file_count,
            "total": file_count,
            "done_videos": 0,
            "done_zips": 0,
            "done_others": 0,
            "done_total": 0,
            "remaining_total": file_count,
        }
        self.requested_limit = requested_limit
        self.selected_count = selected_count
        super().__init__(
            f"Tópico {topic_id} contém {file_count} arquivos. Confirmação necessária antes de baixar."
        )


@dataclass(frozen=True)
class DownloadRequest:
    kind: str  # "gofile" | "gdrive"
    target: str  # Gofile content_id or validated Google Drive URL
    dest: Path


def is_series_request(text: str) -> bool:
    return bool(_SERIES_KEYWORD_RE.search(text))


def resolve_destination(text: str, data_mount: Path = DATA_MOUNT) -> Path:
    subdir = "midia/series" if is_series_request(text) else "midia/filmes"
    return data_mount / subdir


def build_copyparty_url(
    path: Path,
    *,
    data_mount: Path = DATA_MOUNT,
    base_url: str = COPYPARTY_BASE_URL,
) -> str | None:
    """Build a private Tailscale Copyparty URL for a file or folder under allowed media roots."""
    try:
        rel = path.relative_to(data_mount)
    except ValueError:
        try:
            rel = path.resolve(strict=False).relative_to(data_mount.resolve(strict=False))
        except ValueError:
            return None
    rel_parts = rel.parts
    for local_prefix, public_prefix in COPYPARTY_ROOT_MAP:
        prefix_parts = tuple(local_prefix.split("/"))
        if rel_parts[: len(prefix_parts)] == prefix_parts:
            tail = [quote(part, safe="") for part in rel_parts[len(prefix_parts) :]]
            clean_base = base_url.rstrip("/")
            if tail:
                return f"{clean_base}/{public_prefix}/{'/'.join(tail)}"
            return f"{clean_base}/{public_prefix}/"
    return None


def sanitize_filename(name: str, fallback: str = "download.bin") -> str:
    """Return a single safe filename component with no path traversal."""
    cleaned = name.replace("\\", "/").strip()
    base = os.path.basename(cleaned).strip().strip("\x00")
    if not base or base in (".", ".."):
        return fallback
    return base


def sanitize_course_name(name: str | None, fallback: str = "geral") -> str:
    """Sanitize a course folder name safely (no path traversal, safe chars only)."""
    if not name:
        return fallback
    raw = name.strip().replace("\x00", "")
    if not raw or ".." in raw or "/" in raw or "\\" in raw:
        return fallback
    # Keep letters (including PT-BR accents), digits, spaces, hyphens, and underscores.
    cleaned = re.sub(r"[^A-Za-z0-9À-ÖØ-öø-ÿ _-]+", "", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned[:64].rstrip(" ._-") or fallback


def resolve_course_destination(course_name: str | None = None, data_mount: Path = DATA_MOUNT) -> Path:
    """Resolve /srv/dados/midia/cursos/<sanitized>/ guaranteeing containment under cursos."""
    base = data_mount / CURSOS_SUBDIR
    safe_name = sanitize_course_name(course_name, fallback="geral")
    dest = base / safe_name
    base_resolved = base.resolve(strict=False)
    dest_resolved = dest.resolve(strict=False)
    if dest_resolved.parent != base_resolved:
        return base / "geral"
    return dest


def extract_gofile_ids(text: str) -> list[str]:
    """Extract unique Gofile content IDs in appearance order."""
    seen: set[str] = set()
    result: list[str] = []
    for cid in _GOFILE_URL_RE.findall(text):
        if _SAFE_CONTENT_ID_RE.fullmatch(cid) and cid not in seen:
            seen.add(cid)
            result.append(cid)
    return result


def validate_gdrive_url(raw_url: str) -> str | None:
    """Strictly validate a Google Drive URL to prevent SSRF/flag injection."""
    url = raw_url.strip().rstrip(_TRAILING_PUNCT)
    if not url or url.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("https", "http"):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.hostname is None or parts.hostname.lower() != "drive.google.com":
        return None
    if parts.port is not None and parts.port not in (80, 443):
        return None
    if not parts.path or parts.path == "/":
        return None
    return url


def extract_gdrive_urls(text: str) -> list[str]:
    """Extract unique validated Google Drive URLs in appearance order."""
    seen: set[str] = set()
    result: list[str] = []
    for candidate in _URL_CANDIDATE_RE.findall(text):
        validated = validate_gdrive_url(candidate)
        if validated is not None and validated not in seen:
            seen.add(validated)
            result.append(validated)
    return result


def validate_x_url(raw_url: str) -> str | None:
    """Strictly validate an X/Twitter status URL and normalize fx/vx hosts to x.com."""
    url = raw_url.strip().rstrip(_TRAILING_PUNCT)
    if not url or url.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("https", "http"):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    host = (parts.hostname or "").lower()
    if host not in X_ALLOWED_HOSTS:
        return None
    if parts.port is not None and parts.port not in (80, 443):
        return None
    match = _X_STATUS_PATH_RE.fullmatch(parts.path)
    if not match:
        return None
    # Normalize fxtwitter/vxtwitter/twitter and strip /video/<n> or /photo/<n> so yt-dlp accepts GIFs
    user_part, status_id = match.group(1), match.group(2)
    return urlunsplit(("https", "x.com", f"/{user_part}/status/{status_id}", "", ""))


def extract_x_urls(text: str) -> list[str]:
    """Extract unique validated X/Twitter status URLs in appearance order."""
    seen: set[str] = set()
    result: list[str] = []
    for candidate in _URL_CANDIDATE_RE.findall(text):
        validated = validate_x_url(candidate)
        if validated is not None and validated not in seen:
            seen.add(validated)
            result.append(validated)
    return result


def validate_yt_url(raw_url: str) -> str | None:
    """Strictly validate a YouTube watch/shorts/youtu.be URL and normalize to watch?v=<id>."""
    url = raw_url.strip().rstrip(_TRAILING_PUNCT)
    if not url or url.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("https", "http"):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    host = (parts.hostname or "").lower()
    if host not in YT_ALLOWED_HOSTS:
        return None
    if parts.port is not None and parts.port not in (80, 443):
        return None

    video_id: str | None = None
    if host in ("youtu.be", "www.youtu.be"):
        seg = parts.path.strip("/").split("/", 1)[0]
        if _YT_VIDEO_ID_RE.fullmatch(seg):
            video_id = seg
    elif parts.path.rstrip("/") == "/watch":
        v_vals = parse_qs(parts.query).get("v", [])
        if v_vals and _YT_VIDEO_ID_RE.fullmatch(v_vals[0]):
            video_id = v_vals[0]
    else:
        short_match = _YT_SHORTS_PATH_RE.fullmatch(parts.path)
        if short_match:
            video_id = short_match.group(1)

    if video_id is None:
        return None
    return f"https://www.youtube.com/watch?v={video_id}"


def extract_yt_urls(text: str) -> list[str]:
    """Extract unique validated YouTube video URLs in appearance order."""
    seen: set[str] = set()
    result: list[str] = []
    for candidate in _URL_CANDIDATE_RE.findall(text):
        validated = validate_yt_url(candidate)
        if validated is not None and validated not in seen:
            seen.add(validated)
            result.append(validated)
    return result


def is_geo_block_error(message: str) -> bool:
    """Detect YouTube geo-restriction errors from yt-dlp output."""
    lower = message.lower()
    return any(marker in lower for marker in _GEO_BLOCK_MARKERS)


def validate_telegram_url(raw_url: str) -> str | None:
    """Strictly validate a Telegram message link (t.me/c/<id>/<msg>[/<topic>] or t.me/<user>/<msg>)."""
    url = raw_url.strip().rstrip(_TRAILING_PUNCT)
    if not url or url.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("https", "http"):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    host = (parts.hostname or "").lower()
    if host not in TDL_ALLOWED_HOSTS:
        return None
    if parts.port is not None and parts.port not in (80, 443):
        return None

    path = parts.path
    priv_match = _TG_PRIVATE_PATH_RE.fullmatch(path)
    if priv_match:
        channel_id, first_id, second_id = priv_match.group(1), priv_match.group(2), priv_match.group(3)
        norm_path = f"/c/{channel_id}/{first_id}/{second_id}" if second_id else f"/c/{channel_id}/{first_id}"
    else:
        pub_match = _TG_PUBLIC_PATH_RE.fullmatch(path)
        if not pub_match:
            return None
        username, msg_id = pub_match.group(1), pub_match.group(2)
        if username.lower() in _TG_RESERVED_PATHS:
            return None
        norm_path = f"/{username}/{msg_id}"

    qs = parse_qs(parts.query, keep_blank_values=True)
    norm_query = "single" if "single" in qs else ""
    return urlunsplit(("https", "t.me", norm_path, norm_query, ""))


def extract_telegram_urls(text: str) -> list[str]:
    """Extract unique validated Telegram message URLs in appearance order."""
    seen: set[str] = set()
    result: list[str] = []
    for candidate in _URL_CANDIDATE_RE.findall(text):
        validated = validate_telegram_url(candidate)
        if validated is not None and validated not in seen:
            seen.add(validated)
            result.append(validated)
    return result


def parse_telegram_private_link(raw_url: str) -> tuple[str, str] | None:
    """Extract (chat_id, msg_id) from a 2-segment https://t.me/c/<chat_id>/<msg_id> link."""
    validated = validate_telegram_url(raw_url)
    if validated is None:
        return None
    parts = urlsplit(validated)
    match = _TG_PRIVATE_TOPIC_PATH_RE.fullmatch(parts.path)
    if not match:
        return None
    return (match.group(1), match.group(2))


def parse_telegram_chat_topic(raw_url: str) -> tuple[str, str] | None:
    """Extract (chat_id, topic_id) from either /c/<chat>/<topic> or /c/<chat>/<topic>/<msg>."""
    validated = validate_telegram_url(raw_url)
    if validated is None:
        return None
    parts = urlsplit(validated)
    match = _TG_PRIVATE_PATH_RE.fullmatch(parts.path)
    if not match:
        return None
    return (match.group(1), match.group(2))


def normalize_telegram_chat_id(raw_id: object) -> str:
    """Normalize MTProto chat IDs to match t.me/c/<id>/... (strips leading -100)."""
    text = str(raw_id).strip()
    if text.startswith("-100"):
        text = text[4:]
    return text


def parse_course_command(arg: str) -> tuple[str | None, str]:
    """Split `/curso <Nome>` argument into (course_name, remaining_text_with_links).

    Supports:
      - `/curso Python 2026\nhttps://t.me/c/123/1\nhttps://t.me/c/123/2`
      - `/curso Python https://t.me/c/123/1`
      - `/curso Python 2026` (no links yet)
    """
    stripped = arg.strip()
    if not stripped:
        return (None, "")
    lines = stripped.splitlines()
    first_line = lines[0].strip()
    rest_lines = "\n".join(lines[1:]).strip()
    match = _URL_CANDIDATE_RE.search(first_line)
    if match:
        name_part = first_line[: match.start()].strip()
        links_part = first_line[match.start() :].strip()
        if rest_lines:
            links_part = f"{links_part}\n{rest_lines}"
        return (name_part or None, links_part)
    return (first_line or None, rest_lines)


def parse_course_command_with_limit(arg: str) -> tuple[str | None, str, int | None]:
    """Split `/curso [Nome] <link> [N]` into (course_name, links_text, optional_video_limit)."""
    course_name, links_text = parse_course_command(arg)
    if not links_text:
        return (course_name, links_text, None)
    tokens = links_text.split()
    if len(tokens) >= 2 and tokens[-1].isascii() and tokens[-1].isdigit():
        candidate_limit = int(tokens[-1])
        if 1 <= candidate_limit <= 9999:
            trimmed = links_text.rsplit(tokens[-1], 1)[0].strip()
            if extract_telegram_urls(trimmed):
                return (course_name, trimmed, candidate_limit)
    return (course_name, links_text, None)


_TOPIC_VIDEO_EXTS = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v")
_TOPIC_ARCHIVE_EXTS = (".zip", ".7z", ".rar")
_TOPIC_SPLIT_ARCHIVE_RE = re.compile(r"\.(?:zip|7z)\.(?:00[1-9]|0[1-9]\d|[1-9]\d\d)$", re.IGNORECASE)


def classify_topic_message_file(filename: str) -> str:
    """Classify a tdl exported message filename as 'videos', 'zips', or 'others'."""
    lower = str(filename or "").strip().lower()
    if lower.endswith(_TOPIC_VIDEO_EXTS):
        return "videos"
    if lower.endswith(_TOPIC_ARCHIVE_EXTS) or _TOPIC_SPLIT_ARCHIVE_RE.search(lower):
        return "zips"
    return "others"


def sort_topic_messages(messages: list[dict[str, object]]) -> list[dict[str, object]]:
    """Return topic messages sorted ascending by numeric message ID (chronological order)."""
    valid: list[dict[str, object]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        mid = msg.get("id")
        if type(mid) is int:
            valid.append(msg)
    return sorted(valid, key=lambda m: int(m["id"]))  # type: ignore[arg-type]


def build_topic_inventory(
    messages: list[dict[str, object]],
    already_done_ids: set[int] | None = None,
) -> dict[str, int]:
    """Compute counts of videos, zips, and others (total and already downloaded)."""
    sorted_msgs = sort_topic_messages(messages)
    done = set(already_done_ids or ())
    counts = {
        "videos": 0,
        "zips": 0,
        "others": 0,
        "done_videos": 0,
        "done_zips": 0,
        "done_others": 0,
    }
    for msg in sorted_msgs:
        cat = classify_topic_message_file(str(msg.get("file") or ""))
        counts[cat] += 1
        if int(msg["id"]) in done:  # type: ignore[arg-type]
            counts[f"done_{cat}"] += 1
    total = counts["videos"] + counts["zips"] + counts["others"]
    done_total = counts["done_videos"] + counts["done_zips"] + counts["done_others"]
    return {
        **counts,
        "total": total,
        "done_total": done_total,
        "remaining_total": max(0, total - done_total),
    }


def format_topic_inventory(inventory: dict[str, int]) -> str:
    """Format a crisp Portuguese summary line for a topic inventory."""
    v = int(inventory.get("videos", 0))
    z = int(inventory.get("zips", 0))
    o = int(inventory.get("others", 0))
    t = int(inventory.get("total", v + z + o))
    dv = int(inventory.get("done_videos", 0))
    dz = int(inventory.get("done_zips", 0))
    do = int(inventory.get("done_others", 0))
    dt = int(inventory.get("done_total", dv + dz + do))
    line = f"🎬 {v} vídeos · 📦 {z} zips · 📄 {o} outros (total: {t})"
    if dt > 0:
        line += f"\n✅ Já baixados: {dt} arquivo(s) ({dv} vídeos · {dz} zips · {do} outros)"
    return line


def select_topic_batch(
    messages: list[dict[str, object]],
    mode: str = "all",
    limit: int | None = None,
    already_done_ids: set[int] | None = None,
) -> list[dict[str, object]]:
    """Select topic messages to download in chronological order, skipping already_done_ids.

    Modes:
      - "videos_zips": first `limit` videos (chronological) PLUS all zips and others, minus already_done_ids.
      - "zips_only": all zips and others, minus already_done_ids.
      - "all": all messages, minus already_done_ids.
    """
    sorted_msgs = sort_topic_messages(messages)
    done = set(already_done_ids or ())
    if mode == "videos_zips":
        videos = [m for m in sorted_msgs if classify_topic_message_file(str(m.get("file") or "")) == "videos"]
        selected_videos = videos[:limit] if (limit is not None and limit >= 0) else videos
        target_ids = {int(m["id"]) for m in selected_videos}  # type: ignore[arg-type]
        for m in sorted_msgs:
            if classify_topic_message_file(str(m.get("file") or "")) in ("zips", "others"):
                target_ids.add(int(m["id"]))  # type: ignore[arg-type]
        return [m for m in sorted_msgs if int(m["id"]) in target_ids and int(m["id"]) not in done]  # type: ignore[arg-type]
    if mode == "zips_only":
        return [
            m
            for m in sorted_msgs
            if classify_topic_message_file(str(m.get("file") or "")) in ("zips", "others")
            and int(m["id"]) not in done  # type: ignore[arg-type]
        ]
    if mode == "all":
        return [m for m in sorted_msgs if int(m["id"]) not in done]  # type: ignore[arg-type]
    raise ValueError(f"Modo de lote inválido: {mode}")


def encode_topic_job_target(url: str, *, mode: str = "all", limit: int | None = None) -> str:
    """Encode a telegram topic job target with optional batch mode/limit."""
    if mode == "all" and limit is None:
        return url
    return json.dumps({"url": url, "mode": mode, "limit": limit}, ensure_ascii=False)


def decode_topic_job_target(raw: str) -> tuple[str, str, int | None]:
    """Decode a telegram job target back into (url, mode, limit)."""
    stripped = str(raw).strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            if isinstance(data, dict) and isinstance(data.get("url"), str):
                mode = str(data.get("mode") or "all")
                raw_lim = data.get("limit")
                lim = int(raw_lim) if type(raw_lim) is int and raw_lim >= 0 else None
                return (data["url"], mode, lim)
        except (ValueError, TypeError):
            pass
    return (stripped, "all", None)


def _redact_proxy_secret(message: str, proxy: str) -> str:
    if not proxy:
        return message
    redacted = message.replace(proxy, "<YT_PROXY>")
    try:
        parts = urlsplit(proxy)
        if parts.password:
            redacted = redacted.replace(parts.password, "***")
    except ValueError:
        pass
    return redacted


def is_gofile_download_url(url: str) -> bool:
    """Ensure a Gofile file download link uses HTTPS on a gofile.io domain."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    if parts.scheme != "https":
        return False
    if parts.username is not None or parts.password is not None:
        return False
    host = (parts.hostname or "").lower()
    return host == "gofile.io" or host.endswith(".gofile.io")


def parse_download_requests(
    text: str,
    data_mount: Path = DATA_MOUNT,
    *,
    course_name: str | None = None,
) -> list[DownloadRequest]:
    """Detect Gofile, Google Drive, X/Twitter, YouTube, and Telegram links in user text."""
    dest = resolve_destination(text, data_mount=data_mount)
    x_dest = data_mount / X_DOWNLOAD_SUBDIR
    yt_dest = data_mount / YT_DOWNLOAD_SUBDIR
    tg_dest = resolve_course_destination(course_name, data_mount=data_mount)
    requests: list[DownloadRequest] = []
    for cid in extract_gofile_ids(text):
        requests.append(DownloadRequest(kind="gofile", target=cid, dest=dest))
    for url in extract_gdrive_urls(text):
        requests.append(DownloadRequest(kind="gdrive", target=url, dest=dest))
    for url in extract_x_urls(text):
        requests.append(DownloadRequest(kind="x", target=url, dest=x_dest))
    for url in extract_yt_urls(text):
        requests.append(DownloadRequest(kind="yt", target=url, dest=yt_dest))
    for url in extract_telegram_urls(text):
        requests.append(DownloadRequest(kind="telegram", target=url, dest=tg_dest))
    return requests


def build_gdown_argv(gdown_bin: Path, url: str, dest: Path) -> list[str]:
    """Build a shell=False argv for gdown."""
    validated = validate_gdrive_url(url)
    if validated is None:
        raise DownloadError("URL do Google Drive inválida.")
    parts = urlsplit(validated)
    is_folder = "/folders/" in parts.path
    if is_folder:
        return [str(gdown_bin), "--folder", validated, "-O", str(dest)]
    return [str(gdown_bin), "--fuzzy", validated, "-O", f"{dest}/"]


def build_ytdlp_argv(ytdlp_bin: Path, url: str, dest: Path) -> list[str]:
    """Build a shell=False argv for yt-dlp targeting MP4/H.264-friendly output for X/Twitter."""
    validated = validate_x_url(url)
    if validated is None:
        raise DownloadError("URL do X/Twitter inválida.")
    return [
        str(ytdlp_bin),
        "--no-playlist",
        "--restrict-filenames",
        "--no-part",
        "-f",
        X_VIDEO_FORMAT,
        "--merge-output-format",
        "mp4",
        "-P",
        str(dest),
        "-o",
        "%(uploader)s_%(id)s.%(ext)s",
        "--print",
        "after_move:filepath",
        "--",
        validated,
    ]


def build_yt_ytdlp_argv(
    ytdlp_bin: Path,
    url: str,
    dest: Path,
    *,
    proxy: str = "",
) -> list[str]:
    """Build a shell=False argv for yt-dlp targeting H.264/MP4 <=1080p for YouTube."""
    validated = validate_yt_url(url)
    if validated is None:
        raise DownloadError("URL do YouTube inválida.")
    argv = [
        str(ytdlp_bin),
        "--no-playlist",
        "--restrict-filenames",
        "--no-part",
        "--geo-bypass",
        "-f",
        YT_VIDEO_FORMAT,
        "--merge-output-format",
        "mp4",
        "-P",
        str(dest),
        "-o",
        "%(title).80s_%(id)s.%(ext)s",
        "--print",
        "after_move:filepath",
    ]
    clean_proxy = proxy.strip()
    if clean_proxy:
        argv.extend(["--proxy", clean_proxy])
    argv.extend(["--", validated])
    return argv


def build_tdl_argv(
    tdl_bin: Path,
    url: str,
    dest: Path,
    *,
    storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
) -> list[str]:
    """Build a shell=False argv for tdl with conservative concurrency to avoid FloodWait."""
    validated = validate_telegram_url(url)
    if validated is None:
        raise DownloadError("URL do Telegram inválida.")
    return [
        str(tdl_bin),
        "--storage",
        f"type=file,path={storage_path}",
        "dl",
        "-u",
        validated,
        "-d",
        str(dest),
        "--threads",
        "2",
        "--limit",
        "1",
        "--continue",
        "--skip-same",
    ]


def build_tdl_export_argv(
    tdl_bin: Path,
    chat_id: str,
    reply_id: str,
    output_file: Path,
    *,
    storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
) -> list[str]:
    """Build a shell=False argv for tdl chat export on a forum topic reply ID."""
    return [
        str(tdl_bin),
        "--storage",
        f"type=file,path={storage_path}",
        "chat",
        "export",
        "-c",
        chat_id,
        "--reply",
        reply_id,
        "-o",
        str(output_file),
    ]


def build_tdl_file_argv(
    tdl_bin: Path,
    export_file: Path,
    dest: Path,
    *,
    storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
) -> list[str]:
    """Build a shell=False argv for tdl dl from an exported JSON message list."""
    return [
        str(tdl_bin),
        "--storage",
        f"type=file,path={storage_path}",
        "dl",
        "-f",
        str(export_file),
        "-d",
        str(dest),
        "--threads",
        "2",
        "--limit",
        "1",
        "--continue",
        "--skip-same",
    ]


def is_tdl_session_error(message: str) -> bool:
    """Detect missing/expired tdl login session errors."""
    lower = message.lower()
    return any(marker in lower for marker in _TDL_NOT_LOGGED_IN_MARKERS)


def is_tdl_invalid_message_error(message: str) -> bool:
    """Detect tdl errors caused by passing a forum topic ID to `tdl dl -u`."""
    return "invalid message" in message.lower()


def parse_floodwait_seconds(message: str) -> int | None:
    """Detect MTProto FloodWait in tdl output and return cooldown seconds (default 600s)."""
    if not message:
        return None
    lower = message.lower()
    if (
        "floodwait" not in lower
        and "flood_wait" not in lower
        and "flood wait" not in lower
        and "retry after" not in lower
    ):
        return None
    for pat in _FLOODWAIT_PATTERNS:
        m = pat.search(message)
        if m:
            try:
                secs = int(m.group(1))
            except ValueError:
                continue
            if secs > 0:
                return min(secs, 86400)
    return FLOODWAIT_DEFAULT_SECONDS


def build_tdl_chat_ls_argv(
    tdl_bin: Path,
    *,
    storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
) -> list[str]:
    """Build a shell=False argv for `tdl chat ls -o json`."""
    return [
        str(tdl_bin),
        "--storage",
        f"type=file,path={storage_path}",
        "chat",
        "ls",
        "-o",
        "json",
    ]


def build_tdl_up_argv(
    tdl_bin: Path,
    filepath: Path,
    *,
    storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
) -> list[str]:
    """Build a shell=False argv for `tdl up` to Saved Messages with conservative concurrency."""
    return [
        str(tdl_bin),
        "--storage",
        f"type=file,path={storage_path}",
        "up",
        "-p",
        str(filepath),
        "-t",
        "2",
        "-l",
        "1",
    ]


def parse_tdl_chat_ls_json(raw_json: str) -> list[tuple[str, str, str, str]]:
    """Parse `tdl chat ls -o json` output into (chat_id, chat_title, topic_id, topic_title) tuples."""
    try:
        data = json.loads(raw_json)
    except (TypeError, ValueError) as exc:
        raise DownloadError(f"JSON inválido de tdl chat ls: {exc}") from None

    if isinstance(data, dict):
        items = data.get("chats") if isinstance(data.get("chats"), list) else []
    elif isinstance(data, list):
        items = data
    else:
        raise DownloadError("Formato inesperado de tdl chat ls.")

    rows: list[tuple[str, str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for chat in items:
        if not isinstance(chat, dict):
            continue
        raw_cid = chat.get("id")
        if raw_cid is None:
            continue
        chat_id = normalize_telegram_chat_id(raw_cid)
        if not chat_id or not chat_id.isascii() or not chat_id.isdigit():
            continue
        chat_title = str(
            chat.get("visible_name")
            or chat.get("title")
            or chat.get("name")
            or chat.get("username")
            or chat_id
        ).strip()
        topics = chat.get("topics")
        if not isinstance(topics, list):
            continue
        for topic in topics:
            if not isinstance(topic, dict):
                continue
            raw_tid = topic.get("id")
            if raw_tid is None:
                continue
            topic_id = str(raw_tid).strip()
            if not topic_id or not topic_id.isascii() or not topic_id.isdigit():
                continue
            topic_title = str(
                topic.get("title")
                or topic.get("name")
                or topic.get("topic_title")
                or f"topico-{topic_id}"
            ).strip()
            key = (chat_id, topic_id)
            if key in seen:
                continue
            seen.add(key)
            rows.append((chat_id, chat_title, topic_id, topic_title))
    return rows


def _format_size(num_bytes: int) -> str:
    size = float(max(0, num_bytes))
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024.0 or unit == "GiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} GiB"


def _set_media_permissions(path: Path) -> None:
    try:
        if path.is_dir():
            os.chmod(path, 0o2775)
        elif path.is_file():
            os.chmod(path, 0o664)
    except OSError:
        pass


def _make_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _set_media_permissions(path)


def _compute_gofile_wt(token: str, now: float | None = None) -> str:
    time_slot = int(time.time() if now is None else now) // 14400
    raw = f"{GOFILE_UA}::en-US::{token}::{time_slot}::12af056dacea0b".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _http_json(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, timeout: int = 30) -> dict:
    req = Request(url, method=method, headers=headers or {})
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024)
    except HTTPError as exc:
        body = exc.read(300).decode("utf-8", errors="replace")
        raise DownloadError(f"HTTP {exc.code}: {body}") from None
    except (URLError, OSError) as exc:
        raise DownloadError(f"Erro de rede: {exc}") from None
    import json

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DownloadError("Resposta JSON inválida da API Gofile") from exc
    if not isinstance(data, dict):
        raise DownloadError("Resposta inesperada da API Gofile")
    return data


def download_gofile(
    content_id: str,
    dest: Path,
    *,
    timeout: int = DOWNLOAD_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> list[Path]:
    """Download all files from a Gofile content ID using Python stdlib."""
    if not _SAFE_CONTENT_ID_RE.fullmatch(content_id):
        raise DownloadError("ID do Gofile inválido.")

    acc = _http_json(
        f"{GOFILE_API_BASE}/accounts",
        method="POST",
        headers={"User-Agent": GOFILE_UA},
        timeout=30,
    )
    if acc.get("status") != "ok" or not isinstance(acc.get("data"), dict):
        raise DownloadError(f"Falha ao criar sessão Gofile: {acc.get('status', 'erro')}")
    token = acc["data"].get("token")
    if not isinstance(token, str) or not token.strip():
        raise DownloadError("Token Gofile ausente na resposta.")

    wt_dynamic = _compute_gofile_wt(token)
    data: dict | None = None
    last_err = ""
    query = urlencode({"cache": "true", "wt": wt_dynamic, "page": 1, "pageSize": 1000})
    for wt in (wt_dynamic, GOFILE_FALLBACK_WT):
        if wt != wt_dynamic:
            query = urlencode({"cache": "true", "wt": wt, "page": 1, "pageSize": 1000})
        url = f"{GOFILE_API_BASE}/contents/{content_id}?{query}"
        headers = {
            "User-Agent": GOFILE_UA,
            "Authorization": f"Bearer {token}",
            "X-Website-Token": wt,
            "X-BL": "en-US",
        }
        try:
            payload = _http_json(url, method="GET", headers=headers, timeout=30)
        except DownloadError as exc:
            last_err = str(exc)
            continue
        if payload.get("status") == "ok" and isinstance(payload.get("data"), dict):
            data = payload["data"]
            break
        last_err = str(payload.get("status", "erro"))

    if data is None:
        raise DownloadError(f"Gofile API falhou: {last_err}")

    children = data.get("children", {})
    items = list(children.values()) if isinstance(children, dict) else (list(children) if isinstance(children, list) else [])
    folder_name = sanitize_filename(str(data.get("name") or content_id), fallback=content_id)
    target_dir = dest / folder_name if len(items) > 1 else dest
    _make_dir(target_dir)

    downloaded: list[Path] = []
    last_report = 0.0
    for item in items:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadError("Download cancelado.")
        if not isinstance(item, dict) or item.get("type") != "file":
            continue
        file_url = item.get("link")
        if not isinstance(file_url, str) or not is_gofile_download_url(file_url):
            continue
        fname = sanitize_filename(str(item.get("name") or "download.bin"))
        part_path = target_dir / f"{fname}.part"
        out_path = target_dir / fname

        req = Request(
            file_url,
            method="GET",
            headers={"User-Agent": GOFILE_UA, "Cookie": f"accountToken={token}"},
        )
        received = 0
        try:
            with urlopen(req, timeout=timeout) as resp, part_path.open("wb") as fh:
                total = 0
                try:
                    total = int(resp.headers.get("Content-Length") or "0")
                except ValueError:
                    total = 0
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        part_path.unlink(missing_ok=True)
                        raise DownloadError("Download cancelado.")
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
                    received += len(chunk)
                    now = time.monotonic()
                    if on_progress is not None and (now - last_report) >= PROGRESS_EDIT_INTERVAL_SECONDS:
                        last_report = now
                        pct = f" ({int((received / total) * 100)}%)" if total > 0 else ""
                        on_progress(f"⬇️ {fname}: {_format_size(received)}{pct}")
        except (HTTPError, URLError, OSError) as exc:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise DownloadError(f"Falha ao baixar {fname}: {exc}") from None

        part_path.replace(out_path)
        _set_media_permissions(out_path)
        downloaded.append(out_path)

    return downloaded


def _run_cancellable_subprocess(
    argv: list[str],
    *,
    env: dict[str, str],
    timeout: int,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
) -> tuple[int, str, str]:
    try:
        proc = subprocess.Popen(
            argv,
            shell=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
    except OSError as exc:
        raise DownloadError(f"Falha ao executar {Path(argv[0]).name}: {exc}") from None

    if on_proc is not None:
        on_proc(proc)
    deadline = time.monotonic() + timeout
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                raise DownloadError("Download cancelado.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                proc.wait(timeout=5)
                raise DownloadError(f"Tempo limite ({timeout}s) excedido no download.")
            try:
                stdout, stderr = proc.communicate(timeout=min(1.0, remaining))
                return proc.returncode, stdout or "", stderr or ""
            except subprocess.TimeoutExpired:
                continue
    finally:
        if on_proc is not None:
            on_proc(None)


def download_gdrive(
    url: str,
    dest: Path,
    *,
    gdown_bin: Path = DEFAULT_GDOWN_BIN,
    timeout: int = DOWNLOAD_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
) -> None:
    """Download a Google Drive file or folder via the existing gdown CLI (shell=False)."""
    if not gdown_bin.is_file():
        raise DownloadError(f"Utilitário gdown não encontrado em {gdown_bin}.")
    _make_dir(dest)
    argv = build_gdown_argv(gdown_bin, url, dest)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/tmp",
        "XDG_CACHE_HOME": "/tmp/gdown-cache",
        "LANG": "C.UTF-8",
    }
    rc, stdout, stderr = _run_cancellable_subprocess(
        argv,
        env=env,
        timeout=timeout,
        cancel_event=cancel_event,
        on_proc=on_proc,
    )
    if rc != 0:
        tail = (stdout + stderr).strip()[-1000:]
        raise DownloadError(tail or f"gdown saiu com código {rc}")

    for entry in dest.iterdir():
        _set_media_permissions(entry)


def _is_twimg_media_url(url: str) -> bool:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return False
    host = (parts.hostname or "").lower()
    return host == "twimg.com" or host.endswith(".twimg.com")


def download_x_via_fxtwitter(
    url: str,
    dest: Path,
    *,
    timeout: int = 60,
    cancel_event: threading.Event | None = None,
) -> list[Path]:
    """Fallback downloader using api.fxtwitter.com for X GIF/video tweets."""
    validated = validate_x_url(url)
    if validated is None:
        raise DownloadError("URL do X/Twitter inválida.")
    parts = urlsplit(validated)
    api_url = f"{FXTWITTER_API_BASE}{parts.path}"
    payload = _http_json(api_url, method="GET", headers={"User-Agent": GOFILE_UA}, timeout=30)
    tweet = payload.get("tweet")
    if not isinstance(tweet, dict):
        raise DownloadError("Resposta inesperada da API fxtwitter.")
    media = tweet.get("media") if isinstance(tweet.get("media"), dict) else {}
    items = media.get("videos") if isinstance(media.get("videos"), list) and media.get("videos") else media.get("all")
    if not isinstance(items, list):
        return []

    author_raw = ""
    author = tweet.get("author")
    if isinstance(author, dict):
        author_raw = str(author.get("screen_name") or author.get("name") or "")
    safe_author = re.sub(r"[^A-Za-z0-9_.-]+", "_", author_raw).strip("_") or "x"

    _make_dir(dest)
    downloaded: list[Path] = []
    for item in items:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadError("Download cancelado.")
        if not isinstance(item, dict):
            continue
        if item.get("type") not in ("video", "gif"):
            continue
        media_url = item.get("url")
        if not isinstance(media_url, str) or not _is_twimg_media_url(media_url):
            continue
        media_id = re.sub(r"[^0-9A-Za-z_-]+", "", str(item.get("id") or tweet.get("id") or "media"))
        fname = sanitize_filename(f"{safe_author}_{media_id}.mp4", fallback="x_media.mp4")
        part_path = dest / f"{fname}.part"
        out_path = dest / fname
        req = Request(media_url, method="GET", headers={"User-Agent": GOFILE_UA})
        try:
            with urlopen(req, timeout=timeout) as resp, part_path.open("wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        part_path.unlink(missing_ok=True)
                        raise DownloadError("Download cancelado.")
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
        except (HTTPError, URLError, OSError) as exc:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise DownloadError(f"Falha no fallback fxtwitter ({fname}): {exc}") from None
        part_path.replace(out_path)
        _set_media_permissions(out_path)
        downloaded.append(out_path)
    return downloaded


def _collect_ytdlp_files(stdout: str, dest: Path) -> list[Path]:
    downloaded: list[Path] = []
    dest_resolved = dest.resolve()
    for line in stdout.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        path = Path(candidate)
        try:
            if path.is_file() and path.resolve().parent == dest_resolved:
                _set_media_permissions(path)
                downloaded.append(path)
        except OSError:
            continue
    return downloaded


def download_x_video(
    url: str,
    dest: Path,
    *,
    ytdlp_bin: Path = DEFAULT_YTDLP_BIN,
    timeout: int = X_DOWNLOAD_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
) -> list[Path]:
    """Download an X/Twitter video or GIF via yt-dlp (shell=False), with fxtwitter fallback."""
    if not ytdlp_bin.is_file():
        raise DownloadError(f"Utilitário yt-dlp não encontrado em {ytdlp_bin}.")
    _make_dir(dest)
    argv = build_ytdlp_argv(ytdlp_bin, url, dest)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "XDG_CACHE_HOME": "/tmp/ytdlp-cache",
        "LANG": "C.UTF-8",
    }
    rc, stdout, stderr = _run_cancellable_subprocess(
        argv,
        env=env,
        timeout=timeout,
        cancel_event=cancel_event,
        on_proc=on_proc,
    )
    if rc != 0:
        tail = (stderr or stdout).strip()[-1000:]
        if "is not a video" in tail.lower() or "no video could be found" in tail.lower():
            logging.info("yt-dlp rejected X media (%s); trying fxtwitter fallback", tail[:160])
            fallback_files = download_x_via_fxtwitter(url, dest, cancel_event=cancel_event)
            if fallback_files:
                return fallback_files
        raise DownloadError(tail or f"yt-dlp saiu com código {rc}")

    return _collect_ytdlp_files(stdout, dest)


def download_yt_video(
    url: str,
    dest: Path,
    *,
    ytdlp_bin: Path = DEFAULT_YTDLP_BIN,
    proxy: str = "",
    timeout: int = YT_DOWNLOAD_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
) -> list[Path]:
    """Download a YouTube video via yt-dlp (shell=False) with --geo-bypass and optional YT_PROXY."""
    if not ytdlp_bin.is_file():
        raise DownloadError(f"Utilitário yt-dlp não encontrado em {ytdlp_bin}.")
    _make_dir(dest)
    clean_proxy = proxy.strip()
    argv = build_yt_ytdlp_argv(ytdlp_bin, url, dest, proxy=clean_proxy)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "XDG_CACHE_HOME": "/tmp/ytdlp-cache",
        "LANG": "C.UTF-8",
    }
    rc, stdout, stderr = _run_cancellable_subprocess(
        argv,
        env=env,
        timeout=timeout,
        cancel_event=cancel_event,
        on_proc=on_proc,
    )
    if rc != 0:
        tail = _redact_proxy_secret((stderr or stdout).strip()[-1000:], clean_proxy)
        if is_geo_block_error(tail) and not clean_proxy:
            raise DownloadError(
                "Vídeo bloqueado por região no IP do servidor (Brasil).\n"
                "Para baixar vídeos com bloqueio geográfico, configure YT_PROXY em "
                "/etc/default/brina-telegram-bot (ex: socks5h://... ou http://... fora do BR) "
                "ou use um exit node não-BR."
            )
        raise DownloadError(tail or f"yt-dlp saiu com código {rc}")

    return _collect_ytdlp_files(stdout, dest)


def _snapshot_dir_files(dest: Path) -> dict[Path, tuple[int, int]]:
    snap: dict[Path, tuple[int, int]] = {}
    try:
        for entry in dest.iterdir():
            if entry.is_file():
                st = entry.stat()
                snap[entry] = (st.st_size, st.st_mtime_ns)
    except OSError:
        pass
    return snap


def _collect_changed_files(dest: Path, before: dict[Path, tuple[int, int]]) -> list[Path]:
    changed: list[Path] = []
    try:
        for entry in sorted(dest.iterdir()):
            if not entry.is_file():
                continue
            st = entry.stat()
            prev = before.get(entry)
            if prev is None or prev != (st.st_size, st.st_mtime_ns):
                _set_media_permissions(entry)
                changed.append(entry)
    except OSError:
        pass
    return changed


def _raise_if_tdl_session_error(tail: str, storage_path: Path) -> None:
    if is_tdl_session_error(tail):
        raise DownloadError(
            "Sessão do tdl ausente ou expirada.\n"
            f"Reautentique no servidor em {storage_path}:\n"
            f"tdl --storage type=file,path={storage_path} login"
        )


def _check_mtproto_cooldown(state: object | None) -> None:
    if state is None:
        return
    remaining = int(state.mtproto_cooldown_remaining())
    if remaining > 0:
        raise FloodWaitError(
            remaining,
            f"⏳ Cooldown MTProto (FloodWait) ativo por mais {remaining}s. "
            "Aguarde antes de rodar novos comandos tdl.",
        )


def _record_floodwait_if_detected(
    tail: str,
    state: object | None,
    *,
    now: float | None = None,
) -> None:
    wait_seconds = parse_floodwait_seconds(tail)
    if wait_seconds is None:
        return
    if state is not None:
        ts = time.time() if now is None else now
        state.set_mtproto_cooldown_until(ts + wait_seconds)
    raise FloodWaitError(
        wait_seconds,
        f"⏳ Telegram retornou FloodWait ({wait_seconds}s). "
        "Fila tdl pausada automaticamente até o fim do cooldown.",
    )


def refresh_telegram_catalog(
    state: object,
    *,
    tdl_bin: Path = DEFAULT_TDL_BIN,
    storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
    force: bool = False,
    timeout: int = TDL_CHAT_LS_TIMEOUT_SECONDS,
    cooldown_seconds: int = CATALOG_REFRESH_COOLDOWN_SECONDS,
    clock: Callable[[], float] = time.time,
) -> tuple[bool, str]:
    """Run `tdl chat ls -o json` manually (24h cooldown unless force=True) and cache forum topics."""
    remaining = int(state.mtproto_cooldown_remaining())
    if remaining > 0:
        return (
            False,
            f"⏳ Cooldown MTProto (FloodWait) ativo por mais {remaining}s. Catálogo não atualizado.",
        )

    now = clock()
    if not force:
        last_raw = state.get_meta("catalog_last_refresh_at")
        if last_raw is not None:
            try:
                elapsed = now - float(last_raw)
            except ValueError:
                elapsed = cooldown_seconds
            if 0 <= elapsed < cooldown_seconds:
                wait_h = max(1, int((cooldown_seconds - elapsed + 3599) // 3600))
                return (
                    False,
                    f"⏳ Catálogo atualizado recentemente (cooldown de 24h; faltam ~{wait_h}h).\n"
                    "Use /catalogo atualizar force se precisar atualizar agora.",
                )

    if not tdl_bin.is_file():
        return (False, f"Utilitário tdl não encontrado em {tdl_bin}.")
    if not storage_path.exists():
        return (
            False,
            "Sessão do tdl não configurada ainda.\n"
            f"tdl --storage type=file,path={storage_path} login",
        )

    argv = build_tdl_chat_ls_argv(tdl_bin, storage_path=storage_path)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "XDG_CACHE_HOME": "/tmp/tdl-cache",
        "LANG": "C.UTF-8",
    }
    try:
        rc, stdout, stderr = _run_cancellable_subprocess(argv, env=env, timeout=timeout)
    except DownloadError as exc:
        return (False, str(exc))

    if rc != 0:
        tail = (stderr or stdout).strip()[-1000:]
        try:
            _record_floodwait_if_detected(tail, state, now=now)
            _raise_if_tdl_session_error(tail, storage_path)
        except DownloadError as exc:
            return (False, str(exc))
        return (False, f"❌ tdl chat ls falhou: {tail or f'código {rc}'}")

    try:
        rows = parse_tdl_chat_ls_json(stdout)
    except DownloadError as exc:
        return (False, f"❌ {exc}")

    count = int(state.replace_telegram_topics(rows))
    state.set_meta("catalog_last_refresh_at", f"{now:.3f}")
    return (True, f"✅ Catálogo local atualizado: {count} tópico(s) indexado(s). Use /buscar <termo>.")


def _canonical_upload_roots(data_mount: Path = DATA_MOUNT) -> list[Path]:
    roots: list[Path] = []
    for rel in ALLOWED_UPLOAD_ROOTS:
        root = (data_mount / rel).resolve(strict=False)
        roots.append(root)
    return roots


def validate_upload_path(
    path: Path | str,
    *,
    data_mount: Path = DATA_MOUNT,
    max_bytes: int = MAX_TDL_UPLOAD_BYTES,
) -> Path:
    """Strictly validate a file path for `tdl up` (canonical, no symlink, inside allowed roots, <= 2 GiB)."""
    candidate = Path(path)
    if candidate.is_symlink():
        raise DownloadError("Arquivo rejeitado: symlinks não são permitidos.")
    # Reject any symlink parent component between data_mount and candidate
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        raise DownloadError("Arquivo não encontrado.") from None

    if not resolved.is_file():
        raise DownloadError("O caminho selecionado não é um arquivo regular.")

    roots = _canonical_upload_roots(data_mount)
    if not any(resolved.is_relative_to(r) for r in roots):
        raise DownloadError("Arquivo fora das pastas permitidas para envio.")

    # Ensure raw candidate path matches canonical path inside allowed roots (no hidden symlink hop)
    try:
        raw_abs = Path(os.path.abspath(str(candidate)))
        cur = raw_abs
        mount_abs = Path(os.path.abspath(str(data_mount)))
        while cur != mount_abs and cur != cur.parent:
            if cur.is_symlink():
                raise DownloadError("Caminho rejeitado: diretório symlink não permitido.")
            cur = cur.parent
    except OSError:
        raise DownloadError("Falha ao validar caminho do arquivo.") from None

    try:
        size = resolved.stat().st_size
    except OSError:
        raise DownloadError("Falha ao ler tamanho do arquivo.") from None
    if size <= 0:
        raise DownloadError("Arquivo vazio não pode ser enviado.")
    if size > max_bytes:
        raise DownloadError(
            f"Arquivo excede o limite de {_format_size(max_bytes)} ({_format_size(size)})."
        )
    return resolved


def search_local_upload_files(
    term: str,
    *,
    data_mount: Path = DATA_MOUNT,
    max_results: int = 5,
    max_bytes: int = MAX_TDL_UPLOAD_BYTES,
) -> list[dict[str, object]]:
    """Search allowed local media roots for files matching term (no symlink traversal)."""
    cleaned = term.strip()
    if not cleaned or ".." in cleaned or "\x00" in cleaned:
        return []
    needle = cleaned.lower()
    matches: list[dict[str, object]] = []
    roots = _canonical_upload_roots(data_mount)

    for rel in ALLOWED_UPLOAD_ROOTS:
        root_dir = data_mount / rel
        if not root_dir.is_dir() or root_dir.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
            dp = Path(dirpath)
            # Prune hidden and symlink directories
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and not (dp / d).is_symlink()
            )
            for fname in sorted(filenames):
                if fname.startswith("."):
                    continue
                if needle not in fname.lower():
                    continue
                fpath = dp / fname
                if fpath.is_symlink():
                    continue
                try:
                    resolved = fpath.resolve(strict=True)
                    if not any(resolved.is_relative_to(r) for r in roots):
                        continue
                    st = resolved.stat()
                    if not os.path.isfile(resolved):
                        continue
                    matches.append(
                        {
                            "path": resolved,
                            "name": fname,
                            "size": int(st.st_size),
                            "oversized": int(st.st_size) > max_bytes,
                        }
                    )
                except OSError:
                    continue
                if len(matches) >= max_results:
                    return matches
    return matches


def upload_telegram_via_tdl(
    filepath: Path,
    *,
    data_mount: Path = DATA_MOUNT,
    state: object | None = None,
    tdl_bin: Path = DEFAULT_TDL_BIN,
    storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
    timeout: int = TDL_UPLOAD_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
    clock: Callable[[], float] = time.time,
) -> Path:
    """Upload a validated local file (<= 2 GiB) to Saved Messages via `tdl up`."""
    _check_mtproto_cooldown(state)
    validated = validate_upload_path(filepath, data_mount=data_mount)
    if not tdl_bin.is_file():
        raise DownloadError(f"Utilitário tdl não encontrado em {tdl_bin}.")
    if not storage_path.exists():
        raise DownloadError(
            "Sessão do tdl não configurada ainda.\n"
            f"tdl --storage type=file,path={storage_path} login"
        )
    argv = build_tdl_up_argv(tdl_bin, validated, storage_path=storage_path)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "XDG_CACHE_HOME": "/tmp/tdl-cache",
        "LANG": "C.UTF-8",
    }
    rc, stdout, stderr = _run_cancellable_subprocess(
        argv,
        env=env,
        timeout=timeout,
        cancel_event=cancel_event,
        on_proc=on_proc,
    )
    if rc != 0:
        tail = (stderr or stdout).strip()[-1000:]
        _record_floodwait_if_detected(tail, state, now=clock())
        _raise_if_tdl_session_error(tail, storage_path)
        raise DownloadError(tail or f"tdl up saiu com código {rc}")
    return validated


def download_telegram_via_tdl(
    url: str,
    dest: Path,
    *,
    state: object | None = None,
    confirm_topic: bool = False,
    batch_mode: str = "all",
    batch_limit: int | None = None,
    requested_limit: int | None = None,
    tdl_bin: Path = DEFAULT_TDL_BIN,
    storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
    timeout: int = TDL_DOWNLOAD_TIMEOUT_SECONDS,
    export_timeout: int = TDL_TOPIC_EXPORT_TIMEOUT_SECONDS,
    topic_timeout: int = TDL_TOPIC_DOWNLOAD_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
    clock: Callable[[], float] = time.time,
) -> list[Path]:
    """Download a Telegram message/media or forum topic via tdl (shell=False)."""
    _check_mtproto_cooldown(state)
    if not tdl_bin.is_file():
        raise DownloadError(f"Utilitário tdl não encontrado em {tdl_bin}.")
    if not storage_path.exists():
        raise DownloadError(
            "Sessão do tdl não configurada ainda.\n"
            f"Faça login no servidor gravando a sessão em {storage_path} "
            f"(ex: tdl --storage type=file,path={storage_path} login)."
        )
    _make_dir(dest)
    before = _snapshot_dir_files(dest)
    argv = build_tdl_argv(tdl_bin, url, dest, storage_path=storage_path)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "XDG_CACHE_HOME": "/tmp/tdl-cache",
        "LANG": "C.UTF-8",
    }
    rc, stdout, stderr = _run_cancellable_subprocess(
        argv,
        env=env,
        timeout=timeout,
        cancel_event=cancel_event,
        on_proc=on_proc,
    )
    if rc != 0:
        tail = (stderr or stdout).strip()[-1000:]
        _record_floodwait_if_detected(tail, state, now=clock())
        _raise_if_tdl_session_error(tail, storage_path)
        topic_pair = parse_telegram_private_link(url)
        if is_tdl_invalid_message_error(tail) and topic_pair is not None:
            chat_id, msg_id = topic_pair
            logging.info(
                "tdl dl -u failed with invalid message for %s/%s; falling back to forum topic export",
                chat_id,
                msg_id,
            )
            tmp_path: Path | None = None
            filtered_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(prefix="tdl-topic-", suffix=".json", delete=False) as tmp_fh:
                    tmp_path = Path(tmp_fh.name)
                export_argv = build_tdl_export_argv(
                    tdl_bin,
                    chat_id,
                    msg_id,
                    tmp_path,
                    storage_path=storage_path,
                )
                exp_rc, exp_out, exp_err = _run_cancellable_subprocess(
                    export_argv,
                    env=env,
                    timeout=export_timeout,
                    cancel_event=cancel_event,
                    on_proc=on_proc,
                )
                if exp_rc != 0:
                    exp_tail = (exp_err or exp_out).strip()[-1000:]
                    _record_floodwait_if_detected(exp_tail, state, now=clock())
                    _raise_if_tdl_session_error(exp_tail, storage_path)
                    raise DownloadError(exp_tail or f"tdl chat export saiu com código {exp_rc}")
                try:
                    payload = json.loads(tmp_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise DownloadError(f"Falha ao ler JSON exportado do tópico {msg_id}: {exc}") from None
                messages = payload.get("messages") if isinstance(payload, dict) else None
                if not isinstance(messages, list) or len(messages) == 0:
                    raise DownloadError(
                        f"Nenhum arquivo baixável encontrado na mensagem/tópico {msg_id}."
                    )
                sorted_msgs = sort_topic_messages(messages)
                if not sorted_msgs:
                    raise DownloadError(
                        f"Nenhum arquivo baixável encontrado na mensagem/tópico {msg_id}."
                    )
                already_done_ids: set[int] = set()
                getter = getattr(state, "get_topic_downloaded_ids", None)
                if callable(getter):
                    already_done_ids = set(getter(chat_id, msg_id))
                inventory = build_topic_inventory(sorted_msgs, already_done_ids)
                if not confirm_topic and (len(sorted_msgs) > 1 or requested_limit is not None):
                    if requested_limit is not None:
                        sel_count = len(
                            select_topic_batch(
                                sorted_msgs,
                                mode="videos_zips",
                                limit=requested_limit,
                                already_done_ids=already_done_ids,
                            )
                        )
                    else:
                        sel_count = inventory["remaining_total"]
                    raise TopicConfirmationRequired(
                        chat_id=chat_id,
                        topic_id=msg_id,
                        url=url,
                        dest=dest,
                        file_count=len(sorted_msgs),
                        inventory=inventory,
                        requested_limit=requested_limit,
                        selected_count=sel_count,
                    )
                selected_msgs = select_topic_batch(
                    sorted_msgs,
                    mode=batch_mode,
                    limit=batch_limit,
                    already_done_ids=already_done_ids,
                )
                if not selected_msgs:
                    return []
                filtered_payload = {**payload, "messages": selected_msgs}
                with tempfile.NamedTemporaryFile(
                    prefix="tdl-topic-filtered-",
                    suffix=".json",
                    delete=False,
                ) as filt_fh:
                    filtered_path = Path(filt_fh.name)
                filtered_path.write_text(
                    json.dumps(filtered_payload, ensure_ascii=False),
                    encoding="utf-8",
                )
                file_argv = build_tdl_file_argv(
                    tdl_bin,
                    filtered_path,
                    dest,
                    storage_path=storage_path,
                )
                dl_rc, dl_out, dl_err = _run_cancellable_subprocess(
                    file_argv,
                    env=env,
                    timeout=topic_timeout,
                    cancel_event=cancel_event,
                    on_proc=on_proc,
                )
                if dl_rc != 0:
                    dl_tail = (dl_err or dl_out).strip()[-1000:]
                    _record_floodwait_if_detected(dl_tail, state, now=clock())
                    _raise_if_tdl_session_error(dl_tail, storage_path)
                    raise DownloadError(dl_tail or f"tdl saiu com código {dl_rc}")
                recorder = getattr(state, "record_topic_downloaded_msgs", None)
                if callable(recorder):
                    recorder(
                        chat_id,
                        msg_id,
                        [(int(m["id"]), str(m.get("file") or "")) for m in selected_msgs],  # type: ignore[arg-type]
                    )
            finally:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)
                if filtered_path is not None:
                    filtered_path.unlink(missing_ok=True)
        else:
            raise DownloadError(tail or f"tdl saiu com código {rc}")

    return _collect_changed_files(dest, before)


def find_course_archives(course_dir: Path) -> list[Path]:
    """Find extractable archive entrypoints (.zip, .zip.001, .7z, .7z.001, .rar) in course_dir."""
    if not course_dir.is_dir():
        return []
    found: list[Path] = []
    try:
        entries = sorted(course_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if entry.name.startswith(".") or entry.is_symlink() or not entry.is_file():
            continue
        lower_name = entry.name.lower()
        if any(lower_name.endswith(ext) for ext in ARCHIVE_SPLIT_EXTS):
            found.append(entry)
        elif entry.suffix.lower() in ARCHIVE_SINGLE_EXTS:
            found.append(entry)
    return found


def find_missing_split_parts(course_dir: Path) -> list[str]:
    """Return warning strings for split archives (.zip.001 / .7z.001) missing part .002."""
    warnings: list[str] = []
    for arch in find_course_archives(course_dir):
        lower = arch.name.lower()
        for ext in ARCHIVE_SPLIT_EXTS:
            if lower.endswith(ext):
                part2 = course_dir / (arch.name[:-3] + "002")
                if not part2.is_file():
                    warnings.append(f"{arch.name} (falta {part2.name})")
    return warnings


def generate_course_checklist(
    space_dir: Path,
    course_name: str,
    *,
    data_mount: Path = DATA_MOUNT,
) -> tuple[Path, int, int]:
    """Create/update <space_dir>/Cursos/<safe_name>.md preserving existing [x] checkboxes."""
    safe_name = sanitize_course_name(course_name, fallback="")
    if not safe_name:
        raise DownloadError("Nome de curso inválido para checklist.")

    course_dir = resolve_course_destination(safe_name, data_mount=data_mount)
    if not course_dir.is_dir():
        raise DownloadError(f"Pasta de curso não encontrada: {course_dir}")

    lessons: list[str] = []
    for dirpath, dirnames, filenames in os.walk(course_dir, followlinks=False):
        dp = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and not (dp / d).is_symlink()
        )
        for fname in sorted(filenames, key=lambda n: n.lower()):
            if fname.startswith("."):
                continue
            fpath = dp / fname
            lower_fname = fname.lower()
            is_split_archive = any(lower_fname.endswith(ext) for ext in ARCHIVE_SPLIT_EXTS)
            if fpath.is_symlink() or (
                not is_split_archive and fpath.suffix.lower() not in COURSE_CHECKLIST_EXTS
            ):
                continue
            try:
                rel = fpath.relative_to(course_dir).as_posix()
            except ValueError:
                continue
            lessons.append(rel)
    lessons.sort(key=lambda s: s.lower())

    space_resolved = space_dir.resolve()
    cursos_dir = space_dir / "Cursos"
    if cursos_dir.is_symlink():
        raise DownloadError("Diretório Cursos inválido (symlink não permitido).")
    cursos_dir.mkdir(parents=True, exist_ok=True)
    cursos_resolved = cursos_dir.resolve()
    if cursos_resolved.parent != space_resolved:
        raise DownloadError("Diretório Cursos fora de SILVERBULLET_SPACE_DIR.")

    target = cursos_dir / f"{safe_name}.md"
    if target.is_symlink():
        raise DownloadError("Arquivo de checklist inválido (symlink não permitido).")
    target_resolved = target.resolve(strict=False)
    if target_resolved.parent != cursos_resolved or not target_resolved.is_relative_to(space_resolved):
        raise DownloadError("Caminho de checklist fora de SILVERBULLET_SPACE_DIR.")

    completed: set[str] = set()
    if target.is_file():
        try:
            existing_text = target.read_text(encoding="utf-8")
        except OSError as exc:
            raise DownloadError(f"Falha ao ler checklist existente: {exc}") from None
        for line in existing_text.splitlines():
            m = _CHECKLIST_ITEM_RE.match(line)
            if m and m.group(1).lower() == "x":
                completed.add(m.group(2).strip())

    cp_url = build_copyparty_url(course_dir, data_mount=data_mount)
    done_count = sum(1 for item in lessons if item in completed)
    lines = [
        f"# {safe_name}",
        "",
        f"Progresso: {done_count}/{len(lessons)} aulas",
    ]
    if cp_url:
        lines.append(f"Pasta: {cp_url.rstrip('/')}/")
    lines.append("")
    lines.append("## Aulas")
    if lessons:
        for item in lessons:
            mark = "x" if item in completed else " "
            lines.append(f"- [{mark}] {item}")
    else:
        lines.append("_Nenhum arquivo de aula encontrado ainda._")
    lines.append("")
    content = "\n".join(lines)

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(cursos_dir),
            prefix=f".{safe_name}-",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        tmp_path.replace(target)
    except OSError as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise DownloadError(f"Falha ao gravar checklist: {exc}") from None

    return (target, done_count, len(lessons))


def validate_archive_entry_path(entry_path: str) -> bool:
    """Return False for any absolute path, drive path, NUL, or '..' traversal component."""
    if not entry_path or "\x00" in entry_path:
        return False
    stripped = entry_path.strip()
    if not stripped:
        return False
    if stripped.startswith("/") or stripped.startswith("\\"):
        return False
    if re.match(r"^[A-Za-z]:", stripped):
        return False
    parts = re.split(r"[/\\]+", stripped)
    if any(part == ".." for part in parts):
        return False
    return True


def parse_7z_slt_output(stdout: str) -> tuple[int, list[str]]:
    """Parse `7z l -slt` output into (total_uncompressed_bytes, entry_paths)."""
    in_entries = False
    total_bytes = 0
    paths: list[str] = []
    cur_path: str | None = None
    cur_size = 0

    def _flush() -> None:
        nonlocal total_bytes, cur_path, cur_size
        if cur_path is not None:
            paths.append(cur_path)
            total_bytes += cur_size
        cur_path = None
        cur_size = 0

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not in_entries:
            if line == "----------":
                in_entries = True
            continue
        if not line:
            _flush()
            continue
        if line.startswith("Path = "):
            cur_path = line[len("Path = ") :]
        elif line.startswith("Size = "):
            size_str = line[len("Size = ") :].strip()
            if size_str.isascii() and size_str.isdigit():
                cur_size = int(size_str)
    _flush()
    return (total_bytes, paths)


def inspect_archive_7z(
    archive: Path,
    *,
    sevenz_bin: Path = DEFAULT_7Z_BIN,
    timeout: int = ARCHIVE_LIST_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
) -> int:
    """Run `7z l -slt` (shell=False), reject traversal/absolute paths, return total bytes."""
    if not sevenz_bin.is_file():
        raise DownloadError(f"Utilitário 7z não encontrado em {sevenz_bin}.")
    if not archive.is_file():
        raise DownloadError(f"Arquivo não encontrado: {archive.name}")

    argv = [str(sevenz_bin), "l", "-slt", "--", str(archive)]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/tmp",
        "LANG": "C.UTF-8",
    }
    rc, stdout, stderr = _run_cancellable_subprocess(
        argv,
        env=env,
        timeout=timeout,
        cancel_event=cancel_event,
        on_proc=on_proc,
    )
    if rc != 0:
        tail = (stderr or stdout).strip()[-800:]
        raise DownloadError(f"Falha ao inspecionar {archive.name}: {tail or f'código {rc}'}")

    total_bytes, paths = parse_7z_slt_output(stdout)
    for entry_path in paths:
        if not validate_archive_entry_path(entry_path):
            raise DownloadError(
                f"Arquivo {archive.name} rejeitado por caminho inseguro: {entry_path[:120]}"
            )
    return total_bytes


def extract_archive_7z(
    archive: Path,
    dest: Path,
    *,
    data_mount: Path = DATA_MOUNT,
    sevenz_bin: Path = DEFAULT_7Z_BIN,
    min_free_bytes: int = MIN_FREE_BYTES_AFTER_EXTRACT,
    disk_usage: Callable[[str], object] = shutil.disk_usage,
    timeout: int = ARCHIVE_EXTRACT_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
) -> int:
    """Inspect, enforce free-space guard, and extract archive safely with `7z x`."""
    total_bytes = inspect_archive_7z(
        archive,
        sevenz_bin=sevenz_bin,
        cancel_event=cancel_event,
        on_proc=on_proc,
    )
    usage = disk_usage(str(data_mount))
    free_bytes = int(usage.free)
    if free_bytes - total_bytes < min_free_bytes:
        raise DownloadError(
            f"Espaço livre insuficiente em {data_mount}: {_format_size(free_bytes)} livres; "
            f"extração precisa de {_format_size(total_bytes)} + {_format_size(min_free_bytes)} de margem."
        )

    _make_dir(dest)
    argv = [str(sevenz_bin), "x", "-y", f"-o{dest}", "--", str(archive)]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/tmp",
        "LANG": "C.UTF-8",
    }
    rc, stdout, stderr = _run_cancellable_subprocess(
        argv,
        env=env,
        timeout=timeout,
        cancel_event=cancel_event,
        on_proc=on_proc,
    )
    if rc != 0:
        tail = (stderr or stdout).strip()[-800:]
        raise DownloadError(f"Falha ao extrair {archive.name}: {tail or f'código {rc}'}")

    file_count = 0
    for root, dirs, files in os.walk(dest):
        _set_media_permissions(Path(root))
        for d in dirs:
            _set_media_permissions(Path(root) / d)
        for f in files:
            _set_media_permissions(Path(root) / f)
            file_count += 1
    return file_count


def extract_course_archives(
    course_name: str,
    *,
    data_mount: Path = DATA_MOUNT,
    sevenz_bin: Path = DEFAULT_7Z_BIN,
    min_free_bytes: int = MIN_FREE_BYTES_AFTER_EXTRACT,
    ismount: Callable[[str], bool] = os.path.ismount,
    disk_usage: Callable[[str], object] = shutil.disk_usage,
    timeout: int = ARCHIVE_EXTRACT_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_proc: Callable[[subprocess.Popen[str] | None], None] | None = None,
) -> tuple[str, Path, int, int]:
    """Inspect all archives in a course folder and extract them into extraido/."""
    safe_name = sanitize_course_name(course_name, fallback="")
    if not safe_name:
        raise DownloadError("Nome de curso inválido.")
    if not ismount(str(data_mount)):
        raise DownloadError(f"{data_mount} não está montado.")
    course_dir = resolve_course_destination(safe_name, data_mount=data_mount)
    if not course_dir.is_dir():
        raise DownloadError(f"Pasta de curso não encontrada: {course_dir}")

    archives = find_course_archives(course_dir)
    if not archives:
        raise DownloadError(f"Nenhum arquivo compactado encontrado em {course_dir}.")

    total_needed = 0
    for arch in archives:
        total_needed += inspect_archive_7z(
            arch,
            sevenz_bin=sevenz_bin,
            cancel_event=cancel_event,
            on_proc=on_proc,
        )

    usage = disk_usage(str(data_mount))
    free_bytes = int(usage.free)
    if free_bytes - total_needed < min_free_bytes:
        raise DownloadError(
            f"Espaço livre insuficiente em {data_mount}: {_format_size(free_bytes)} livres; "
            f"extração precisa de {_format_size(total_needed)} + {_format_size(min_free_bytes)} de margem."
        )

    dest = course_dir / "extraido"
    _make_dir(dest)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/tmp",
        "LANG": "C.UTF-8",
    }
    for arch in archives:
        argv = [str(sevenz_bin), "x", "-y", f"-o{dest}", "--", str(arch)]
        rc, stdout, stderr = _run_cancellable_subprocess(
            argv,
            env=env,
            timeout=timeout,
            cancel_event=cancel_event,
            on_proc=on_proc,
        )
        if rc != 0:
            tail = (stderr or stdout).strip()[-800:]
            raise DownloadError(f"Falha ao extrair {arch.name}: {tail or f'código {rc}'}")

    file_count = 0
    for root, dirs, files in os.walk(dest):
        _set_media_permissions(Path(root))
        for d in dirs:
            _set_media_permissions(Path(root) / d)
        for f in files:
            _set_media_permissions(Path(root) / f)
            file_count += 1
    return (safe_name, dest, file_count, len(archives))


class DownloadInbox:
    """Bounded SQLite download queue drained by 1 fixed background worker thread."""

    def __init__(
        self,
        state: object | None = None,
        *,
        data_mount: Path = DATA_MOUNT,
        gdown_bin: Path = DEFAULT_GDOWN_BIN,
        ytdlp_bin: Path = DEFAULT_YTDLP_BIN,
        tdl_bin: Path = DEFAULT_TDL_BIN,
        tdl_storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
        sevenz_bin: Path = DEFAULT_7Z_BIN,
        disk_usage: Callable[[str], object] = shutil.disk_usage,
        ismount: Callable[[str], bool] = os.path.ismount,
        max_queued: int = MAX_QUEUED_JOBS,
        notify: Callable[[str, dict | None], int | None] | None = None,
        edit_message: Callable[[int, str, dict | None], None] | None = None,
        send_video: Callable[[Path, str], None] | None = None,
        silverbullet_space_dir: Path | None = None,
        yt_proxy: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._state = state
        self._data_mount = data_mount
        self._gdown_bin = gdown_bin
        self._ytdlp_bin = ytdlp_bin
        self._tdl_bin = tdl_bin
        self._tdl_storage_path = tdl_storage_path
        self._sevenz_bin = sevenz_bin
        self._disk_usage = disk_usage
        self._ismount = ismount
        self._max_queued = max_queued
        self._notify = notify
        self._edit_message = edit_message
        self._send_video = send_video
        self._silverbullet_space_dir = silverbullet_space_dir
        self._yt_proxy = yt_proxy.strip()
        self._clock = clock

        self._wakeup = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._active_job_id: int | None = None
        self._active_cancel = threading.Event()
        self._active_proc: subprocess.Popen[str] | None = None
        self._worker: threading.Thread | None = None
        self._active_course: str | None = None
        self._active_course_expires: float = 0.0

    def set_active_course(self, name: str, ttl_seconds: float = ACTIVE_COURSE_TTL_SECONDS) -> tuple[str, Path]:
        safe_name = sanitize_course_name(name, fallback="geral")
        dest = resolve_course_destination(safe_name, data_mount=self._data_mount)
        with self._lock:
            self._active_course = safe_name
            self._active_course_expires = self._clock() + max(1.0, ttl_seconds)
        return (safe_name, dest)

    def get_active_course(self) -> str | None:
        with self._lock:
            if self._active_course is None:
                return None
            if self._clock() > self._active_course_expires:
                self._active_course = None
                self._active_course_expires = 0.0
                return None
            return self._active_course

    def clear_active_course(self) -> None:
        with self._lock:
            self._active_course = None
            self._active_course_expires = 0.0

    def start(self) -> None:
        if self._state is None:
            return
        self._state.recover_interrupted_downloads()
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(target=self._worker_loop, name="dl-worker", daemon=True)
        self._worker.start()
        self._wakeup.set()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            self._active_cancel.set()
            if self._active_proc is not None:
                try:
                    self._active_proc.terminate()
                except OSError:
                    pass
        self._wakeup.set()
        if self._worker is not None:
            self._worker.join(timeout=5.0)

    def cancel_job(self, job_id: int) -> bool:
        if self._state is None:
            return False
        cancelled = bool(self._state.cancel_download_job(job_id))
        with self._lock:
            if self._active_job_id == job_id:
                self._active_cancel.set()
                if self._active_proc is not None:
                    try:
                        self._active_proc.terminate()
                    except OSError:
                        pass
        return cancelled

    @staticmethod
    def cancel_markup(job_id: int) -> dict:
        return {"inline_keyboard": [[{"text": f"❌ Cancelar #{job_id}", "callback_data": f"dl:cancel:{job_id}"}]]}

    @staticmethod
    def retry_markup(job_id: int) -> dict:
        return {"inline_keyboard": [[{"text": f"🔁 Repetir #{job_id}", "callback_data": f"retry:{job_id}"}]]}

    def retry_job(self, job_id: int, chat_id: int | None = None) -> tuple[str, dict | None]:
        """Re-enqueue a failed or cancelled job with the same (kind, url, dest)."""
        del chat_id
        if self._state is None:
            return ("⚠️ Fila de downloads não inicializada.", None)
        job = self._state.get_download_job(job_id)
        if job is None:
            return (f"⚠️ Job #{job_id} não encontrado.", None)
        status = str(job.get("status", ""))
        if status in ("queued", "running"):
            return (f"⏳ Job #{job_id} ainda está ativo ({status}).", self.cancel_markup(job_id))
        if status == "done":
            return (f"✅ Job #{job_id} já foi concluído.", None)
        if status not in ("failed", "cancelled"):
            return (f"⚠️ Job #{job_id} não pode ser repetido (status: {status}).", None)

        if not self._ismount(str(self._data_mount)):
            return (f"🔴 {self._data_mount} não está montado! Download não iniciado.", None)

        kind = str(job["kind"])
        if kind in ("telegram", "telegram_topic", "tdl_upload"):
            cooldown = int(self._state.mtproto_cooldown_remaining())
            if cooldown > 0:
                return (
                    f"⏳ Cooldown MTProto (FloodWait) ativo por mais {cooldown}s. "
                    f"Tente repetir #{job_id} depois.",
                    self.retry_markup(job_id),
                )

        new_id = self._state.enqueue_download_job(
            kind,
            str(job["url"]),
            str(job["dest"]),
            max_queued=self._max_queued,
        )
        if new_id is None:
            return (
                f"⚠️ Fila cheia (máximo {self._max_queued} tarefas). Use /fila para gerenciar.",
                self.retry_markup(job_id),
            )
        self._wakeup.set()
        return (
            f"🔁 Job #{job_id} ({kind}) reenfileirado como #{new_id} → {job['dest']}\n"
            "Use /fila para acompanhar.",
            self.cancel_markup(new_id),
        )

    def enqueue_from_text(
        self,
        text: str,
        *,
        course_name: str | None = None,
        topic_limit: int | None = None,
    ) -> tuple[str, dict | None] | None:
        """If text has supported URLs, persist jobs in SQLite and wake the single worker."""
        effective_course = course_name if course_name is not None else self.get_active_course()
        requests = parse_download_requests(
            text,
            data_mount=self._data_mount,
            course_name=effective_course,
        )
        if not requests:
            return None

        if not self._ismount(str(self._data_mount)):
            return (f"🔴 {self._data_mount} não está montado! Download não iniciado.", None)

        if self._state is None:
            return ("⚠️ Fila de downloads não inicializada.", None)

        enqueued: list[tuple[int, DownloadRequest]] = []
        rejected = 0
        for req in requests:
            job_target = req.target
            if req.kind == "telegram" and topic_limit is not None:
                job_target = encode_topic_job_target(
                    req.target,
                    mode="videos_zips",
                    limit=topic_limit,
                )
            job_id = self._state.enqueue_download_job(
                req.kind,
                job_target,
                str(req.dest),
                max_queued=self._max_queued,
            )
            if job_id is None:
                rejected += 1
            else:
                enqueued.append((job_id, req))

        if not enqueued:
            return (f"⚠️ Fila cheia (máximo {self._max_queued} downloads). Use /fila para gerenciar.", None)

        lines: list[str] = []
        buttons: list[list[dict]] = []
        labels = {
            "gofile": "📦 Gofile",
            "gdrive": "☁️ Google Drive",
            "x": "🐦 Vídeo/GIF do X",
            "yt": "▶️ Vídeo do YouTube",
            "telegram": "📨 Telegram (tdl)",
        }
        if len(enqueued) <= 5:
            for job_id, req in enqueued:
                lines.append(f"{labels[req.kind]} na fila (#{job_id}) → {req.dest}")
                buttons.append([{"text": f"❌ Cancelar #{job_id}", "callback_data": f"dl:cancel:{job_id}"}])
        else:
            first_id = enqueued[0][0]
            last_id = enqueued[-1][0]
            dest_set = list(dict.fromkeys(str(req.dest) for _jid, req in enqueued))
            dest_summary = dest_set[0] if len(dest_set) == 1 else f"{len(dest_set)} pastas"
            lines.append(f"📥 {len(enqueued)} link(s) na fila (#{first_id}..#{last_id}) → {dest_summary}")
            cp_url = build_copyparty_url(Path(dest_set[0]), data_mount=self._data_mount) if len(dest_set) == 1 else None
            if cp_url:
                lines.append(f"Acesso (Tailscale): {cp_url}")
        if rejected:
            lines.append(f"⚠️ {rejected} link(s) ignorado(s): fila cheia ({self._max_queued}).")
        lines.append("Use /fila para acompanhar. Te aviso aqui assim que terminar!")

        self._wakeup.set()
        markup = {"inline_keyboard": buttons} if buttons else None
        return ("\n".join(lines), markup)

    def try_enqueue(
        self,
        text: str,
        notify: Callable[[str], None],
        send_video: Callable[[Path, str], None] | None = None,
    ) -> str | None:
        """Backwards-compatible wrapper checking URLs and mount state."""
        requests = parse_download_requests(text, data_mount=self._data_mount)
        if not requests:
            return None
        if not self._ismount(str(self._data_mount)):
            return f"🔴 {self._data_mount} não está montado! Download não iniciado."
        if self._state is not None:
            res = self.enqueue_from_text(text)
            return res[0] if res is not None else None
        return None

    def _set_active_proc(self, proc: subprocess.Popen[str] | None) -> None:
        with self._lock:
            self._active_proc = proc

    def enqueue_unzip(self, course_name: str) -> tuple[str, dict | None]:
        """Validate a course folder and enqueue safe 7z extraction into extraido/."""
        safe_name = sanitize_course_name(course_name, fallback="")
        if not safe_name:
            return ("Uso: /deszipar <NomeDoCurso>", None)

        if not self._ismount(str(self._data_mount)):
            return (f"🔴 {self._data_mount} não está montado! Extração não iniciada.", None)

        course_dir = resolve_course_destination(safe_name, data_mount=self._data_mount)
        if not course_dir.is_dir():
            return (f"⚠️ Pasta de curso não encontrada: {course_dir}", None)

        archives = find_course_archives(course_dir)
        if not archives:
            return (
                f"⚠️ Nenhum arquivo compactado encontrado em {course_dir}.\n"
                "Formatos suportados: .zip, .zip.001, .7z, .7z.001, .rar",
                None,
            )

        if self._state is None:
            return ("⚠️ Fila de downloads não inicializada.", None)

        dest = course_dir / "extraido"
        job_id = self._state.enqueue_download_job(
            "unzip",
            safe_name,
            str(dest),
            max_queued=self._max_queued,
        )
        if job_id is None:
            return (f"⚠️ Fila cheia (máximo {self._max_queued} tarefas). Use /fila para gerenciar.", None)

        self._wakeup.set()
        cp_url = build_copyparty_url(dest, data_mount=self._data_mount)
        cp_line = f"\nDestino (Tailscale): {cp_url.rstrip('/')}/" if cp_url else ""
        return (
            f"📦 Extração na fila (#{job_id}): {len(archives)} arquivo(s) em {safe_name}\n"
            f"Destino: {dest}{cp_line}\n"
            "Os arquivos originais serão preservados. Use /fila para acompanhar.",
            self.cancel_markup(job_id),
        )

    def enqueue_upload(self, filepath: Path | str) -> tuple[str, dict | None]:
        """Validate a local file (<= 2 GiB, no symlink) and enqueue `tdl up`."""
        if not self._ismount(str(self._data_mount)):
            return (f"🔴 {self._data_mount} não está montado! Upload não iniciado.", None)
        if self._state is None:
            return ("⚠️ Fila de downloads não inicializada.", None)
        cooldown = int(self._state.mtproto_cooldown_remaining())
        if cooldown > 0:
            return (f"⏳ Cooldown MTProto (FloodWait) ativo por mais {cooldown}s.", None)
        try:
            validated = validate_upload_path(filepath, data_mount=self._data_mount)
        except DownloadError as exc:
            return (f"❌ {exc}", None)

        job_id = self._state.enqueue_download_job(
            "tdl_upload",
            str(validated),
            str(validated.parent),
            max_queued=self._max_queued,
        )
        if job_id is None:
            return (f"⚠️ Fila cheia (máximo {self._max_queued} tarefas). Use /fila para gerenciar.", None)

        self._wakeup.set()
        size_txt = _format_size(validated.stat().st_size)
        return (
            f"📤 Upload na fila (#{job_id}): {validated.name} ({size_txt})\n"
            "Destino: Mensagens Salvas (via tdl up -t 2 -l 1). Use /fila para acompanhar.",
            self.cancel_markup(job_id),
        )

    def handle_topic_confirm_callback(self, action: str, raw_id: str) -> tuple[str, str, dict | None]:
        """Handle tgtopic:<action>:<id> callbacks for multi-file forum topics."""
        valid_video_batch = action.startswith("v") and action[1:].isascii() and action[1:].isdigit()
        if action not in ("ok", "no", "zips", "all") and not valid_video_batch:
            return ("Ação inválida.", "Ação de confirmação inválida.", None)
        if not raw_id.isascii() or not raw_id.isdigit():
            return ("Ação inválida.", "Ação de confirmação inválida.", None)
        if self._state is None:
            return ("Estado indisponível.", "Erro: estado SQLite indisponível.", None)
        new_status = "cancelled" if action == "no" else "confirmed"
        status, payload = self._state.consume_pending_action(int(raw_id), "tg_topic", new_status=new_status)
        if status == "expired":
            return ("Confirmação expirada.", "⌛ Confirmação de tópico expirada (limite de 10 min).", None)
        if status != "ok" or payload is None:
            return ("Já processada.", "ℹ️ Esta confirmação de tópico já foi processada.", None)

        url = str(payload.get("url", ""))
        dest = str(payload.get("dest", ""))
        count = int(payload.get("count", 0))
        if action == "no":
            return ("Cancelado.", f"❌ Download do tópico cancelado ({count} arquivos).", None)

        if action == "zips":
            mode, limit = "zips_only", None
            label = "só ZIPs/arquivos"
        elif action == "all":
            mode, limit = "all", None
            label = f"tudo restante ({count} arquivos no tópico)"
        elif valid_video_batch:
            mode, limit = "videos_zips", int(action[1:])
            label = f"até {limit} vídeos + arquivos"
        else:
            mode = str(payload.get("mode") or "all")
            raw_lim = payload.get("limit")
            limit = int(raw_lim) if type(raw_lim) is int and raw_lim >= 0 else None
            label = (
                f"vídeos 1..{limit} + arquivos"
                if (mode == "videos_zips" and limit is not None)
                else f"{count} arquivos"
            )

        encoded_target = encode_topic_job_target(url, mode=mode, limit=limit)
        job_id = self._state.enqueue_download_job(
            "telegram_topic",
            encoded_target,
            dest,
            max_queued=self._max_queued,
        )
        if job_id is None:
            return ("Fila cheia.", f"⚠️ Fila cheia (máximo {self._max_queued} tarefas).", None)
        self._wakeup.set()
        return (
            "Download na fila!",
            f"📥 Download do tópico confirmado (#{job_id}, {label}) → {dest}\nUse /fila para acompanhar.",
            self.cancel_markup(job_id),
        )

    def _course_name_for_dest(self, dest: Path) -> str | None:
        cursos_base = (self._data_mount / CURSOS_SUBDIR).resolve(strict=False)
        dest_res = dest.resolve(strict=False)
        if dest_res.parent == cursos_base:
            return dest_res.name
        if dest_res.name == "extraido" and dest_res.parent.parent == cursos_base:
            return dest_res.parent.name
        return None

    def _build_course_completion_markup(self, dest: Path) -> tuple[dict | None, str]:
        course_name = self._course_name_for_dest(dest)
        if not course_name or self._state is None:
            return (None, "")
        course_dir = resolve_course_destination(course_name, data_mount=self._data_mount)
        row: list[dict[str, str]] = []
        note_lines: list[str] = []

        archives = find_course_archives(course_dir)
        if archives:
            missing_parts = find_missing_split_parts(course_dir)
            if missing_parts:
                note_lines.append("⚠️ Partes ausentes detectadas: " + ", ".join(missing_parts))
            unzip_aid = self._state.create_pending_action(
                "curso_unzip",
                {"course_name": course_name},
                ttl_seconds=86400,
            )
            row.append({"text": "📦 Deszipar", "callback_data": f"curso:unzip:{unzip_aid}"})

        cp_url = build_copyparty_url(course_dir, data_mount=self._data_mount)
        if cp_url:
            row.append({"text": "📂 Abrir pasta", "url": f"{cp_url.rstrip('/')}/"})

        chk_aid = self._state.create_pending_action(
            "curso_checklist",
            {"course_name": course_name},
            ttl_seconds=86400,
        )
        row.append({"text": "📚 Checklist", "callback_data": f"curso:checklist:{chk_aid}"})

        markup = {"inline_keyboard": [row]} if row else None
        note = ("\n" + "\n".join(note_lines)) if note_lines else ""
        return (markup, note)

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            job = self._state.claim_next_download_job() if self._state is not None else None
            if job is None:
                self._wakeup.wait(timeout=2.0)
                self._wakeup.clear()
                continue
            self._execute_job(job)

    def _execute_job(self, job: dict[str, object]) -> None:
        job_id = int(job["id"])
        kind = str(job["kind"])
        target = str(job["url"])
        dest = Path(str(job["dest"]))
        msg_id = int(job["message_id"]) if type(job.get("message_id")) is int else None

        cancel_event = threading.Event()
        with self._lock:
            self._active_job_id = job_id
            self._active_cancel = cancel_event
            self._active_proc = None

        def _report(text: str, *, active: bool, reply_markup: dict | None = None) -> None:
            kb = self.cancel_markup(job_id) if active else reply_markup
            if msg_id is not None and self._edit_message is not None:
                try:
                    self._edit_message(msg_id, text, kb)
                    return
                except Exception:
                    pass
            if not active and self._notify is not None:
                try:
                    self._notify(text, kb)
                except Exception:
                    pass

        try:
            if not self._ismount(str(self._data_mount)):
                raise DownloadError(f"{self._data_mount} não está montado.")

            _report(f"⏳ #{job_id} ({kind}) baixando para {dest}...", active=True)

            if kind == "gofile":
                files = download_gofile(
                    target,
                    dest,
                    cancel_event=cancel_event,
                    on_progress=lambda p: _report(f"⏳ #{job_id} (gofile)\n{p}", active=True),
                )
                if not files:
                    self._state.update_download_job(job_id, status="done", result="0 arquivos")
                    _report(f"⚠️ #{job_id} Gofile {target}: nenhum arquivo encontrado.", active=False)
                    return
                lines_out: list[str] = []
                for p in files[:10]:
                    cp_url = build_copyparty_url(p, data_mount=self._data_mount)
                    if cp_url:
                        lines_out.append(f"• {p.name}\n  {cp_url}")
                    else:
                        lines_out.append(f"• {p.name}")
                self._state.update_download_job(job_id, status="done", result=f"{len(files)} arquivo(s)")
                _report(
                    f"✅ #{job_id} Gofile concluído ({len(files)} arquivo(s)) em {dest}!\n"
                    + "\n".join(lines_out)
                    + "\nO Jellyfin detectará os arquivos em breve.",
                    active=False,
                )
            elif kind == "gdrive":
                download_gdrive(
                    target,
                    dest,
                    gdown_bin=self._gdown_bin,
                    cancel_event=cancel_event,
                    on_proc=self._set_active_proc,
                )
                self._state.update_download_job(job_id, status="done", result="concluído")
                cp_url = build_copyparty_url(dest, data_mount=self._data_mount)
                cp_line = f"\nDownload rápido (Tailscale): {cp_url}" if cp_url else ""
                _report(
                    f"✅ #{job_id} Google Drive concluído!\n"
                    f"Salvo em {dest}.{cp_line}\n"
                    "O Jellyfin detectará os arquivos em breve.",
                    active=False,
                )
            elif kind == "x":
                files = download_x_video(
                    target,
                    dest,
                    ytdlp_bin=self._ytdlp_bin,
                    cancel_event=cancel_event,
                    on_proc=self._set_active_proc,
                )
                if not files:
                    self._state.update_download_job(job_id, status="done", result="0 vídeos")
                    _report(f"⚠️ #{job_id} X: nenhum vídeo encontrado.", active=False)
                    return
                summary_lines: list[str] = []
                for fpath in files:
                    size_bytes = fpath.stat().st_size
                    size_txt = _format_size(size_bytes)
                    cp_url = build_copyparty_url(fpath, data_mount=self._data_mount)
                    entry = f"• {fpath.name} ({size_txt})"
                    if cp_url:
                        entry += f"\n  {cp_url}"
                    summary_lines.append(entry)
                    if (
                        self._send_video is not None
                        and fpath.suffix.lower() == ".mp4"
                        and 0 < size_bytes <= X_MAX_TELEGRAM_VIDEO_BYTES
                    ):
                        try:
                            self._send_video(fpath, f"🎬 {fpath.name} ({size_txt})")
                        except Exception as exc:
                            logging.warning("Failed to send X video back on Telegram: %s", exc)
                self._state.update_download_job(job_id, status="done", result=summary_lines[0].splitlines()[0][:200])
                _report(
                    f"✅ #{job_id} Vídeo do X concluído!\n"
                    + "\n".join(summary_lines)
                    + f"\nSalvo em {dest}",
                    active=False,
                )
            elif kind == "yt":
                files = download_yt_video(
                    target,
                    dest,
                    ytdlp_bin=self._ytdlp_bin,
                    proxy=self._yt_proxy,
                    cancel_event=cancel_event,
                    on_proc=self._set_active_proc,
                )
                if not files:
                    self._state.update_download_job(job_id, status="done", result="0 vídeos")
                    _report(f"⚠️ #{job_id} YouTube: nenhum vídeo encontrado.", active=False)
                    return
                summary_lines = []
                for fpath in files:
                    size_bytes = fpath.stat().st_size
                    size_txt = _format_size(size_bytes)
                    cp_url = build_copyparty_url(fpath, data_mount=self._data_mount)
                    entry = f"• {fpath.name} ({size_txt})"
                    if cp_url:
                        entry += f"\n  {cp_url}"
                    summary_lines.append(entry)
                    if (
                        self._send_video is not None
                        and fpath.suffix.lower() == ".mp4"
                        and 0 < size_bytes <= YT_MAX_TELEGRAM_VIDEO_BYTES
                    ):
                        try:
                            self._send_video(fpath, f"▶️ {fpath.name} ({size_txt})")
                        except Exception as exc:
                            logging.warning("Failed to send YouTube video back on Telegram: %s", exc)
                self._state.update_download_job(job_id, status="done", result=summary_lines[0].splitlines()[0][:200])
                _report(
                    f"✅ #{job_id} Vídeo do YouTube concluído!\n"
                    + "\n".join(summary_lines)
                    + f"\nSalvo em {dest}",
                    active=False,
                )
            elif kind in ("telegram", "telegram_topic"):
                topic_url, spec_mode, spec_limit = decode_topic_job_target(target)
                req_lim = (
                    spec_limit
                    if (kind == "telegram" and spec_mode == "videos_zips" and spec_limit is not None)
                    else None
                )
                files = download_telegram_via_tdl(
                    topic_url,
                    dest,
                    state=self._state,
                    confirm_topic=(kind == "telegram_topic"),
                    batch_mode=spec_mode if kind == "telegram_topic" else "all",
                    batch_limit=spec_limit if kind == "telegram_topic" else None,
                    requested_limit=req_lim,
                    tdl_bin=self._tdl_bin,
                    storage_path=self._tdl_storage_path,
                    cancel_event=cancel_event,
                    on_proc=self._set_active_proc,
                )
                cp_dir = build_copyparty_url(dest, data_mount=self._data_mount)
                cp_dir_display = f"{cp_dir.rstrip('/')}/" if cp_dir else None
                course_kb, split_note = self._build_course_completion_markup(dest)
                if not files:
                    self._state.update_download_job(job_id, status="done", result="concluído (sem novos arquivos)")
                    cp_line = f"\nPasta (Tailscale): {cp_dir_display}" if cp_dir_display else ""
                    _report(
                        f"✅ #{job_id} Telegram (tdl) concluído em {dest} (nenhum arquivo novo ou já existente).{cp_line}{split_note}",
                        active=False,
                        reply_markup=course_kb,
                    )
                    return
                summary_lines = []
                for fpath in files[:10]:
                    size_txt = _format_size(fpath.stat().st_size)
                    cp_url = build_copyparty_url(fpath, data_mount=self._data_mount)
                    entry = f"• {fpath.name} ({size_txt})"
                    if cp_url:
                        entry += f"\n  {cp_url}"
                    summary_lines.append(entry)
                self._state.update_download_job(job_id, status="done", result=f"{len(files)} arquivo(s)")
                extra = f"\n… e mais {len(files) - 10} arquivo(s)." if len(files) > 10 else ""
                cp_line = f"\nPasta (Tailscale): {cp_dir_display}" if cp_dir_display else ""
                _report(
                    f"✅ #{job_id} Telegram (tdl) concluído ({len(files)} arquivo(s))!\n"
                    + "\n".join(summary_lines)
                    + extra
                    + f"\nSalvo em {dest}"
                    + cp_line
                    + split_note,
                    active=False,
                    reply_markup=course_kb,
                )
            elif kind == "tdl_upload":
                uploaded = upload_telegram_via_tdl(
                    Path(target),
                    data_mount=self._data_mount,
                    state=self._state,
                    tdl_bin=self._tdl_bin,
                    storage_path=self._tdl_storage_path,
                    cancel_event=cancel_event,
                    on_proc=self._set_active_proc,
                )
                size_txt = _format_size(uploaded.stat().st_size)
                self._state.update_download_job(job_id, status="done", result=f"enviado: {uploaded.name[:80]}")
                _report(
                    f"✅ #{job_id} Upload concluído para Mensagens Salvas!\n• {uploaded.name} ({size_txt})",
                    active=False,
                )
            elif kind == "unzip":
                safe_name, extract_dest, file_count, archive_count = extract_course_archives(
                    target,
                    data_mount=self._data_mount,
                    sevenz_bin=self._sevenz_bin,
                    ismount=self._ismount,
                    disk_usage=self._disk_usage,
                    cancel_event=cancel_event,
                    on_proc=self._set_active_proc,
                )
                cp_url = build_copyparty_url(extract_dest, data_mount=self._data_mount)
                cp_display = f"{cp_url.rstrip('/')}/" if cp_url else None
                cp_line = f"\nAcesso (Tailscale): {cp_display}" if cp_display else ""
                course_kb, split_note = self._build_course_completion_markup(extract_dest)
                self._state.update_download_job(
                    job_id,
                    status="done",
                    result=f"{file_count} arquivo(s) extraído(s)",
                )
                _report(
                    f"✅ #{job_id} Extração concluída ({safe_name})!\n"
                    f"• Arquivos compactados processados: {archive_count}\n"
                    f"• Arquivos em extraido/: {file_count}\n"
                    f"• Originais preservados em {extract_dest.parent}\n"
                    f"Pasta: {extract_dest}{cp_line}{split_note}",
                    active=False,
                    reply_markup=course_kb,
                )
            else:
                raise DownloadError(f"Tipo de download desconhecido: {kind}")
        except TopicConfirmationRequired as exc:
            inv = exc.inventory
            inv_text = format_topic_inventory(inv)
            zips_count = int(inv.get("zips", 0))
            others_count = int(inv.get("others", 0))
            extras_count = zips_count + others_count
            done_videos = int(inv.get("done_videos", 0))
            if exc.requested_limit is not None and exc.selected_count == 0:
                self._state.update_download_job(
                    job_id,
                    status="done",
                    result=f"vídeos 1..{exc.requested_limit} + arquivos já baixados",
                )
                _report(
                    f"✅ #{job_id} Tópico t.me/c/{exc.chat_id}/{exc.topic_id}\n"
                    f"{inv_text}\n"
                    f"Os vídeos 1..{exc.requested_limit} e todos os arquivos (ZIPs/outros) já foram baixados!",
                    active=False,
                )
                return
            action_payload: dict[str, object] = {
                "url": exc.url,
                "dest": str(exc.dest),
                "chat_id": exc.chat_id,
                "topic_id": exc.topic_id,
                "count": exc.file_count,
            }
            if exc.requested_limit is not None:
                action_payload["mode"] = "videos_zips"
                action_payload["limit"] = exc.requested_limit
                action_id = self._state.create_pending_action(
                    "tg_topic",
                    action_payload,
                    ttl_seconds=600,
                )
                confirm_kb = {
                    "inline_keyboard": [
                        [
                            {
                                "text": f"✅ Baixar vídeos 1..{exc.requested_limit} + {extras_count} arquivo(s)",
                                "callback_data": f"tgtopic:ok:{action_id}",
                            },
                            {
                                "text": "❌ Cancelar",
                                "callback_data": f"tgtopic:no:{action_id}",
                            },
                        ]
                    ]
                }
            else:
                action_id = self._state.create_pending_action(
                    "tg_topic",
                    action_payload,
                    ttl_seconds=600,
                )
                if done_videos >= 10:
                    step1 = done_videos + 10
                    step2 = done_videos + 20
                    label1 = f"🎬 Até {step1} (+10)"
                    label2 = f"🎬 Até {step2} (+20)"
                else:
                    step1 = 10
                    step2 = 20
                    label1 = "🎬 Até 10 vídeos + arquivos"
                    label2 = "🎬 Até 20 vídeos + arquivos"
                kb_rows: list[list[dict[str, str]]] = [
                    [
                        {"text": label1, "callback_data": f"tgtopic:v{step1}:{action_id}"},
                        {"text": label2, "callback_data": f"tgtopic:v{step2}:{action_id}"},
                    ]
                ]
                if extras_count > 0:
                    kb_rows.append(
                        [
                            {
                                "text": f"📦 Só ZIPs/arquivos ({extras_count})",
                                "callback_data": f"tgtopic:zips:{action_id}",
                            }
                        ]
                    )
                kb_rows.append(
                    [{"text": "⬇️ Baixar tudo (restantes)", "callback_data": f"tgtopic:all:{action_id}"}]
                )
                kb_rows.append([{"text": "❌ Cancelar", "callback_data": f"tgtopic:no:{action_id}"}])
                confirm_kb = {"inline_keyboard": kb_rows}
            self._state.update_download_job(
                job_id,
                status="cancelled",
                result=f"aguardando confirmação ({exc.file_count} arquivos)",
            )
            _report(
                f"📋 #{job_id} Tópico t.me/c/{exc.chat_id}/{exc.topic_id}\n"
                f"{inv_text}\n"
                f"Destino: {exc.dest}\n"
                "Escolha o lote para baixar (expira em 10 min):",
                active=False,
                reply_markup=confirm_kb,
            )
        except FloodWaitError as exc:
            logging.warning("Download #%s (%s) paused by FloodWait (%ss)", job_id, kind, exc.wait_seconds)
            self._state.update_download_job(job_id, status="failed", result=f"FloodWait {exc.wait_seconds}s")
            _report(
                f"⏳ #{job_id} ({kind}) pausado:\n{exc}",
                active=False,
                reply_markup=self.retry_markup(job_id),
            )
        except DownloadError as exc:
            if cancel_event.is_set() or "cancelado" in str(exc).lower():
                self._state.update_download_job(job_id, status="cancelled", result="cancelado pelo usuário")
                _report(
                    f"🛑 #{job_id} ({kind}) cancelado.",
                    active=False,
                    reply_markup=self.retry_markup(job_id),
                )
            else:
                logging.warning("Download #%s (%s) failed: %s", job_id, kind, exc)
                self._state.update_download_job(job_id, status="failed", result=str(exc)[:300])
                extra = " (verifique se está como 'Qualquer pessoa com o link')" if kind == "gdrive" else ""
                _report(
                    f"❌ #{job_id} Falha no {kind}{extra}:\n{str(exc)[:900]}",
                    active=False,
                    reply_markup=self.retry_markup(job_id),
                )
        except Exception as exc:
            logging.error("Unexpected download #%s (%s) error: %s", job_id, kind, type(exc).__name__)
            self._state.update_download_job(job_id, status="failed", result=type(exc).__name__)
            _report(
                f"❌ #{job_id} Erro interno no download ({kind}).",
                active=False,
                reply_markup=self.retry_markup(job_id),
            )
        finally:
            with self._lock:
                self._active_job_id = None
                self._active_proc = None
