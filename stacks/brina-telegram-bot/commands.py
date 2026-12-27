"""Read-only server status commands and Passo 1 health JSON reader."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable

from config import Config
from opencode_go import OpenCodeGoClient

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
    "• X / Twitter (x.com, twitter.com, fxtwitter.com, vxtwitter.com) → /srv/dados/compartilhado/telegram/x"
)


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


class CommandHandler:
    """Dispatches allowlisted read-only commands plus /go to OpenCodeGoClient."""

    def __init__(
        self,
        config: Config,
        opencode: OpenCodeGoClient | None = None,
        *,
        systemd_show: Callable[[str, int], str] = default_systemd_show,
        http_probe: Callable[[str, int], str] = default_http_probe,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._opencode = opencode
        self._systemd_show = systemd_show
        self._http_probe = http_probe
        self._clock = clock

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
        parts = text.strip().split(maxsplit=1)
        if not parts:
            return HELP_TEXT
        raw_cmd = parts[0].split("@", 1)[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if raw_cmd in ("/start", "/help"):
            return HELP_TEXT
        if raw_cmd == "/status":
            return self.cmd_status()
        if raw_cmd == "/disco":
            return self.cmd_disco()
        if raw_cmd == "/backup":
            return self.cmd_backup()
        if raw_cmd == "/saude":
            return self.cmd_saude()
        if raw_cmd == "/livros":
            return self.cmd_livros()
        if raw_cmd == "/torrents":
            return self.cmd_torrents()
        if raw_cmd == "/go":
            if self._opencode is None:
                return "OpenCode Go está desativado (OPENCODE_ENABLED=false)."
            return self._opencode.ask(arg)
        return "Comando não reconhecido. Use /help para ver os comandos disponíveis."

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
