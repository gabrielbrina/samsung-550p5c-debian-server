"""Gofile, Google Drive, and X/Twitter downloader inbox (stdlib + gdown + yt-dlp)."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

DATA_MOUNT = Path("/srv/dados")
DEFAULT_GDOWN_BIN = Path("/opt/samsung-homelab-bot/.venv/bin/gdown")
DEFAULT_YTDLP_BIN = Path("/usr/local/bin/yt-dlp")
X_DOWNLOAD_SUBDIR = "compartilhado/telegram/x"
X_VIDEO_FORMAT = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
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
GOFILE_API_BASE = "https://api.gofile.io"
GOFILE_FALLBACK_WT = "4fd6sg89d7s6"
GOFILE_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CHUNK_SIZE = 256 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 1800
MAX_CONCURRENT_DOWNLOADS = 2

_GOFILE_URL_RE = re.compile(r"https?://(?:www\.)?gofile\.io/d/([A-Za-z0-9]+)", re.IGNORECASE)
_URL_CANDIDATE_RE = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)
_SERIES_KEYWORD_RE = re.compile(r"\bs[eé]rie", re.IGNORECASE)
_X_STATUS_PATH_RE = re.compile(r"^/(?:i/web|[A-Za-z0-9_]{1,32})/status/[0-9]+(?:/.*)?$", re.IGNORECASE)
_TRAILING_PUNCT = ".,;:!?)]}>"
_SAFE_CONTENT_ID_RE = re.compile(r"^[A-Za-z0-9]{1,64}$")


class DownloadError(RuntimeError):
    """Raised when a download fails validation or transfer."""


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


def sanitize_filename(name: str, fallback: str = "download.bin") -> str:
    """Return a single safe filename component with no path traversal."""
    cleaned = name.replace("\\", "/").strip()
    base = os.path.basename(cleaned).strip().strip("\x00")
    if not base or base in (".", ".."):
        return fallback
    return base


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
    if not _X_STATUS_PATH_RE.fullmatch(parts.path):
        return None
    # Normalize fxtwitter/vxtwitter/twitter to canonical https://x.com/<path> (no tracking query)
    return urlunsplit(("https", "x.com", parts.path, "", ""))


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


def parse_download_requests(text: str, data_mount: Path = DATA_MOUNT) -> list[DownloadRequest]:
    """Detect Gofile, Google Drive, and X/Twitter links in user text."""
    dest = resolve_destination(text, data_mount=data_mount)
    x_dest = data_mount / X_DOWNLOAD_SUBDIR
    requests: list[DownloadRequest] = []
    for cid in extract_gofile_ids(text):
        requests.append(DownloadRequest(kind="gofile", target=cid, dest=dest))
    for url in extract_gdrive_urls(text):
        requests.append(DownloadRequest(kind="gdrive", target=url, dest=dest))
    for url in extract_x_urls(text):
        requests.append(DownloadRequest(kind="x", target=url, dest=x_dest))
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
    """Build a shell=False argv for yt-dlp targeting MP4/H.264-friendly output."""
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


def download_gofile(content_id: str, dest: Path, *, timeout: int = DOWNLOAD_TIMEOUT_SECONDS) -> list[Path]:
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
    for item in items:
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
        try:
            with urlopen(req, timeout=timeout) as resp, part_path.open("wb") as fh:
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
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


def download_gdrive(
    url: str,
    dest: Path,
    *,
    gdown_bin: Path = DEFAULT_GDOWN_BIN,
    timeout: int = DOWNLOAD_TIMEOUT_SECONDS,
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
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise DownloadError(f"Tempo limite ({timeout}s) excedido no download do Google Drive.") from None
    except OSError as exc:
        raise DownloadError(f"Falha ao executar gdown: {exc}") from None

    if proc.returncode != 0:
        tail = (proc.stdout + proc.stderr).strip()[-1000:]
        raise DownloadError(tail or f"gdown saiu com código {proc.returncode}")

    for entry in dest.iterdir():
        _set_media_permissions(entry)


def download_x_video(
    url: str,
    dest: Path,
    *,
    ytdlp_bin: Path = DEFAULT_YTDLP_BIN,
    timeout: int = X_DOWNLOAD_TIMEOUT_SECONDS,
) -> list[Path]:
    """Download an X/Twitter video via yt-dlp (shell=False) into dest."""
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
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise DownloadError(f"Tempo limite ({timeout}s) excedido no download do X.") from None
    except OSError as exc:
        raise DownloadError(f"Falha ao executar yt-dlp: {exc}") from None

    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip()[-1000:]
        raise DownloadError(tail or f"yt-dlp saiu com código {proc.returncode}")

    downloaded: list[Path] = []
    dest_resolved = dest.resolve()
    for line in proc.stdout.splitlines():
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


class DownloadInbox:
    """Runs Gofile, Google Drive, and X/Twitter downloads in bounded background threads."""

    def __init__(
        self,
        *,
        data_mount: Path = DATA_MOUNT,
        gdown_bin: Path = DEFAULT_GDOWN_BIN,
        ytdlp_bin: Path = DEFAULT_YTDLP_BIN,
        ismount: Callable[[str], bool] = os.path.ismount,
        max_concurrent: int = MAX_CONCURRENT_DOWNLOADS,
    ) -> None:
        self._data_mount = data_mount
        self._gdown_bin = gdown_bin
        self._ytdlp_bin = ytdlp_bin
        self._ismount = ismount
        self._sem = threading.Semaphore(max_concurrent)

    def try_enqueue(
        self,
        text: str,
        notify: Callable[[str], None],
        send_video: Callable[[Path, str], None] | None = None,
    ) -> str | None:
        """If text contains supported URLs, enqueue downloads and return immediate reply."""
        requests = parse_download_requests(text, data_mount=self._data_mount)
        if not requests:
            return None

        if not self._ismount(str(self._data_mount)):
            return f"🔴 {self._data_mount} não está montado! Download não iniciado."

        lines: list[str] = []
        for req in requests:
            if req.kind == "gofile":
                lines.append(f"📦 Gofile na fila: {req.target} → {req.dest}")
            elif req.kind == "gdrive":
                lines.append(f"☁️ Google Drive na fila → {req.dest}")
            else:
                lines.append(f"🐦 Vídeo do X na fila → {req.dest}")
            thread = threading.Thread(
                target=self._run_one,
                args=(req, notify, send_video),
                name=f"dl-{req.kind}",
                daemon=True,
            )
            thread.start()

        lines.append("Te aviso aqui assim que terminar!")
        return "\n".join(lines)

    def _run_one(
        self,
        req: DownloadRequest,
        notify: Callable[[str], None],
        send_video: Callable[[Path, str], None] | None = None,
    ) -> None:
        with self._sem:
            try:
                if req.kind == "gofile":
                    files = download_gofile(req.target, req.dest)
                    if not files:
                        notify(f"⚠️ Nenhum arquivo encontrado em Gofile {req.target}.")
                        return
                    names = "\n".join(f"• {p.name}" for p in files[:15])
                    notify(
                        f"✅ Gofile concluído ({len(files)} arquivo(s)) em {req.dest}!\n"
                        f"{names}\n"
                        "O Jellyfin detectará os arquivos em breve."
                    )
                elif req.kind == "gdrive":
                    download_gdrive(req.target, req.dest, gdown_bin=self._gdown_bin)
                    notify(
                        f"✅ Google Drive concluído!\n"
                        f"Salvo em {req.dest}.\n"
                        "O Jellyfin detectará os arquivos em breve."
                    )
                else:
                    files = download_x_video(req.target, req.dest, ytdlp_bin=self._ytdlp_bin)
                    if not files:
                        notify(f"⚠️ Nenhum vídeo encontrado em {req.target}.")
                        return
                    summary_lines: list[str] = []
                    for fpath in files:
                        size_bytes = fpath.stat().st_size
                        size_txt = _format_size(size_bytes)
                        summary_lines.append(f"• {fpath.name} ({size_txt})")
                        if (
                            send_video is not None
                            and fpath.suffix.lower() == ".mp4"
                            and 0 < size_bytes <= X_MAX_TELEGRAM_VIDEO_BYTES
                        ):
                            try:
                                send_video(fpath, f"🎬 {fpath.name} ({size_txt})")
                            except Exception as exc:
                                logging.warning("Failed to send X video back on Telegram: %s", exc)
                    notify(
                        f"✅ Vídeo do X concluído ({len(files)} arquivo(s))!\n"
                        + "\n".join(summary_lines)
                        + f"\nSalvo em {req.dest}"
                    )
            except DownloadError as exc:
                logging.warning("Download failed (%s): %s", req.kind, exc)
                if req.kind == "gofile":
                    label = f"Gofile {req.target}"
                    extra = ""
                elif req.kind == "gdrive":
                    label = "Google Drive"
                    extra = " (verifique se está como 'Qualquer pessoa com o link')"
                else:
                    label = "X/Twitter"
                    extra = ""
                notify(f"❌ Falha no {label}{extra}:\n{str(exc)[:1000]}")
            except Exception as exc:
                logging.error("Unexpected download error (%s): %s", req.kind, type(exc).__name__)
                notify(f"❌ Erro interno no download ({req.kind}).")
