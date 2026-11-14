import asyncio

from relay_engine.application.diagnostics import NullDiagnostics
from relay_engine.application.runtime_support import RuntimeSettings
from relay_engine.application.runtime_tasks import RuntimeTasks
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.domain.diagnostics import DiagnosticMeasurements, MaintenanceDetail
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_maintenance import open_maintenance_repository


async def maintain(
    settings: SqliteSettings, stopped: asyncio.Event, *, retention_days: int,
    timing: RuntimeSettings, tasks: RuntimeTasks,
    diagnostics: DiagnosticObserver | None = None,
) -> None:
    if stopped.is_set():
        return
    observer = NullDiagnostics() if diagnostics is None else diagnostics
    async with open_maintenance_repository(settings) as repository:
        completed = False
        try:
            while not stopped.is_set():
                await timing.wait(stopped, timing.retention_seconds)
                if stopped.is_set():
                    break
                cutoff = max(0, timing.clock() - retention_days * 86_400_000)
                for _ in range(10):
                    if stopped.is_set():
                        break
                    started = None
                    if observer.enabled:
                        started = timing.monotonic()
                        observer.emit(MaintenanceDetail(
                            "retention", "started",
                            measurements=DiagnosticMeasurements(item_count=100),
                        ))
                    removed = await repository.retain(cutoff, limit=100)
                    if observer.enabled and started is not None:
                        observer.emit(MaintenanceDetail(
                            "retention", measurements=DiagnosticMeasurements(
                                item_count=removed,
                                duration_ms=max(0, int((timing.monotonic() - started) * 1000)),
                            ),
                        ))
                    if removed < 100:
                        break
            completed = True
        finally:
            tasks.capture(completed)
