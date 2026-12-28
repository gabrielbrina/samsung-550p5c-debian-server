"""Oráculo de papel: store Telegram photo references and reveal predictions once."""

from __future__ import annotations

from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Callable, Iterable, Iterator
import unicodedata


@dataclass(frozen=True)
class OraclePrediction:
    id: int
    book_title: str
    file_id: str
    note: str
    created_at: float
    unsealed_at: float | None = None

    def age_days(self, now: float | None = None) -> int:
        """Count full days sealed, stopping at the first reveal."""
        end = self.unsealed_at
        if end is None:
            end = time.time() if now is None else now
        return max(0, int((end - self.created_at) // 86_400))


@dataclass(frozen=True)
class UnsealResult:
    id: int
    book_title: str
    file_id: str
    note: str
    created_at: float
    unsealed_at: float
    age_days: int
    already_unsealed: bool
    text: str
    reply_markup: dict[str, list[list[dict[str, str]]]]


def build_unseal_markup(pred_id: int) -> dict[str, list[list[dict[str, str]]]]:
    button = {
        "text": "🔓 Terminei / Revelar",
        "callback_data": f"oracle:unseal:{pred_id}",
    }
    return {"inline_keyboard": [[button]]}


def format_age_ptbr(age_days: int) -> str:
    if age_days <= 0:
        return "hoje"
    return "1 dia" if age_days == 1 else f"{age_days} dias"


def _sealed_line(prediction: OraclePrediction, now: float) -> str:
    days = prediction.age_days(now)
    when = "hoje" if days == 0 else f"há {format_age_ptbr(days)}"
    return f"#{prediction.id} · {prediction.book_title} · selada {when}"


def format_sealed_text(prediction: OraclePrediction, now: float | None = None) -> str:
    line = _sealed_line(prediction, time.time() if now is None else now)
    return f"🔒 Oráculo de papel\n{line}\nRevele a previsão quando terminar o livro."


def format_sealed_list(predictions: list[OraclePrediction], now: float | None = None) -> str:
    if not predictions:
        return "Nenhuma previsão selada por enquanto."
    if now is None:
        now = time.time()
    lines = [_sealed_line(prediction, now) for prediction in predictions]
    return "🔒 Previsões seladas\n" + "\n".join(lines)


def format_unsealed_text(
    book_title: str, age_days: int, note: str = "", already_unsealed: bool = False
) -> str:
    if already_unsealed:
        when = "no mesmo dia" if age_days <= 0 else f"após {format_age_ptbr(age_days)}"
        message = f"Previsão já revelada {when}."
    else:
        when = "hoje" if age_days <= 0 else f"após {format_age_ptbr(age_days)}"
        message = f"Previsão revelada {when}."
    text = f"🔓 Oráculo de papel · {book_title}\n{message}"
    return f"{text}\n\n{note}" if note else text


class OracleStore:
    def __init__(self, db_path: Path | str, *, clock: Callable[[], float] = time.time) -> None:
        self.db_path = Path(db_path)
        self._clock = clock
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with suppress(OSError):
            self.db_path.parent.chmod(0o700)
        self._init_db()
        with suppress(OSError):
            self.db_path.chmod(0o600)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn

    def _init_db(self) -> None:
        with self._write() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS oracle_predictions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    book_title TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    unsealed_at REAL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_oracle_predictions_sealed "
                "ON oracle_predictions(unsealed_at, created_at, id);"
            )

    def seal_prediction(self, book_title: str, file_id: str, note: str = "") -> OraclePrediction:
        book_title, file_id, note = book_title.strip(), file_id.strip(), note.strip()
        if not 1 <= len(book_title) <= 256:
            raise ValueError("book_title must contain 1 to 256 characters")
        if not 1 <= len(file_id) <= 512:
            raise ValueError("file_id must contain 1 to 512 characters")
        if len(note) > 600:
            raise ValueError("note must contain at most 600 characters")

        with self._write() as conn:
            now = self._clock()
            cursor = conn.execute(
                "INSERT INTO oracle_predictions(book_title, file_id, note, created_at) "
                "VALUES (?, ?, ?, ?);",
                (book_title, file_id, note, now),
            )
            return OraclePrediction(cursor.lastrowid, book_title, file_id, note, now)

    @staticmethod
    def _lookup(conn: sqlite3.Connection, pred_id: int) -> OraclePrediction | None:
        row = conn.execute(
            "SELECT id, book_title, file_id, note, created_at, unsealed_at "
            "FROM oracle_predictions WHERE id = ?;",
            (pred_id,),
        ).fetchone()
        return OraclePrediction(**row) if row is not None else None

    def get_prediction(self, pred_id: int) -> OraclePrediction | None:
        with closing(self._connect()) as conn:
            return self._lookup(conn, pred_id)

    def list_sealed(self, limit: int = 100) -> list[OraclePrediction]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, book_title, file_id, note, created_at, unsealed_at
                FROM oracle_predictions WHERE unsealed_at IS NULL
                ORDER BY created_at ASC, id ASC LIMIT ?;
                """,
                (max(0, limit),),
            )
            return [OraclePrediction(**row) for row in rows]

    def unseal_prediction(self, pred_id: int) -> UnsealResult:
        if type(pred_id) is not int or not 0 < pred_id <= 2**63 - 1:
            raise ValueError("pred_id must be a positive SQLite row ID")

        with self._write() as conn:
            prediction = self._lookup(conn, pred_id)
            if prediction is None:
                raise LookupError(f"Prediction {pred_id} not found")
            unsealed_at = prediction.unsealed_at
            already_unsealed = unsealed_at is not None
            if unsealed_at is None:
                unsealed_at = self._clock()
                conn.execute(
                    "UPDATE oracle_predictions SET unsealed_at = ? WHERE id = ?;",
                    (unsealed_at, pred_id),
                )

        days = prediction.age_days(unsealed_at)
        return UnsealResult(
            id=pred_id,
            book_title=prediction.book_title,
            file_id=prediction.file_id,
            note=prediction.note,
            created_at=prediction.created_at,
            unsealed_at=unsealed_at,
            age_days=days,
            already_unsealed=already_unsealed,
            text=format_unsealed_text(prediction.book_title, days, prediction.note, already_unsealed),
            reply_markup=build_unseal_markup(pred_id),
        )


def _db_path(db_path: Path | str | None) -> Path | str:
    if db_path is not None:
        return db_path
    return os.environ.get("ORACLE_DB_PATH") or os.environ.get("STATE_DB_PATH") or Path("oracle.db")


def seal_prediction(
    book_title: str,
    file_id: str,
    note: str = "",
    *,
    db_path: Path | str | None = None,
    clock: Callable[[], float] = time.time,
) -> OraclePrediction:
    return OracleStore(_db_path(db_path), clock=clock).seal_prediction(book_title, file_id, note)


def list_sealed(
    *,
    db_path: Path | str | None = None,
    limit: int = 100,
    clock: Callable[[], float] = time.time,
) -> list[OraclePrediction]:
    return OracleStore(_db_path(db_path), clock=clock).list_sealed(limit)


def unseal_prediction(
    pred_id: int,
    *,
    db_path: Path | str | None = None,
    clock: Callable[[], float] = time.time,
) -> UnsealResult:
    return OracleStore(_db_path(db_path), clock=clock).unseal_prediction(pred_id)


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[\W_]+", " ", plain).strip()


def is_book_finished(book_title: str, finished_titles: Iterable[str]) -> bool:
    query = _normalize(book_title)
    return bool(query) and any(_normalize(title) == query for title in finished_titles)


def is_book_finished_in_sqlite(
    book_title: str,
    db_path: Path | str,
    *,
    table: str = "books",
    title_column: str = "title",
    status_column: str = "status",
    finished_values: Iterable[str] = ("finished", "read", "completed", "concluido", "lido"),
) -> bool:
    for identifier in (table, title_column, status_column):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", identifier):
            raise ValueError(f"Invalid SQLite identifier: {identifier!r}")

    statuses = {_normalize(value) for value in finished_values}
    uri = Path(db_path).absolute().as_uri() + "?mode=ro"
    sql = f'SELECT b."{title_column}", b."{status_column}" FROM "{table}" AS b;'
    try:
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as conn:
            titles = (
                title for title, status in conn.execute(sql)
                if isinstance(title, str) and isinstance(status, str) and _normalize(status) in statuses
            )
            return is_book_finished(book_title, titles)
    except sqlite3.OperationalError:
        return False
