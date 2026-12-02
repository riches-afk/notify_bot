import json
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from urllib.parse import parse_qsl

import httpx

from relay_engine.application.polling import open_polling
from relay_engine.application.polymarket_factory import PolymarketTop10Factory
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.models import TextContent, TextPresentation, TextSpan
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polling_fixture import GatedScheduler, Reports
from tests.application.polymarket_fixture import polymarket_config, runtime_sources
from tests.application.source_runtime_fixture import RecordingSecrets, source_configuration
from tests.application.test_polymarket_summary_delivery import LoopbackFactory
from tests.application.ws_supervisor_fixture import StreamReports
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, response


class PolymarketTagRuntimeTests(IsolatedAsyncioTestCase):
    async def test_isolates_query_policy_when_both_runtimes_bind_native_and_explicit_factories(
        self,
    ) -> None:
        # Given two fixture source IDs with independent ranking sizes and exclusion policies.
        registry = Registry()
        registry.register("sources", "polymarket_top10", PolymarketTop10Factory())
        with https_server() as server:
            native = partial(
                PolymarketTop10Source, endpoint=server.url + "/events",
                client_factory=lambda: httpx.AsyncClient(
                    verify=server.ssl_context, trust_env=False,
                ),
            )
            with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source", native):
                for streaming, limits in (
                    (False, (10, 10)), (True, (10, 10)),
                    (False, (20, 100)), (True, (20, 100)),
                ):
                    parsed = source_configuration([
                        polymarket_config() | {"id": "first", "options": {
                            "top_n": limits[0], "exclude_tag_ids": ["21", "1", "21"],
                        }},
                        polymarket_config() | {"id": "second", "options": {
                            "top_n": limits[1], "exclude_tag_ids": ["100639"],
                        }},
                    ])
                    snapshot = parsed.snapshot
                    for supplied in (None, registry):
                        with self.subTest(streaming=streaming, explicit=supplied is not None,
                                          limits=limits):
                            async with runtime_sources(parsed, streaming, supplied) as sources:
                                self.assertTrue(server.records.empty())
                                self.assertEqual([item.binding.source_id for item in sources],
                                                 ["first", "second"])
                                # When each source fetches a page eligible under its own policy.
                                for owned, top_n, excluded, retained_tag in zip(
                                    sources, limits, (["1", "21"], ["100639"]), ("100639", "1"),
                                    strict=True,
                                ):
                                    server.enqueue(response([event(owned.binding.source_id) | {
                                        "tags": [{"id": retained_tag}],
                                    }]))
                                    batch = await owned.source.fetch(None)
                                    # Then repeated keys and content retain that source's policy.
                                    request = server.records.get_nowait()
                                    self.assertEqual(parse_qsl(request.query), [
                                        ("active", "true"), ("closed", "false"),
                                        ("archived", "false"),
                                        ("order", "volume24hr"), ("ascending", "false"),
                                        ("limit", str(top_n)), ("offset", "0"),
                                        *(("exclude_tag_id", identifier)
                                          for identifier in excluded),
                                    ])
                                    self.assertEqual(request.path, "/events")
                                    content = batch.events[0].content
                                    assert isinstance(content, TextContent)
                                    url = (
                                        "https://polymarket.com/event/event-"
                                        + owned.binding.source_id
                                    )
                                    self.assertEqual(content, TextContent(
                                        text=f"Polymarket · TOP {top_n}\n\n01 · Parent event "
                                             f"({url})\nVol：12.5 · Mkts：0/0",
                                        presentation=TextPresentation(spans=(
                                            TextSpan(text=f"Polymarket · TOP {top_n}", bold=True),
                                            TextSpan(text="\n\n01 · "),
                                            TextSpan(text="Parent event", bold=True, url=url),
                                            TextSpan(text="\nVol：12.5 · Mkts：0/0"),
                                        )),
                                    ))
                                    self.assertEqual(owned.binding.config_hash,
                                                     snapshot.config_hash)
                                self.assertTrue(server.records.empty())
                    self.assertIs(parsed.snapshot, snapshot)

    async def test_keeps_created_policy_when_native_or_loopback_factory_options_are_mutated(
        self,
    ) -> None:
        # Given real factories and a validated list that remains mutable to its caller.
        with https_server() as server:
            native = partial(
                PolymarketTop10Source, endpoint=server.url + "/events",
                client_factory=lambda: httpx.AsyncClient(
                    verify=server.ssl_context, trust_env=False,
                ),
            )
            with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source", native):
                for factory, top_n in (
                    (PolymarketTop10Factory(), 10), (LoopbackFactory(server), 10),
                    (PolymarketTop10Factory(), 100), (LoopbackFactory(server), 100),
                ):
                    with self.subTest(factory=type(factory).__name__, top_n=top_n):
                        options = PolymarketTop10Options.model_validate({
                            "top_n": top_n, "exclude_tag_ids": ["21", "1"],
                        })
                        source = factory.create(options)
                        self.addAsyncCleanup(source.aclose)
                        options.exclude_tag_ids[:] = ["100639"]
                        server.enqueue(response([event("retained") | {"tags": [{"id": "100639"}]}]))
                        # When fetching after the original options list has changed.
                        batch = await source.fetch(None)
                        # Then the source uses its immutable creation-time copy.
                        query = parse_qsl(server.records.get_nowait().query)
                        self.assertEqual([value for key, value in query if key == "limit"],
                                         [str(top_n)])
                        self.assertEqual([value for key, value in query if key == "exclude_tag_id"],
                                         ["1", "21"])
                        content = batch.events[0].content
                        assert isinstance(content, TextContent)
                        self.assertEqual(content, TextContent(
                            text=f"Polymarket · TOP {top_n}\n\n01 · Parent event "
                                 "(https://polymarket.com/event/event-retained)\n"
                                 "Vol：12.5 · Mkts：0/0",
                            presentation=TextPresentation(spans=(
                                TextSpan(text=f"Polymarket · TOP {top_n}", bold=True),
                                TextSpan(text="\n\n01 · "),
                                TextSpan(text="Parent event", bold=True,
                                         url="https://polymarket.com/event/event-retained"),
                                TextSpan(text="\nVol：12.5 · Mkts：0/0"),
                            )),
                        ))

    async def test_keeps_transport_settings_when_default_bindings_enable_tag_exclusions(
        self,
    ) -> None:
        # Given enabled exclusions, reduced limits, a timeout and a global proxy.
        for streaming, top_n in ((False, 10), (True, 10), (False, 100), (True, 100)):
            parsed = parse_configuration(json.dumps({
                "schema_version": 1, "sources": [polymarket_config() | {
                    "timeout_seconds": 37, "options": {"top_n": top_n, "exclude_tag_ids": ["1"]},
                }], "engine": {"max_event_bytes": 1024},
                "network": {"proxy": {"enabled": True, "url": "socks5://127.0.0.1:1080"}},
            }), builtin_registry())
            # When each native runtime binds the source without starting acquisition.
            async with runtime_sources(parsed, streaming) as sources:
                source = sources[0].source
                assert isinstance(source, PolymarketTop10Source)
                # Then factory wiring preserves the complete transport contract.
                self.assertEqual(source._settings, PolymarketSettings(
                    timeout_seconds=37, max_event_bytes=1024, max_decoded_response_bytes=4096,
                    proxy=Socks5Proxy("127.0.0.1", 1080), top_n=top_n,
                ))
                self.assertEqual(sources[0].binding.timeout_seconds, 37)
                self.assertEqual(sources[0].interval_seconds, 3600)

    async def test_persists_original_snapshot_when_enabled_policy_waits_for_scheduled_acquisition(
        self,
    ) -> None:
        # Given an enabled policy and a disabled fixture source retained in the original snapshot.
        parsed = source_configuration([
            polymarket_config() | {"id": "first", "options": {"exclude_tag_ids": ["1"]}},
            polymarket_config() | {"id": "second", "enabled": False,
                                   "options": {"exclude_tag_ids": ["100639"]}},
        ])
        snapshot = parsed.snapshot
        with https_server() as server:
            native = partial(
                PolymarketTop10Source, endpoint=server.url + "/events",
                client_factory=lambda: httpx.AsyncClient(
                    verify=server.ssl_context, trust_env=False,
                ),
            )
            with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source", native):
                for streaming in (False, True):
                    with TemporaryDirectory(prefix="tag-runtime-") as directory:
                        settings = SqliteSettings(Path(directory) / "relay.db")
                        scheduler, reports = GatedScheduler(), Reports()
                        context = (open_streaming(
                            settings, parsed=parsed, secrets=RecordingSecrets(), reporter=reports,
                            stream_reporter=StreamReports(), scheduler_factory=scheduler.factory,
                        ) if streaming else open_polling(
                            settings, parsed=parsed, secrets=RecordingSecrets(), reporter=reports,
                            scheduler_factory=scheduler.factory,
                        ))
                        # When composition enters before the first scheduled poll.
                        async with context as session:
                            self.assertTrue(server.records.empty())
                            self.assertFalse(scheduler.started.is_set())
                            self.assertEqual([(job.source_id, job.interval_seconds)
                                              for job in scheduler.jobs], [("first", 3600)])
                            self.assertEqual(await session.repository.load_snapshot(
                                snapshot.config_hash,
                            ), snapshot)
                            server.enqueue(response([event("retained")]))
                            await scheduler.jobs[0].operation()
                            # Then the explicit poll keeps the original binding and stored snapshot.
                            pending = await session.repository.list_due_events(2**62, 10)
                            self.assertEqual(len(pending), 1)
                            self.assertEqual(pending[0].route_config_hash, snapshot.config_hash)
                            self.assertEqual(reports.items[-1].source_id, "first")
                            self.assertEqual(reports.items[-1].code, "poll_ok")
                            self.assertEqual(parse_qsl(server.records.get_nowait().query)[-1],
                                             ("exclude_tag_id", "1"))
        self.assertIs(parsed.snapshot, snapshot)
