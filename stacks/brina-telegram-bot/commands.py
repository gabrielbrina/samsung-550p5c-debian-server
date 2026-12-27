"""Read-only server status commands and Passo 1 health JSON reader."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import http.client
import json
from pathlib import Path
import random
import re
import shutil
import sqlite3
import subprocess
import time
from typing import Any, Callable
from urllib.parse import quote, urlencode

from config import Config
from opencode_go import OpenCodeGoClient

SUNDAY_EDITION_DIR = Path("/srv/dados/compartilhado/kindle/sunday-edition")
SUNDAY_STEM_RE = re.compile(r"^BRINA-Sunday-\d{4}-\d{2}-\d{2}$")
MOVIES_DIR = Path("/srv/dados/midia/filmes")
MOVIE_EXTENSIONS = frozenset({".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv", ".webm"})
BRINAFLIX_URL = "https://flix.home.gabrielbrina.com.br"
HOMEBOX_DB_PATH = Path("/srv/local/homebox/data/homebox.db")
HOMEBOX_URL = "https://box.home.gabrielbrina.com.br"
JELLYFIN_HOST = "127.0.0.1"
JELLYFIN_PORT = 8096
TAILSCALE_TIMEOUT_SECONDS = 4
WARRANTY_DAYS_AHEAD = 30
DIRECT_PLAY_CODECS = frozenset({"h264", "hevc", "h265"})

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
    "/cinema [max_min] — roleta BRINAFLIX (3 filmes, ex: /cinema 95)\n"
    "/rota — diagnóstico Tailscale (Direct vs DERP relay)\n"
    "/status — serviços essenciais e endpoints locais\n"
    "/disco — SSD, HDD (/srv/dados) e espaço livre\n"
    "/backup — último backup pCloud, .verified e cryptcheck\n"
    "/saude — CPU, SMART e frescor do watchdog\n"
    "/livros — BrinaBooks, BookOrbit e snapshot diário\n"
    "/torrents — qBittorrent e taxas (via watchdog)\n"
    "/go <texto> — perguntar ao OpenCode Go (quando ativado)\n"
    "/help — esta ajuda\n"
    "Links:\n"
    "• Gofile ou Google Drive → /srv/dados/midia/filmes (adicione 'série' para /srv/dados/midia/series)\n"
    "• X / Twitter (x.com, twitter.com, fxtwitter.com, vxtwitter.com) → /srv/dados/compartilhado/telegram/x\n"
    "• YouTube (youtube.com/watch, youtu.be, shorts, m.youtube.com) → /srv/dados/compartilhado/telegram/yt"
)


def build_panel_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "🩺 Saúde", "callback_data": "panel:saude"},
                {"text": "📥 Fila", "callback_data": "panel:fila"},
            ],
            [
                {"text": "📚 Livros", "callback_data": "panel:livros"},
                {"text": "🎬 Cinema", "callback_data": "panel:cinema"},
            ],
            [
                {"text": "☀️ Hoje", "callback_data": "panel:hoje"},
                {"text": "🗺️ Rota", "callback_data": "panel:rota"},
            ],
            [
                {"text": "🔄 Atualizar", "callback_data": "panel:main"},
            ],
        ]
    }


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
        homebox_db_path: Path = HOMEBOX_DB_PATH,
        jellyfin_movies: Callable[[str, int | None, int], list[dict[str, Any]] | None] = default_jellyfin_movies,
        tailscale_status: Callable[[int], dict[str, Any] | None] = default_tailscale_status,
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
        self._homebox_db_path = homebox_db_path
        self._jellyfin_movies = jellyfin_movies
        self._tailscale_status = tailscale_status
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

        if raw_cmd in ("/start", "/help"):
            return (HELP_TEXT, build_panel_keyboard())
        if raw_cmd == "/painel":
            return self.cmd_painel()
        if raw_cmd == "/hoje":
            return self.cmd_hoje()
        if raw_cmd == "/fila":
            return self.cmd_fila()
        if raw_cmd == "/cinema":
            return self.cmd_cinema(arg)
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
        if raw_cmd == "/go":
            if self._opencode is None:
                return ("OpenCode Go está desativado (OPENCODE_ENABLED=false).", None)
            return (self._opencode.ask(arg), None)
        return ("Comando não reconhecido. Use /help ou /painel.", None)

    def render_panel_view(self, view: str) -> tuple[str, dict[str, Any]]:
        if view == "saude":
            return (self.cmd_saude(), build_panel_keyboard())
        if view == "livros":
            return (self.cmd_livros(), build_panel_keyboard())
        if view == "cinema":
            text, cinema_kb = self.cmd_cinema()
            rows = list(cinema_kb["inline_keyboard"]) if cinema_kb and "inline_keyboard" in cinema_kb else []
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
            return ("📥 Fila vazia. Envie um link do Gofile, Google Drive, X ou YouTube!", None)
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
