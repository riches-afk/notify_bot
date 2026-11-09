import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from relay_engine.domain.errors import ValueConstraintError

type TargetName = Literal["first", "second"]


@dataclass(frozen=True, slots=True)
class ReceiptCounts:
    attempts: int
    deliveries: int
    receipts: int


@dataclass(frozen=True, slots=True)
class ReceiptRow:
    receipt: str
    target: str
    attempts: int


class ReceiptLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._changed = threading.Condition()
        self._connection = sqlite3.connect(path, check_same_thread=False)
        self._connection.execute("PRAGMA cache_size=-512")
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute(
            "CREATE TABLE receipts (receipt TEXT NOT NULL, target TEXT NOT NULL, "
            "attempts INTEGER NOT NULL, PRIMARY KEY (receipt, target)) WITHOUT ROWID",
        )
        self._connection.commit()

    def record(self, receipt: str, target: TargetName) -> None:
        with self._changed, self._connection:
            self._connection.execute(
                "INSERT INTO receipts VALUES (?, ?, 1) "
                "ON CONFLICT(receipt, target) DO UPDATE SET attempts=attempts+1",
                (receipt, target),
            )
        with self._changed:
            self._changed.notify_all()

    def counts(self, target: TargetName | None = None) -> ReceiptCounts:
        where = "" if target is None else " WHERE target=?"
        parameters = () if target is None else (target,)
        with self._changed, closing(self._connection.execute(
            "SELECT COALESCE(SUM(attempts), 0), COUNT(*), COUNT(DISTINCT receipt) "
            f"FROM receipts{where}", parameters,
        )) as cursor:
            row = cursor.fetchone()
            return ReceiptCounts(int(row[0]), int(row[1]), int(row[2]))

    def attempts(self, receipt: str, target: TargetName) -> int:
        with self._changed, closing(self._connection.execute(
            "SELECT attempts FROM receipts WHERE receipt=? AND target=?", (receipt, target),
        )) as cursor:
            row = cursor.fetchone()
            return 0 if row is None else int(row[0])

    def rows(self, *, limit: int = 100) -> tuple[ReceiptRow, ...]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueConstraintError("receipt query limit must be an integer in 1..1000")
        with self._changed, closing(self._connection.execute(
            "SELECT receipt, target, attempts FROM receipts ORDER BY receipt, target LIMIT ?",
            (limit,),
        )) as cursor:
            return tuple(ReceiptRow(str(row[0]), str(row[1]), int(row[2])) for row in cursor)

    def wait_for_attempts(self, minimum: int, *, timeout_seconds: float = 5) -> bool:
        with self._changed:
            return self._changed.wait_for(
                lambda: self.counts().attempts >= minimum, timeout=timeout_seconds,
            )

    def close(self) -> None:
        with self._changed:
            self._connection.close()


@contextmanager
def receipt_ledger() -> Iterator[ReceiptLedger]:
    with (
        TemporaryDirectory(prefix="phase7-receipts-") as directory,
        closing(ReceiptLedger(Path(directory) / "receipts.sqlite3")) as ledger,
    ):
        yield ledger
