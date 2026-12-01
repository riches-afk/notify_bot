from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from relay_engine.application.config_check import check_configuration
from relay_engine.application.network_runtime import preflight_network
from relay_engine.application.polling_tasks import collect
from relay_engine.application.runtime_hooks import ManagedPublisher, ManagedRuntimeHooks
from relay_engine.application.runtime_support import (
    RuntimeSettings,
    bind_streaming_session,
    streaming_session,
)
from relay_engine.application.runtime_support import SessionFactory as SessionFactory
from relay_engine.application.runtime_tasks import RuntimeTasks
from relay_engine.contracts.llm_debug import LlmDebugSink
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.matrix_trust import RequiredMatrixRoom

if TYPE_CHECKING:
    from relay_engine.application.runtime_services import RuntimeServices


class Runtime:
    def __init__(
        self, config_path: Path, *, session_factory: SessionFactory | None = None,
        matrix_credentials: Path | None = None,
        managed: ManagedRuntimeHooks | None = None,
    ) -> None:
        self._config_path = config_path
        self._matrix_credentials = matrix_credentials
        self._managed = managed
        self._factory = streaming_session if session_factory is None else session_factory
        self._supplied_factory = session_factory is not None
        self._stopped = asyncio.Event()
        self._stop_requested = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._invoked = False
        self._operation: asyncio.Task[None] | None = None
        self._services: RuntimeServices | None = None
        self._tasks = RuntimeTasks(self.stop)
        self._settings = RuntimeSettings()

    def stop(self) -> None:
        self._stop_requested = True
        self._stopped.set()
        if self._services is not None:
            self._services.stop()

    def _signal_stop(self) -> None:
        self._stop_requested = True
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self.stop)

    async def run(self) -> None:
        if self._invoked:
            raise ValueConstraintError("runtime cannot overlap or restart")
        self._invoked = True
        self._loop = asyncio.get_running_loop()
        if self._stop_requested:
            self.stop()
        self._operation = asyncio.create_task(self._execute())
        cancellation = await collect(self._operation, on_cancel=self.stop)
        self._operation.result()
        if cancellation is not None:
            raise cancellation

    async def aclose(self) -> None:
        self.stop()
        if self._operation is not None:
            cancellation = await collect(self._operation, on_cancel=self.stop)
            self._operation.result()
            if cancellation is not None:
                raise cancellation

    async def _execute(self) -> None:
        if self._stop_requested:
            return
        environment: Mapping[str, str] = os.environ
        required_room: RequiredMatrixRoom | None = None
        if self._matrix_credentials is None:
            parsed = check_configuration(self._config_path)
        else:
            from relay_engine.application.matrix_credentials import matrix_credentials_context

            context = matrix_credentials_context(
                self._config_path, self._matrix_credentials,
            )
            environment = context.environment
            required_room = context.required_room
            parsed = check_configuration(self._config_path, environment=environment)
        if self._stop_requested:
            return
        from relay_engine.infrastructure.secrets import SecretResolver

        config = parsed.config
        secrets = SecretResolver(environment)
        proxy = preflight_network(config, secrets=secrets)
        if proxy is not None and self._supplied_factory:
            raise ConfigurationError(
                "network.proxy", "supplied session factory cannot enforce global proxy",
            )
        from relay_engine.application.runtime_services import RuntimeServices
        from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
        from relay_engine.infrastructure.sqlite_connection import SqliteSettings

        settings = SqliteSettings(
            Path(config.storage.sqlite_path), busy_timeout_ms=config.storage.busy_timeout_ms,
            max_event_bytes=config.engine.max_event_bytes,
            max_batch_events=config.engine.max_batch_events,
        )
        if self._managed is not None:
            from relay_engine.infrastructure.database_binding import verify_database_binding

            self._managed.verify_configuration()
            verify_database_binding(settings.database, self._managed.expected_database)
        if self._stop_requested:
            return
        resources = AsyncExitStack()
        completed = False
        try:
            publisher = await resources.enter_async_context(open_runtime_owner(settings.database))
            if self._managed is not None:
                publisher = ManagedPublisher(publisher, self._managed)
            if not self._stop_requested:
                self._services = RuntimeServices(
                    parsed, settings, publisher=publisher, tasks=self._tasks,
                    stopped=self._stopped, timing=self._settings,
                )
                diagnostics = self._services.diagnostics

                def bind_logger(sink: LlmDebugSink) -> SessionFactory:
                    return bind_streaming_session(
                        diagnostics, required_matrix_room=required_room,
                        llm_config_path=self._config_path, llm_environment=environment,
                        llm_debug_sink=sink,
                    )
                await self._services.run(
                    self._factory, secrets,
                    bind_logger=None if self._supplied_factory else bind_logger,
                )
            completed = True
        finally:
            self._tasks.capture(completed)
            await self._tasks.finish(resources.aclose())
            if self._tasks.error is not None:
                raise self._tasks.error
