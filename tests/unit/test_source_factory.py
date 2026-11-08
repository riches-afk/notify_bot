from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.infrastructure.plugin_schemas import HttpOptions
from tests.application.source_runtime_fixture import RecordingSecrets


class SourceFactoryTests(IsolatedAsyncioTestCase):
    async def test_maps_settings_when_factory_receives_validated_options(self) -> None:
        """Given validated options; When creating; Then detach execution settings from secrets."""
        options = HttpOptions(
            url="https://unused.invalid/feed", content_path="payload", content_kind="json",
            headers={"Accept": "application/json", "Authorization": "${ENV:POLL_AUTH}"},
            query_params={"category": "news"}, items_path="data.items", external_id_path="id",
            occurred_at_path="at", cursor_query_param="cursor", next_checkpoint_path="next",
        )
        secrets = RecordingSecrets()
        factory = HttpJsonPollFactory(
            secrets, timeout_seconds=7, max_event_bytes=1000, max_batch_events=3,
            max_decoded_response_bytes=2000,
        )
        settings = factory.execution_settings(options)
        with patch("httpx.AsyncClient", side_effect=AssertionError("SDK allocated")):
            source = factory.create(options)
            await source.aclose()
        options.headers.clear()
        options.query_params.clear()
        self.assertEqual(settings, HttpExecutionSettings(
            options.url, "payload", "json", literal_headers=(("Accept", "application/json"),),
            secret_headers=(("Authorization", "POLL_AUTH"),), query_params=(("category", "news"),),
            items_path="data.items", external_id_path="id", occurred_at_path="at",
            cursor_query_param="cursor", next_checkpoint_path="next", timeout_seconds=7,
            max_event_bytes=1000, max_batch_events=3, max_decoded_response_bytes=2000,
        ))
        self.assertEqual(secrets.lookups, [])

    async def test_rejects_conflict_when_static_query_uses_cursor_name(self) -> None:
        """Given a schema-valid query conflict; When creating; Then fail before SDK allocation."""
        options = HttpOptions(
            url="https://unused.invalid", content_path="payload", content_kind="json",
            query_params={"cursor": "static"}, cursor_query_param="cursor",
            next_checkpoint_path="next",
        )
        with self.assertRaises(ConfigurationError):
            HttpJsonPollFactory(RecordingSecrets()).create(options)

    async def test_keeps_construction_cold_when_default_factory_is_used(self) -> None:
        """Given a default factory; When creating and closing; Then resolve no secrets or SDK."""
        options = HttpOptions(
            url="https://unused.invalid", content_path="payload", content_kind="json",
        )
        secrets = RecordingSecrets()
        with patch("httpx.AsyncClient", side_effect=AssertionError("SDK allocated")):
            source = HttpJsonPollFactory(secrets).create(options)
            await source.aclose()
        self.assertEqual(secrets.lookups, [])
