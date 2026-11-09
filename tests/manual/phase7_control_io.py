import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Final

from pydantic import TypeAdapter

from relay_engine.domain.models import JsonValue
from tests.manual.cli_process import PythonChild

type SqlValue = str | int | None
type SqlRows = tuple[tuple[SqlValue, ...], ...]

SQL_ROWS: Final = TypeAdapter(SqlRows)
JSON_RECORD: Final = TypeAdapter(dict[str, JsonValue])
HEADER_CANARY: Final = "control-private-header-87ac72"
BODY_CANARY: Final = "control-private-body-16e81b"
PATH_CANARY: Final = "control-private-destination-793df0"


@dataclass(frozen=True, slots=True)
class ControlReport:
    scenario: str
    events: int
    succeeded: int
    distinct_receipts: int
    first_attempts: int
    second_attempts: int
    exit_codes: tuple[int, ...]
    signals_sent: int
    intentional_kills: int = 0


@dataclass(frozen=True, slots=True)
class CommandResult:
    returncode: int
    stdout: bytes
    stderr: bytes


def rows(database: Path, query: str, parameters: tuple[SqlValue, ...] = ()) -> SqlRows:
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        return SQL_ROWS.validate_python(connection.execute(query, parameters).fetchall())


def scan_private_output(child: PythonChild, canaries: tuple[str, ...]) -> None:
    forbidden = tuple(value.encode() for value in canaries)
    overlap = max(map(len, forbidden)) - 1
    for path in (child.stdout_path, child.stderr_path):
        with path.open("rb") as stream:
            previous = b""
            while chunk := stream.read(4096):
                combined = previous + chunk
                assert not any(value in combined for value in forbidden), "private CLI output"
                previous = combined[-overlap:]


def log_records(child: PythonChild) -> Iterator[dict[str, JsonValue]]:
    with child.stderr_path.open("rb") as stream:
        for line in stream:
            if line.endswith(b"\n"):
                yield JSON_RECORD.validate_json(line)


async def wait_condition(child: PythonChild, condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not condition():
            child.ensure_running()
            try:
                async with asyncio.timeout(0.05):
                    await child.wait()
            except TimeoutError:
                continue
            child.ensure_running()


async def wait_gate(event: Event) -> None:
    assert await asyncio.to_thread(event.wait, 5), "physical response gate not reached"


def identities(database: Path) -> SqlRows:
    return rows(database, "SELECT e.id, e.source_id, e.external_id, d.id, d.target_id "
                "FROM incoming_events e JOIN deliveries d ON d.event_id=e.id "
                "ORDER BY e.source_id, e.external_id, d.target_id")


def checkpoints(database: Path) -> SqlRows:
    return rows(database, "SELECT source_id, checkpoint_json FROM source_state ORDER BY source_id")


def assert_checkpoints(database: Path) -> None:
    assert checkpoints(database) == (("feed", '"1"'),), "HTTP cursor or generic WS checkpoint"


def succeeded(database: Path, count: int) -> bool:
    return rows(database, "SELECT COUNT(*) FROM deliveries WHERE status='succeeded'") == ((count,),)
