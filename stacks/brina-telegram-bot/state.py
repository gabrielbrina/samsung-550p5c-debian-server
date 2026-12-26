"""SQLite state store (DELETE journal, FULL sync, zero message bodies)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import time
from typing import Callable


def _utc_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


@dataclass(frozen=True)
class ReservationResult:
    allowed: bool
    reservation_id: int | None
    reason: str = ""


class StateStore:
    """Thread-safe/process-safe SQLite store with BEGIN IMMEDIATE reservations."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        retention_days: int = 14,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.db_path = Path(db_path)
        self.retention_days = retention_days
        self._clock = clock
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.db_path.parent, 0o700)
        except OSError:
            pass
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    day_utc TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reserved_tokens INTEGER NOT NULL,
                    actual_tokens INTEGER,
                    reserved_microusd INTEGER NOT NULL,
                    actual_microusd INTEGER
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_requests_day ON ai_requests(day_utc);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ai_requests_ts ON ai_requests(ts);"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts_sent (
                    event TEXT PRIMARY KEY,
                    sent_ts REAL NOT NULL,
                    count INTEGER NOT NULL DEFAULT 1
                );
                """
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def get_update_offset(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'telegram_offset';"
            ).fetchone()
            return int(row["value"]) if row else 0
        finally:
            conn.close()

    def set_update_offset(self, offset: int) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO meta(key, value) VALUES ('telegram_offset', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                """,
                (str(int(offset)),),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def reserve_ai_budget(
        self,
        *,
        model: str,
        reserved_tokens: int,
        reserved_microusd: int,
        rate_limit_rpm: int,
        daily_max_requests: int,
        daily_max_tokens: int,
        daily_max_microusd: int,
    ) -> ReservationResult:
        """Atomically enforce RPM, daily count, token, and USD caps via BEGIN IMMEDIATE."""
        now = self._clock()
        day = _utc_day(now)
        minute_ago = now - 60.0

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")

            rpm_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM ai_requests WHERE ts >= ?;",
                (minute_ago,),
            ).fetchone()
            if int(rpm_row["cnt"]) >= rate_limit_rpm:
                conn.execute("ROLLBACK;")
                return ReservationResult(False, None, f"limite de {rate_limit_rpm} req/min atingido")

            day_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS cnt,
                    COALESCE(SUM(COALESCE(actual_tokens, reserved_tokens)), 0) AS toks,
                    COALESCE(SUM(COALESCE(actual_microusd, reserved_microusd)), 0) AS cost
                FROM ai_requests
                WHERE day_utc = ?;
                """,
                (day,),
            ).fetchone()

            if int(day_row["cnt"]) >= daily_max_requests:
                conn.execute("ROLLBACK;")
                return ReservationResult(False, None, f"limite diário de {daily_max_requests} requisições atingido")

            if int(day_row["toks"]) + reserved_tokens > daily_max_tokens:
                conn.execute("ROLLBACK;")
                return ReservationResult(False, None, f"limite diário de {daily_max_tokens} tokens atingido")

            if int(day_row["cost"]) + reserved_microusd > daily_max_microusd:
                conn.execute("ROLLBACK;")
                usd_cap = daily_max_microusd / 1_000_000
                return ReservationResult(False, None, f"orçamento diário de US$ {usd_cap:.2f} atingido")

            cur = conn.execute(
                """
                INSERT INTO ai_requests(ts, day_utc, model, status, reserved_tokens, reserved_microusd)
                VALUES (?, ?, ?, 'reserved', ?, ?);
                """,
                (now, day, model, int(reserved_tokens), int(reserved_microusd)),
            )
            res_id = int(cur.lastrowid)
            conn.execute("COMMIT;")
            return ReservationResult(True, res_id, "")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def finalize_ai_reservation(
        self,
        reservation_id: int,
        *,
        status: str,
        actual_tokens: int | None = None,
        actual_microusd: int | None = None,
    ) -> None:
        """Finalize a reservation. On timeout/unknown cost, leave actual_* NULL so reservation stands."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                UPDATE ai_requests
                SET status = ?, actual_tokens = ?, actual_microusd = ?
                WHERE id = ?;
                """,
                (status, actual_tokens, actual_microusd, int(reservation_id)),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def get_daily_ai_usage(self, day_utc: str | None = None) -> dict[str, int]:
        day = day_utc or _utc_day(self._clock())
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS requests,
                    COALESCE(SUM(COALESCE(actual_tokens, reserved_tokens)), 0) AS tokens,
                    COALESCE(SUM(COALESCE(actual_microusd, reserved_microusd)), 0) AS microusd
                FROM ai_requests
                WHERE day_utc = ?;
                """,
                (day,),
            ).fetchone()
            return {
                "requests": int(row["requests"]),
                "tokens": int(row["tokens"]),
                "microusd": int(row["microusd"]),
            }
        finally:
            conn.close()

    def can_send_alert(self, event: str, dedup_seconds: int) -> bool:
        """Return True if alert is allowed to send (event 'test' always bypasses dedup)."""
        if event == "test" or dedup_seconds <= 0:
            return True
        now = self._clock()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT sent_ts FROM alerts_sent WHERE event = ?;",
                (event,),
            ).fetchone()
            if row is None:
                return True
            return (now - float(row["sent_ts"])) >= dedup_seconds
        finally:
            conn.close()

    def record_alert_sent(self, event: str) -> None:
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO alerts_sent(event, sent_ts, count) VALUES (?, ?, 1)
                ON CONFLICT(event) DO UPDATE SET
                    sent_ts = excluded.sent_ts,
                    count = alerts_sent.count + 1;
                """,
                (event, now),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def prune_old_records(self) -> int:
        cutoff = self._clock() - (self.retention_days * 86400.0)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cur1 = conn.execute("DELETE FROM ai_requests WHERE ts < ?;", (cutoff,))
            cur2 = conn.execute("DELETE FROM alerts_sent WHERE sent_ts < ?;", (cutoff,))
            conn.execute("COMMIT;")
            return int(cur1.rowcount) + int(cur2.rowcount)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
