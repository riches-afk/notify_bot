from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.application.source_runtime import open_source_runtime
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import JsonContent
from relay_engine.domain.polling import SourceError
from relay_engine.infrastructure.config_schema import EngineConfig
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.application.source_runtime_fixture import (
    RecordingSecrets,
    http_config,
    source_configuration,
)
from tests.sources.http_fixture import HttpResponse, https_server


class SourceRuntimeHttpTests(IsolatedAsyncioTestCase):
    async def test_executes_bound_sources_when_runtime_is_driven_over_https(self) -> None:
        """Given bound adapters; When fetching HTTPS; Then apply isolated policy and secrets."""
        secrets = RecordingSecrets({"POLL_AUTH": "first-private"})
        with https_server() as server:
            first, second = http_config("first"), http_config("second")
            second["timeout_seconds"] = 9
            parsed = source_configuration([first, second])
            received_settings: list[HttpExecutionSettings] = []

            def trusted_source(
                settings: HttpExecutionSettings, provider: SecretProvider,
            ) -> HttpJsonPollSource:
                from dataclasses import replace

                received_settings.append(settings)
                return HttpJsonPollSource(
                    replace(settings, url=server.url), provider,
                    client_factory=lambda: httpx.AsyncClient(
                        verify=server.ssl_context, trust_env=False,
                    ),
                )

            with patch(
                "relay_engine.application.source_factory.HttpJsonPollSource", trusted_source,
            ):
                async with open_source_runtime(parsed, secrets=secrets) as owned:
                    for item in owned:
                        server.enqueue(HttpResponse(body=b'[{"payload":null}]'))
                        batch = await item.source.fetch(None)
                        self.assertEqual(batch.events[0].content, JsonContent(value=None))
                        self.assertEqual(server.records.get_nowait().headers["authorization"],
                                         secrets.values["POLL_AUTH"])
                        secrets.values["POLL_AUTH"] = "rotated-private"
            self.assertEqual([item.timeout_seconds for item in received_settings], [3, 9])
            self.assertEqual(server.records.qsize(), 0)
        self.assertEqual(secrets.lookups, ["POLL_AUTH"] * 4)
        self.assertNotIn("first-private", parsed.snapshot.rules_json)

    async def test_applies_limits_when_supplied_http_factory_is_executable(self) -> None:
        """Given executable HTTP metadata; When fetching; Then honor its execution byte budget."""
        with https_server() as server:
            registry = Registry()
            secrets = RecordingSecrets()
            registry.register("sources", "http_json_poll", HttpJsonPollFactory(
                secrets, max_decoded_response_bytes=2,
            ))
            parsed = source_configuration([{
                "id": "feed", "plugin": "http_json_poll",
                "dedup": {"mode": "content_window", "window_seconds": 2},
                "options": {"url": server.url, "content_path": "payload", "content_kind": "json"},
            }], registry)
            with patch("relay_engine.sources.http_json_poll.HttpJsonPollSource._new_client",
                       lambda _: httpx.AsyncClient(verify=server.ssl_context, trust_env=False)):
                async with open_source_runtime(parsed, secrets=secrets, registry=registry) as owned:
                    server.enqueue(HttpResponse(body=b"[] "))
                    with self.assertRaises(SourceError) as raised:
                        await owned[0].source.fetch(None)
                    self.assertEqual(raised.exception.code, "limit")

    async def test_rejects_valid_http_schema_when_supplied_registry_has_no_factory(self) -> None:
        """Given canonical schema-only HTTP metadata; When supplied explicitly; Then reject it."""
        parsed = source_configuration([http_config()])
        with self.assertRaises(ConfigurationError):
            async with open_source_runtime(
                parsed, secrets=RecordingSecrets({"POLL_AUTH": "placeholder"}),
                registry=builtin_registry(),
            ):
                self.fail("metadata must not be mistaken for an adapter")

    async def test_rejects_body_limit_when_outside_supported_range(self) -> None:
        """Given invalid operational limits; When entering; Then fail without resource creation."""
        parsed = source_configuration([])
        for limit in (0, -1, 33_554_433, True):
            with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                async with open_source_runtime(
                    parsed, secrets=RecordingSecrets(), max_decoded_response_bytes=limit,
                ):
                    self.fail("invalid limit reached caller")

    async def test_derives_engine_limits_when_default_http_factory_is_bound(self) -> None:
        """Given reduced engine budgets; When opening; Then keep them outside routing snapshots."""
        parsed = source_configuration([http_config()])
        parsed = type(parsed)(parsed.config.model_copy(update={
            "engine": EngineConfig(max_event_bytes=200, max_batch_events=2),
        }), parsed.snapshot)
        with patch(
            "relay_engine.application.source_factory.HttpJsonPollSource",
            side_effect=HttpJsonPollSource,
        ) as constructor:
            async with open_source_runtime(
                parsed, secrets=RecordingSecrets({"POLL_AUTH": "placeholder"}),
                max_decoded_response_bytes=1000,
            ):
                settings = constructor.call_args.args[0]
                self.assertEqual((settings.max_event_bytes, settings.max_batch_events,
                                  settings.max_decoded_response_bytes), (200, 2, 1000))
