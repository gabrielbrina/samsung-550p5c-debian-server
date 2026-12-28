"""Read-only server status commands and Passo 1 health JSON reader."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import http.client
import ipaddress
import json
from pathlib import Path
import random
import re
import shutil
import sqlite3
import subprocess
import time
from typing import Any, Callable
from urllib.parse import quote, urlencode, urlsplit

from config import Config
from downloads import (
    DATA_MOUNT,
    DEFAULT_TDL_BIN,
    DEFAULT_TDL_STORAGE_PATH,
    MAX_TDL_UPLOAD_BYTES,
    _format_size,
    build_copyparty_url,
    refresh_telegram_catalog,
    resolve_course_destination,
    sanitize_course_name,
    search_local_upload_files,
)
from opencode_go import OpenCodeGoClient
import oracle
import os
import quiz_game
import sys
import tempfile


def _load_city_mail_module() -> Any | None:
    try:
        import city_mail  # type: ignore[import-not-found]
        return city_mail
    except ImportError:
        pass
    for candidate in (
        Path(__file__).resolve().parent.parent / "city-mail",
        Path("/opt/city-mail"),
    ):
        if (candidate / "city_mail.py").is_file():
            s = str(candidate)
            if s not in sys.path:
                sys.path.insert(0, s)
            try:
                import city_mail  # type: ignore[import-not-found]
                return city_mail
            except ImportError:
                return None
    return None

SUNDAY_EDITION_DIR = Path("/srv/dados/compartilhado/kindle/sunday-edition")
SUNDAY_STEM_RE = re.compile(r"^BRINA-Sunday-\d{4}-\d{2}-\d{2}$")
MOVIES_DIR = Path("/srv/dados/midia/filmes")
MEDIA_ROOT = Path("/srv/dados/midia")
MOVIE_EXTENSIONS = frozenset({".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv", ".webm"})
BRINAFLIX_URL = "https://flix.home.gabrielbrina.com.br"
JELLYFIN_SETUP_HINT = (
    "Configure JELLYFIN_API_KEY em /etc/default/brina-telegram-bot "
    "(crie a chave em https://flix.home.gabrielbrina.com.br/ → Painel → Chaves de API)."
)
SUBTITLE_SUFFIXES: tuple[str, ...] = (".pt-BR.srt", ".pt-PT.srt", ".pt.srt", ".en.srt", ".srt")
MAX_SRT_BYTES = 5 * 1024 * 1024
_SRT_TIMING_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_ASS_TAG_RE = re.compile(r"\{\\[^}]*\}")
HOMEBOX_DB_PATH = Path("/srv/local/homebox/data/homebox.db")
HOMEBOX_URL = "https://box.home.gabrielbrina.com.br"
JELLYFIN_HOST = "127.0.0.1"
JELLYFIN_PORT = 8096
TAILSCALE_TIMEOUT_SECONDS = 4
WARRANTY_DAYS_AHEAD = 30
DIRECT_PLAY_CODECS = frozenset({"h264", "hevc", "h265"})

SILVERBULLET_URL = "https://notes.home.gabrielbrina.com.br"
MAX_NOTA_CHARS = 2000

READECK_HOST = "127.0.0.1"
READECK_PORT = 8182
READECK_URL = "https://save.home.gabrielbrina.com.br/"
READECK_SETUP_HINT = (
    "Gere um API token em https://save.home.gabrielbrina.com.br/profile/tokens "
    "e salve em /etc/brina-telegram-bot/readeck.token"
)

EZBOOKKEEPING_HOST = "127.0.0.1"
EZBOOKKEEPING_PORT = 8184
EZBOOKKEEPING_URL = "https://money.home.gabrielbrina.com.br/"
EZBOOKKEEPING_SETUP_HINT = (
    "Configure o token da API do ezBookkeeping em /etc/brina-telegram-bot/ezbookkeeping.token "
    f"({EZBOOKKEEPING_URL})"
)
GASTO_PENDING_TTL_SECONDS = 600
_BOOKMARK_TRAILING_PUNCT = ".,;:!?)]}>"
_BRL_AMOUNT_RE = re.compile(r"^(?:R\$\s*)?([0-9][0-9.,]*)\s+(.+)$", re.IGNORECASE)
_OBFUSCATED_IP_LABEL_RE = re.compile(r"^0x[0-9a-f]+$", re.IGNORECASE)

ALLOWED_UNITS: tuple[str, ...] = (
    "ssh.service",
    "tailscaled.service",
    "jellyfin.service",
    "qbittorrent-nox.service",
    "brinabooks.service",
    "brinabooks-backup.timer",
    "samsung-backup.timer",
)

LOCAL_PROBES: dict[str, tuple[str, int, str]] = {
    "jellyfin": ("127.0.0.1", 8096, "/health"),
    "qbittorrent": ("127.0.0.1", 8080, "/"),
    "brinabooks": ("127.0.0.1", 8787, "/"),
    "bookorbit": ("127.0.0.1", 8788, "/"),
}

HELP_TEXT = (
    "Comandos disponíveis:\n"
    "/painel — painel interativo com botões\n"
    "/hoje — resumo diário, garantias Homebox e Sunday Edition (.done)\n"
    "/fila — downloads ativos e recentes\n"
    "/repetir <id> — reinicia um job que falhou ou foi cancelado (alias /retry)\n"
    "/cinema [max_min] — roleta BRINAFLIX (3 filmes, ex: /cinema 95)\n"
    "/atualizar — dispara scan da biblioteca do BRINAFLIX (Jellyfin)\n"
    "/sussurro — últimas 4 falas do filme/série em reprodução no Jellyfin\n"
    "/rota — diagnóstico Tailscale (Direct vs DERP relay)\n"
    "/status — serviços essenciais e endpoints locais\n"
    "/disco — SSD, HDD (/srv/dados) e espaço livre\n"
    "/backup — último backup pCloud, .verified e cryptcheck\n"
    "/saude — CPU, SMART e frescor do watchdog\n"
    "/livros — BrinaBooks, BookOrbit e snapshot diário\n"
    "/torrents — qBittorrent e taxas (via watchdog)\n"
    "/nota <texto> — nota rápida no SilverBullet (Inbox/YYYY-MM-DD.md)\n"
    "/salvar <URL> [domingo] — salvar link no Readeck (tag domingo opcional)\n"
    "/gasto <valor> <descrição> — registrar gasto no ezBookkeeping (com confirmação)\n"
    "/curso <nome> [links...] [N] — define pasta ou baixa tópico/links t.me/c/... (N = até N vídeos + ZIPs)\n"
    "/deszipar <nome> — extrai .zip/.zip.001/.7z/.rar em /srv/dados/midia/cursos/<nome>/extraido\n"
    "/catalogo atualizar [force] — indexa tópicos de fóruns no SQLite local (cooldown 24h)\n"
    "/buscar <termo> — busca tópicos no catálogo local (zero API Telegram)\n"
    "/continuar — progresso de estudos dos checklists em SilverBullet\n"
    "/enviar <termo> — envia arquivo local (≤2 GiB) para Mensagens Salvas via tdl up\n"
    "/jogo — Quem escreveu isso? (quiz com seus destaques e notas)\n"
    "/oraculo — previsões em papel seladas (envie foto com legenda /oraculo <livro>)\n"
    "/correio <surface|thinkpad> <msg> — carta assíncrona (texto ou áudio) entre cidades\n"
    "/limpar — remove teclado antigo fixo do chat\n"
    "/go <texto> — perguntar ao OpenCode Go (quando ativado)\n"
    "/help — esta ajuda\n"
    "Links:\n"
    "• Gofile ou Google Drive → /srv/dados/midia/filmes (adicione 'série' para /srv/dados/midia/series)\n"
    "• X / Twitter (x.com, twitter.com, fxtwitter.com, vxtwitter.com) → /srv/dados/compartilhado/telegram/x\n"
    "• YouTube (youtube.com/watch, youtu.be, shorts, m.youtube.com) → /srv/dados/compartilhado/telegram/yt\n"
    "• Telegram (t.me/c/<canal>/<msg> ou t.me/<user>/<msg>) → /srv/dados/midia/cursos/<nome|geral> (via tdl)"
)


BOT_COMMANDS: list[dict[str, str]] = [
    {"command": "painel", "description": "Painel interativo com botões"},
    {"command": "hoje", "description": "Resumo diário, garantias e Sunday Edition"},
    {"command": "saude", "description": "CPU, SMART e frescor do watchdog"},
    {"command": "disco", "description": "SSD, HDD (/srv/dados) e espaço livre"},
    {"command": "backup", "description": "Status do backup pCloud e BrinaBooks"},
    {"command": "fila", "description": "Downloads ativos e recentes"},
    {"command": "repetir", "description": "Repetir download que falhou ou foi cancelado"},
    {"command": "curso", "description": "Baixar links t.me/c/... em pasta de curso"},
    {"command": "deszipar", "description": "Extrair arquivos .zip/.7z/.rar de um curso"},
    {"command": "catalogo", "description": "Atualizar catálogo local de tópicos (tdl)"},
    {"command": "buscar", "description": "Buscar tópicos no catálogo local"},
    {"command": "continuar", "description": "Continuar curso pelo checklist SilverBullet"},
    {"command": "enviar", "description": "Enviar arquivo local (≤2 GiB) p/ Salvas"},
    {"command": "jogo", "description": "Quiz: Quem escreveu isso?"},
    {"command": "oraculo", "description": "Oráculo de papel (previsões de livros)"},
    {"command": "correio", "description": "Correio assíncrono (surface/thinkpad)"},
    {"command": "cinema", "description": "Roleta BRINAFLIX (3 filmes)"},
    {"command": "atualizar", "description": "Atualizar biblioteca do BRINAFLIX (Jellyfin)"},
    {"command": "sussurro", "description": "Últimas 4 falas da legenda no Jellyfin"},
    {"command": "rota", "description": "Diagnóstico Tailscale (Direct vs DERP)"},
    {"command": "livros", "description": "BrinaBooks, BookOrbit e snapshot diário"},
    {"command": "nota", "description": "Nota rápida no SilverBullet"},
    {"command": "salvar", "description": "Salvar link no Readeck"},
    {"command": "gasto", "description": "Registrar gasto no ezBookkeeping"},
    {"command": "go", "description": "Perguntar ao OpenCode Go"},
    {"command": "status", "description": "Serviços essenciais e endpoints locais"},
    {"command": "help", "description": "Ajuda e lista de comandos"},
]

PANEL_MARKUP: dict[str, Any] = {
    "inline_keyboard": [
        [
            {"text": "🩺 Saúde", "callback_data": "panel:saude"},
            {"text": "💾 Disco", "callback_data": "panel:disco"},
            {"text": "☁️ Backup", "callback_data": "panel:backup"},
        ],
        [
            {"text": "📥 Fila", "callback_data": "panel:fila"},
            {"text": "🎬 Cinema", "callback_data": "panel:cinema"},
            {"text": "📚 Livros", "callback_data": "panel:livros"},
        ],
        [
            {"text": "☀️ Hoje", "callback_data": "panel:hoje"},
            {"text": "🗺️ Rota", "callback_data": "panel:rota"},
            {"text": "👂 Sussurro", "callback_data": "panel:sussurro"},
        ],
        [
            {"text": "🔄 Atualizar Painel", "callback_data": "panel:home"},
            {"text": "🎞️ Atualizar Lib", "callback_data": "jellyfin:refresh"},
        ],
        [
            {"text": "🏠 BRINA Home", "url": "https://home.gabrielbrina.com.br/"},
            {"text": "📁 Arquivos", "url": "https://files.home.gabrielbrina.com.br/"},
        ],
    ]
}


def build_panel_keyboard() -> dict[str, Any]:
    return {"inline_keyboard": [list(row) for row in PANEL_MARKUP["inline_keyboard"]]}


def find_latest_sunday_edition(directory: Path = SUNDAY_EDITION_DIR) -> dict[str, Any] | None:
    """Return metadata for the newest BRINA-Sunday-YYYY-MM-DD.done edition, if readable."""
    try:
        if not directory.is_dir():
            return None
        markers = sorted(
            (p for p in directory.glob("BRINA-Sunday-*.done") if SUNDAY_STEM_RE.fullmatch(p.stem)),
            key=lambda p: p.stem,
            reverse=True,
        )
    except OSError:
        return None
    if not markers:
        return None
    done = markers[0]
    stem = done.stem
    epub = directory / f"{stem}.epub"
    pdf = directory / f"{stem}.pdf"
    return {
        "stem": stem,
        "done": done,
        "epub": epub if epub.is_file() else None,
        "pdf": pdf if pdf.is_file() else None,
    }


def resolve_sunday_edition_file(
    stem: str,
    fmt: str,
    directory: Path = SUNDAY_EDITION_DIR,
) -> Path | None:
    """Safely resolve a validated Sunday Edition EPUB or PDF file path."""
    if not SUNDAY_STEM_RE.fullmatch(stem):
        return None
    if fmt not in ("epub", "pdf"):
        return None
    done = directory / f"{stem}.done"
    target = directory / f"{stem}.{fmt}"
    try:
        if not done.is_file() or not target.is_file():
            return None
        if target.resolve().parent != directory.resolve():
            return None
    except OSError:
        return None
    return target


@dataclass(frozen=True)
class HealthSnapshot:
    ok: bool
    stale: bool
    reason: str
    age_seconds: int | None
    data: dict[str, Any] | None


def _parse_iso_timestamp(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def load_health_snapshot(
    path: Path,
    *,
    max_bytes: int = 16384,
    max_age_seconds: int = 900,
    clock: Callable[[], float] = time.time,
) -> HealthSnapshot:
    """Safely read Passo 1's sanitized /run/brina-health/public/status.json (schema 1)."""
    if not path.is_file():
        return HealthSnapshot(False, True, "arquivo de saúde ausente", None, None)
    try:
        with path.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError:
        return HealthSnapshot(False, True, "arquivo de saúde ilegível", None, None)

    if len(raw) > max_bytes:
        return HealthSnapshot(False, True, "arquivo de saúde excede 16 KiB", None, None)

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HealthSnapshot(False, True, "JSON de saúde inválido", None, None)

    if not isinstance(data, dict):
        return HealthSnapshot(False, True, "JSON de saúde não é objeto", None, None)

    schema = data.get("schema") if "schema" in data else data.get("schema_version")
    if type(schema) is not int or schema != 1:
        return HealthSnapshot(False, True, f"schema inesperado ({schema!r})", None, None)

    gen_ts = _parse_iso_timestamp(data.get("generated_at"))
    if gen_ts is None:
        return HealthSnapshot(False, True, "campo generated_at ausente/inválido", None, data)

    age = int(max(0.0, clock() - gen_ts))
    stale = age > max_age_seconds
    reason = f"dados desatualizados ({age}s > {max_age_seconds}s)" if stale else "ok"
    return HealthSnapshot(True, stale, reason, age, data)


def _format_bytes(value: Any) -> str:
    if type(value) not in (int, float) or value < 0:
        return "n/d"
    num = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if num < 1024.0 or unit == "TiB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024.0
    return f"{num:.1f} TiB"


def _format_rate(bps: Any) -> str:
    if type(bps) not in (int, float) or bps < 0:
        return "n/d"
    return f"{_format_bytes(bps)}/s"


def default_systemd_show(unit: str, timeout: int = 2) -> str:
    """Query a single allowlisted systemd unit using shell=False and fixed argv."""
    if unit not in ALLOWED_UNITS:
        return "blocked"
    argv = ["/usr/bin/systemctl", "show", unit, "--property=ActiveState", "--value"]
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    out = proc.stdout.strip()
    return out if proc.returncode == 0 and out else "unknown"


def default_http_probe(name: str, timeout: int = 2) -> str:
    """Probe a fixed loopback HTTP endpoint (never follows redirects, zero auth creds)."""
    target = LOCAL_PROBES.get(name)
    if target is None:
        return "blocked"
    host, port, path = target
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read(128)
        return f"HTTP {resp.status}"
    except (OSError, http.client.HTTPException):
        return "down"
    finally:
        conn.close()


def _root_disk_fallback() -> str:
    try:
        usage = shutil.disk_usage("/")
        return f"{_format_bytes(usage.free)} livres / {_format_bytes(usage.total)}"
    except OSError:
        return "n/d"


def parse_cinema_max_minutes(arg: str) -> int | None:
    """Parse optional max runtime in minutes for /cinema (1..600)."""
    text = arg.strip()
    if not text or text in ("0", "all", "todos"):
        return None
    if not text.isascii() or not text.isdigit():
        return None
    val = int(text)
    if val <= 0 or val > 600:
        return None
    return val


def default_jellyfin_movies(
    api_key: str,
    max_minutes: int | None = None,
    timeout: int = 3,
) -> list[dict[str, Any]] | None:
    """Query local Jellyfin API for unplayed movies with Direct Play codec info."""
    if not api_key:
        return None
    query = urlencode(
        {
            "Recursive": "true",
            "IncludeItemTypes": "Movie",
            "IsPlayed": "false",
            "Fields": "MediaStreams,RunTimeTicks",
            "Limit": "150",
        }
    )
    conn = http.client.HTTPConnection(JELLYFIN_HOST, JELLYFIN_PORT, timeout=timeout)
    try:
        conn.request("GET", f"/Items?{query}", headers={"X-Emby-Token": api_key, "Accept": "application/json"})
        resp = conn.getresponse()
        raw = resp.read(2 * 1024 * 1024)
        if resp.status != 200:
            return None
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, http.client.HTTPException, UnicodeDecodeError, json.JSONDecodeError):
        return None
    finally:
        conn.close()

    items = payload.get("Items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return None

    movies: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        if not name:
            continue
        year = item.get("ProductionYear")
        ticks = item.get("RunTimeTicks")
        minutes: int | None = None
        if type(ticks) in (int, float) and ticks > 0:
            minutes = int(round(float(ticks) / 600_000_000.0))
        if max_minutes is not None and minutes is not None and minutes > max_minutes:
            continue
        if max_minutes is not None and minutes is None:
            continue
        codec = ""
        streams = item.get("MediaStreams")
        if isinstance(streams, list):
            for st in streams:
                if isinstance(st, dict) and st.get("Type") == "Video":
                    codec = str(st.get("Codec") or "").strip().lower()
                    break
        direct_play = codec in DIRECT_PLAY_CODECS if codec else False
        movies.append(
            {
                "name": name,
                "year": year if type(year) is int else None,
                "minutes": minutes,
                "codec": codec.upper() if codec else "",
                "direct_play": direct_play,
            }
        )
    return movies


def sample_local_movies(
    movies_dir: Path = MOVIES_DIR,
    limit: int = 3,
    rng: random.Random | None = None,
) -> list[dict[str, Any]] | None:
    """Fail-safe read-only sampler of movie files under /srv/dados/midia/filmes."""
    try:
        if not movies_dir.is_dir():
            return None
        candidates: list[Path] = []
        for entry in movies_dir.iterdir():
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_file() and entry.suffix.lower() in MOVIE_EXTENSIONS:
                    candidates.append(entry)
                elif entry.is_dir():
                    for sub in entry.iterdir():
                        if not sub.name.startswith(".") and sub.is_file() and sub.suffix.lower() in MOVIE_EXTENSIONS:
                            candidates.append(sub)
            except OSError:
                continue
    except OSError:
        return None

    if not candidates:
        return []
    chooser = rng if rng is not None else random.Random()
    picked = chooser.sample(candidates, k=min(limit, len(candidates)))
    return [
        {
            "name": p.stem,
            "year": None,
            "minutes": None,
            "codec": "",
            "direct_play": False,
        }
        for p in picked
    ]


def default_jellyfin_sessions(
    api_key: str,
    timeout: int = 3,
) -> list[dict[str, Any]] | None:
    """Query local Jellyfin API (/Sessions) for active playback sessions."""
    if not api_key:
        return None
    conn = http.client.HTTPConnection(JELLYFIN_HOST, JELLYFIN_PORT, timeout=timeout)
    try:
        conn.request("GET", "/Sessions", headers={"X-Emby-Token": api_key, "Accept": "application/json"})
        resp = conn.getresponse()
        raw = resp.read(2 * 1024 * 1024)
        if resp.status != 200:
            return None
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, http.client.HTTPException, UnicodeDecodeError, json.JSONDecodeError):
        return None
    finally:
        conn.close()
    if not isinstance(payload, list):
        return None
    return [item for item in payload if isinstance(item, dict)]


def default_jellyfin_refresh(api_key: str, timeout: int = 8) -> tuple[bool, str]:
    """Trigger a local Jellyfin library scan via POST /Library/Refresh."""
    if not api_key:
        return (False, "API key ausente")
    conn = http.client.HTTPConnection(JELLYFIN_HOST, JELLYFIN_PORT, timeout=timeout)
    try:
        conn.request(
            "POST",
            "/Library/Refresh",
            headers={"X-Emby-Token": api_key, "Accept": "application/json"},
        )
        resp = conn.getresponse()
        resp.read(1024)
        if resp.status in (200, 202, 204):
            return (True, f"HTTP {resp.status}")
        return (False, f"HTTP {resp.status}")
    except (OSError, http.client.HTTPException) as exc:
        return (False, type(exc).__name__)
    finally:
        conn.close()


def _extract_position_ticks(session: dict[str, Any]) -> float | None:
    play_state = session.get("PlayState")
    if not isinstance(play_state, dict):
        return None
    ticks = play_state.get("PositionTicks")
    if type(ticks) in (int, float) and ticks >= 0:
        return float(ticks)
    return None


def pick_active_jellyfin_session(sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the best active playing/paused Jellyfin session with NowPlayingItem and PositionTicks."""
    candidates: list[tuple[int, dict[str, Any]]] = []
    for session in sessions:
        item = session.get("NowPlayingItem")
        if not isinstance(item, dict):
            continue
        ticks = _extract_position_ticks(session)
        if ticks is None:
            continue
        play_state = session.get("PlayState")
        is_paused = bool(play_state.get("IsPaused", False)) if isinstance(play_state, dict) else False
        has_path = bool(str(item.get("Path") or "").strip())
        # Lower rank = higher priority: playing+path > paused+path > playing > paused
        rank = (0 if has_path else 2) + (1 if is_paused else 0)
        candidates.append((rank, session))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]


def format_media_title(item: dict[str, Any]) -> str:
    """Format a movie or episode title cleanly for Telegram display."""
    name = str(item.get("Name") or "").strip()
    series_name = str(item.get("SeriesName") or "").strip()
    if series_name:
        season = item.get("ParentIndexNumber")
        episode = item.get("IndexNumber")
        ep_code = ""
        if type(season) is int and type(episode) is int:
            ep_code = f"S{season:02d}E{episode:02d}"
        elif type(episode) is int:
            ep_code = f"E{episode:02d}"
        parts = [p for p in (ep_code, name) if p]
        return f"{series_name} — {' '.join(parts)}" if parts else series_name
    return name or "Mídia em reprodução"


def format_timestamp_mmss(seconds: float) -> str:
    """Format non-negative seconds as MM:SS (or HH:MM:SS when >= 1 hour)."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def find_matching_srt(
    media_path_raw: str,
    *,
    media_root: Path = MEDIA_ROOT,
) -> Path | None:
    """Find the best external .srt next to a media file, strictly inside media_root."""
    raw = media_path_raw.strip()
    if not raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return None
    candidate = Path(raw)
    if not candidate.is_absolute() or ".." in candidate.parts:
        return None
    try:
        root_resolved = media_root.resolve()
        media_resolved = candidate.resolve()
    except OSError:
        return None
    if not media_resolved.is_relative_to(root_resolved):
        return None

    parent = media_resolved.parent
    stem = media_resolved.stem
    if not stem:
        return None
    try:
        if not parent.is_dir():
            return None
    except OSError:
        return None

    def _validate_srt(path: Path) -> Path | None:
        try:
            if not path.is_file():
                return None
            resolved = path.resolve()
            if not resolved.is_relative_to(root_resolved):
                return None
            if resolved.suffix.lower() != ".srt":
                return None
            return resolved
        except OSError:
            return None

    # Exact priority match first (.pt-BR.srt, .pt-PT.srt, .pt.srt, .en.srt, .srt)
    for suffix in SUBTITLE_SUFFIXES:
        found = _validate_srt(parent / f"{stem}{suffix}")
        if found is not None:
            return found

    # Case-insensitive fallback in the same directory
    try:
        siblings = [p for p in parent.iterdir() if p.name.startswith(f"{stem}.")]
    except OSError:
        return None
    lower_map = {p.name[len(stem):].lower(): p for p in siblings}
    for suffix in SUBTITLE_SUFFIXES:
        hit = lower_map.get(suffix.lower())
        if hit is not None:
            found = _validate_srt(hit)
            if found is not None:
                return found
    return None


def _timing_to_seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_srt_text(text: str) -> list[tuple[float, float, str]]:
    """Parse SRT subtitle text into sorted (start_sec, end_sec, clean_text) cues."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    cues: list[tuple[float, float, str]] = []
    for block in re.split(r"\n{2,}", normalized.strip()):
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        timing_idx = -1
        match: re.Match[str] | None = None
        for idx, line in enumerate(lines):
            m = _SRT_TIMING_RE.search(line)
            if m is not None:
                timing_idx = idx
                match = m
                break
        if match is None:
            continue
        start_sec = _timing_to_seconds(match.group(1), match.group(2), match.group(3), match.group(4))
        end_sec = _timing_to_seconds(match.group(5), match.group(6), match.group(7), match.group(8))
        raw_dialogue = lines[timing_idx + 1:]
        cleaned_lines: list[str] = []
        for ln in raw_dialogue:
            ln = _HTML_TAG_RE.sub("", ln)
            ln = _ASS_TAG_RE.sub("", ln)
            ln = re.sub(r"\s+", " ", ln).strip()
            if ln:
                cleaned_lines.append(ln)
        if not cleaned_lines:
            continue
        cues.append((start_sec, end_sec, " ".join(cleaned_lines)))
    cues.sort(key=lambda c: c[0])
    return cues


def parse_srt_cues(srt_path: Path, *, max_bytes: int = MAX_SRT_BYTES) -> list[tuple[float, float, str]]:
    """Read an .srt file (UTF-8 with latin-1 fallback) and parse dialogue cues."""
    try:
        with srt_path.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError:
        return []
    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="replace")
    return parse_srt_text(text)


def extract_recent_cues(
    cues: list[tuple[float, float, str]],
    pos_sec: float,
    *,
    limit: int = 4,
) -> list[tuple[float, float, str]]:
    """Return the last `limit` dialogue cues whose start time is <= pos_sec + 1.0."""
    cutoff = pos_sec + 1.0
    eligible = [cue for cue in cues if cue[0] <= cutoff]
    if limit <= 0:
        return []
    return eligible[-limit:]


def default_tailscale_status(timeout: int = TAILSCALE_TIMEOUT_SECONDS) -> dict[str, Any] | None:
    """Run `tailscale status --json` with shell=False and short timeout."""
    ts_bin = shutil.which("tailscale") or "/usr/bin/tailscale"
    try:
        proc = subprocess.run(
            [ts_bin, "status", "--json"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _short_ts_name(node: dict[str, Any]) -> str:
    host = str(node.get("HostName") or "").strip()
    if host:
        return host
    dns = str(node.get("DNSName") or "").strip().rstrip(".")
    return dns.split(".", 1)[0] if dns else "desconhecido"


def format_tailscale_route_report(data: dict[str, Any]) -> str:
    """Format sanitized Tailscale node/peer route & DERP relay status (no keys/IPs)."""
    lines = ["🗺️ Tailscale (/rota):"]
    self_node = data.get("Self")
    if isinstance(self_node, dict):
        s_name = _short_ts_name(self_node)
        s_online = "online" if self_node.get("Online") is not False else "offline"
        s_relay = str(self_node.get("Relay") or "").strip()
        s_route = f"DERP ({s_relay})" if s_relay else "local"
        lines.append(f"- {s_name} (este servidor): {s_online} | {s_route}")

    peers_raw = data.get("Peer")
    peers: list[dict[str, Any]] = []
    if isinstance(peers_raw, dict):
        peers = [p for p in peers_raw.values() if isinstance(p, dict)]
    peers.sort(key=lambda p: (not bool(p.get("Online")), _short_ts_name(p).lower()))

    if not peers:
        lines.append("- Peers: nenhum peer retornado")
        return "\n".join(lines)

    for peer in peers:
        name = _short_ts_name(peer)
        online = bool(peer.get("Online"))
        cur_addr = str(peer.get("CurAddr") or "").strip()
        relay = str(peer.get("Relay") or "").strip()
        if not online:
            state = "offline"
            route = f"último relay {relay}" if relay else "sem rota ativa"
        elif cur_addr:
            state = "online"
            route = "Direct"
        elif relay:
            state = "online"
            route = f"DERP ({relay})"
        else:
            state = "online"
            route = "relay/aguardando"
        icon = "🟢" if online else "⚪"
        lines.append(f"{icon} {name}: {state} | {route}")
    return "\n".join(lines)


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.startswith("0001-01-01"):
        return None
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def query_homebox_warranties(
    db_path: Path = HOMEBOX_DB_PATH,
    *,
    days_ahead: int = WARRANTY_DAYS_AHEAD,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Read-only SQLite query for Homebox items with warranty expiring within `days_ahead` days."""
    try:
        if not db_path.is_file() or db_path.stat().st_size == 0:
            return []
    except OSError:
        return []

    ref_day = today if today is not None else datetime.now(timezone.utc).date()
    uri = f"file:{quote(str(db_path))}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.execute("PRAGMA query_only=ON")
        cols_info = conn.execute("PRAGMA table_info(items)").fetchall()
        cols = {str(row[1]).lower(): str(row[1]) for row in cols_info if len(row) >= 2}
        if "name" not in cols:
            return []
        warranty_col = None
        for candidate in (
            "warranty_expires",
            "warranty_expires_at",
            "warranty_expiration",
            "warranty_expiration_date",
        ):
            if candidate in cols:
                warranty_col = cols[candidate]
                break
        if warranty_col is None:
            return []

        select_parts = [cols["name"], warranty_col]
        where_parts = [f"{warranty_col} IS NOT NULL", f"TRIM({warranty_col}) != ''"]
        if "archived" in cols:
            where_parts.append(f"COALESCE({cols['archived']}, 0) = 0")
        if "lifetime_warranty" in cols:
            where_parts.append(f"COALESCE({cols['lifetime_warranty']}, 0) = 0")

        sql = f"SELECT {', '.join(select_parts)} FROM items WHERE {' AND '.join(where_parts)}"
        rows = conn.execute(sql).fetchall()
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    expiring: list[dict[str, Any]] = []
    for name, raw_exp in rows:
        exp_date = _parse_iso_date(raw_exp)
        if exp_date is None:
            continue
        delta = (exp_date - ref_day).days
        if 0 <= delta <= days_ahead:
            expiring.append(
                {
                    "name": str(name).strip() or "item",
                    "expires": exp_date.isoformat(),
                    "days_left": delta,
                }
            )
    expiring.sort(key=lambda item: (item["days_left"], item["name"].lower()))
    return expiring


def append_silverbullet_note(
    space_dir: Path,
    text: str,
    *,
    now_ts: float | None = None,
) -> tuple[bool, str]:
    """Safely append a timestamped bullet to <space_dir>/Inbox/YYYY-MM-DD.md."""
    cleaned = text.strip()
    if not cleaned:
        return (False, "Uso: /nota <texto>")
    if len(cleaned) > MAX_NOTA_CHARS:
        return (False, f"Nota muito longa ({len(cleaned)} > {MAX_NOTA_CHARS} caracteres).")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return (False, "Nota rejeitada: caracteres de controle não são permitidos.")
    if "../" in cleaned or "..\\" in cleaned:
        return (False, "Nota rejeitada: sequência de travessia de diretório detectada.")

    ts = time.time() if now_ts is None else now_ts
    dt = datetime.fromtimestamp(ts)
    date_str = dt.strftime("%Y-%m-%d")
    hh_mm = dt.strftime("%H:%M")

    try:
        space_resolved = space_dir.resolve()
        inbox_dir = space_dir / "Inbox"
        if inbox_dir.is_symlink():
            return (False, "Diretório Inbox inválido (symlink não permitido).")
        inbox_dir.mkdir(parents=True, exist_ok=True)
        inbox_resolved = inbox_dir.resolve()
        if inbox_resolved.parent != space_resolved:
            return (False, "Diretório Inbox fora de SILVERBULLET_SPACE_DIR.")

        target = inbox_dir / f"{date_str}.md"
        if target.is_symlink():
            return (False, "Arquivo de nota inválido (symlink não permitido).")
        target_resolved = target.resolve()
        if target_resolved.parent != inbox_resolved or not target_resolved.is_relative_to(space_resolved):
            return (False, "Caminho de nota fora de SILVERBULLET_SPACE_DIR.")

        with target.open("a", encoding="utf-8") as fh:
            fh.write(f"- {hh_mm} — {cleaned}\n")
    except OSError as exc:
        return (False, f"Falha ao salvar nota: {type(exc).__name__}")

    return (True, f"📝 Nota salva em Inbox/{date_str}.md ({hh_mm}).\n{SILVERBULLET_URL}/Inbox/{date_str}")


def _is_blocked_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return _is_blocked_ip(addr.ipv4_mapped)
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_bookmark_url(raw_url: str) -> str | None:
    """Validate an http/https URL and block private/loopback/internal SSRF targets."""
    url = raw_url.strip().rstrip(_BOOKMARK_TRAILING_PUNCT)
    if not url or url.startswith("-") or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.port is not None and parts.port not in (80, 443):
        return None
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return None

    # Check IP literals (IPv4 / IPv6 / IPv4-mapped IPv6).
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        return None if _is_blocked_ip(ip_obj) else url

    # Block localhost / internal DNS suffixes and single-label hosts.
    if (
        host == "localhost"
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".home.arpa")
        or "." not in host
    ):
        return None

    # Block obfuscated IPv4 notations (hex labels, pure-digit labels, octal leading zero).
    labels = host.split(".")
    if all(lbl.isdigit() or _OBFUSCATED_IP_LABEL_RE.fullmatch(lbl) for lbl in labels):
        return None

    return url


def default_readeck_save(
    url: str,
    labels: list[str],
    token: str,
    timeout: int = 10,
) -> tuple[bool, str]:
    """POST a bookmark to local Readeck instance (127.0.0.1:8182)."""
    body = json.dumps({"url": url, "labels": labels}).encode("utf-8")
    conn = http.client.HTTPConnection(READECK_HOST, READECK_PORT, timeout=timeout)
    try:
        conn.request(
            "POST",
            "/api/bookmarks",
            body=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        resp = conn.getresponse()
        resp.read(4096)
        if 200 <= resp.status < 300:
            return (True, f"HTTP {resp.status}")
        return (False, f"HTTP {resp.status}")
    except (OSError, http.client.HTTPException) as exc:
        return (False, type(exc).__name__)
    finally:
        conn.close()


def parse_brl_expense(arg: str) -> tuple[int, str] | None:
    """Parse BRL expense like '42,90 mercado' or 'R$ 15.50 café' into (cents, description)."""
    match = _BRL_AMOUNT_RE.match(arg.strip())
    if not match:
        return None
    raw_num, raw_desc = match.group(1), match.group(2).strip()
    if not raw_desc or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_desc):
        return None
    if len(raw_desc) > 200:
        return None

    if "," in raw_num and "." in raw_num:
        # Decide decimal separator by whichever appears last.
        if raw_num.rfind(",") > raw_num.rfind("."):
            normalized = raw_num.replace(".", "").replace(",", ".")
        else:
            normalized = raw_num.replace(",", "")
    elif "," in raw_num:
        parts = raw_num.split(",")
        if len(parts) != 2 or not parts[1].isdigit() or len(parts[1]) > 2:
            return None
        normalized = f"{parts[0]}.{parts[1]}"
    elif "." in raw_num:
        parts = raw_num.split(".")
        if len(parts) == 2 and len(parts[1]) <= 2 and parts[1].isdigit():
            normalized = f"{parts[0]}.{parts[1]}"
        elif all(p.isdigit() for p in parts):
            normalized = "".join(parts)
        else:
            return None
    else:
        normalized = raw_num

    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", normalized):
        return None
    if "." in normalized:
        reais_s, frac_s = normalized.split(".", 1)
        cents = int(reais_s) * 100 + int(frac_s.ljust(2, "0"))
    else:
        cents = int(normalized) * 100
    if cents <= 0 or cents > 100_000_000:
        return None
    return (cents, raw_desc)


def format_brl_cents(cents: int) -> str:
    reais = cents // 100
    rem = cents % 100
    reais_fmt = f"{reais:,}".replace(",", ".")
    return f"R$ {reais_fmt},{rem:02d}"


_COURSE_CHECKBOX_RE = re.compile(r"^(\s*-\s*\[)([ xX])(\]\s+)(.+?)\s*$")


def scan_course_checklists(
    space_dir: Path,
    *,
    data_mount: Path = DATA_MOUNT,
) -> list[dict[str, Any]]:
    """Scan <space_dir>/Cursos/*.md for study checklist progress (zero MTProto)."""
    cursos_dir = space_dir / "Cursos"
    try:
        if not cursos_dir.is_dir() or cursos_dir.is_symlink():
            return []
        cursos_resolved = cursos_dir.resolve()
        space_resolved = space_dir.resolve()
        if cursos_resolved.parent != space_resolved:
            return []
        entries = list(cursos_dir.glob("*.md"))
    except OSError:
        return []

    results: list[dict[str, Any]] = []
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            resolved = entry.resolve()
            if resolved.parent != cursos_resolved:
                continue
            content = resolved.read_text(encoding="utf-8")
            mtime = resolved.stat().st_mtime
        except OSError:
            continue

        total = 0
        done = 0
        next_lesson: str | None = None
        for line in content.splitlines():
            m = _COURSE_CHECKBOX_RE.match(line)
            if not m:
                continue
            total += 1
            if m.group(2).lower() == "x":
                done += 1
            elif next_lesson is None:
                next_lesson = m.group(4).strip()

        if total == 0:
            continue

        stem = entry.stem
        course_dir = resolve_course_destination(stem, data_mount=data_mount)
        cp_url = build_copyparty_url(course_dir, data_mount=data_mount)
        sb_url = f"{SILVERBULLET_URL}/Cursos/{quote(stem, safe='')}"
        results.append(
            {
                "name": stem,
                "file": entry.name,
                "done": done,
                "total": total,
                "next_lesson": next_lesson,
                "copyparty_url": f"{cp_url.rstrip('/')}/" if cp_url else None,
                "silverbullet_url": sb_url,
                "mtime": mtime,
            }
        )

    # Prioritize in-progress courses first, then incomplete, then most recently modified.
    results.sort(
        key=lambda c: (
            0 if (0 < c["done"] < c["total"]) else (1 if c["done"] < c["total"] else 2),
            -float(c["mtime"]),
            c["name"].lower(),
        )
    )
    return results


def mark_course_lesson_done(
    space_dir: Path,
    filename: str,
    lesson: str,
) -> tuple[bool, str]:
    """Atomically mark a specific `- [ ] <lesson>` line as `- [x]` in Cursos/<filename>."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".md"):
        return (False, "Arquivo de checklist inválido.")
    cursos_dir = space_dir / "Cursos"
    try:
        if not cursos_dir.is_dir() or cursos_dir.is_symlink():
            return (False, "Diretório Cursos não encontrado.")
        space_resolved = space_dir.resolve()
        cursos_resolved = cursos_dir.resolve()
        if cursos_resolved.parent != space_resolved:
            return (False, "Diretório Cursos inválido.")
        target = cursos_dir / filename
        if target.is_symlink() or not target.is_file():
            return (False, "Checklist não encontrado.")
        target_resolved = target.resolve()
        if target_resolved.parent != cursos_resolved:
            return (False, "Caminho de checklist inválido.")
        raw = target_resolved.read_text(encoding="utf-8")
    except OSError as exc:
        return (False, f"Erro ao ler checklist: {type(exc).__name__}")

    lines = raw.splitlines(keepends=True)
    updated = False
    new_lines: list[str] = []
    done_count = 0
    total_count = 0
    for line in lines:
        nl = "\n" if line.endswith("\n") else ""
        stripped_line = line[:-1] if nl else line
        m = _COURSE_CHECKBOX_RE.match(stripped_line)
        if m:
            total_count += 1
            is_x = m.group(2).lower() == "x"
            item_text = m.group(4).strip()
            if not updated and not is_x and item_text == lesson.strip():
                stripped_line = f"{m.group(1)}x{m.group(3)}{m.group(4)}"
                updated = True
                is_x = True
            if is_x:
                done_count += 1
        new_lines.append(stripped_line + nl)

    if not updated:
        return (False, "Aula já concluída ou não encontrada no checklist.")

    # Update header progress line if present.
    final_lines: list[str] = []
    for line in new_lines:
        if line.startswith("Progresso: "):
            nl = "\n" if line.endswith("\n") else ""
            final_lines.append(f"Progresso: {done_count}/{total_count} aulas{nl}")
        else:
            final_lines.append(line)

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(cursos_resolved),
            prefix=".chk-",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write("".join(final_lines))
            fh.flush()
            os.fsync(fh.fileno())
        tmp_path.replace(target_resolved)
    except OSError as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        return (False, f"Erro ao salvar checklist: {type(exc).__name__}")

    return (True, f"Aula concluída ({done_count}/{total_count}).")


def default_ezbookkeeping_add(
    amount_cents: int,
    description: str,
    token: str,
    timeout: int = 10,
) -> tuple[bool, str]:
    """POST an expense transaction to local ezBookkeeping API v1 (127.0.0.1:8184)."""
    payload = {
        "type": 3,
        "amount": int(amount_cents),
        "comment": description,
        "time": int(time.time()),
    }
    body = json.dumps(payload).encode("utf-8")
    conn = http.client.HTTPConnection(EZBOOKKEEPING_HOST, EZBOOKKEEPING_PORT, timeout=timeout)
    try:
        conn.request(
            "POST",
            "/api/v1/transactions/add.json",
            body=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        resp = conn.getresponse()
        resp.read(4096)
        if 200 <= resp.status < 300:
            return (True, f"HTTP {resp.status}")
        return (False, f"HTTP {resp.status}")
    except (OSError, http.client.HTTPException) as exc:
        return (False, type(exc).__name__)
    finally:
        conn.close()


class CommandHandler:
    """Dispatches allowlisted read-only commands plus /go to OpenCodeGoClient."""

    def __init__(
        self,
        config: Config,
        opencode: OpenCodeGoClient | None = None,
        *,
        state: Any | None = None,
        sunday_dir: Path = SUNDAY_EDITION_DIR,
        movies_dir: Path = MOVIES_DIR,
        media_root: Path = MEDIA_ROOT,
        homebox_db_path: Path = HOMEBOX_DB_PATH,
        data_mount: Path = DATA_MOUNT,
        tdl_bin: Path = DEFAULT_TDL_BIN,
        tdl_storage_path: Path = DEFAULT_TDL_STORAGE_PATH,
        jellyfin_movies: Callable[[str, int | None, int], list[dict[str, Any]] | None] = default_jellyfin_movies,
        jellyfin_sessions: Callable[[str, int], list[dict[str, Any]] | None] = default_jellyfin_sessions,
        jellyfin_refresh: Callable[[str, int], tuple[bool, str]] = default_jellyfin_refresh,
        tailscale_status: Callable[[int], dict[str, Any] | None] = default_tailscale_status,
        readeck_save: Callable[[str, list[str], str, int], tuple[bool, str]] = default_readeck_save,
        ezbookkeeping_add: Callable[[int, str, str, int], tuple[bool, str]] = default_ezbookkeeping_add,
        systemd_show: Callable[[str, int], str] = default_systemd_show,
        http_probe: Callable[[str, int], str] = default_http_probe,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ) -> None:
        self._config = config
        self._opencode = opencode
        self._state = state
        self._sunday_dir = sunday_dir
        self._movies_dir = movies_dir
        self._media_root = media_root
        self._homebox_db_path = homebox_db_path
        self._data_mount = data_mount
        self._tdl_bin = tdl_bin
        self._tdl_storage_path = tdl_storage_path
        self._jellyfin_movies = jellyfin_movies
        self._jellyfin_sessions = jellyfin_sessions
        self._jellyfin_refresh = jellyfin_refresh
        self._tailscale_status = tailscale_status
        self._readeck_save = readeck_save
        self._ezbookkeeping_add = ezbookkeeping_add
        self._systemd_show = systemd_show
        self._http_probe = http_probe
        self._clock = clock
        self._rng = rng

    def _health(self) -> HealthSnapshot:
        return load_health_snapshot(
            self._config.health_status_path,
            max_bytes=self._config.health_max_bytes,
            max_age_seconds=self._config.health_max_age_seconds,
            clock=self._clock,
        )

    def _health_banner(self, snap: HealthSnapshot) -> str:
        if not snap.ok:
            return f"Watchdog: indisponível ({snap.reason})"
        if snap.stale:
            return f"Watchdog: DESATUALIZADO ({snap.age_seconds}s)"
        return f"Watchdog: ok ({snap.age_seconds}s atrás)"

    def handle(self, text: str) -> str:
        reply, _markup = self.handle_with_markup(text)
        return reply

    def handle_with_markup(self, text: str) -> tuple[str, dict[str, Any] | None]:
        parts = text.strip().split(maxsplit=1)
        if not parts:
            return (HELP_TEXT, None)
        raw_cmd = parts[0].split("@", 1)[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if raw_cmd == "/start":
            return (HELP_TEXT, {"remove_keyboard": True})
        if raw_cmd == "/help":
            return (HELP_TEXT, build_panel_keyboard())
        if raw_cmd == "/limpar":
            return ("🧹 Teclado antigo removido. Use /painel ou /help.", {"remove_keyboard": True})
        if raw_cmd == "/deszipar":
            return ("Uso: /deszipar <NomeDoCurso>", None)
        if raw_cmd in ("/repetir", "/retry"):
            clean_id = arg.lstrip("#")
            if not clean_id or not clean_id.isascii() or not clean_id.isdigit():
                return ("Uso: /repetir <id> (ex: /repetir 14)", None)
            return ("⚠️ Fila de downloads indisponível.", None)
        if raw_cmd == "/catalogo":
            return (self.cmd_catalogo(arg), None)
        if raw_cmd == "/buscar":
            return self.cmd_buscar(arg)
        if raw_cmd == "/continuar":
            return self.cmd_continuar()
        if raw_cmd == "/enviar":
            return self.cmd_enviar(arg)
        if raw_cmd == "/jogo":
            return self.cmd_jogo()
        if raw_cmd == "/oraculo":
            return self.cmd_oraculo(arg)
        if raw_cmd == "/correio":
            return self.cmd_correio(arg)
        if raw_cmd == "/painel":
            return self.cmd_painel()
        if raw_cmd == "/hoje":
            return self.cmd_hoje()
        if raw_cmd == "/fila":
            return self.cmd_fila()
        if raw_cmd == "/cinema":
            return self.cmd_cinema(arg)
        if raw_cmd in ("/atualizar", "/scan", "/lib"):
            return self.cmd_atualizar()
        if raw_cmd == "/sussurro":
            return self.cmd_sussurro()
        if raw_cmd == "/rota":
            return (self.cmd_rota(), None)
        if raw_cmd == "/status":
            return (self.cmd_status(), None)
        if raw_cmd == "/disco":
            return (self.cmd_disco(), None)
        if raw_cmd == "/backup":
            return (self.cmd_backup(), None)
        if raw_cmd == "/saude":
            return (self.cmd_saude(), None)
        if raw_cmd == "/livros":
            return (self.cmd_livros(), None)
        if raw_cmd == "/torrents":
            return (self.cmd_torrents(), None)
        if raw_cmd == "/nota":
            return (self.cmd_nota(arg), None)
        if raw_cmd == "/salvar":
            return (self.cmd_salvar(arg), None)
        if raw_cmd == "/gasto":
            return self.cmd_gasto(arg)
        if raw_cmd == "/go":
            if self._opencode is None:
                return ("OpenCode Go está desativado (OPENCODE_ENABLED=false).", None)
            return (self._opencode.ask(arg), None)
        return ("Comando não reconhecido. Use /help ou /painel.", None)

    def render_panel_view(self, view: str) -> tuple[str, dict[str, Any]]:
        if view == "saude":
            return (self.cmd_saude(), build_panel_keyboard())
        if view == "disco":
            return (self.cmd_disco(), build_panel_keyboard())
        if view == "backup":
            return (self.cmd_backup(), build_panel_keyboard())
        if view == "livros":
            return (self.cmd_livros(), build_panel_keyboard())
        if view == "cinema":
            text, cinema_kb = self.cmd_cinema()
            rows = list(cinema_kb["inline_keyboard"]) if cinema_kb and "inline_keyboard" in cinema_kb else []
            rows.extend(build_panel_keyboard()["inline_keyboard"])
            return (text, {"inline_keyboard": rows})
        if view == "sussurro":
            text, sus_kb = self.cmd_sussurro()
            rows = list(sus_kb["inline_keyboard"]) if sus_kb and "inline_keyboard" in sus_kb else []
            rows.extend(build_panel_keyboard()["inline_keyboard"])
            return (text, {"inline_keyboard": rows})
        if view == "rota":
            return (self.cmd_rota(), build_panel_keyboard())
        if view == "fila":
            text, fila_kb = self.cmd_fila()
            rows = list(fila_kb["inline_keyboard"]) if fila_kb and "inline_keyboard" in fila_kb else []
            rows.extend(build_panel_keyboard()["inline_keyboard"])
            return (text, {"inline_keyboard": rows})
        if view == "hoje":
            text, hoje_kb = self.cmd_hoje()
            rows = list(hoje_kb["inline_keyboard"]) if hoje_kb and "inline_keyboard" in hoje_kb else []
            rows.extend(build_panel_keyboard()["inline_keyboard"])
            return (text, {"inline_keyboard": rows})
        return self.cmd_painel()

    def cmd_painel(self) -> tuple[str, dict[str, Any]]:
        snap = self._health()
        jobs = self._state.list_download_jobs(limit=5) if self._state is not None else []
        active_cnt = sum(1 for j in jobs if j.get("status") in ("queued", "running"))
        healthy = snap.data.get("healthy") if (snap.ok and snap.data) else None
        cpu = snap.data.get("cpu_c") if (snap.ok and snap.data) else None
        cpu_txt = f"{cpu}°C" if type(cpu) in (int, float) else "n/d"
        text = (
            "🎛 Painel BRINA\n"
            f"- {self._health_banner(snap)}\n"
            f"- Healthy: {healthy if type(healthy) is bool else 'n/d'} | CPU: {cpu_txt}\n"
            f"- Downloads ativos/na fila: {active_cnt}\n"
            "Escolha uma seção abaixo:"
        )
        return (text, build_panel_keyboard())

    def cmd_fila(self) -> tuple[str, dict[str, Any] | None]:
        if self._state is None:
            return ("📥 Fila de downloads indisponível.", None)
        jobs = self._state.list_download_jobs(limit=5)
        if not jobs:
            return ("📥 Fila vazia. Envie um link do Gofile, Google Drive, X, YouTube ou t.me/c/...", None)
        icons = {
            "queued": "🕒",
            "running": "⏳",
            "done": "✅",
            "failed": "❌",
            "cancelled": "🛑",
        }
        lines = ["📥 Fila de downloads:"]
        buttons: list[list[dict[str, str]]] = []
        for job in jobs:
            jid = int(job["id"])
            status = str(job.get("status", "?"))
            kind = str(job.get("kind", "?"))
            icon = icons.get(status, "•")
            result = str(job.get("result") or "").strip()
            suffix = f" — {result[:60]}" if result else ""
            lines.append(f"{icon} #{jid} [{kind}] {status}{suffix}")
            if status in ("queued", "running"):
                buttons.append([{"text": f"❌ Cancelar #{jid}", "callback_data": f"dl:cancel:{jid}"}])
            elif status == "failed":
                buttons.append([{"text": f"🔁 Repetir #{jid}", "callback_data": f"retry:{jid}"}])
        markup = {"inline_keyboard": buttons} if buttons else None
        return ("\n".join(lines), markup)

    def cmd_cinema(self, arg: str = "") -> tuple[str, dict[str, Any]]:
        max_min = parse_cinema_max_minutes(arg)
        roll_arg = str(max_min) if max_min is not None else ""
        markup: dict[str, Any] = {
            "inline_keyboard": [
                [{"text": "🎲 Sortear outros 3", "callback_data": f"cinema:roll:{roll_arg}"}],
                [{"text": "🎬 Abrir BRINAFLIX", "url": BRINAFLIX_URL}],
            ]
        }

        header = f"🎬 Roleta BRINAFLIX (≤{max_min} min):" if max_min is not None else "🎬 Roleta BRINAFLIX:"
        lines = [header]

        movies: list[dict[str, Any]] | None = None
        source_label = ""
        api_key = getattr(self._config, "jellyfin_api_key", "")
        if api_key:
            movies = self._jellyfin_movies(api_key, max_min, self._config.local_probe_timeout_seconds + 1)
            if movies is not None:
                source_label = "Jellyfin (não assistidos)"

        if movies is not None:
            chooser = self._rng if self._rng is not None else random.Random()
            if movies:
                picked = chooser.sample(movies, k=min(3, len(movies)))
                lines.append(f"Fonte: {source_label}")
                for idx, item in enumerate(picked, start=1):
                    year_txt = f" ({item['year']})" if item.get("year") else ""
                    min_txt = f" · {item['minutes']} min" if item.get("minutes") else ""
                    codec = item.get("codec") or ""
                    if codec:
                        dp_txt = f" · Direct Play {codec}" if item.get("direct_play") else f" · {codec}"
                    else:
                        dp_txt = ""
                    lines.append(f"{idx}. {item['name']}{year_txt}{min_txt}{dp_txt}")
            else:
                lines.append("Nenhum filme não assistido encontrado com esse filtro.")
        else:
            local_picked = sample_local_movies(self._movies_dir, limit=3, rng=self._rng)
            if local_picked is None:
                lines.append("- Acervo indisponível (/srv/dados/midia/filmes não montado ou inacessível).")
            elif not local_picked:
                lines.append("- Nenhum arquivo de filme encontrado em /srv/dados/midia/filmes.")
            else:
                lines.append("Fonte: /srv/dados/midia/filmes (modo offline/sem API key)")
                if max_min is not None:
                    lines.append("(filtro de duração indisponível sem JELLYFIN_API_KEY)")
                for idx, item in enumerate(local_picked, start=1):
                    lines.append(f"{idx}. {item['name']}")

        lines.append(f"- Acesso: {BRINAFLIX_URL}")
        return ("\n".join(lines), markup)

    def cmd_atualizar(self) -> tuple[str, dict[str, Any] | None]:
        api_key = getattr(self._config, "jellyfin_api_key", "") or ""
        if not api_key:
            return (f"⚠️ {JELLYFIN_SETUP_HINT}", None)
        ok, detail = self._jellyfin_refresh(api_key, min(self._config.http_timeout_seconds, 10))
        if ok:
            return (
                "🎞️ Scan da biblioteca do BRINAFLIX iniciado!\n"
                f"Acesse: {BRINAFLIX_URL}",
                None,
            )
        return (f"❌ Falha ao atualizar biblioteca do BRINAFLIX ({detail}).", None)

    def cmd_sussurro(self) -> tuple[str, dict[str, Any] | None]:
        """Return the last 4 subtitle cues from the active Jellyfin playback session."""
        api_key = getattr(self._config, "jellyfin_api_key", "")
        if not api_key:
            return (JELLYFIN_SETUP_HINT, None)

        markup: dict[str, Any] = {
            "inline_keyboard": [
                [{"text": "🔄 Atualizar falas", "callback_data": "sussurro:refresh"}],
            ]
        }
        timeout = self._config.local_probe_timeout_seconds + 1
        sessions = self._jellyfin_sessions(api_key, timeout)
        if sessions is None:
            return ("👂 Sussurro: não consegui consultar as sessões do Jellyfin agora.", markup)

        session = pick_active_jellyfin_session(sessions)
        if session is None:
            return ("👂 Sussurro: nenhuma reprodução ativa no Jellyfin agora.", markup)

        item = session["NowPlayingItem"]
        play_state = session["PlayState"]
        pos_ticks = _extract_position_ticks(session) or 0.0
        pos_sec = pos_ticks / 10_000_000.0
        paused = bool(play_state.get("IsPaused", False))
        icon = "⏸" if paused else "▶️"
        title = format_media_title(item)
        header = f"👂 Sussurro — {title}\n{icon} {format_timestamp_mmss(pos_sec)}"

        raw_path = str(item.get("Path") or "").strip()
        if not raw_path:
            return (f"{header}\nSem caminho de mídia reportado pelo Jellyfin.", markup)

        srt_path = find_matching_srt(raw_path, media_root=self._media_root)
        if srt_path is None:
            return (f"{header}\nNenhuma legenda externa (.srt) válida encontrada ao lado do arquivo.", markup)

        cues = parse_srt_cues(srt_path)
        recent = extract_recent_cues(cues, pos_sec, limit=4)
        if not recent:
            return (f"{header} · {srt_path.name}\nNenhuma fala encontrada até este ponto na legenda.", markup)

        lines = [f"{header} · {srt_path.name}", ""]
        for start_sec, _end_sec, text in recent:
            lines.append(f"[{format_timestamp_mmss(start_sec)}] {text}")
        return ("\n".join(lines), markup)

    def cmd_rota(self) -> str:
        data = self._tailscale_status(TAILSCALE_TIMEOUT_SECONDS)
        if data is None:
            return "🗺️ Tailscale (/rota): indisponível (tailscale status --json falhou ou expirou)."
        return format_tailscale_route_report(data)

    def cmd_hoje(self) -> tuple[str, dict[str, Any] | None]:
        snap = self._health()
        lines = ["☀️ Resumo BRINA (Hoje):", f"- {self._health_banner(snap)}"]
        if snap.ok and snap.data is not None:
            healthy = snap.data.get("healthy")
            cpu = snap.data.get("cpu_c")
            cpu_txt = f"{cpu}°C" if type(cpu) in (int, float) else "n/d"
            ssd = snap.data.get("ssd") if isinstance(snap.data.get("ssd"), dict) else {}
            hdd = snap.data.get("hdd") if isinstance(snap.data.get("hdd"), dict) else {}
            backup = snap.data.get("backup") if isinstance(snap.data.get("backup"), dict) else {}
            books = snap.data.get("books") if isinstance(snap.data.get("books"), dict) else {}
            lines.append(f"- Saúde: healthy={healthy} | CPU={cpu_txt}")
            lines.append(
                f"- SSD: SMART={ssd.get('smart', 'n/d')}, livre={_format_bytes(ssd.get('free_bytes'))}"
            )
            lines.append(
                f"- HDD: montado={hdd.get('mounted', 'n/d')}, SMART={hdd.get('smart', 'n/d')}, "
                f"livre={_format_bytes(hdd.get('free_bytes'))}"
            )
            lines.append(
                f"- Backup pCloud: run={backup.get('pcloud_run_id') or backup.get('run_id') or 'n/d'}, "
                f"verified={backup.get('pcloud_verified', 'n/d')}, "
                f"completo={backup.get('pcloud_complete', 'n/d')}"
            )
            snap_at = backup.get("brinabooks_latest") or books.get("snapshot_at") or "n/d"
            lines.append(f"- BrinaBooks snapshot: {snap_at}")
        else:
            lines.append("- Métricas do watchdog indisponíveis no momento.")

        if self._state is not None:
            jobs = self._state.list_download_jobs(limit=3)
            if jobs:
                done_cnt = sum(1 for j in jobs if j.get("status") == "done")
                active_cnt = sum(1 for j in jobs if j.get("status") in ("queued", "running"))
                lines.append(f"- Downloads: {active_cnt} ativo(s)/fila, {done_cnt} concluído(s) recente(s)")

        today_utc = datetime.fromtimestamp(self._clock(), tz=timezone.utc).date()
        warranties = query_homebox_warranties(
            self._homebox_db_path,
            days_ahead=WARRANTY_DAYS_AHEAD,
            today=today_utc,
        )
        if warranties:
            lines.append(f"🛡️ Garantias (≤{WARRANTY_DAYS_AHEAD}d):")
            for item in warranties[:5]:
                days_left = item["days_left"]
                when = "hoje" if days_left == 0 else f"{days_left}d"
                lines.append(f"• {item['name']} — vence em {when} ({item['expires']})")
            lines.append(f"  {HOMEBOX_URL}")

        edition = find_latest_sunday_edition(self._sunday_dir)
        buttons: list[list[dict[str, str]]] = []
        if edition is not None:
            stem = edition["stem"]
            lines.append(f"📰 Sunday Edition pronta: {stem}")
            row: list[dict[str, str]] = []
            if edition["epub"] is not None:
                row.append({"text": "📖 EPUB", "callback_data": f"sunday:epub:{stem}"})
            if edition["pdf"] is not None:
                row.append({"text": "📄 PDF", "callback_data": f"sunday:pdf:{stem}"})
            if row:
                buttons.append(row)
        else:
            lines.append("📰 Sunday Edition: nenhuma edição .done encontrada")

        space_dir = getattr(self._config, "silverbullet_space_dir", Path("/srv/local/silverbullet/space"))
        courses = scan_course_checklists(space_dir, data_mount=self._data_mount)
        if courses:
            top = courses[0]
            nxt = f" — próxima: {top['next_lesson']}" if top.get("next_lesson") else " (concluído!)"
            lines.append(f"📚 Estudo: {top['name']} ({top['done']}/{top['total']} aulas){nxt}")

        markup = {"inline_keyboard": buttons} if buttons else None
        return ("\n".join(lines), markup)

    def cmd_status(self) -> str:
        timeout = self._config.local_probe_timeout_seconds
        snap = self._health()
        lines = ["Status dos serviços:", self._health_banner(snap)]
        for unit in ALLOWED_UNITS:
            state = self._systemd_show(unit, timeout)
            lines.append(f"- {unit}: {state}")
        lines.append("Endpoints locais:")
        for name in LOCAL_PROBES:
            lines.append(f"- {name}: {self._http_probe(name, timeout)}")
        return "\n".join(lines)

    def cmd_disco(self) -> str:
        snap = self._health()
        lines = ["Discos:", self._health_banner(snap)]
        if not snap.ok or snap.data is None:
            lines.append(f"- / (fallback local): {_root_disk_fallback()}")
            lines.append("- /srv/dados: sem dados do watchdog")
            return "\n".join(lines)

        ssd = snap.data.get("ssd") if isinstance(snap.data.get("ssd"), dict) else {}
        hdd = snap.data.get("hdd") if isinstance(snap.data.get("hdd"), dict) else {}

        ssd_free = _format_bytes(ssd.get("free_bytes"))
        ssd_total = _format_bytes(ssd.get("total_bytes"))
        ssd_smart = ssd.get("smart", "n/d")
        ssd_used = f"{ssd['used_pct']}%" if type(ssd.get("used_pct")) in (int, float) else "n/d"
        ssd_temp = f", temp={ssd['temp_c']}°C" if type(ssd.get("temp_c")) in (int, float) else ""
        lines.append(
            f"- SSD (/): SMART={ssd_smart}, uso={ssd_used}{ssd_temp}, {ssd_free} livres / {ssd_total}"
        )

        mounted = hdd.get("mounted")
        uuid_ok = hdd.get("uuid_ok")
        hdd_smart = hdd.get("smart", "n/d")
        hdd_used = f"{hdd['used_pct']}%" if type(hdd.get("used_pct")) in (int, float) else "n/d"
        hdd_temp = f", temp={hdd['temp_c']}°C" if type(hdd.get("temp_c")) in (int, float) else ""
        if mounted is False:
            lines.append(f"- HDD (/srv/dados): NÃO MONTADO (uuid_ok={uuid_ok}, SMART={hdd_smart})")
        else:
            hdd_free = _format_bytes(hdd.get("free_bytes"))
            hdd_total = _format_bytes(hdd.get("total_bytes"))
            lines.append(
                f"- HDD (/srv/dados): montado={mounted}, uuid_ok={uuid_ok}, "
                f"SMART={hdd_smart}, uso={hdd_used}{hdd_temp}, {hdd_free} livres / {hdd_total}"
            )
        return "\n".join(lines)

    def cmd_backup(self) -> str:
        snap = self._health()
        lines = ["Backup pCloud:", self._health_banner(snap)]
        if not snap.ok or snap.data is None:
            lines.append("- Status do backup indisponível (sem JSON válido do watchdog).")
            return "\n".join(lines)

        backup = snap.data.get("backup") if isinstance(snap.data.get("backup"), dict) else {}
        books = snap.data.get("books") if isinstance(snap.data.get("books"), dict) else {}

        pcloud_run_id = backup.get("pcloud_run_id") or backup.get("run_id") or "n/d"
        pcloud_verified = backup.get("pcloud_verified", backup.get("verified_at", "n/d"))
        pcloud_complete = backup.get("pcloud_complete", backup.get("remote_marker", "n/d"))
        brinabooks_ok = backup.get("brinabooks_ok", "n/d")
        brinabooks_latest = backup.get("brinabooks_latest") or books.get("snapshot_at") or "n/d"

        lines.append(f"- pCloud Run ID: {pcloud_run_id}")
        # Keep .verified separate from final completion/remote publication per backup-to-pcloud.sh.
        lines.append(f"- pCloud .verified: {pcloud_verified}")
        lines.append(f"- pCloud completo: {pcloud_complete}")
        lines.append(f"- BrinaBooks ok: {brinabooks_ok}")
        lines.append(f"- BrinaBooks snapshot: {brinabooks_latest}")
        return "\n".join(lines)

    def cmd_saude(self) -> str:
        snap = self._health()
        lines = ["Saúde do servidor:", self._health_banner(snap)]
        if not snap.ok or snap.data is None:
            lines.append("- Métricas de CPU/SMART indisponíveis no momento.")
            return "\n".join(lines)

        healthy = snap.data.get("healthy")
        alerts = snap.data.get("alerts") if isinstance(snap.data.get("alerts"), list) else []
        cpu_c = snap.data.get("cpu_c")
        cpu_text = f"{cpu_c}°C" if type(cpu_c) in (int, float) else "n/d"
        ssd = snap.data.get("ssd") if isinstance(snap.data.get("ssd"), dict) else {}
        hdd = snap.data.get("hdd") if isinstance(snap.data.get("hdd"), dict) else {}

        lines.append(f"- Healthy: {healthy if type(healthy) is bool else 'n/d'}")
        lines.append(f"- Alertas: {', '.join(str(a) for a in alerts) if alerts else 'nenhum'}")
        lines.append(f"- CPU: {cpu_text}")
        lines.append(f"- SSD SMART: {ssd.get('smart', 'n/d')}")
        lines.append(f"- HDD montado: {hdd.get('mounted', 'n/d')} | uuid_ok: {hdd.get('uuid_ok', 'n/d')}")
        lines.append(f"- HDD SMART: {hdd.get('smart', 'n/d')}")
        return "\n".join(lines)

    def cmd_livros(self) -> str:
        timeout = self._config.local_probe_timeout_seconds
        snap = self._health()
        backup = (
            snap.data.get("backup")
            if (snap.ok and snap.data and isinstance(snap.data.get("backup"), dict))
            else {}
        )
        books = (snap.data.get("books") if (snap.ok and snap.data and isinstance(snap.data.get("books"), dict)) else {})
        snapshot_at = backup.get("brinabooks_latest") or books.get("snapshot_at") or "n/d"
        lines = [
            "Livros:",
            f"- brinabooks.service: {self._systemd_show('brinabooks.service', timeout)}",
            f"- brinabooks-backup.timer: {self._systemd_show('brinabooks-backup.timer', timeout)}",
            f"- BrinaBooks (:8787): {self._http_probe('brinabooks', timeout)}",
            f"- BookOrbit (:8788): {self._http_probe('bookorbit', timeout)}",
            f"- Último snapshot: {snapshot_at}",
        ]
        if not snap.ok or snap.stale:
            lines.append(f"- {self._health_banner(snap)}")
        return "\n".join(lines)

    def cmd_torrents(self) -> str:
        timeout = self._config.local_probe_timeout_seconds
        snap = self._health()
        torrents = (
            snap.data.get("torrents")
            if (snap.ok and snap.data and isinstance(snap.data.get("torrents"), dict))
            else {}
        )
        lines = [
            "Torrents:",
            f"- qbittorrent-nox.service: {self._systemd_show('qbittorrent-nox.service', timeout)}",
            f"- WebUI (:8080): {self._http_probe('qbittorrent', timeout)}",
            f"- Download: {_format_rate(torrents.get('download_bps'))}",
            f"- Upload: {_format_rate(torrents.get('upload_bps'))}",
        ]
        if not snap.ok or snap.stale:
            lines.append(f"- {self._health_banner(snap)}")
        return "\n".join(lines)

    def cmd_nota(self, arg: str) -> str:
        space_dir = getattr(self._config, "silverbullet_space_dir", Path("/srv/local/silverbullet/space"))
        _ok, msg = append_silverbullet_note(space_dir, arg, now_ts=self._clock())
        return msg

    def cmd_salvar(self, arg: str) -> str:
        tokens = arg.strip().split()
        if not tokens:
            return "Uso: /salvar <URL> [domingo]"
        url = validate_bookmark_url(tokens[0])
        if url is None:
            return "URL inválida ou bloqueada (apenas http/https público)."
        labels = ["domingo"] if any(t.lower() == "domingo" for t in tokens[1:]) else []
        token = getattr(self._config, "readeck_api_token", "")
        if not token:
            return READECK_SETUP_HINT
        timeout = max(self._config.local_probe_timeout_seconds + 3, 5)
        ok, detail = self._readeck_save(url, labels, token, timeout)
        if not ok:
            return f"❌ Falha ao salvar no Readeck: {detail}"
        tag_txt = " (tag: domingo)" if labels else ""
        return f"🔖 Link salvo no Readeck{tag_txt}.\n{READECK_URL}"

    def cmd_gasto(self, arg: str) -> tuple[str, dict[str, Any] | None]:
        parsed = parse_brl_expense(arg)
        if parsed is None:
            return ("Uso: /gasto <valor> <descrição>\nEx: /gasto 42,90 mercado", None)
        if self._state is None:
            return ("Estado SQLite indisponível para confirmar gasto.", None)
        cents, description = parsed
        action_id = self._state.create_pending_action(
            "gasto",
            {"amount_cents": cents, "description": description},
            ttl_seconds=GASTO_PENDING_TTL_SECONDS,
        )
        amount_txt = format_brl_cents(cents)
        text = (
            "💸 Confirmar gasto?\n"
            f"Valor: {amount_txt}\n"
            f"Descrição: {description}\n"
            "(Expira em 10 min)"
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "✅ Confirmar", "callback_data": f"gasto:ok:{action_id}"},
                    {"text": "❌ Cancelar", "callback_data": f"gasto:no:{action_id}"},
                ]
            ]
        }
        return (text, markup)

    def handle_gasto_callback(self, action: str, raw_id: str) -> tuple[str, str]:
        if action not in ("ok", "no") or not raw_id.isascii() or not raw_id.isdigit():
            return ("Ação inválida.", "Ação de gasto inválida.")
        if self._state is None:
            return ("Estado indisponível.", "Erro: estado SQLite indisponível.")
        new_status = "confirmed" if action == "ok" else "cancelled"
        status, payload = self._state.consume_pending_action(int(raw_id), "gasto", new_status=new_status)
        if status == "expired":
            return ("Confirmação expirada.", "⌛ Confirmação de gasto expirada (limite de 10 min).")
        if status != "ok" or payload is None:
            return ("Ação já processada.", "ℹ️ Este gasto já foi processado ou não existe.")

        cents = int(payload.get("amount_cents", 0))
        desc = str(payload.get("description", ""))
        amount_txt = format_brl_cents(cents)
        if action == "no":
            return ("Gasto cancelado.", f"❌ Gasto cancelado: {amount_txt} — {desc}")

        token = getattr(self._config, "ezbookkeeping_token", "")
        if not token:
            return (
                "Token não configurado.",
                f"ℹ️ Gasto de {amount_txt} ({desc}) não enviado.\n{EZBOOKKEEPING_SETUP_HINT}",
            )
        timeout = max(self._config.local_probe_timeout_seconds + 3, 5)
        ok, detail = self._ezbookkeeping_add(cents, desc, token, timeout)
        if ok:
            return ("Gasto registrado!", f"✅ Gasto registrado: {amount_txt} — {desc}\n{EZBOOKKEEPING_URL}")
        return (
            "Erro ao registrar.",
            f"❌ Falha ao registrar gasto ({amount_txt} — {desc}): {detail}\n{EZBOOKKEEPING_URL}",
        )

    def cmd_catalogo(self, arg: str = "") -> str:
        tokens = arg.strip().lower().split()
        if not tokens:
            count = self._state.count_telegram_topics() if self._state is not None else 0
            return (
                f"📚 Catálogo local: {count} tópico(s) indexado(s).\n"
                "Uso: /catalogo atualizar [force]\n"
                "Para pesquisar (sem API Telegram): /buscar <termo>"
            )
        if tokens[0] != "atualizar":
            return "Uso: /catalogo atualizar [force]"
        if self._state is None:
            return "Estado SQLite indisponível."
        force = len(tokens) > 1 and tokens[1] == "force"
        _ok, msg = refresh_telegram_catalog(
            self._state,
            tdl_bin=self._tdl_bin,
            storage_path=self._tdl_storage_path,
            force=force,
            clock=self._clock,
        )
        return msg

    def cmd_buscar(self, arg: str = "") -> tuple[str, dict[str, Any] | None]:
        term = arg.strip()
        if not term:
            return ("Uso: /buscar <termo>\nBusca apenas no catálogo SQLite local.", None)
        if self._state is None:
            return ("Estado SQLite indisponível.", None)
        matches = self._state.search_telegram_topics(term, limit=8)
        if not matches:
            return (
                f"🔎 Nenhum tópico encontrado para '{term}'.\n"
                "Se o catálogo estiver vazio ou antigo, rode /catalogo atualizar.",
                None,
            )

        lines = [f"🔎 Resultados locais para '{term}' ({len(matches)}):"]
        buttons: list[list[dict[str, str]]] = []
        for idx, item in enumerate(matches, start=1):
            chat_id = item["chat_id"]
            chat_title = item["chat_title"]
            topic_id = item["topic_id"]
            topic_title = item["topic_title"]
            safe_name = sanitize_course_name(topic_title, fallback="geral")
            course_dir = resolve_course_destination(safe_name, data_mount=self._data_mount)
            is_local = course_dir.is_dir()
            local_tag = " [local]" if is_local else ""
            lines.append(f"{idx}. {topic_title}{local_tag} — {chat_title}")

            aid = self._state.create_pending_action(
                "buscar_dl",
                {
                    "url": f"https://t.me/c/{chat_id}/{topic_id}",
                    "course_name": safe_name,
                    "topic_title": topic_title,
                },
                ttl_seconds=3600,
            )
            row: list[dict[str, str]] = [
                {"text": f"⬇️ Baixar #{idx}", "callback_data": f"buscar:dl:{aid}"},
            ]
            if is_local:
                cp_url = build_copyparty_url(course_dir, data_mount=self._data_mount)
                if cp_url:
                    row.append({"text": "📂 Local", "url": f"{cp_url.rstrip('/')}/"})
            buttons.append(row)

        return ("\n".join(lines), {"inline_keyboard": buttons})

    def cmd_continuar(self) -> tuple[str, dict[str, Any] | None]:
        space_dir = getattr(self._config, "silverbullet_space_dir", Path("/srv/local/silverbullet/space"))
        courses = scan_course_checklists(space_dir, data_mount=self._data_mount)
        if not courses:
            return (
                "📚 Nenhum checklist de curso encontrado em Cursos/*.md no SilverBullet.\n"
                "Ao concluir um curso, toque em [📚 Checklist] para gerar um!",
                None,
            )

        top = courses[0]
        lines = [
            f"📚 Continuar estudando — {top['name']}",
            f"Progresso: {top['done']}/{top['total']} aulas",
        ]
        buttons: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        if top.get("copyparty_url"):
            row.append({"text": "▶️ Abrir", "url": str(top["copyparty_url"])})
        if top.get("next_lesson"):
            lines.append(f"Próxima aula: {top['next_lesson']}")
            if self._state is not None:
                aid = self._state.create_pending_action(
                    "estudo_done",
                    {"file": top["file"], "lesson": top["next_lesson"]},
                    ttl_seconds=86400,
                )
                row.append({"text": "✅ Concluída", "callback_data": f"estudo:done:{aid}"})
        else:
            lines.append("🎉 Todas as aulas concluídas!")
        row.append({"text": "📋 Checklist", "url": str(top["silverbullet_url"])})
        if row:
            buttons.append(row)

        if len(courses) > 1:
            lines.append("")
            lines.append("Outros cursos:")
            for c in courses[1:5]:
                lines.append(f"• {c['name']}: {c['done']}/{c['total']} aulas")

        return ("\n".join(lines), {"inline_keyboard": buttons} if buttons else None)

    def handle_estudo_done_callback(self, raw_id: str) -> tuple[str, str, dict[str, Any] | None]:
        if not raw_id.isascii() or not raw_id.isdigit():
            return ("Ação inválida.", "Ação inválida.", None)
        if self._state is None:
            return ("Estado indisponível.", "Estado SQLite indisponível.", None)
        status, payload = self._state.consume_pending_action(int(raw_id), "estudo_done", new_status="confirmed")
        if status != "ok" or payload is None:
            return ("Já processada.", "ℹ️ Esta aula já foi marcada.", None)
        space_dir = getattr(self._config, "silverbullet_space_dir", Path("/srv/local/silverbullet/space"))
        ok, msg = mark_course_lesson_done(
            space_dir,
            str(payload.get("file", "")),
            str(payload.get("lesson", "")),
        )
        text, markup = self.cmd_continuar()
        toast = msg if ok else f"Aviso: {msg}"
        return (toast, text, markup)

    def cmd_enviar(self, arg: str = "") -> tuple[str, dict[str, Any] | None]:
        term = arg.strip()
        if not term:
            return (
                "Uso: /enviar <termo>\n"
                "Busca arquivos locais (≤2 GiB) para enviar às Mensagens Salvas via tdl up.",
                None,
            )
        if self._state is None:
            return ("Estado SQLite indisponível.", None)
        matches = search_local_upload_files(
            term,
            data_mount=self._data_mount,
            max_results=5,
            max_bytes=MAX_TDL_UPLOAD_BYTES,
        )
        if not matches:
            return (f"🔎 Nenhum arquivo encontrado para '{term}'.", None)

        if len(matches) == 1:
            m = matches[0]
            size_txt = _format_size(int(m["size"]))
            if m["oversized"]:
                return (
                    f"❌ '{m['name']}' ({size_txt}) excede o limite de 2.0 GiB para envio via tdl up.",
                    None,
                )
            aid = self._state.create_pending_action(
                "enviar_up",
                {"path": str(m["path"]), "name": str(m["name"]), "size": int(m["size"])},
                ttl_seconds=600,
            )
            markup = {
                "inline_keyboard": [
                    [
                        {"text": "📤 Enviar p/ Salvas", "callback_data": f"enviar:ok:{aid}"},
                        {"text": "❌ Cancelar", "callback_data": f"enviar:no:{aid}"},
                    ]
                ]
            }
            return (
                f"📤 Confirmar envio para Mensagens Salvas?\n"
                f"Arquivo: {m['name']}\n"
                f"Tamanho: {size_txt}\n"
                "(Expira em 10 min)",
                markup,
            )

        lines = [f"📤 Encontrados {len(matches)} arquivo(s) para '{term}':"]
        buttons: list[list[dict[str, str]]] = []
        for idx, m in enumerate(matches, start=1):
            size_txt = _format_size(int(m["size"]))
            if m["oversized"]:
                lines.append(f"{idx}. {m['name']} ({size_txt} — >2 GiB ❌)")
                continue
            lines.append(f"{idx}. {m['name']} ({size_txt})")
            aid = self._state.create_pending_action(
                "enviar_up",
                {"path": str(m["path"]), "name": str(m["name"]), "size": int(m["size"])},
                ttl_seconds=600,
            )
            buttons.append(
                [
                    {"text": f"📤 Enviar #{idx}", "callback_data": f"enviar:ok:{aid}"},
                    {"text": "❌ Cancelar", "callback_data": f"enviar:no:{aid}"},
                ]
            )
        return ("\n".join(lines), {"inline_keyboard": buttons} if buttons else None)

    def _state_dir(self) -> Path:
        return Path(self._config.state_db_path).parent

    def _city_mail_db_path(self) -> Path:
        env = os.environ.get("CITY_MAIL_DB_PATH", "").strip()
        if env:
            return Path(env)
        default_dir = Path("/var/lib/brina-city-mail")
        if default_dir.is_dir() and os.access(default_dir, os.W_OK):
            return default_dir / "city_mail.db"
        return self._state_dir() / "city_mail.db"

    def cmd_jogo(self) -> tuple[str, dict[str, Any] | None]:
        game = quiz_game.QuizGame(
            silverbullet_dir=getattr(self._config, "silverbullet_space_dir", Path("/srv/local/silverbullet/space")),
            db_path=self._state_dir() / "quiz_game.db",
            opencode_client=self._opencode,
            opencode_enabled=bool(self._opencode),
            rng=self._rng,
            clock=self._clock,
        )
        res = game.start_round()
        return (str(res.get("text", "Erro ao iniciar rodada.")), res.get("reply_markup"))

    def handle_quiz_callback(self, cb_data: str) -> tuple[str, str, dict[str, Any] | None]:
        if cb_data == "quiz:new":
            text, markup = self.cmd_jogo()
            return ("Nova rodada!", text, markup)
        parts = cb_data.split(":", 2)
        if len(parts) != 3:
            return ("Ação inválida.", "Ação inválida.", None)
        _, round_id, choice = parts
        game = quiz_game.QuizGame(
            silverbullet_dir=getattr(self._config, "silverbullet_space_dir", Path("/srv/local/silverbullet/space")),
            db_path=self._state_dir() / "quiz_game.db",
            opencode_client=self._opencode,
            opencode_enabled=bool(self._opencode),
            rng=self._rng,
            clock=self._clock,
        )
        res = game.answer_round(round_id, choice)
        toast = "Acertou! 🎯" if res.get("correct") else "Resposta registrada!"
        return (toast, str(res.get("text", "")), res.get("reply_markup"))

    def cmd_oraculo(self, arg: str = "") -> tuple[str, dict[str, Any] | None]:
        clean = arg.strip()
        if clean and clean.lower() not in ("listar", "lista", "list"):
            return (
                "🔮 Oráculo de papel\n"
                "Envie uma foto da sua anotação com legenda:\n"
                "/oraculo <Nome do Livro> | <nota opcional>\n\n"
                "Para ver previsões seladas, use /oraculo.",
                None,
            )
        store = oracle.OracleStore(self._state_dir() / "oracle.db", clock=self._clock)
        sealed = store.list_sealed(limit=10)
        text = oracle.format_sealed_list(sealed, now=self._clock())
        if not sealed:
            text += "\n\nEnvie uma foto com legenda /oraculo <Nome do Livro> para selar uma previsão."
            return (text, None)
        buttons = [
            [
                {
                    "text": f"🔓 #{p.id} · {p.book_title[:28]}",
                    "callback_data": f"oracle:unseal:{p.id}",
                }
            ]
            for p in sealed
        ]
        return (text, {"inline_keyboard": buttons})

    def seal_oraculo_photo(self, caption: str, file_id: str) -> tuple[str, dict[str, Any] | None]:
        parts = caption.strip().split(maxsplit=1)
        rest = parts[1].strip() if len(parts) > 1 else ""
        if not rest:
            return ("Uso na legenda da foto: /oraculo <Nome do Livro> | <nota opcional>", None)
        if "|" in rest:
            title, note = (seg.strip() for seg in rest.split("|", 1))
        else:
            title, note = rest, ""
        store = oracle.OracleStore(self._state_dir() / "oracle.db", clock=self._clock)
        try:
            pred = store.seal_prediction(title, file_id, note)
        except ValueError as exc:
            return (f"❌ {exc}", None)
        return (oracle.format_sealed_text(pred, now=self._clock()), oracle.build_unseal_markup(pred.id))

    def unseal_oraculo(self, pred_id: int) -> oracle.UnsealResult | None:
        store = oracle.OracleStore(self._state_dir() / "oracle.db", clock=self._clock)
        try:
            return store.unseal_prediction(pred_id)
        except (ValueError, LookupError):
            return None

    def cmd_correio(self, arg: str = "") -> tuple[str, dict[str, Any] | None]:
        cm = _load_city_mail_module()
        if cm is None:
            return ("⚠️ Módulo city_mail indisponível.", None)
        clean = arg.strip()
        with cm.CityMailStore(self._city_mail_db_path()) as store:
            if not clean or clean.lower() in ("status", "fila", "pendentes"):
                counts = store.pending_counts()
                return (
                    "✉️ Correio entre cidades\n"
                    f"• surface: {counts.get('surface', 0)} pendente(s)\n"
                    f"• thinkpad: {counts.get('thinkpad', 0)} pendente(s)\n\n"
                    "Para enviar:\n"
                    "• Texto: /correio surface <mensagem>\n"
                    "• Áudio: envie um voice note com legenda /correio surface",
                    None,
                )
            parts = clean.split(maxsplit=1)
            if len(parts) < 2:
                return ("Uso: /correio <surface|thinkpad> <mensagem>", None)
            target, body = parts[0], parts[1].strip()
            try:
                msg = store.seal_text(target, body, sender_host="telegram")
            except ValueError as exc:
                return (f"❌ {exc}\nDestinos válidos: surface ou thinkpad.", None)
            return (
                f"✉️ Carta #{msg.id} selada para {msg.target}.\n"
                "Será entregue automaticamente quando o notebook ficar online.",
                None,
            )

    def seal_correio_voice(self, caption: str, file_id: str) -> tuple[str, dict[str, Any] | None]:
        cm = _load_city_mail_module()
        if cm is None:
            return ("⚠️ Módulo city_mail indisponível.", None)
        parts = caption.strip().split(maxsplit=2)
        if len(parts) < 2:
            return ("Uso na legenda do áudio: /correio <surface|thinkpad> [legenda]", None)
        target = parts[1]
        note = parts[2].strip() if len(parts) > 2 else ""
        with cm.CityMailStore(self._city_mail_db_path()) as store:
            try:
                msg = store.seal_voice(target, file_id, caption=note, sender_host="telegram")
            except ValueError as exc:
                return (f"❌ {exc}\nDestinos válidos: surface ou thinkpad.", None)
            return (
                f"🎙️ Carta em áudio #{msg.id} selada para {msg.target}.\n"
                "Será entregue automaticamente quando o notebook ficar online.",
                None,
            )
