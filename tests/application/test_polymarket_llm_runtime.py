import asyncio
from unittest.mock import patch

from relay_engine.application.acquired_work import AcquiredWork
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import SourceBatch
from relay_engine.domain.polymarket_rendering import PreparedObservation
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.registry import Registry
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_llm_runtime_fixture import (
    PolymarketLlmRuntimeFixture,
    UnusedLlmService,
)
from tests.application.test_runtime_failures import FalsyFailure


class PolymarketLlmRuntimeTests(PolymarketLlmRuntimeFixture):
    async def test_requires_path_before_sources_when_native_summary_has_no_service(self) -> None:
        """Given enabled native summary; When no owner path exists; Then fail before I/O."""
        self.configure_summary()
        for streaming in (False, True):
            with (self.subTest(streaming=streaming),
                  patch("relay_engine.application.polymarket_factory.PolymarketTop10Factory.create",
                        side_effect=AssertionError("source created before LLM preflight")),
                  self.assertRaises(ConfigurationError) as raised):
                async with self.summary_scope(streaming):
                    self.fail("missing LLM path reached caller")
            self.assertEqual(raised.exception.path, "llm_config_path")
            self.assertFalse(self.path.exists())

    async def test_opens_without_llm_when_feature_or_source_is_disabled(self) -> None:
        """Given disabled admission; When either opener enters; Then require no LLM modules."""
        for source_enabled in (False, True):
            self.configure_summary(enabled=False)
            source = self.parsed.config.sources[0]
            self.parsed = type(self.parsed)(self.parsed.config.model_copy(update={
                "sources": (source.model_copy(update={
                    "enabled": source_enabled,
                    "options": PolymarketTop10Options.model_validate({"llm_summary": {
                        "enabled": not source_enabled, "node": "summary",
                    }}).model_dump(mode="json"),
                }),),
            }), self.parsed.snapshot)
            for streaming in (False, True):
                with (self.subTest(source_enabled=source_enabled, streaming=streaming),
                      patch.dict("sys.modules", {
                          "relay_engine.application.llm": None,
                          "relay_engine.contracts.llm": None,
                          "relay_engine.application.polymarket_summary": None,
                      })):
                    async with self.summary_scope(streaming) as session:
                        self.assertEqual(len(session._sources), int(source_enabled))
                        self.assertFalse(self.scheduler.started.is_set())

    async def test_borrows_without_inference_when_multiple_native_sources_are_enabled(self) -> None:
        """Given a borrowed service; When native sessions enter; Then bind without inference."""
        self.configure_summary(count=2)
        service = UnusedLlmService()
        observation = PreparedObservation(SourceBatch(events=()), None)
        for streaming in (False, True):
            with (self.subTest(streaming=streaming),
                  patch.object(PolymarketTop10Source, "fetch_observation",
                               return_value=observation) as fetch,
                  patch.object(PolymarketTop10Source, "fetch",
                               side_effect=AssertionError("ordinary fetch used"))):
                async with self.summary_scope(
                    streaming, service=service, config_path=self.path.with_suffix(".yaml"),
                ) as session:
                    self.assertEqual(len(session._sources), 2)
                    self.assertFalse(self.scheduler.started.is_set())
                    fetch.assert_not_called()
                    for runner in session._sources:
                        assert runner._acquire is not None
                        work = await runner._acquire(None)
                        assert isinstance(work, AcquiredWork)
                        self.assertIs(work.original_batch, observation.original_batch)

    async def test_rejects_mutated_node_when_native_summary_borrows_service(self) -> None:
        # Given valid root nodes and a source option changed after full configuration parsing.
        self.configure_summary()
        source = self.parsed.config.sources[0]
        source.options["llm_summary"] = {
            "enabled": True, "node": "unknown", "timeout_seconds": 8,
        }
        # When either public opener borrows a service for that unknown node.
        for streaming in (False, True):
            with (self.subTest(streaming=streaming),
                  patch("relay_engine.application.polymarket_factory.PolymarketTop10Factory.create",
                        side_effect=AssertionError("source constructed before node preflight")),
                  self.assertRaises(ConfigurationError) as raised):
                async with self.summary_scope(streaming, service=UnusedLlmService()):
                    self.fail("unknown node reached caller")
            # Then startup fails before source construction, inference or SQLite entry.
            self.assertEqual(raised.exception.path, "sources.0.options.llm_summary.node")
            self.assertFalse(self.path.exists())

    async def test_keeps_custom_fetch_when_registry_owns_the_polymarket_name(self) -> None:
        """Given a custom factory under the native name; When polling; Then retain its fetch."""
        self.configure_summary()
        self.sources.options_schema = PolymarketTop10Options
        registry = Registry()
        registry.register("sources", "polymarket_top10", self.sources)
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                async with self.summary_scope(streaming, registry=registry) as session:
                    running = await self.start(session)
                    try:
                        await self.scheduler.jobs[-1].operation()
                        self.assertEqual(await session.repository.get_checkpoint("feed"),
                                         "next-page")
                    finally:
                        session.stop()
                        await running
                self.assertEqual(self.sources.sources[-1].checkpoints, [
                    None if not streaming else "next-page",
                ])

    async def test_preserves_falsy_fatal_when_context_exit_has_a_later_failure(self) -> None:
        """Given a falsy owned fatal; When the caller also fails; Then retain the first object."""
        fatal = FalsyFailure("first")
        for streaming in (False, True):
            with (self.subTest(streaming=streaming), self.assertRaises(FalsyFailure) as raised):
                async with self.summary_scope(streaming, registry=self.registry) as session:
                    session._fail(fatal)
                    raise LookupError("later")
            self.assertIs(raised.exception, fatal)

    async def test_drains_active_fetch_when_context_exit_is_cancelled(self) -> None:
        """Given admitted work; When context close is cancelled; Then drain before return."""
        self.sources.sources.clear()
        context = self.summary_scope(False, registry=self.registry)
        session = await context.__aenter__()
        source = self.sources.sources[0]
        source.release.clear()
        running = await self.start(session)
        polling = asyncio.create_task(self.scheduler.jobs[0].operation())
        await asyncio.wait_for(source.entered.wait(), 5)
        closing = asyncio.create_task(context.__aexit__(None, None, None))
        try:
            await asyncio.wait_for(self.scheduler.paused.wait(), 5)
            closing.cancel()
            self.assertFalse(source.closed)
        finally:
            source.release.set()
            await polling
            await running
            with self.assertRaises(asyncio.CancelledError):
                await closing
        self.assertTrue(source.closed)
