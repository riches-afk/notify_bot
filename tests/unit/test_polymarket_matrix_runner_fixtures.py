import asyncio
import os
import ssl
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase

import httpx

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import TextContent
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.manual.polymarket_matrix_data import METADATA, A, B
from tests.manual.polymarket_matrix_fixture import polymarket_entry_point
from tests.manual.polymarket_matrix_gamma import QUERY, gamma_feed
from tests.manual.polymarket_matrix_plugin import (
    LoopbackPolymarketFactory,
    LoopbackPolymarketOptions,
)


class PolymarketRunnerFixtureTests(IsolatedAsyncioTestCase):
    async def test_returns_parent_digest_when_verified_https_has_nuisance_markets(self) -> None:
        """Given ten parents with child markets; When fetching TLS; Then render only the parents."""
        async with asyncio.timeout(10), gamma_feed() as gamma:
            gamma.first_release.set()
            factory = LoopbackPolymarketFactory({"LOOPBACK_HTTP_CA": str(gamma.certificate)})
            source = factory.create(LoopbackPolymarketOptions(endpoint=gamma.endpoint))
            try:
                batch = await source.fetch(None)
            finally:
                await source.aclose()

            self.assertEqual(len(batch.events), 1)
            self.assertEqual(batch.events[0].content, TextContent(text=A.body))
            self.assertEqual(batch.events[0].external_id, A.external_id(1))
            self.assertEqual(batch.checkpoint, {
                "version": 1, "revision": 1, "last_signature": A.signature,
            })
            self.assertEqual((gamma.requests, gamma.errors), (1, 0))

    async def test_rejects_request_when_production_query_is_incomplete(self) -> None:
        """Given verified TLS; When omitting a required query item; Then reject without a page."""
        async with asyncio.timeout(10), gamma_feed() as gamma:
            context = ssl.create_default_context(cafile=gamma.certificate)
            async with httpx.AsyncClient(verify=context, trust_env=False) as client:
                result = await client.get(gamma.endpoint, params=QUERY[:-1])

            self.assertEqual(result.status_code, 400)
            self.assertEqual(gamma.errors, 1)
            self.assertFalse(gamma.first_entered.is_set())

    async def test_rejects_certificate_when_source_has_no_fixture_ca(self) -> None:
        """Given a private certificate; When using normal HTTPX trust; Then no Gamma GET arrives."""
        async with asyncio.timeout(10), gamma_feed() as gamma:
            source = PolymarketTop10Source(PolymarketSettings(timeout_seconds=2),
                                         endpoint=gamma.endpoint)
            try:
                with self.assertRaises(SourceError) as raised:
                    await source.fetch(None)
            finally:
                await source.aclose()

            self.assertEqual(raised.exception.code, "request")
            self.assertEqual(gamma.requests, 0)


class PolymarketRunnerInputTests(TestCase):
    def test_preserves_signature_when_only_fixture_metadata_changes(self) -> None:
        """Given changed metadata or ranking; When comparing; Then identity uses ordered IDs."""
        original, metadata, changed = A, METADATA, B

        self.assertEqual(original.signature, metadata.signature)
        self.assertNotEqual(original.body, metadata.body)
        self.assertNotEqual(original.signature, changed.signature)
        self.assertNotEqual(original.external_id(1), original.external_id(3))

    def test_rejects_endpoint_when_factory_is_given_a_public_provider(self) -> None:
        """Given no CA or secrets; When selecting a public endpoint; Then reject before I/O."""
        factory = LoopbackPolymarketFactory({})

        with self.assertRaises(ConfigurationError):
            factory.create(LoopbackPolymarketOptions(endpoint="https://example.invalid/events"))

    def test_replaces_inherited_imports_when_selecting_an_artifact_root(self) -> None:
        """Given discovery metadata; When selecting an artifact; Then retain no inherited src."""
        selected = Path("tests").resolve()
        with polymarket_entry_point() as entry:
            environment = entry.environment(selected)

            self.assertEqual(environment["PYTHONPATH"].split(os.pathsep), [
                str(entry.path), str(Path(__file__).resolve().parents[2]), str(selected),
            ])
            metadata = entry.path / "relay_polymarket_acceptance-0.0.0.dist-info"
            self.assertTrue((metadata / "entry_points.txt").is_file())
