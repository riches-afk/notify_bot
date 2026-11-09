import json
import sqlite3
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
from typing import Final

from pydantic import TypeAdapter

from tests.manual.phase7_acceptance_models import (
    AcceptanceFailure,
    DurableCounts,
    FailureCode,
    Reconciliation,
)

_EVENT: Final = TypeAdapter(tuple[str, str, str, str, str, str])
_DELIVERY: Final = TypeAdapter(tuple[str, str, str, str, str, str])
_RECEIPT: Final = TypeAdapter(tuple[str, str, int])
_INTEGER: Final = TypeAdapter(int)


@contextmanager
def readonly(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA cache_size=-512")
        connection.execute("BEGIN")
        yield connection


def _count(connection: sqlite3.Connection, query: str) -> int:
    with closing(connection.execute(query)) as cursor:
        return _INTEGER.validate_python(cursor.fetchone()[0], strict=True)


def durable_counts(database: Path) -> DurableCounts | None:
    if not database.exists():
        return None
    with readonly(database) as connection:
        if _count(connection, "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND "
                  "name IN ('incoming_events','deliveries','delivery_attempts',"
                  "'dead_letters')") != 4:
            return None
        return DurableCounts(
            events=_count(connection, "SELECT COUNT(*) FROM incoming_events"),
            routed=_count(connection, "SELECT COUNT(*) FROM incoming_events WHERE status='routed'"),
            deliveries=_count(connection, "SELECT COUNT(*) FROM deliveries"),
            succeeded=_count(connection, "SELECT COUNT(*) FROM deliveries "
                             "WHERE status='succeeded'"),
            backlog=_count(connection, "SELECT (SELECT COUNT(*) FROM incoming_events "
                           "WHERE status='pending') + (SELECT COUNT(*) FROM deliveries "
                           "WHERE status IN ('pending','retry','sending'))"),
            attempts=_count(connection, "SELECT COUNT(*) FROM delivery_attempts"),
            unsettled_or_failed=_count(connection, "SELECT COUNT(*) FROM delivery_attempts "
                                      "WHERE outcome!='success' OR finished_at_ms IS NULL"),
            dlq=_count(connection, "SELECT COUNT(*) FROM dead_letters"),
        )


def _expected_events(per_source: int) -> Iterator[tuple[str, str, str, str, str, str]]:
    for source, kind in (("feed", "http"), ("stream", "ws")):
        for index in range(per_source):
            receipt = f"{kind}-{index:05d}"
            yield source, receipt, receipt, source, receipt, receipt


def _expected_deliveries(per_source: int) -> Iterator[tuple[str, str, str, str, str, str]]:
    for source, kind in (("feed", "http"), ("stream", "ws")):
        for index in range(per_source):
            receipt = f"{kind}-{index:05d}"
            for target in ("first", "second"):
                yield source, receipt, target, receipt, "receipts", "notices"


def _digest_pairs(
    actual: Generator[tuple[str, str], None, None],
    expected: Iterator[tuple[str, str]], code: FailureCode,
) -> str:
    digest = sha256()
    with closing(actual) as values:
        for observed, wanted in zip_longest(values, expected):
            if observed != wanted or observed is None:
                raise AcceptanceFailure(code)
            digest.update(json.dumps(observed, separators=(",", ":")).encode() + b"\n")
    return digest.hexdigest()


def _event_pairs(
    connection: sqlite3.Connection, per_source: int,
) -> Generator[tuple[str, str], None, None]:
    with closing(connection.execute(
        "SELECT source_id,external_id,dedup_key,json_extract(payload_json,'$.source_id'),"
        "json_extract(payload_json,'$.dedup_key'),"
        "json_extract(payload_json,'$.content.value.receipt') FROM incoming_events "
        "ORDER BY source_id,external_id",
    )) as cursor:
        rows = (_EVENT.validate_python(row, strict=True) for row in cursor)
        for actual, expected in zip_longest(rows, _expected_events(per_source)):
            if actual != expected or actual is None:
                raise AcceptanceFailure("event_identity")
            yield actual[0], actual[1]


def _delivery_pairs(
    connection: sqlite3.Connection, per_source: int,
) -> Generator[tuple[str, str], None, None]:
    with closing(connection.execute(
        "SELECT e.source_id,e.external_id,d.target_id,json_extract(d.content_json,'$.text'),"
        "d.route_id,d.client_id FROM deliveries d JOIN incoming_events e ON e.id=d.event_id "
        "ORDER BY e.source_id,e.external_id,d.target_id",
    )) as cursor:
        rows = (_DELIVERY.validate_python(row, strict=True) for row in cursor)
        for actual, expected in zip_longest(rows, _expected_deliveries(per_source)):
            if actual != expected or actual is None:
                raise AcceptanceFailure("delivery_identity")
            yield actual[1], actual[2]


def _receipt_pairs(connection: sqlite3.Connection) -> Generator[tuple[str, str], None, None]:
    with closing(connection.execute(
        "SELECT receipt,target,attempts FROM receipts ORDER BY receipt,target",
    )) as cursor:
        for row in cursor:
            receipt, target, attempts = _RECEIPT.validate_python(row, strict=True)
            if attempts != 1:
                raise AcceptanceFailure("receipt_identity")
            yield receipt, target


def reconcile(database: Path, receipts: Path, per_source: int) -> Reconciliation:
    counts = durable_counts(database)
    if counts is None or not counts.drained(per_source):
        raise AcceptanceFailure("durable_counts")
    with readonly(database) as connection, readonly(receipts) as ledger:
        event_digest = _digest_pairs(
            _event_pairs(connection, per_source),
            ((source, receipt) for source, receipt, *_ in _expected_events(per_source)),
            "event_identity",
        )
        delivery_digest = _digest_pairs(
            _delivery_pairs(connection, per_source),
            ((receipt, target) for _, receipt, target, *_ in _expected_deliveries(per_source)),
            "delivery_identity",
        )
        receipt_digest = _digest_pairs(
            _receipt_pairs(ledger),
            ((receipt, target) for _, receipt, target, *_ in _expected_deliveries(per_source)),
            "receipt_identity",
        )
        wire_attempts = _count(ledger, "SELECT COALESCE(SUM(attempts),0) FROM receipts")
        distinct = _count(ledger, "SELECT COUNT(*) FROM receipts")
        unique = _count(ledger, "SELECT COUNT(DISTINCT receipt) FROM receipts")
    return Reconciliation(
        events=counts.events, deliveries=counts.succeeded, durable_attempts=counts.attempts,
        receipts=unique, distinct_receipt_deliveries=distinct, wire_attempts=wire_attempts,
        backlog=counts.backlog, dlq=counts.dlq, event_digest=event_digest,
        delivery_digest=delivery_digest, receipt_digest=receipt_digest,
    )
