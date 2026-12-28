"""Local queue for Correio de outra cidade."""

import fcntl
import sqlite3
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

VALID_TARGETS = frozenset({"surface", "thinkpad"})
VALID_KINDS = frozenset({"voice", "text"})
DEFAULT_DB_PATH = Path("/var/lib/brina-city-mail/city_mail.db")
MAX_TEXT = 1024

_SCHEMA = """
CREATE TABLE IF NOT EXISTS city_mail_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target TEXT NOT NULL CHECK (target IN ('surface', 'thinkpad')),
    kind TEXT NOT NULL CHECK (kind IN ('voice', 'text')),
    file_id TEXT,
    text TEXT NOT NULL DEFAULT '',
    sender_host TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    delivered_at REAL,
    CHECK (length(text) <= 1024 AND length(sender_host) <= 64),
    CHECK ((kind = 'voice' AND file_id IS NOT NULL AND
            length(trim(file_id)) > 0 AND length(file_id) <= 256)
        OR (kind = 'text' AND coalesce(file_id, '') = '' AND length(trim(text)) > 0))
);
CREATE INDEX IF NOT EXISTS city_mail_pending
    ON city_mail_messages(target, delivered_at, created_at, id);
"""


@dataclass(frozen=True)
class CityMailMessage:
    id: int
    target: str
    kind: str
    file_id: str | None
    text: str
    sender_host: str
    created_at: float
    delivered_at: float | None


def normalize_target(target: str) -> str:
    normalized = target.strip().lower() if isinstance(target, str) else ""
    if normalized not in VALID_TARGETS:
        raise ValueError("Invalid city mail target")
    return normalized


def _timestamp(value: float | None) -> float:
    if value is None:
        return time.time()
    try:
        # Every stored date must also be renderable in the Telegram header.
        timestamp = float(value)
        datetime.fromtimestamp(timestamp, timezone.utc)
        return timestamp
    except (ValueError, TypeError, OverflowError, OSError):
        raise ValueError("Invalid timestamp") from None


class CityMailStore:
    def __init__(self, path: str | Path = DEFAULT_DB_PATH) -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Create privately before SQLite opens the file or creates WAL sidecars.
        with suppress(FileExistsError):
            self.path.touch(mode=0o600, exist_ok=False)
        self._db = sqlite3.connect(self.path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA busy_timeout = 5000")
            # Simultaneous WAL upgrades can return SQLITE_BUSY despite busy_timeout.
            with self._lock("schema"):
                self._db.execute("PRAGMA journal_mode = WAL")
                self._db.executescript(_SCHEMA)
        except (OSError, sqlite3.Error):
            self.close()
            raise

    @contextmanager
    def _lock(self, scope: str) -> Iterator[None]:
        lock = self.path.with_name(f"{self.path.name}.{scope}.lock")
        with suppress(FileExistsError):
            lock.touch(mode=0o600, exist_ok=False)
        # Closing releases flock even on failure. Keep the inode for waiting logins.
        with lock.open("rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "CityMailStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def seal_voice(
        self, target: str, file_id: str, caption: str = "", sender_host: str = "",
        created_at: float | None = None,
    ) -> CityMailMessage:
        return self.seal(target, "voice", file_id=file_id, text=caption,
                         sender_host=sender_host, created_at=created_at)

    def seal_text(
        self, target: str, text: str, sender_host: str = "", created_at: float | None = None,
    ) -> CityMailMessage:
        return self.seal(target, "text", text=text, sender_host=sender_host, created_at=created_at)

    def seal(
        self, target: str, kind: str, *, file_id: str | None = None, text: str = "",
        sender_host: str = "", created_at: float | None = None,
    ) -> CityMailMessage:
        target = normalize_target(target)
        if not isinstance(kind, str) or kind not in VALID_KINDS:
            raise ValueError("Invalid message kind")
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise ValueError("Invalid text or caption")
        if not isinstance(sender_host, str) or len(sender_host) > 64:
            raise ValueError("Invalid sender_host")
        if kind == "voice":
            if not isinstance(file_id, str) or not file_id.strip() or len(file_id) > 256:
                raise ValueError("Invalid voice file_id")
            file_id = file_id.strip()
        elif file_id not in (None, "") or not text.strip():
            raise ValueError("Text messages require a body and no file_id")

        row = self._db.execute(
            """INSERT INTO city_mail_messages (target, kind, file_id, text, sender_host, created_at)
               VALUES (?, ?, ?, ?, ?, ?) RETURNING *""",
            (target, kind, file_id or None, text, sender_host.strip(), _timestamp(created_at)),
        ).fetchone()
        return CityMailMessage(**row)

    def list_pending(self, target: str | None = None) -> list[CityMailMessage]:
        sql = "SELECT * FROM city_mail_messages WHERE delivered_at IS NULL"
        params: tuple[str, ...] = ()
        if target is not None:
            sql += " AND target = ?"
            params = (normalize_target(target),)
        rows = self._db.execute(sql + " ORDER BY created_at, id", params)
        return [CityMailMessage(**row) for row in rows]

    def list_recent(self, limit: int = 20, target: str | None = None) -> list[CityMailMessage]:
        if not isinstance(limit, int) or limit < 0:
            raise ValueError("Invalid limit")
        sql = "SELECT * FROM city_mail_messages"
        params: tuple[str, ...] = ()
        if target is not None:
            sql += " WHERE target = ?"
            params = (normalize_target(target),)
        rows = self._db.execute(sql + " ORDER BY created_at DESC, id DESC LIMIT ?", (*params, limit))
        return [CityMailMessage(**row) for row in rows]

    def pending_counts(self) -> dict[str, int]:
        counts = dict.fromkeys(VALID_TARGETS, 0)
        counts.update(self._db.execute(
            "SELECT target, count(*) FROM city_mail_messages WHERE delivered_at IS NULL GROUP BY target"
        ))
        return counts

    def mark_delivered(self, message_id: int, delivered_at: float | None = None) -> bool:
        result = self._db.execute(
            "UPDATE city_mail_messages SET delivered_at = ? WHERE id = ? AND delivered_at IS NULL",
            (_timestamp(delivered_at), message_id),
        )
        return result.rowcount == 1

    @contextmanager
    def claim_pending(self, target: str) -> Iterator[list[CityMailMessage]]:
        """Hold the target lock from the pending read through all sends and marks."""
        target = normalize_target(target)
        with self._lock(target):
            yield self.list_pending(target)
