import asyncio
from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.polling import open_polling
from relay_engine.clients.factories import AppriseClientFactory
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.client_options import AppriseOptions, ClientExecutionPolicy
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.application.dispatcher_fixture import DispatchClient
from tests.application.polling_fixture import PollingFixture


def default_configuration() -> ParsedConfiguration:
    return parse_configuration("""
schema_version: 1
engine:
  shutdown_grace_seconds: 17
  max_event_bytes: 200
  max_batch_events: 2
workers:
  routing_scan_interval_seconds: 7
  dispatch_scan_interval_seconds: 11
  dispatch_concurrency: 3
  backlog_soft_limit: 4
  backlog_hard_limit: 9
retry:
  routing_max_attempts: 2
  delivery_max_attempts: 3
  base_delay_seconds: 4
  max_delay_seconds: 8
sources:
  - id: feed
    plugin: http_json_poll
    timeout_seconds: 3
    options:
      url: https://example.invalid/feed
      external_id_path: id
      content_path: body
      content_kind: text
clients:
  - id: output
    plugin: apprise
targets:
  - id: destination
    client_id: output
    destination: {url_env: OUTPUT_URL}
routes:
  - id: forward
    source_ids: [feed]
    when: {content_kind: text}
    processors:
      - plugin: text_prefix
        options: {prefix: "prefix "}
    target_ids: [destination]
""", builtin_registry(), {"OUTPUT_URL": "placeholder"})


class PollingDefaultPreflightTests(PollingFixture):
    async def test_binds_configured_limits_when_default_registries_construct_pipeline(self) -> None:
        """Given nondefault policy; When opening default factories; Then bind it without HTTP."""
        parsed = default_configuration()
        settings_seen: list[HttpExecutionSettings] = []
        clients: list[DispatchClient] = []
        sources: list[HttpJsonPollSource] = []
        before = asyncio.all_tasks()

        def source(settings: HttpExecutionSettings, secrets: SecretProvider) -> HttpJsonPollSource:
            settings_seen.append(settings)
            adapter = HttpJsonPollSource(settings, secrets)
            sources.append(adapter)
            return adapter

        def client(factory: AppriseClientFactory, options: AppriseOptions) -> DispatchClient:
            adapter = DispatchClient(ClientExecutionPolicy(
                options.timeout_seconds, options.max_concurrency,
            ))
            clients.append(adapter)
            return adapter

        with (
            patch("relay_engine.application.source_factory.HttpJsonPollSource", source),
            patch.object(AppriseClientFactory, "create", client),
            patch.object(HttpJsonPollSource, "_new_client", side_effect=AssertionError("HTTP")),
        ):
            async with open_polling(
                self.settings, parsed=parsed, secrets=self.secrets, reporter=self.reports,
                max_decoded_response_bytes=1000,
            ) as session:
                self.assertEqual(asyncio.all_tasks(), before)
                bound = settings_seen[0]
                self.assertEqual((bound.timeout_seconds, bound.max_event_bytes,
                                  bound.max_batch_events, bound.max_decoded_response_bytes),
                                 (3, 200, 2, 1000))
                limits = session._dispatcher._runtime.settings
                self.assertEqual((limits.global_concurrency, limits.scan_interval_seconds,
                                  limits.shutdown_grace_seconds), (3, 11, 17))
                self.assertEqual(session._scan_interval, 7)
                self.assertEqual((session._sources[0]._backlog_soft_limit,
                                  session._sources[0]._backlog_hard_limit), (4, 9))

        self.assertTrue(clients[0].closed)
        self.assertTrue(sources[0]._closed)

    async def test_rejects_before_database_when_http_response_limit_is_invalid(self) -> None:
        """Given invalid execution budgets; When opening; Then reject before any SQLite creation."""
        for limit in (0, 33_554_433):
            with self.subTest(limit=limit), self.assertRaises(ValueConstraintError):
                async with open_polling(
                    self.settings, parsed=self.parsed, secrets=self.secrets, reporter=self.reports,
                    registry=self.registry, max_decoded_response_bytes=limit,
                ):
                    self.fail("invalid response budget must not yield")
            self.assertFalse(self.path.exists())

    async def test_rejects_before_database_when_default_source_secret_is_unavailable(self) -> None:
        """Given unavailable Source credentials; When opening; Then fail without HTTP or SQLite."""
        parsed = default_configuration()
        configured = parsed.config.sources[0]
        configured = configured.model_copy(update={"options": {
            **configured.options, "headers": {"Authorization": "${ENV:POLL_AUTH}"},
        }})
        parsed = replace(parsed, config=parsed.config.model_copy(update={"sources": (configured,)}))

        with self.assertRaises(ConfigurationError):
            async with open_polling(
                self.settings, parsed=parsed, secrets=SecretResolver({}), reporter=self.reports,
            ):
                self.fail("missing Source credentials must not yield")

        self.assertFalse(self.path.exists())

    async def test_rejects_before_database_when_enabled_source_is_websocket(self) -> None:
        """Given an enabled WebSocket Source; When opening polling; Then do not silently skip it."""
        parsed = default_configuration()
        configured = parsed.config.sources[0].model_copy(update={"plugin": "ws_json"})
        parsed = replace(parsed, config=parsed.config.model_copy(update={"sources": (configured,)}))

        with self.assertRaises(ConfigurationError):
            async with open_polling(
                self.settings, parsed=parsed, secrets=self.secrets, reporter=self.reports,
            ):
                self.fail("WebSocket is outside polling scope")

        self.assertFalse(self.path.exists())
