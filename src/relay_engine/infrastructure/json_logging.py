import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Final, TextIO

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import RuntimePhase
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
    cancelled = False
    while not collector.done():
        try:
            await asyncio.shield(collector)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


class _StreamHandler(logging.Handler):
    def __init__(self, stream: TextIO) -> None:
        super().__init__()
        self.stream: TextIO | None = stream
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
        self.stream = None
        super().close()


class JsonLogWriter:
    """Serialize bounded diagnostic batches; own no record queue or caller stream lifecycle."""

    def __init__(self, level: LogLevel, stream: TextIO) -> None:
        self._logger = logging.Logger("relay.json.owned", _LEVELS[level])
        self._logger.propagate = False
        self._handler = _StreamHandler(stream)
        self._logger.addHandler(self._handler)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relay-json-log")
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    def failures(self) -> int:
        return self._handler.failures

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
            self._handler.flush()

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
                    try:
                        self._handler.flush()
                    finally:
                        self._logger.removeHandler(self._handler)
                        self._handler.close()

                await asyncio.get_running_loop().run_in_executor(self._executor, release)
        finally:
            await asyncio.to_thread(self._executor.shutdown, wait=True)


@asynccontextmanager
async def open_json_logger(
    level: LogLevel, *, stream: TextIO | None = None,
) -> AsyncIterator[JsonLogWriter]:
    """Own an isolated stderr writer; context exit physically drains and releases its handler."""
    writer = JsonLogWriter(level, sys.stderr if stream is None else stream)
    try:
        yield writer
    finally:
        await _drain(writer._close())
