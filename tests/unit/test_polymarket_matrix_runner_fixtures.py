import asyncio
import json
import os
import ssl
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

import httpx

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.manual.polymarket_matrix_data import DETAIL_CANARY, METADATA, A, B, C, Digest, Parent
from tests.manual.polymarket_matrix_fixture import polymarket_entry_point
from tests.manual.polymarket_matrix_gamma import QUERY, gamma_feed
from tests.manual.polymarket_matrix_plugin import (
    LoopbackPolymarketFactory,
    LoopbackPolymarketOptions,
)
from tests.manual.polymarket_matrix_scenario import source_failure_reported


class PolymarketRunnerFixtureTests(IsolatedAsyncioTestCase):
    async def test_returns_parent_digest_when_verified_https_has_nuisance_markets(self) -> None:
        """Given bad optional details; When fetching TLS; Then render all ten ranked titles."""
        async with asyncio.timeout(10), gamma_feed() as gamma:
            gamma.first_release.set()
            factory = LoopbackPolymarketFactory({"LOOPBACK_HTTP_CA": str(gamma.certificate)})
            source = factory.create(LoopbackPolymarketOptions(endpoint=gamma.endpoint))
            try:
                batch = await source.fetch(None)
            finally:
                await source.aclose()

            self.assertEqual(len(batch.events), 1)
            self.assertEqual(batch.events[0].content, A.content)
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
    def test_requires_runtime_failure_when_source_emits_module_stderr(self) -> None:
        """Given mixed stderr; When checking a failed poll; Then require its Runtime JSON record."""
        observations = (
            (b"custom-source-error\n", False),
            (b'custom-source-error\n{"code":"poll_failed"}\n', True),
        )
        with TemporaryDirectory(prefix="polymarket-stderr-") as directory:
            path = Path(directory) / "stderr.log"
            for stderr, expected in observations:
                with self.subTest(expected=expected):
                    path.write_bytes(stderr)

                    self.assertEqual(source_failure_reported(path), expected)

    def test_expects_metadata_digest_when_parent_details_are_unrecognized(self) -> None:
        # Given unknown children and known original counts in the manual fixture.
        expected = ["Polymarket · TOP 10", ""]
        volumes = ("9.99K", "9.98K", "9.96K", "9.95K", "9.94K",
                   "9.92K", "9.91K", "9.9K", "9.89K", "9.88K")
        for rank, (parent, volume) in enumerate(zip(A.parents, volumes, strict=True), 1):
            expected.extend((f"{rank:02d} · {parent.title} "
                             f"(https://polymarket.com/event/{parent.slug})",
                             f"Vol：{volume} · Mkts：0/1", ""))
        # When the independently specified fixture body is assembled.
        body = A.body
        # Then title links and exact compact metadata match the acceptance contract.
        self.assertEqual(body.splitlines(), expected[:-1])

    def test_retains_malformed_child_when_rankings_and_metadata_change(self) -> None:
        """Given one corrupt child; When serializing every phase; Then preserve its wire failure."""
        for digest in (A, METADATA, B, A, C):
            with self.subTest(signature=digest.signature):
                flagged = [parent for parent in digest.parents if parent.detail_failure]
                self.assertEqual([parent.id for parent in flagged], ["1"])
                self.assertNotIn(DETAIL_CANARY, flagged[0].title)
                markets = flagged[0].wire()["markets"]
                assert isinstance(markets, list)
                child = markets[0]
                assert isinstance(child, dict)
                outcomes = child["outcomes"]
                assert isinstance(outcomes, str)
                self.assertIn(DETAIL_CANARY, outcomes)
                with self.assertRaises(json.JSONDecodeError):
                    json.loads(outcomes)

    def test_omits_corruption_when_parent_uses_four_positional_fields(self) -> None:
        """Given the original Parent arguments; When serializing; Then opt out of detail failure."""
        parent = Parent("plain", "Plain parent", "plain", 100.0)

        self.assertFalse(parent.detail_failure)
        self.assertNotIn(DETAIL_CANARY, json.dumps(parent.wire()))

    def test_changes_body_when_only_volume_and_slug_change(self) -> None:
        # Given stable IDs/titles and changed displayed metadata.
        changed = Digest(tuple(replace(
            parent, volume=parent.volume + 500, slug="changed-" + parent.slug,
        ) for parent in A.parents))

        # When expected source bodies are compared.
        equal = A.body == changed.body
        # Then metadata changes the body without changing ordered-ID identity.
        self.assertFalse(equal)
        self.assertEqual(A.signature, changed.signature)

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
