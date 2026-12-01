import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, TextIO

from relay_engine.domain.diagnostics import MAX_DIAGNOSTIC_COUNT, DiagnosticRecord
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.llm_debug import LlmDebugRecord
from relay_engine.domain.runtime_status import RuntimePhase
from relay_engine.infrastructure.json_diagnostics import diagnostic_line
from relay_engine.infrastructure.json_log_file import open_log_file
from relay_engine.infrastructure.json_log_format import (
    LogLevel,
    Report,
    metrics_line,
    phase_line,
    report_line,
    validate_metrics,
)

_LEVELS: Final[dict[LogLevel, int]] = {
    "DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARNING": logging.WARNING,
    "ERROR": logging.ERROR, "CRITICAL": logging.CRITICAL,
}
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


async def _drain[T](operation: Awaitable[T]) -> T:
    task = asyncio.ensure_future(operation)
    collector = asyncio.gather(task, return_exceptions=True)
    cancelled: asyncio.CancelledError | None = None
    while not collector.done():
        try:
            await asyncio.shield(collector)
        except asyncio.CancelledError as interruption:
            if cancelled is None:
                cancelled = interruption
    result = task.result()
    if cancelled is not None:
        raise cancelled
    return result


class _StreamHandler(logging.Handler):
    def __init__(self, stream: TextIO, *, owned: bool = False) -> None:
        super().__init__()
        self.stream: TextIO | None = stream
        self.owned = owned
        self.failures = 0
        self.setFormatter(logging.Formatter("%(message)s"))

    def _attempt(self, operation: Callable[[], int | None]) -> None:
        try:
            operation()
        except OSError:
            self.failures += 1
        except ValueError:
            if self.stream is None or not self.stream.closed:
                raise
            self.failures += 1

    def emit(self, record: logging.LogRecord) -> None:
        stream = self.stream
        assert stream is not None
        message = self.format(record) + "\n"
        self._attempt(lambda: stream.write(message))

    def flush(self) -> None:
        if self.stream is not None:
            self._attempt(self.stream.flush)

    def close(self) -> None:
        try:
            if self.owned and self.stream is not None:
                self._attempt(self.stream.close)
        finally:
            self.stream = None
            super().close()


class JsonLogWriter:
    """Serialize reports and diagnostics; own no record queue or caller stream lifecycle."""

    def __init__(self, level: LogLevel, stream: TextIO | None) -> None:
        self._logger = logging.Logger("relay.json.owned", _LEVELS[level])
        self._logger.propagate = False
        self._handlers: list[_StreamHandler] = []
        if stream is not None:
            handler = _StreamHandler(stream)
            self._handlers.append(handler)
            self._logger.addHandler(handler)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relay-json-log")
        self._lock = asyncio.Lock()
        self._closed = False
        self._diagnostics_dropped = 0

    @property
    def failures(self) -> int:
        return sum(handler.failures for handler in self._handlers)

    @property
    def diagnostics_dropped(self) -> int:
        return self._diagnostics_dropped

    async def _open_file(self, path: str, database: Path | None) -> None:
        def acquire() -> None:
            handler = _StreamHandler(open_log_file(path, database), owned=True)
            self._handlers.append(handler)
            self._logger.addHandler(handler)

        await _drain(asyncio.get_running_loop().run_in_executor(self._executor, acquire))

    async def publish(
        self, records: tuple[Report, ...], *, timestamp_ms: int,
        metrics: tuple[tuple[str, int], ...] = (), phase: RuntimePhase | None = None,
    ) -> None:
        """Write at most 4096 reports and fixed aggregate counts, draining before cancellation."""
        if len(records) > 4096:
            raise ValueConstraintError("JSON log batch exceeds 4096 records")
        if type(timestamp_ms) is not int or not 0 <= timestamp_ms <= 253402300799999:
            raise ValueConstraintError("JSON log timestamp is outside supported UTC bounds")
        validate_metrics(metrics)
        timestamp = (_EPOCH + timedelta(milliseconds=timestamp_ms)).isoformat(
            timespec="milliseconds",
        ).replace("+00:00", "Z")
        def write() -> None:
            for report in records:
                self._emit(report_line(report, timestamp))
            if metrics:
                self._emit(metrics_line(metrics, timestamp))
            if phase is not None:
                self._emit(phase_line(phase, timestamp))
            for handler in self._handlers:
                handler.flush()

        async with self._lock:
            if self._closed:
                raise ValueConstraintError("JSON log writer is closed")
            await _drain(asyncio.get_running_loop().run_in_executor(self._executor, write))

    async def publish_diagnostics(self, records: tuple[DiagnosticRecord, ...]) -> None:
        """Write separate bounded DEBUG batches on the same owned executor and level threshold."""
        if self._logger.level > logging.DEBUG:
            return
        if len(records) > 1024:
            raise ValueConstraintError("JSON diagnostic batch exceeds 1024 records")

        def write() -> None:
            for record in records:
                try:
                    line = diagnostic_line(record)
                except ValueConstraintError:
                    self._diagnostics_dropped = min(
                        MAX_DIAGNOSTIC_COUNT, self._diagnostics_dropped + 1,
                    )
                    continue
                self._emit((logging.DEBUG, line))
            for handler in self._handlers:
                handler.flush()

        async with self._lock:
            if self._closed:
                raise ValueConstraintError("JSON log writer is closed")
            await _drain(asyncio.get_running_loop().run_in_executor(self._executor, write))

    async def publish_llm_debug(self, record: LlmDebugRecord) -> None:
        """Drain an explicitly enabled, already redacted full record regardless of engine level."""
        def write() -> None:
            self._logger.handle(logging.LogRecord(
                self._logger.name, logging.DEBUG, "", 0, record.model_dump_json(), (), None,
            ))
            for handler in self._handlers:
                handler.flush()

        async with self._lock:
            if self._closed:
                raise ValueConstraintError("JSON log writer is closed")
            await _drain(asyncio.get_running_loop().run_in_executor(self._executor, write))

    def _emit(self, line: tuple[int, str]) -> None:
        level, message = line
        if level >= self._logger.level:
            self._logger.handle(logging.LogRecord(
                self._logger.name, level, "", 0, message, (), None,
            ))

    async def _close(self) -> None:
        self._closed = True
        try:
            async with self._lock:
                def release() -> None:
                    with ExitStack() as stack:
                        for handler in self._handlers:
                            self._logger.removeHandler(handler)
                            stack.callback(handler.close)
                        for handler in self._handlers:
                            handler.flush()

                await asyncio.get_running_loop().run_in_executor(self._executor, release)
        finally:
            await asyncio.to_thread(self._executor.shutdown, wait=True)


@asynccontextmanager
async def open_json_logger(
    level: LogLevel, *, stream: TextIO | None = None,
    log_file: str | None = None, database: Path | None = None,
) -> AsyncIterator[JsonLogWriter]:
    """Write JSON to one sink: the configured file or caller stream/stderr; drain on exit."""
    if log_file is not None:
        writer = JsonLogWriter(level, None)
    else:
        writer = JsonLogWriter(level, sys.stderr if stream is None else stream)
    try:
        if log_file is not None:
            await writer._open_file(log_file, database)
        yield writer
    finally:
        await _drain(writer._close())
