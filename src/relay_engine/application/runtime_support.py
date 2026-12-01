from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.llm_debug import LlmDebugSink
from relay_engine.contracts.observability import OutcomeObserver
from relay_engine.contracts.polling import PollingReporter
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.streaming import StreamReporter
from relay_engine.domain.matrix_trust import RequiredMatrixRoom

if TYPE_CHECKING:
    from relay_engine.application.polling_session import PollingSession
    from relay_engine.infrastructure.config import ParsedConfiguration
    from relay_engine.infrastructure.sqlite_connection import SqliteSettings


class SessionFactory(Protocol):
    def __call__(
        self, settings: SqliteSettings, *, parsed: ParsedConfiguration,
        secrets: SecretProvider, reporter: PollingReporter, stream_reporter: StreamReporter,
        outcomes: OutcomeObserver,
    ) -> AbstractAsyncContextManager[PollingSession]: ...


def streaming_session(
    settings: SqliteSettings, *, parsed: ParsedConfiguration,
    secrets: SecretProvider, reporter: PollingReporter, stream_reporter: StreamReporter,
    outcomes: OutcomeObserver, diagnostics: DiagnosticObserver | None = None,
    required_matrix_room: RequiredMatrixRoom | None = None,
    llm_config_path: Path | None = None,
    llm_environment: Mapping[str, str] | None = None,
    llm_debug_sink: LlmDebugSink | None = None,
) -> AbstractAsyncContextManager[PollingSession]:
    from relay_engine.application.streaming import open_streaming

    if required_matrix_room is not None:
        return open_streaming(
            settings, parsed=parsed, secrets=secrets, reporter=reporter,
            stream_reporter=stream_reporter, outcomes=outcomes, diagnostics=diagnostics,
            required_matrix_room=required_matrix_room,
            llm_config_path=llm_config_path, llm_environment=llm_environment,
            llm_debug_sink=llm_debug_sink,
        )
    return open_streaming(
        settings, parsed=parsed, secrets=secrets, reporter=reporter,
        stream_reporter=stream_reporter, outcomes=outcomes, diagnostics=diagnostics,
        llm_config_path=llm_config_path, llm_environment=llm_environment,
        llm_debug_sink=llm_debug_sink,
    )


def bind_streaming_session(
    diagnostics: DiagnosticObserver, *, required_matrix_room: RequiredMatrixRoom | None = None,
    llm_config_path: Path | None = None, llm_environment: Mapping[str, str] | None = None,
    llm_debug_sink: LlmDebugSink | None = None,
) -> SessionFactory:
    """Bind built-in observations without adding keywords to the injected factory contract."""
    if required_matrix_room is None:
        return partial(streaming_session, diagnostics=diagnostics,
                       llm_config_path=llm_config_path, llm_environment=llm_environment,
                       llm_debug_sink=llm_debug_sink)
    return partial(streaming_session, diagnostics=diagnostics,
                   required_matrix_room=required_matrix_room,
                   llm_config_path=llm_config_path, llm_environment=llm_environment,
                   llm_debug_sink=llm_debug_sink)


def utc_ms() -> int:
    return time.time_ns() // 1_000_000


def boottime_ns() -> int:
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


async def wait_interval(wake: asyncio.Event, seconds: float) -> None:
    deadline = asyncio.timeout(seconds)
    try:
        async with deadline:
            await wake.wait()
    except TimeoutError:
        if not deadline.expired():
            raise


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    heartbeat_seconds: float = 5
    metrics_seconds: float = 60
    retention_seconds: float = 3600
    clock: Callable[[], int] = utc_ms
    boottime: Callable[[], int] = boottime_ns
    monotonic: Callable[[], float] = time.monotonic
    wait: Callable[[asyncio.Event, float], Awaitable[None]] = wait_interval
