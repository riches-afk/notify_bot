import json
from collections.abc import Callable
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.application.observability import InMemoryTelemetry
from relay_engine.application.polling import open_polling
from relay_engine.application.source_runtime import open_source_runtime
from relay_engine.application.streaming import open_streaming
from relay_engine.application.streaming_source_runtime import open_streaming_source_runtime
from relay_engine.contracts.polling import PollingReport
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.domain.runtime_status import SourceStatus
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_fixture import polymarket_config
from tests.application.source_runtime_fixture import RecordingSecrets, source_configuration
from tests.application.ws_supervisor_fixture import StreamReports
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, response
from tests.sources.polymarket_summary_fixture import assert_rich_content
from tests.sources.test_polymarket_parse_logging import fallback_parent


class PolymarketParseReportingTests(IsolatedAsyncioTestCase):
    def test_keeps_poll_metrics_and_success_when_only_fallback_is_reported(self) -> None:
        """Given no poll yet; When fallback is reported; Then count neither success nor failure."""
        telemetry = InMemoryTelemetry(("first",), clock=lambda: 99)
        before = telemetry.metric_counts()
        report = PollingReport("first", "parent_parse_fallback", parent_ordinal=1)

        telemetry.emit(report)

        self.assertEqual(telemetry.metric_counts(), before)
        self.assertEqual(telemetry.sample(100).sources, (SourceStatus("first", None),))
        self.assertEqual(telemetry.drain_records(), (report,))

    def test_retains_prior_success_when_fallback_arrives_before_next_commit(self) -> None:
        """Given a committed poll; When fallback arrives later; Then retain its timestamp."""
        now = 10
        telemetry = InMemoryTelemetry(("first",), clock=lambda: now)
        telemetry.emit(PollingReport("first", "poll_ok"))
        now = 99

        telemetry.emit(PollingReport("first", "parent_parse_fallback", parent_ordinal=2))

        self.assertEqual(telemetry.sample(100).sources, (SourceStatus("first", 10),))
        counts = dict(telemetry.metric_counts())
        self.assertEqual(counts["source_fetch_success_total"], 1)
        self.assertEqual(counts["source_fetch_errors_total"], 0)

    async def test_attributes_callbacks_when_both_default_source_runtimes_bind_two_sources(
        self,
    ) -> None:
        """Given two configured IDs; When native adapters fetch; Then report each configured ID."""
        parsed = source_configuration([
            polymarket_config() | {"id": "first"}, polymarket_config() | {"id": "second"},
        ])

        def native(
            settings: PolymarketSettings, *, on_parse_fallback: Callable[[int], None] | None = None,
            exclude_tag_ids: frozenset[str] = frozenset(),
        ) -> PolymarketTop10Source:
            return PolymarketTop10Source(
                settings, on_parse_fallback=on_parse_fallback,
                exclude_tag_ids=exclude_tag_ids,
                client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json=[fallback_parent()]),
                )),
            )

        with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source", native):
            for streaming in (False, True):
                telemetry = InMemoryTelemetry(("first", "second"), clock=lambda: 1)
                if streaming:
                    async with open_streaming_source_runtime(
                        parsed, secrets=RecordingSecrets(), reporter=StreamReports(),
                        polling_reporter=telemetry,
                    ) as sources:
                        for owned in sources.polling:
                            await owned.source.fetch(None)
                else:
                    async with open_source_runtime(
                        parsed, secrets=RecordingSecrets(), reporter=telemetry,
                    ) as polling:
                        for owned in polling:
                            await owned.source.fetch(None)

                self.assertEqual(telemetry.drain_records(), (
                    PollingReport("first", "parent_parse_fallback", parent_ordinal=1),
                    PollingReport("second", "parent_parse_fallback", parent_ordinal=1),
                ))

    async def test_reports_success_once_when_default_composition_commits_fallback_batch(
        self,
    ) -> None:
        with https_server() as server:
            native = partial(
                PolymarketTop10Source, endpoint=server.url + "/events",
                client_factory=lambda: httpx.AsyncClient(
                    verify=server.ssl_context, trust_env=False, follow_redirects=False,
                    timeout=4, limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
                ),
            )
            with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source", native):
                for top_n, ordinal in ((10, 1), (20, 11), (100, 100)):
                    # Given the legacy default case and full Top N pages with bad optional details.
                    parsed = source_configuration([polymarket_config() | {
                        "options": {} if top_n == 10 else {"top_n": top_n},
                    }])
                    parents = ([fallback_parent()] if top_n == 10 else [
                        event(str(i), f"Row {i}") | {"slug": str(i), "volume24hr": None}
                        if top_n == 100 else event(str(i), f"Parent {i}")
                        for i in range(1, top_n + 1)
                    ])
                    if top_n != 10:
                        parents[ordinal - 1]["markets"] = {}
                    blocks = [f"Polymarket · TOP {top_n}"]
                    for i, parent in enumerate(parents, 1):
                        block = f"{i:02d} · {parent['title']}"
                        if top_n == 10 or i != ordinal:
                            block += f" (https://polymarket.com/event/{parent['slug']})\n"
                            block += ("Mkts：0/0" if top_n == 100 else
                                      f"Vol：12.5 · Mkts：0/{1 if top_n == 10 else 0}")
                        blocks.append(block)
                    expected = "\n\n".join(blocks)
                    signature = sha256(json.dumps(
                        [parent["id"] for parent in parents], separators=(",", ":"),
                    ).encode()).hexdigest()
                    for streaming in (False, True):
                        with (self.subTest(top_n=top_n, ordinal=ordinal, streaming=streaming),
                              TemporaryDirectory() as directory):
                            telemetry = InMemoryTelemetry(("top10",), clock=lambda: 42)
                            settings = SqliteSettings(Path(directory) / "relay.db")
                            context = (open_streaming(
                                settings, parsed=parsed, secrets=RecordingSecrets(),
                                reporter=telemetry, stream_reporter=StreamReports(),
                            ) if streaming else open_polling(
                                settings, parsed=parsed, secrets=RecordingSecrets(),
                                reporter=telemetry,
                            ))
                            async with context as session:
                                # When the default native factory polls the trusted TLS origin.
                                server.enqueue(response(parents))
                                await session._poll(0)
                                # Then recovery reports its exact rank and commits one full digest.
                                pending = await session.repository.list_due_events(2**62, 10)
                                only_event, = pending
                                assert_rich_content(only_event.content, expected)
                                self.assertEqual(await session.repository.get_checkpoint("top10"), {
                                    "version": 1, "revision": 1, "last_signature": signature,
                                })
                                self.assertEqual(telemetry.drain_records(), (
                                    PollingReport("top10", "parent_parse_fallback",
                                                  parent_ordinal=ordinal),
                                    PollingReport("top10", "poll_ok"),
                                ))
                                self.assertEqual(telemetry.sample(43).sources,
                                                 (SourceStatus("top10", 42),))
                                counts = dict(telemetry.metric_counts())
                                self.assertEqual(counts["source_fetch_success_total"], 1)
                                self.assertEqual(counts["source_fetch_errors_total"], 0)
