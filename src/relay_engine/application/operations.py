from dataclasses import dataclass
from pathlib import Path
from time import CLOCK_BOOTTIME, clock_gettime_ns, time_ns
from typing import Final, Literal

from relay_engine.domain.operations import QueueItem, StatusReport
from relay_engine.infrastructure.dlq_config import dlq_storage_settings, read_dlq_configuration
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner, read_runtime_snapshot
from relay_engine.infrastructure.sqlite_backup import backup_database
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_maintenance import migrate_database
from relay_engine.infrastructure.sqlite_operations import open_operations_reader

FRESHNESS_BUDGET_NS: Final = 15_000_000_000


@dataclass(frozen=True, slots=True)
class DatabaseStatusObservation:
    report: StatusReport
    age_ns: int | None


def read_operation_settings(config_path: Path) -> SqliteSettings:
    return dlq_storage_settings(read_dlq_configuration(config_path))


async def read_status(config_path: Path) -> StatusReport:
    settings = read_operation_settings(config_path)
    return await read_database_status(settings.database, busy_timeout_ms=settings.busy_timeout_ms)


async def read_database_status(database: Path, *, busy_timeout_ms: int = 5000) -> StatusReport:
    return (await observe_database_status(database, busy_timeout_ms=busy_timeout_ms)).report


async def observe_database_status(
    database: Path, *, busy_timeout_ms: int = 5000,
) -> DatabaseStatusObservation:
    settings = SqliteSettings(database, busy_timeout_ms=busy_timeout_ms)
    async with open_operations_reader(settings) as reader:
        sample = await reader.sample(time_ns() // 1_000_000)
        await reader.probe()
        runtime = await read_runtime_snapshot(settings.database)
        age = None
        if runtime is not None and runtime.phase == "running":
            age = clock_gettime_ns(CLOCK_BOOTTIME) - runtime.sampled_boottime_ns
        healthy = age is not None and 0 <= age <= FRESHNESS_BUDGET_NS
    return DatabaseStatusObservation(StatusReport(sample, runtime, healthy), age)


async def read_queue(
    config_path: Path, *, limit: int = 50,
    status: Literal["pending", "sending", "retry"] | None = None,
) -> tuple[QueueItem, ...]:
    settings = read_operation_settings(config_path)
    async with open_operations_reader(settings) as reader:
        return await reader.list_queue(limit=limit, status=status)


async def initialize_database(config_path: Path) -> None:
    settings = read_operation_settings(config_path)
    async with open_runtime_owner(settings.database):
        await migrate_database(settings)


async def make_backup(config_path: Path, *, destination: Path) -> None:
    settings = read_operation_settings(config_path)
    await backup_database(settings, destination=destination)
