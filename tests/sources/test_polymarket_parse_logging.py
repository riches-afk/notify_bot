import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import assert_never
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.sources.polymarket_fixture import event
from tests.sources.polymarket_summary_fixture import digest_text, quoted_market


def fallback_parent(identifier: str = "private-id-canary") -> dict[str, JsonValue]:
    return event(identifier, "private-title-canary") | {"markets": [{
        "closed": False, "question": "private-question-canary",
        "outcomes": "private-invalid-json-canary", "outcomePrices": "[0.5]",
    }]}


def offline_source(
    document: JsonValue, callback: Callable[[int], None] | None = None,
) -> PolymarketTop10Source:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=document)

    return PolymarketTop10Source(
        PolymarketSettings(), on_parse_fallback=callback,
        client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handle), trust_env=False,
        ),
    )


class PolymarketParseLoggingTests(IsolatedAsyncioTestCase):
    async def test_reports_each_parent_once_when_optional_fields_fail(self) -> None:
        """Given two malformed parents; When fetching; Then report original ordinals once each."""
        ordinals: list[int] = []
        recovered: dict[str, JsonValue] = {**fallback_parent("first"), "markets": [
            False, {**quoted_market(), "outcomePrices": "private-bad-price"},
            quoted_market("healthy"),
        ]}
        source = offline_source([
            event("healthy"), recovered, fallback_parent("second"),
        ], ordinals.append)
        self.addAsyncCleanup(source.aclose)

        batch = await source.fetch(None)

        self.assertEqual(ordinals, [2, 3])
        self.assertEqual(len(batch.events), 1)

    async def test_reports_fallback_when_ordered_ids_are_unchanged(self) -> None:
        """Given a committed baseline; When optional parsing fails again; Then still report it."""
        ordinals: list[int] = []
        source = offline_source([fallback_parent()], ordinals.append)
        self.addAsyncCleanup(source.aclose)
        baseline = (await source.fetch(None)).checkpoint
        ordinals.clear()

        batch = await source.fetch(baseline)

        self.assertEqual(ordinals, [1])
        self.assertEqual(batch.events, ())
        self.assertFalse(batch.has_checkpoint)

    async def test_emits_safe_error_when_no_callback_is_supplied(self) -> None:
        """Given private optional data; When the direct Source falls back; Then log no raw data."""
        source = offline_source([fallback_parent()])
        self.addAsyncCleanup(source.aclose)

        with self.assertLogs("relay_engine.sources.polymarket_top10", level="ERROR") as logs:
            await source.fetch(None)

        self.assertEqual(len(logs.records), 1)
        record, = logs.records
        self.assertEqual(record.levelname, "ERROR")
        self.assertIn("optional_details_invalid", record.getMessage())
        self.assertIn("1", record.getMessage())
        self.assertIsNone(record.exc_info)
        self.assertIsNone(record.stack_info)
        self.assertNotIn("private", "\n".join(logs.output))
        self.assertNotIn("https://", "\n".join(logs.output))

    async def test_avoids_duplicate_module_log_when_callback_is_supplied(self) -> None:
        """Given an injected reporter; When falling back; Then only the reporter is called."""
        ordinals: list[int] = []
        source = offline_source([fallback_parent()], ordinals.append)
        self.addAsyncCleanup(source.aclose)

        with self.assertNoLogs("relay_engine.sources.polymarket_top10", level="ERROR"):
            await source.fetch(None)

        self.assertEqual(ordinals, [1])

    async def test_waits_for_physical_cleanup_when_callback_is_ready(self) -> None:
        """Given gated close; When parsing falls back; Then physical close precedes emit."""
        closing, release = asyncio.Event(), asyncio.Event()
        order: list[str | int] = []

        class GatedBody(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                yield json.dumps([event("first"), {**fallback_parent(), "markets": [
                    False, quoted_market(),
                ]}]).encode()

            async def aclose(self) -> None:
                closing.set()
                await release.wait()
                order.append("closed")

        def handle(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=GatedBody())

        source = PolymarketTop10Source(
            PolymarketSettings(), on_parse_fallback=order.append,
            client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )
        self.addAsyncCleanup(source.aclose)
        fetching = asyncio.create_task(source.fetch_observation(None))
        try:
            await asyncio.wait_for(closing.wait(), 2)
            self.assertEqual(order, [])
        finally:
            release.set()
            observation = await fetching

        self.assertEqual(order, ["closed", 2])
        self.assertIn("Markets shown: 1/2", digest_text(observation.original_batch))
        self.assertIn("Yes: 25.50%", digest_text(observation.original_batch))

    async def test_propagates_callback_defect_when_http_and_parse_have_finished(self) -> None:
        """Given callback defects; When reporting; Then never misclassify as HTTP failure."""
        for failure in (TimeoutError("private-timeout"), LookupError("private-defect"),
                        asyncio.CancelledError()):
            def fail(ordinal: int, failure: BaseException = failure) -> None:
                raise failure

            source = offline_source([fallback_parent()], fail)
            self.addAsyncCleanup(source.aclose)

            with self.subTest(failure=type(failure)), self.assertRaises(type(failure)) as raised:
                await source.fetch(None)

            self.assertIs(raised.exception, failure)

    async def test_converts_callback_source_error_when_reporter_violates_contract(self) -> None:
        """Given a callback SourceError; When reporting; Then fail as a safe programming defect."""
        def fail(ordinal: int) -> None:
            raise SourceError("decode")

        source = offline_source([fallback_parent()], fail)
        self.addAsyncCleanup(source.aclose)

        with self.assertRaises(ValueConstraintError) as raised:
            await source.fetch(None)

        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)
        self.assertNotIn("decode", str(raised.exception))

    async def test_propagates_logger_defect_when_default_logging_fails(self) -> None:
        """Given a broken logger; When fallback is emitted; Then do not swallow its defect."""
        source = offline_source([fallback_parent()])
        self.addAsyncCleanup(source.aclose)
        failure = TimeoutError("private-logger-defect")

        with (patch("logging.Logger.error", side_effect=failure),
              self.assertRaises(TimeoutError) as raised):
            await source.fetch(None)

        self.assertIs(raised.exception, failure)

    async def test_keeps_source_errors_when_core_network_or_whole_json_is_invalid(self) -> None:
        """Given ordinary failures; When fetching; Then keep codes and emit no optional fallback."""
        for response, expected in (
            (httpx.Response(200, json=[{"title": "private-title"}]), "mapping"),
            (httpx.Response(200, content=b"private-invalid-json"), "decode"),
            (httpx.Response(503), "response"),
            (httpx.ReadError("private-network"), "request"),
        ):
            ordinals: list[int] = []

            def handle(
                request: httpx.Request, response: httpx.Response | httpx.ReadError = response,
            ) -> httpx.Response:
                match response:
                    case httpx.ReadError():
                        raise response
                    case httpx.Response():
                        return response
                    case unreachable:
                        assert_never(unreachable)

            source = PolymarketTop10Source(
                PolymarketSettings(), on_parse_fallback=ordinals.append,
                client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)),
            )
            self.addAsyncCleanup(source.aclose)

            with self.subTest(expected=expected), self.assertRaises(SourceError) as raised:
                await source.fetch(None)

            self.assertEqual(raised.exception.code, expected)
            self.assertEqual(ordinals, [])
