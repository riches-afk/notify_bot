from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.application.delivery import _jitter
from relay_engine.application.delivery_dispatcher import now_ms
from relay_engine.application.matrix_credentials import MatrixCredentialsContext
from relay_engine.application.matrix_runtime import open_matrix_runtime_root
from relay_engine.application.observed_deliveries import ObservedDeliveryRepository
from relay_engine.application.observed_inbox import ObservedPollingRepository
from relay_engine.application.polling_session import PollingSession
from relay_engine.application.polling_tasks import collect
from relay_engine.application.polymarket_llm_runtime import open_polymarket_llm
from relay_engine.application.routing_compiler import RoutingCompiler
from relay_engine.application.streaming_source_runtime import open_streaming_source_runtime
from relay_engine.application.ws_supervisor import WebSocketSupervisor
from relay_engine.contracts.diagnostics import DiagnosticObserver
from relay_engine.contracts.llm_debug import LlmDebugSink
from relay_engine.contracts.observability import OutcomeObserver
from relay_engine.contracts.polling import PollingReporter, PollingStorage
from relay_engine.contracts.scheduler import PollingScheduler, PollJob
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.contracts.streaming import StreamReporter
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_storage import MatrixClientId
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.config import ParsedConfiguration, _snapshot, _validate_references
from relay_engine.infrastructure.polling_scheduler import ApsPollingScheduler
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_polling import open_polling_storage

if TYPE_CHECKING:
    from relay_engine.contracts.llm import LlmService


@asynccontextmanager
async def open_streaming(
    settings: SqliteSettings, *, parsed: ParsedConfiguration, secrets: SecretProvider,
    reporter: PollingReporter, stream_reporter: StreamReporter, registry: Registry | None = None,
    scheduler_factory: Callable[[], PollingScheduler] | None = None,
    max_decoded_response_bytes: int = 33_554_432, max_message_bytes: int = 1_048_576,
    clock: Callable[[], int] = now_ms, jitter: Callable[[], float] = _jitter,
    outcomes: OutcomeObserver | None = None,
    diagnostics: DiagnosticObserver | None = None,
    matrix_contexts: Mapping[MatrixClientId, MatrixCredentialsContext] | None = None,
    llm_service: LlmService | None = None, llm_config_path: Path | None = None,
    llm_environment: Mapping[str, str] | None = None,
    llm_debug_sink: LlmDebugSink | None = None,
) -> AsyncIterator[PollingSession]:
    """Compose streaming; diagnostics is the optional built-in binding seam for worker observers."""
    config = parsed.config
    _validate_references(config)
    if _snapshot(config).config_hash != parsed.snapshot.config_hash:
        raise ConfigurationError("snapshot", "snapshot does not match current configuration")
    effective_settings = replace(
        settings,
        max_event_bytes=min(settings.max_event_bytes, config.engine.max_event_bytes),
        max_batch_events=min(settings.max_batch_events, config.engine.max_batch_events),
    )
    resources = AsyncExitStack()
    session_owner: PollingSession | None = None
    completed = False
    try:
        resources.enter_context(open_matrix_runtime_root(config))
        llm_opener = (open_polymarket_llm if config.llm is None or not config.llm.debug
                      or llm_debug_sink is None else partial(
                          open_polymarket_llm, llm_debug_sink=llm_debug_sink,
                      ))
        llm_context = await resources.enter_async_context(llm_opener(
            parsed, registry=registry, llm_service=llm_service,
            llm_config_path=llm_config_path, llm_environment=llm_environment,
        ))
        source_opener = (open_streaming_source_runtime if llm_context is None else partial(
            open_streaming_source_runtime, llm_context=llm_context,
        ))
        sources = await resources.enter_async_context(source_opener(
            parsed, secrets=secrets, reporter=stream_reporter, registry=registry,
            polling_reporter=reporter,
            max_decoded_response_bytes=max_decoded_response_bytes,
            max_message_bytes=max_message_bytes,
            max_event_bytes=effective_settings.max_event_bytes,
        ))
        runtime = await resources.enter_async_context(open_client_runtime(
            config, secrets=secrets, registry=registry, matrix_contexts=matrix_contexts,
        ))
        compiler = RoutingCompiler(runtime.registry)
        compiler.compile(parsed.snapshot)
        for target in config.targets:
            client = runtime.clients.get(target.client_id)
            if client is not None:
                await client.validate_destination(dict(target.destination))
        scheduler = ApsPollingScheduler() if scheduler_factory is None else scheduler_factory()
        resources.push_async_callback(scheduler.aclose)

        async def poll(index: int) -> None:
            await session._poll(index)

        def committed() -> None:
            session._router.notify()

        for index, source in enumerate(sources.polling):
            scheduler.add(PollJob(
                source.binding.source_id, source.interval_seconds, partial(poll, index),
            ))
        retry = config.retry
        storage = await resources.enter_async_context(open_polling_storage(
            effective_settings, routing_retry_policy=RoutingRetryPolicy(
                retry.routing_max_attempts, retry.base_delay_seconds, retry.max_delay_seconds,
            ), delivery_retry_policy=DeliveryRetryPolicy(
                retry.delivery_max_attempts, retry.base_delay_seconds, retry.max_delay_seconds,
            ), clock=clock, jitter=jitter,
        ))
        await storage.inbox.persist_snapshot(parsed.snapshot)
        if outcomes is not None:
            storage = PollingStorage(
                ObservedPollingRepository(storage.inbox, outcomes),
                ObservedDeliveryRepository(storage.deliveries, outcomes),
            )
        supervisors = tuple(WebSocketSupervisor(
            owned.source, storage.inbox, owned.binding,
            backlog_soft_limit=config.workers.backlog_soft_limit,
            backlog_hard_limit=config.workers.backlog_hard_limit,
            on_committed=committed, reporter=stream_reporter, jitter=jitter,
            diagnostics=diagnostics,
        ) for owned in sources.streaming)
        session = PollingSession(
            storage, runtime, compiler=compiler, sources=sources.polling, scheduler=scheduler,
            config=config, reporter=reporter, clock=clock, supervisors=supervisors,
            diagnostics=diagnostics,
        )
        session_owner = session
        resources.push_async_callback(session.aclose)
        yield session
        completed = True
    finally:
        failure = session_owner._lifecycle.error if session_owner is not None else None
        if failure is None and not completed:
            failure = sys.exception()
        closing = asyncio.create_task(resources.aclose())
        cancellation = await collect(closing)
        if failure is not None:
            raise failure
        if session_owner is not None and session_owner._lifecycle.error is not None:
            raise session_owner._lifecycle.error
        closing.result()
        if cancellation is not None:
            raise cancellation
