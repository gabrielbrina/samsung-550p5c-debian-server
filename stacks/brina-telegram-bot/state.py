"""SQLite state store (DELETE journal, FULL sync, zero message bodies)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, Callable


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
                CREATE TABLE IF NOT EXISTS kv_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telegram_topics (
                    chat_id TEXT NOT NULL,
                    chat_title TEXT NOT NULL,
                    topic_id TEXT NOT NULL,
                    topic_title TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, topic_id)
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_telegram_topics_title ON telegram_topics(topic_title);"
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS download_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    url TEXT NOT NULL,
                    dest TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    message_id INTEGER,
                    result TEXT NOT NULL DEFAULT ''
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_download_jobs_status ON download_jobs(status, id);"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pending_actions_status ON pending_actions(status, expires_at);"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS topic_downloaded_msgs (
                    chat_id INTEGER NOT NULL,
                    topic_id INTEGER NOT NULL,
                    msg_id INTEGER NOT NULL,
                    filename TEXT NOT NULL DEFAULT '',
                    downloaded_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, topic_id, msg_id)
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

    def get_meta(self, key: str) -> str | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM kv_meta WHERE key = ?;",
                (key,),
            ).fetchone()
            return str(row["value"]) if row is not None else None
        finally:
            conn.close()

    def set_meta(self, key: str, value: str) -> None:
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO kv_meta(key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at;
                """,
                (key, str(value), now),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def get_mtproto_cooldown_until(self) -> float:
        raw = self.get_meta("mtproto_cooldown_until")
        if raw is None:
            return 0.0
        try:
            return float(raw)
        except ValueError:
            return 0.0

    def set_mtproto_cooldown_until(self, until_ts: float) -> None:
        self.set_meta("mtproto_cooldown_until", f"{float(until_ts):.3f}")

    def mtproto_cooldown_remaining(self) -> int:
        remaining = self.get_mtproto_cooldown_until() - self._clock()
        if remaining <= 0:
            return 0
        return int(math.ceil(remaining))

    def replace_telegram_topics(self, rows: list[tuple[str, str, str, str]]) -> int:
        """Replace cached forum topics atomically. Each row is (chat_id, chat_title, topic_id, topic_title)."""
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("DELETE FROM telegram_topics;")
            conn.executemany(
                """
                INSERT INTO telegram_topics(chat_id, chat_title, topic_id, topic_title, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, topic_id) DO UPDATE SET
                    chat_title = excluded.chat_title,
                    topic_title = excluded.topic_title,
                    updated_at = excluded.updated_at;
                """,
                [(str(cid), str(ct), str(tid), str(tt), now) for cid, ct, tid, tt in rows],
            )
            conn.execute("COMMIT;")
            return len(rows)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def count_telegram_topics(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM telegram_topics;").fetchone()
            return int(row["cnt"]) if row is not None else 0
        finally:
            conn.close()

    def lookup_telegram_topic(self, chat_id: str, topic_id: str) -> dict[str, str] | None:
        clean_chat = str(chat_id).strip()
        if clean_chat.startswith("-100"):
            clean_chat = clean_chat[4:]
        clean_topic = str(topic_id).strip()
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT chat_id, chat_title, topic_id, topic_title
                FROM telegram_topics
                WHERE chat_id = ? AND topic_id = ?;
                """,
                (clean_chat, clean_topic),
            ).fetchone()
            if row is None:
                return None
            return {
                "chat_id": str(row["chat_id"]),
                "chat_title": str(row["chat_title"]),
                "topic_id": str(row["topic_id"]),
                "topic_title": str(row["topic_title"]),
            }
        finally:
            conn.close()

    def search_telegram_topics(self, term: str, *, limit: int = 8) -> list[dict[str, str]]:
        cleaned = term.strip()
        if not cleaned:
            return []
        escaped = cleaned.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT chat_id, chat_title, topic_id, topic_title
                FROM telegram_topics
                WHERE topic_title LIKE ? ESCAPE '\\' OR chat_title LIKE ? ESCAPE '\\'
                ORDER BY topic_title COLLATE NOCASE ASC, chat_title COLLATE NOCASE ASC
                LIMIT ?;
                """,
                (pattern, pattern, max(1, int(limit))),
            ).fetchall()
            return [
                {
                    "chat_id": str(r["chat_id"]),
                    "chat_title": str(r["chat_title"]),
                    "topic_id": str(r["topic_id"]),
                    "topic_title": str(r["topic_title"]),
                }
                for r in rows
            ]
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
            cur3 = conn.execute(
                "DELETE FROM download_jobs WHERE status IN ('done', 'failed', 'cancelled') AND updated_at < ?;",
                (cutoff,),
            )
            cur4 = conn.execute(
                "DELETE FROM pending_actions WHERE expires_at < ?;",
                (cutoff,),
            )
            conn.execute("COMMIT;")
            return int(cur1.rowcount) + int(cur2.rowcount) + int(cur3.rowcount) + int(cur4.rowcount)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def recover_interrupted_downloads(self) -> int:
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                """
                UPDATE download_jobs
                SET status = 'failed', updated_at = ?, result = 'interrompido por reinício do bot'
                WHERE status = 'running';
                """,
                (now,),
            )
            conn.execute("COMMIT;")
            return int(cur.rowcount)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def enqueue_download_job(
        self,
        kind: str,
        url: str,
        dest: str,
        *,
        max_queued: int = 50,
    ) -> int | None:
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM download_jobs WHERE status IN ('queued', 'running');"
            ).fetchone()
            if int(row["cnt"]) >= max_queued:
                conn.execute("ROLLBACK;")
                return None
            cur = conn.execute(
                """
                INSERT INTO download_jobs(kind, url, dest, status, created_at, updated_at)
                VALUES (?, ?, ?, 'queued', ?, ?);
                """,
                (kind, url, dest, now, now),
            )
            job_id = int(cur.lastrowid)
            conn.execute("COMMIT;")
            return job_id
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def set_download_job_message_id(self, job_id: int, message_id: int) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                "UPDATE download_jobs SET message_id = ? WHERE id = ?;",
                (int(message_id), int(job_id)),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def claim_next_download_job(self) -> dict[str, object] | None:
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                """
                SELECT id, kind, url, dest, status, created_at, updated_at, message_id, result
                FROM download_jobs
                WHERE status = 'queued'
                ORDER BY id ASC
                LIMIT 1;
                """
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK;")
                return None
            conn.execute(
                "UPDATE download_jobs SET status = 'running', updated_at = ? WHERE id = ?;",
                (now, int(row["id"])),
            )
            conn.execute("COMMIT;")
            item = dict(row)
            item["status"] = "running"
            item["updated_at"] = now
            return item
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def update_download_job(
        self,
        job_id: int,
        *,
        status: str | None = None,
        result: str | None = None,
    ) -> None:
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            if status is not None and result is not None:
                conn.execute(
                    "UPDATE download_jobs SET status = ?, result = ?, updated_at = ? WHERE id = ?;",
                    (status, result[:500], now, int(job_id)),
                )
            elif status is not None:
                conn.execute(
                    "UPDATE download_jobs SET status = ?, updated_at = ? WHERE id = ?;",
                    (status, now, int(job_id)),
                )
            elif result is not None:
                conn.execute(
                    "UPDATE download_jobs SET result = ?, updated_at = ? WHERE id = ?;",
                    (result[:500], now, int(job_id)),
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def cancel_download_job(self, job_id: int) -> bool:
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                """
                UPDATE download_jobs
                SET status = 'cancelled', updated_at = ?, result = 'cancelado pelo usuário'
                WHERE id = ? AND status IN ('queued', 'running');
                """,
                (now, int(job_id)),
            )
            conn.execute("COMMIT;")
            return int(cur.rowcount) > 0
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def get_download_job(self, job_id: int) -> dict[str, object] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT id, kind, url, dest, status, created_at, updated_at, message_id, result
                FROM download_jobs
                WHERE id = ?;
                """,
                (int(job_id),),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def list_download_jobs(self, limit: int = 5) -> list[dict[str, object]]:
        conn = self._connect()
        try:
            active = conn.execute(
                """
                SELECT id, kind, url, dest, status, created_at, updated_at, message_id, result
                FROM download_jobs
                WHERE status IN ('queued', 'running')
                ORDER BY id ASC;
                """
            ).fetchall()
            recent = conn.execute(
                """
                SELECT id, kind, url, dest, status, created_at, updated_at, message_id, result
                FROM download_jobs
                WHERE status NOT IN ('queued', 'running')
                ORDER BY id DESC
                LIMIT ?;
                """,
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in active] + [dict(r) for r in recent]
        finally:
            conn.close()

    def create_pending_action(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        ttl_seconds: int = 600,
    ) -> int:
        now = self._clock()
        expires_at = now + max(1, int(ttl_seconds))
        encoded = json.dumps(payload, ensure_ascii=False)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                """
                INSERT INTO pending_actions(kind, payload_json, status, created_at, expires_at)
                VALUES (?, ?, 'pending', ?, ?);
                """,
                (kind, encoded, now, expires_at),
            )
            action_id = int(cur.lastrowid)
            conn.execute("COMMIT;")
            return action_id
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def consume_pending_action(
        self,
        action_id: int,
        kind: str,
        *,
        new_status: str = "confirmed",
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically transition a pending action once. Returns (status, payload_or_none)."""
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                """
                SELECT id, kind, payload_json, status, expires_at
                FROM pending_actions
                WHERE id = ? AND kind = ?;
                """,
                (int(action_id), kind),
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK;")
                return ("not_found", None)
            cur_status = str(row["status"])
            if cur_status != "pending":
                conn.execute("ROLLBACK;")
                return (cur_status, None)
            if now > float(row["expires_at"]):
                conn.execute(
                    "UPDATE pending_actions SET status = 'expired' WHERE id = ?;",
                    (int(action_id),),
                )
                conn.execute("COMMIT;")
                return ("expired", None)
            conn.execute(
                "UPDATE pending_actions SET status = ? WHERE id = ?;",
                (new_status, int(action_id)),
            )
            conn.execute("COMMIT;")
            try:
                data = json.loads(str(row["payload_json"]))
            except (ValueError, TypeError):
                return ("invalid", None)
            if not isinstance(data, dict):
                return ("invalid", None)
            return ("ok", data)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    @staticmethod
    def _norm_int_id(raw: int | str) -> int:
        text = str(raw).strip()
        if text.startswith("-100"):
            text = text[4:]
        return int(text)

    def get_topic_downloaded_ids(self, chat_id: int | str, topic_id: int | str) -> set[int]:
        """Return set of already-downloaded message IDs for a (chat_id, topic_id) pair."""
        cid = self._norm_int_id(chat_id)
        tid = self._norm_int_id(topic_id)
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT msg_id
                FROM topic_downloaded_msgs
                WHERE chat_id = ? AND topic_id = ?;
                """,
                (cid, tid),
            ).fetchall()
            return {int(r["msg_id"]) for r in rows}
        finally:
            conn.close()

    def record_topic_downloaded_msgs(
        self,
        chat_id: int | str,
        topic_id: int | str,
        items: list[tuple[int, str]],
    ) -> int:
        """Record completed (msg_id, filename) entries for a (chat_id, topic_id) topic."""
        if not items:
            return 0
        cid = self._norm_int_id(chat_id)
        tid = self._norm_int_id(topic_id)
        now = self._clock()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.executemany(
                """
                INSERT INTO topic_downloaded_msgs(chat_id, topic_id, msg_id, filename, downloaded_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, topic_id, msg_id) DO UPDATE SET
                    filename = excluded.filename,
                    downloaded_at = excluded.downloaded_at;
                """,
                [(cid, tid, int(mid), str(fname)[:300], now) for mid, fname in items],
            )
            conn.execute("COMMIT;")
            return len(items)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
