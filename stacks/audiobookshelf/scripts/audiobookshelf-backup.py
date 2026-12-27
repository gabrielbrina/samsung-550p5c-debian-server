#!/usr/bin/env python3
"""Backup online SQLite, verificacao e staging do Audiobookshelf (BRINAAUDIO).

Politica de seguranca:
- Allowlist positiva estrita: apenas manifest.json, bancos SQLite consistentes
  de /config (via sqlite3.Connection.backup()) e arquivos pequenos de config.
- Nunca copia arquivos de audio (*.mp3, *.m4a, *.m4b, *.flac, *.ogg, *.opus,
  etc.), /audiobooks, /podcasts, /metadata/{cache,streams,transcodes,backups,
  logs,items,authors} nem arquivos WAL/SHM ativos.
- Teto rigido de 16 MiB por arquivo (aviso em 12 MiB, alvo < 4 MiB) e limite
  de descompressao de 256 MiB na verificacao.
- Falha fechado em UUID incorreto, symlinks, travamento concorrente, corrupcao,
  arquivo antigo (>36h) ou data futura.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import posixpath
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

EXPECTED_HDD_UUID = "4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7"
EXPECTED_HDD_FSTYPE = "ext4"

DEFAULT_MOUNT_POINT = Path("/srv/dados")
DEFAULT_CONFIG_DIR = Path("/srv/local/audiobookshelf/config")
DEFAULT_BACKUP_DIR = Path("/srv/dados/backups/audiobookshelf")
DEFAULT_LOCK_FILE = Path("/run/lock/audiobookshelf-backup.lock")
ARCHIVE_NAME = "latest.zip"
MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1

TARGET_BYTES = 4 * 1024 * 1024
WARN_BYTES = 12 * 1024 * 1024
MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_AGE_SECONDS = 36 * 3600
MAX_FUTURE_SKEW_SECONDS = 300
MAX_PODCAST_EPISODES = 5
SQLITE_BUSY_TIMEOUT_MS = 10_000
COPY_CHUNK_BYTES = 64 * 1024

ALLOWED_DB_SUFFIXES = frozenset({".sqlite", ".sqlite3", ".db"})
ALLOWED_CONFIG_FILENAMES = frozenset({"config.json", "settings.json", "metadata.json"})
FORBIDDEN_EXTENSIONS = frozenset(
    {
        ".mp3",
        ".m4a",
        ".m4b",
        ".flac",
        ".ogg",
        ".opus",
        ".wav",
        ".aac",
        ".wma",
        ".ape",
        ".alac",
    }
)
FORBIDDEN_SUFFIXES = ("-wal", "-shm", "-journal")
FORBIDDEN_DIR_NAMES = frozenset(
    {
        "audiobooks",
        "podcasts",
        "cache",
        "streams",
        "transcodes",
        "backups",
        "logs",
        "items",
        "authors",
    }
)


class BackupError(RuntimeError):
    """Erro fatal de backup, verificacao ou staging."""


@dataclass(frozen=True)
class MountInfo:
    uuid: str
    fstype: str


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def default_mount_probe(mount_point: Path) -> MountInfo:
    try:
        subprocess.run(
            ["mountpoint", "-q", "--", str(mount_point)],
            check=True,
            capture_output=True,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        raise BackupError(f"{mount_point} nao e um ponto de montagem ativo.") from exc

    uuid_proc = subprocess.run(
        ["findmnt", "-rn", "-o", "UUID", "--", str(mount_point)],
        check=False,
        capture_output=True,
        text=True,
    )
    fstype_proc = subprocess.run(
        ["findmnt", "-rn", "-o", "FSTYPE", "--", str(mount_point)],
        check=False,
        capture_output=True,
        text=True,
    )
    return MountInfo(
        uuid=uuid_proc.stdout.strip(),
        fstype=fstype_proc.stdout.strip(),
    )


def ensure_real_dir(path: Path, label: str, *, create: bool = False) -> None:
    if path.is_symlink():
        raise BackupError(f"{label} nao pode ser symlink: {path}")
    if not path.exists():
        if create:
            path.mkdir(parents=True, mode=0o700, exist_ok=True)
        else:
            raise BackupError(f"{label} ausente: {path}")
    if not path.is_dir():
        raise BackupError(f"{label} nao e diretorio: {path}")
    resolved = path.resolve(strict=True)
    # Permite diferenca apenas quando /var -> /private/var etc.? No Linux/Debian
    # os paths reais devem coincidir exatamente.
    if str(resolved) != str(path):
        raise BackupError(f"{label} contem symlink no caminho: {path} -> {resolved}")


def ensure_not_symlink_file(path: Path, label: str) -> None:
    if path.is_symlink():
        raise BackupError(f"{label} nao pode ser symlink: {path}")
    if not path.exists():
        raise BackupError(f"{label} ausente: {path}")
    if not path.is_file():
        raise BackupError(f"{label} nao e arquivo regular: {path}")


def validate_mount(
    mount_point: Path,
    expected_uuid: str,
    expected_fstype: str,
    mount_probe: Callable[[Path], MountInfo],
) -> MountInfo:
    ensure_real_dir(mount_point, "mountpoint")
    info = mount_probe(mount_point)
    if info.uuid != expected_uuid:
        raise BackupError(
            f"UUID de {mount_point} divergente: esperado={expected_uuid}, obtido={info.uuid or 'vazio'}"
        )
    if info.fstype != expected_fstype:
        raise BackupError(
            f"FSTYPE de {mount_point} divergente: esperado={expected_fstype}, obtido={info.fstype or 'vazio'}"
        )
    return info


def is_safe_archive_member(name: str) -> bool:
    """Allowlist positiva de entradas permitidas dentro do zip."""
    if not name or "\x00" in name or "\\" in name:
        return False
    if name.startswith("/") or name.endswith("/"):
        return False
    normalized = posixpath.normpath(name)
    if normalized != name or normalized.startswith("..") or "/../" in normalized:
        return False
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False

    if normalized == MANIFEST_NAME:
        return True

    if len(parts) != 2 or parts[0] != "config":
        return False

    filename = parts[1]
    lower = filename.lower()
    if lower.endswith(FORBIDDEN_SUFFIXES):
        return False
    if any(part.lower() in FORBIDDEN_DIR_NAMES for part in parts[:-1]):
        return False
    ext = Path(lower).suffix
    if ext in FORBIDDEN_EXTENSIONS:
        return False
    if ext in ALLOWED_DB_SUFFIXES:
        return True
    if filename in ALLOWED_CONFIG_FILENAMES:
        return True
    return False


def is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(COPY_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sqlite_online_backup(src_path: Path, dst_path: Path) -> str:
    """Cria copia consistente via API online backup do SQLite e roda integrity_check."""
    if src_path.is_symlink():
        raise BackupError(f"Banco SQLite nao pode ser symlink: {src_path}")
    src_uri = f"file:{src_path}?mode=ro"
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if dst_path.exists():
        dst_path.unlink()

    src_conn: Optional[sqlite3.Connection] = None
    dst_conn: Optional[sqlite3.Connection] = None
    try:
        src_conn = sqlite3.connect(src_uri, uri=True, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000.0)
        src_conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        dst_conn = sqlite3.connect(str(dst_path))
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except sqlite3.Error as exc:
        raise BackupError(f"Falha no backup online de {src_path.name}: {exc}") from exc
    finally:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()

    return check_sqlite_integrity(dst_path)


def check_sqlite_integrity(db_path: Path) -> str:
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute("PRAGMA integrity_check").fetchone()
    except sqlite3.Error as exc:
        raise BackupError(f"Falha ao validar integridade SQLite de {db_path.name}: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()
    result = row[0] if row else ""
    if result != "ok":
        raise BackupError(f"Integridade SQLite falhou em {db_path.name}: {result}")
    return result


def audit_podcast_retention(db_path: Path, max_episodes: int = MAX_PODCAST_EPISODES) -> dict:
    """Auditoria somente-leitura da politica de retencao de podcasts.

    Nunca apaga audio e nunca falha o backup se o esquema variar.
    """
    summary = {
        "checked": False,
        "max_episodes_policy": max_episodes,
        "podcasts_total": 0,
        "warnings": [],
    }
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "podcasts" not in tables:
            return summary

        podcast_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(podcasts)").fetchall()
        }
        select_cols = ["id"]
        for opt in ("title", "autoDownloadEpisodes", "maxEpisodesToKeep"):
            if opt in podcast_cols:
                select_cols.append(opt)

        rows = conn.execute(f"SELECT {', '.join(select_cols)} FROM podcasts").fetchall()
        summary["checked"] = True
        summary["podcasts_total"] = len(rows)

        episode_counts: dict[str, int] = {}
        if "podcastEpisodes" in tables:
            ep_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(podcastEpisodes)").fetchall()
            }
            if "podcastId" in ep_cols:
                for erow in conn.execute(
                    "SELECT podcastId, COUNT(*) AS cnt FROM podcastEpisodes GROUP BY podcastId"
                ).fetchall():
                    episode_counts[str(erow["podcastId"])] = int(erow["cnt"])

        for row in rows:
            pid = str(row["id"])
            title = row["title"] if "title" in podcast_cols and row["title"] else pid
            auto_dl = bool(row["autoDownloadEpisodes"]) if "autoDownloadEpisodes" in podcast_cols else False
            keep = row["maxEpisodesToKeep"] if "maxEpisodesToKeep" in podcast_cols else None
            if auto_dl and (keep is None or int(keep) <= 0 or int(keep) > max_episodes):
                summary["warnings"].append(
                    f"Podcast '{title}': autoDownloadEpisodes ativo com maxEpisodesToKeep={keep} (limite: {max_episodes})."
                )
            ep_count = episode_counts.get(pid, 0)
            if ep_count > max_episodes:
                summary["warnings"].append(
                    f"Podcast '{title}': {ep_count} episodios registrados (acima de {max_episodes})."
                )
    except sqlite3.Error as exc:
        summary["warnings"].append(f"Auditoria de podcasts indisponivel: {exc}")
    finally:
        if conn is not None:
            conn.close()
    return summary


def collect_config_sources(config_dir: Path) -> tuple[list[Path], list[Path]]:
    """Coleta apenas arquivos de nivel superior permitidos em config/."""
    ensure_real_dir(config_dir, "config dir")
    db_files: list[Path] = []
    extra_files: list[Path] = []

    for entry in sorted(config_dir.iterdir(), key=lambda p: p.name):
        name = entry.name
        lower = name.lower()
        if lower.endswith(FORBIDDEN_SUFFIXES):
            continue
        if entry.is_symlink():
            if Path(lower).suffix in ALLOWED_DB_SUFFIXES or name in ALLOWED_CONFIG_FILENAMES:
                raise BackupError(f"Arquivo permitido nao pode ser symlink: {entry}")
            continue
        if not entry.is_file():
            continue
        if Path(lower).suffix in ALLOWED_DB_SUFFIXES:
            db_files.append(entry)
        elif name in ALLOWED_CONFIG_FILENAMES:
            extra_files.append(entry)

    if not db_files:
        raise BackupError(f"Nenhum banco SQLite encontrado em {config_dir}.")
    return db_files, extra_files


def verify_archive(
    archive_path: Path,
    *,
    max_archive_bytes: int = MAX_ARCHIVE_BYTES,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_BYTES,
    max_age_seconds: Optional[int] = None,
    now_fn: Callable[[], dt.datetime] = utc_now,
) -> dict:
    """Verifica estrutura, allowlist, limites, hashes e integridade SQLite."""
    ensure_not_symlink_file(archive_path, "arquivo de backup")
    archive_size = archive_path.stat().st_size
    if archive_size == 0:
        raise BackupError(f"Arquivo de backup vazio: {archive_path}")
    if archive_size > max_archive_bytes:
        raise BackupError(
            f"Arquivo de backup excede limite rigido ({archive_size} > {max_archive_bytes} bytes)."
        )

    try:
        zf = zipfile.ZipFile(archive_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise BackupError(f"Arquivo zip corrompido ou ilegivel: {exc}") from exc

    with zf:
        seen_names: set[str] = set()
        total_uncompressed = 0
        manifest_data: Optional[dict] = None
        actual_hashes: dict[str, tuple[str, int]] = {}

        with tempfile.TemporaryDirectory(prefix="abs-verify-") as tmp_str:
            tmp_root = Path(tmp_str)
            for info in zf.infolist():
                name = info.filename
                if name in seen_names:
                    raise BackupError(f"Entrada duplicada no zip: {name}")
                seen_names.add(name)

                if is_zip_symlink(info):
                    raise BackupError(f"Symlink proibido no zip: {name}")
                if not is_safe_archive_member(name):
                    raise BackupError(f"Entrada nao permitida pela allowlist: {name}")

                dest = tmp_root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                entry_bytes = 0
                try:
                    with zf.open(info, "r") as src, dest.open("wb") as dst:
                        while True:
                            chunk = src.read(COPY_CHUNK_BYTES)
                            if not chunk:
                                break
                            entry_bytes += len(chunk)
                            total_uncompressed += len(chunk)
                            if total_uncompressed > max_decompressed_bytes:
                                raise BackupError(
                                    f"Descompressao excedeu o teto de {max_decompressed_bytes} bytes."
                                )
                            digest.update(chunk)
                            dst.write(chunk)
                except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                    raise BackupError(f"Falha ao extrair {name}: {exc}") from exc

                if name == MANIFEST_NAME:
                    try:
                        manifest_data = json.loads(dest.read_text(encoding="utf-8"))
                    except (ValueError, UnicodeDecodeError) as exc:
                        raise BackupError(f"manifest.json invalido: {exc}") from exc
                else:
                    actual_hashes[name] = (digest.hexdigest(), entry_bytes)

            if manifest_data is None:
                raise BackupError("manifest.json ausente no arquivo de backup.")
            if not isinstance(manifest_data, dict):
                raise BackupError("manifest.json deve ser um objeto JSON.")
            if manifest_data.get("version") != MANIFEST_VERSION:
                raise BackupError(f"Versao de manifesto nao suportada: {manifest_data.get('version')}")

            created_raw = manifest_data.get("created_at")
            if not isinstance(created_raw, str):
                raise BackupError("manifest.json sem created_at valido.")
            try:
                created_at = dt.datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise BackupError(f"created_at invalido no manifesto: {created_raw}") from exc
            if created_at.tzinfo is None:
                raise BackupError("created_at deve incluir fuso horario (UTC).")

            now = now_fn()
            age_seconds = (now - created_at).total_seconds()
            if age_seconds < -MAX_FUTURE_SKEW_SECONDS:
                raise BackupError(
                    f"Backup com data no futuro ({created_at.isoformat()} vs {now.isoformat()})."
                )
            if max_age_seconds is not None and age_seconds > max_age_seconds:
                raise BackupError(
                    f"Backup antigo demais ({int(age_seconds)}s > {max_age_seconds}s)."
                )

            files_meta = manifest_data.get("files")
            if not isinstance(files_meta, dict) or not files_meta:
                raise BackupError("manifest.json sem lista de arquivos.")

            if set(files_meta.keys()) != set(actual_hashes.keys()):
                raise BackupError("Conjunto de arquivos diverge do manifest.json.")

            db_checked = 0
            for rel_name, meta in files_meta.items():
                if not isinstance(meta, dict):
                    raise BackupError(f"Metadado invalido para {rel_name}.")
                expected_sha = meta.get("sha256")
                expected_size = meta.get("size")
                actual_sha, actual_size = actual_hashes[rel_name]
                if actual_sha != expected_sha or actual_size != expected_size:
                    raise BackupError(f"Checksum/tamanho divergente em {rel_name}.")
                if Path(rel_name).suffix.lower() in ALLOWED_DB_SUFFIXES:
                    check_sqlite_integrity(tmp_root / rel_name)
                    db_checked += 1

            if db_checked == 0:
                raise BackupError("Nenhum banco SQLite valido encontrado no arquivo.")

    return {
        "archive_path": str(archive_path),
        "archive_bytes": archive_size,
        "uncompressed_bytes": total_uncompressed,
        "created_at": manifest_data["created_at"],
        "files_count": len(actual_hashes),
        "db_checked": db_checked,
        "podcast_audit": manifest_data.get("podcast_audit"),
    }


def run_backup(
    *,
    config_dir: Path = DEFAULT_CONFIG_DIR,
    backup_dir: Path = DEFAULT_BACKUP_DIR,
    mount_point: Path = DEFAULT_MOUNT_POINT,
    expected_uuid: str = EXPECTED_HDD_UUID,
    expected_fstype: str = EXPECTED_HDD_FSTYPE,
    lock_file: Path = DEFAULT_LOCK_FILE,
    max_archive_bytes: int = MAX_ARCHIVE_BYTES,
    mount_probe: Callable[[Path], MountInfo] = default_mount_probe,
    now_fn: Callable[[], dt.datetime] = utc_now,
) -> dict:
    """Executa backup atomico sob lock exclusivo."""
    validate_mount(mount_point, expected_uuid, expected_fstype, mount_probe)
    ensure_real_dir(config_dir, "config dir")
    ensure_real_dir(backup_dir, "backup dir", create=True)
    lock_file.parent.mkdir(parents=True, exist_ok=True)

    with lock_file.open("a+") as lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BackupError(f"Outro backup ja esta em execucao (lock: {lock_file}).") from exc

        db_files, extra_files = collect_config_sources(config_dir)
        tmp_zip_fd: Optional[int] = None
        tmp_zip_path: Optional[Path] = None
        try:
            with tempfile.TemporaryDirectory(prefix="abs-backup-") as stage_str:
                stage_root = Path(stage_str)
                stage_cfg = stage_root / "config"
                stage_cfg.mkdir(parents=True, exist_ok=True)

                files_manifest: dict[str, dict] = {}
                podcast_audit: Optional[dict] = None

                for db_src in db_files:
                    dst = stage_cfg / db_src.name
                    integrity = sqlite_online_backup(db_src, dst)
                    rel = f"config/{db_src.name}"
                    files_manifest[rel] = {
                        "sha256": sha256_file(dst),
                        "size": dst.stat().st_size,
                        "kind": "sqlite",
                        "integrity": integrity,
                    }
                    if podcast_audit is None:
                        audit = audit_podcast_retention(dst)
                        if audit.get("checked") or audit.get("warnings"):
                            podcast_audit = audit

                for extra_src in extra_files:
                    dst = stage_cfg / extra_src.name
                    shutil.copy2(extra_src, dst)
                    rel = f"config/{extra_src.name}"
                    files_manifest[rel] = {
                        "sha256": sha256_file(dst),
                        "size": dst.stat().st_size,
                        "kind": "config",
                    }

                manifest = {
                    "version": MANIFEST_VERSION,
                    "service": "audiobookshelf",
                    "created_at": now_fn().astimezone(dt.timezone.utc).isoformat(),
                    "files": files_manifest,
                    "podcast_audit": podcast_audit or {"checked": False, "warnings": []},
                }

                tmp_zip_fd, tmp_zip_name = tempfile.mkstemp(
                    prefix=".latest-", suffix=".zip.tmp", dir=str(backup_dir)
                )
                os.close(tmp_zip_fd)
                tmp_zip_fd = None
                tmp_zip_path = Path(tmp_zip_name)

                with zipfile.ZipFile(
                    tmp_zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
                ) as zf:
                    for rel_name in sorted(files_manifest.keys()):
                        zf.write(stage_root / rel_name, arcname=rel_name)
                    zf.writestr(
                        MANIFEST_NAME,
                        json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"),
                    )

                os.chmod(tmp_zip_path, 0o600)

                report = verify_archive(
                    tmp_zip_path,
                    max_archive_bytes=max_archive_bytes,
                    now_fn=now_fn,
                )

                dest_zip = backup_dir / ARCHIVE_NAME
                os.replace(tmp_zip_path, dest_zip)
                tmp_zip_path = None
                report["archive_path"] = str(dest_zip)

                archive_bytes = report["archive_bytes"]
                if archive_bytes > WARN_BYTES:
                    print(
                        f"[audiobookshelf-backup] AVISO: tamanho {archive_bytes} bytes acima de {WARN_BYTES} bytes (alvo < {TARGET_BYTES}).",
                        file=sys.stderr,
                    )
                for warn in (manifest["podcast_audit"].get("warnings") or []):
                    print(f"[audiobookshelf-backup] AUDITORIA: {warn}", file=sys.stderr)
                return report
        finally:
            if tmp_zip_fd is not None:
                os.close(tmp_zip_fd)
            if tmp_zip_path is not None and tmp_zip_path.exists():
                tmp_zip_path.unlink(missing_ok=True)


def run_stage(
    target_dir: Path,
    *,
    backup_dir: Path = DEFAULT_BACKUP_DIR,
    mount_point: Path = DEFAULT_MOUNT_POINT,
    expected_uuid: str = EXPECTED_HDD_UUID,
    expected_fstype: str = EXPECTED_HDD_FSTYPE,
    max_archive_bytes: int = MAX_ARCHIVE_BYTES,
    max_age_seconds: int = MAX_AGE_SECONDS,
    mount_probe: Callable[[Path], MountInfo] = default_mount_probe,
    now_fn: Callable[[], dt.datetime] = utc_now,
) -> dict:
    """Copia latest.zip validado para <target_dir>/audiobookshelf/latest.zip."""
    validate_mount(mount_point, expected_uuid, expected_fstype, mount_probe)
    ensure_real_dir(backup_dir, "backup dir")
    ensure_real_dir(target_dir, "target dir")

    source_zip = backup_dir / ARCHIVE_NAME
    report = verify_archive(
        source_zip,
        max_archive_bytes=max_archive_bytes,
        max_age_seconds=max_age_seconds,
        now_fn=now_fn,
    )

    dest_dir = target_dir / "audiobookshelf"
    ensure_real_dir(dest_dir, "staging subdir", create=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".stage-", suffix=".zip.tmp", dir=str(dest_dir))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(source_zip, tmp_path)
        os.chmod(tmp_path, 0o600)
        verify_archive(
            tmp_path,
            max_archive_bytes=max_archive_bytes,
            max_age_seconds=max_age_seconds,
            now_fn=now_fn,
        )
        dest_zip = dest_dir / ARCHIVE_NAME
        os.replace(tmp_path, dest_zip)
        report["staged_path"] = str(dest_zip)
        return report
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Backup SQLite online e staging do Audiobookshelf (BRINAAUDIO)."
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=Path(os.environ.get("ABS_CONFIG_DIR", str(DEFAULT_CONFIG_DIR))),
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=Path(os.environ.get("ABS_BACKUP_DIR", str(DEFAULT_BACKUP_DIR))),
    )
    parser.add_argument(
        "--mount-point",
        type=Path,
        default=Path(os.environ.get("ABS_MOUNT_POINT", str(DEFAULT_MOUNT_POINT))),
    )
    parser.add_argument(
        "--expected-uuid",
        default=os.environ.get("EXPECTED_HDD_UUID", EXPECTED_HDD_UUID),
    )
    parser.add_argument(
        "--lock-file",
        type=Path,
        default=Path(os.environ.get("ABS_LOCK_FILE", str(DEFAULT_LOCK_FILE))),
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("backup", help="Executa backup online atomico para latest.zip")

    verify_p = sub.add_parser("verify", help="Valida integridade e allowlist de um arquivo zip")
    verify_p.add_argument("archive", type=Path, nargs="?")

    stage_p = sub.add_parser("stage", help="Valida e copia latest.zip para o diretorio de staging")
    stage_p.add_argument("target_dir", type=Path)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            report = run_backup(
                config_dir=args.config_dir,
                backup_dir=args.backup_dir,
                mount_point=args.mount_point,
                expected_uuid=args.expected_uuid,
                lock_file=args.lock_file,
            )
        elif args.command == "verify":
            archive = args.archive or (args.backup_dir / ARCHIVE_NAME)
            report = verify_archive(archive)
        elif args.command == "stage":
            report = run_stage(
                args.target_dir,
                backup_dir=args.backup_dir,
                mount_point=args.mount_point,
                expected_uuid=args.expected_uuid,
            )
        else:
            parser.error(f"Comando desconhecido: {args.command}")
            return 2
    except BackupError as exc:
        print(f"[audiobookshelf-backup] ERRO: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
