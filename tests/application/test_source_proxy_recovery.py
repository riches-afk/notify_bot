import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.application.polling_tasks import PollingTasks, collect
from relay_engine.application.source_runner import SourceRunner
from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.delivery_retry import DeliveryRetryPolicy
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import PollBinding
from relay_engine.domain.repository import BatchCommit
from relay_engine.domain.routing_retry import RoutingRetryPolicy
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_polling import open_polling_storage
from tests.application.polymarket_fixture import polymarket_config
from tests.application.source_runner_fixture import Reports
from tests.application.source_runtime_fixture import http_config, source_configuration
from tests.sources.proxy_fixture import AUTH, DOMAIN, proxy_https_server, proxy_settings
from tests.sources.proxy_source_fixture import (
    BODY_CANARY,
    HEADER_CANARY,
    PATH_CANARY,
    SOURCE_KINDS,
    SourceKind,
    expected_checkpoint,
    make_source,
    wire_response,
    without_ambient_proxy,
)
from tests.sources.socks_wire_faults import (
    WIRE_CANARY,
    SocksWireFaults,
    WireCase,
    drain_connections,
    wire_proxy,
)

type FirstReply = Literal["healthy", "eof", "fragment"]


@dataclass(frozen=True, slots=True)
class TickObservation:
    fatal_callback: tuple[str, ...]
    poll_reports: tuple[PollingReport, ...]
    commits: int
    checkpoint: JsonValue
    durable_events: int
    proxy_attempts: int
    origin_requests: int


@pytest.mark.parametrize("kind", SOURCE_KINDS)
@pytest.mark.parametrize("first_reply", ("healthy", "eof", "fragment"))
def test_recovers_without_fatal_when_next_explicit_tick_has_healthy_proxy(
    kind: SourceKind, first_reply: FirstReply, caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        # Given an original parsed snapshot, real SQLite, actual Source and owned polling jobs.
        controls = SocksWireFaults(WireCase("method", first_reply))
        with (TemporaryDirectory() as directory, proxy_https_server() as server,
              without_ambient_proxy(), caplog.at_level(logging.DEBUG)):
            endpoint = server.url.replace("127.0.0.1", DOMAIN)
            match kind:
                case "http_json_poll":
                    configured = http_config()
                    configured["dedup"] = {"mode": "external_id"}
                    configured["options"] = {
                        "url": endpoint + PATH_CANARY, "content_path": "payload",
                        "content_kind": "json", "items_path": "items",
                        "external_id_path": "id", "cursor_query_param": "cursor",
                        "next_checkpoint_path": "next",
                        "headers": {"Authorization": "${ENV:POLL_AUTH}"},
                    }
                case "polymarket_top10":
                    configured = polymarket_config()
                case source_unreachable:
                    assert_never(source_unreachable)
            parsed = source_configuration([configured])
            configuration = parsed.config.sources[0]
            source_id = configuration.id
            binding = PollBinding(source_id, parsed.snapshot.config_hash, ExternalIdDedup(),
                                  configuration.timeout_seconds)
            fatal: list[str] = []
            commits: list[BatchCommit[DedupPolicy]] = []
            notifications: list[str] = []
            reports = Reports()

            def fatal_callback(error: BaseException) -> None:
                fatal.append(f"{type(error).__module__}.{type(error).__qualname__}")

            tasks = PollingTasks(fatal_callback)
            async with (
                asyncio.timeout(10), wire_proxy(controls, None) as proxy,
                open_polling_storage(
                    SqliteSettings(Path(directory) / "proxy-recovery.db"),
                    routing_retry_policy=RoutingRetryPolicy(),
                    delivery_retry_policy=DeliveryRetryPolicy(), clock=lambda: 1000,
                ) as storage,
            ):
                inbox = storage.inbox
                await inbox.persist_snapshot(parsed.snapshot)
                source = make_source(kind, endpoint, proxy_settings(proxy))
                runner = SourceRunner(
                    source, inbox, binding, backlog_soft_limit=10, backlog_hard_limit=20,
                    on_committed=lambda: notifications.append("committed"), reporter=reports,
                )
                original_commit = inbox.commit_batch

                async def commit_batch(commit: BatchCommit[DedupPolicy]) -> int:
                    commits.append(commit)
                    return await original_commit(commit)

                async def explicit_tick() -> None:
                    operation = tasks.start(runner.run_once())
                    assert await collect(operation) is None
                    await drain_connections(proxy)
                    assert not tasks.pending

                async def observe() -> TickObservation:
                    return TickObservation(
                        tuple(fatal), tuple(reports.items), len(commits),
                        await inbox.get_checkpoint(source_id),
                        len(await inbox.list_due_events(1000, 10)), proxy.connection_count,
                        server.records.qsize(),
                    )

                before = asyncio.all_tasks()
                try:
                    with (patch.object(inbox, "commit_batch", commit_batch),
                          patch("ssl.create_default_context", return_value=server.ssl_context)):
                        server.enqueue(wire_response(kind))
                        # When the first explicit tick sees EOF or a legitimate split reply.
                        await explicit_tick()
                        first = await observe()
                        controls.case = WireCase()
                        server.enqueue(wire_response(kind))
                        await explicit_tick()
                        second = await observe()
                    # Then only the next explicit tick may recover; no hidden same-tick retry.
                    match first_reply:
                        case "eof":
                            expected_first = TickObservation(
                                (), (PollingReport(source_id, "poll_failed", "request"),),
                                0, None, 0, 1, 0,
                            )
                            expected_commits = 1
                            expected_requests = 1
                            assert controls.peer_closed.is_set()
                        case "healthy" | "fragment":
                            expected_first = TickObservation(
                                (), (PollingReport(source_id, "poll_ok"),),
                                1, expected_checkpoint(kind), 1, 1, 1,
                            )
                            expected_commits = 2
                            expected_requests = 2
                        case reply_unreachable:
                            assert_never(reply_unreachable)
                    events = await inbox.list_due_events(1000, 10)
                    assert events[0].source_id == source_id
                    assert events[0].route_config_hash == parsed.snapshot.config_hash
                    assert BODY_CANARY in events[0].content.model_dump_json()
                    assert await inbox.load_snapshot(parsed.snapshot.config_hash) == parsed.snapshot
                    for canary in (*AUTH, HEADER_CANARY, BODY_CANARY, PATH_CANARY,
                                   WIRE_CANARY.decode(), endpoint, proxy.url):
                        assert canary not in caplog.text
                    expected_second = TickObservation(
                        (), (*expected_first.poll_reports, PollingReport(source_id, "poll_ok")),
                        expected_commits, expected_checkpoint(kind), 1, 2, expected_requests,
                    )
                    assert (first, second) == (expected_first, expected_second), (first, second)
                    assert len(notifications) == expected_commits
                finally:
                    tasks.stopping = True
                    pending = tuple(tasks.pending)
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    await source.aclose()
                    await drain_connections(proxy)
                assert not tasks.pending
                assert not tasks.callbacks
                assert asyncio.all_tasks() == before

    asyncio.run(scenario(), debug=True)
