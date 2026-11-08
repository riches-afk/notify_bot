from dataclasses import replace
from unittest.mock import patch

from relay_engine.application.source_factory import HttpJsonPollFactory
from relay_engine.application.source_registry import source_registry
from relay_engine.application.streaming import open_streaming
from relay_engine.application.websocket_factory import WsJsonFactory
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.plugin_schemas import HttpOptions, WebSocketOptions
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from relay_engine.sources.ws_json import WsJsonSource
from tests.application.polling_fixture import LocalSource
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.application.streaming_fixture import StreamingFixture
from tests.application.ws_supervisor_fixture import StreamSource


def builtin_configuration() -> ParsedConfiguration:
    return parse_configuration("""
schema_version: 1
sources:
  - id: http
    plugin: http_json_poll
    options:
      url: https://unused.invalid
      content_path: body
      content_kind: text
      external_id_path: id
      headers: {Authorization: "${ENV:HTTP_AUTH}"}
  - id: ws
    plugin: ws_json
    options:
      url: wss://unused.invalid
      content_path: body
      content_kind: text
      external_id_path: id
      reconnect_max_seconds: 12
      headers: {Authorization: "${ENV:WS_AUTH}"}
""", builtin_registry(), {"HTTP_AUTH": "placeholder", "WS_AUTH": "placeholder"})


class StreamingDefaultPreflightTests(StreamingFixture):
    async def test_keeps_builtin_sources_cold_when_entering_default_composition(self) -> None:
        """Given real builtin factories; When entering; Then bind WS policy without fetching."""
        parsed = builtin_configuration()
        secrets = RecordingSecrets({"HTTP_AUTH": "private-http", "WS_AUTH": "private-ws"})

        with (patch.object(HttpJsonPollSource, "fetch", side_effect=AssertionError("HTTP")),
              patch.object(WsJsonSource, "stream", side_effect=AssertionError("WS"))):
            async with open_streaming(
                self.settings, parsed=parsed, secrets=secrets, reporter=self.reports,
                stream_reporter=self.stream_reports,
            ) as session:
                binding = session._supervisors[0]._binding
                self.assertEqual(binding.policy.replay, "none")
                self.assertEqual(binding.policy.reconnect_max_seconds, 12)
                self.assertEqual(await session.repository.load_snapshot(
                    parsed.snapshot.config_hash,
                ), parsed.snapshot)

    async def test_checks_relevant_secrets_when_builtin_http_or_ws_credentials_are_missing(
        self,
    ) -> None:
        """Given missing credentials; When preflighting builtins; Then create no adapter or DB."""
        parsed = builtin_configuration()
        for values in ({}, {"HTTP_AUTH": "private"}):
            secrets = RecordingSecrets(values)
            with (self.subTest(values=tuple(values)),
                  patch.object(HttpJsonPollFactory, "create") as http,
                  patch.object(WsJsonFactory, "create") as ws,
                  self.assertRaises(ConfigurationError) as raised):
                async with open_streaming(
                    self.settings, parsed=parsed, secrets=secrets, reporter=self.reports,
                    stream_reporter=self.stream_reports,
                ):
                    self.fail("missing source secret must not yield")

            self.assertFalse(self.path.exists())
            self.assertFalse(http.called)
            self.assertFalse(ws.called)
            self.assertNotIn("private", str(raised.exception))

    async def test_binds_default_factories_when_registry_is_omitted(self) -> None:
        """Given builtin schemas; When opening defaults; Then bind cold executable settings."""
        parsed = builtin_configuration()
        http_settings: list[HttpExecutionSettings] = []
        ws_settings: list[WebSocketExecutionSettings] = []
        secrets = RecordingSecrets({"HTTP_AUTH": "private-http", "WS_AUTH": "private-ws"})

        def http(factory: HttpJsonPollFactory, options: HttpOptions) -> LocalSource:
            http_settings.append(factory.execution_settings(options))
            return LocalSource()

        def ws(factory: WsJsonFactory, options: WebSocketOptions) -> StreamSource:
            ws_settings.append(factory.execution_settings(options))
            factory.on_rejected("mapping")
            return self.stream

        with (patch.object(HttpJsonPollFactory, "create", http),
              patch.object(WsJsonFactory, "create", ws)):
            async with open_streaming(
                self.settings, parsed=parsed, secrets=secrets, reporter=self.reports,
                stream_reporter=self.stream_reports, max_message_bytes=1000,
                max_decoded_response_bytes=2000,
            ) as session:
                self.assertEqual(self.stream.checkpoints, [])
                self.assertEqual(http_settings[0].max_decoded_response_bytes, 2000)
                self.assertEqual(ws_settings[0].max_message_bytes, 1000)
                self.assertEqual(ws_settings[0].secret_headers, (("Authorization", "WS_AUTH"),))
                self.assertEqual(session._supervisors[0]._binding.policy.replay, "none")
                self.assertEqual(self.stream_reports.items[0].source_id, "ws")
                self.assertEqual(self.stream_reports.items[0].code, "frame_rejected")
                self.assertEqual(secrets.lookups, ["HTTP_AUTH", "WS_AUTH"])

        registry = source_registry(discover=False)
        self.assertTrue(registry.get("sources", "ws_json").schema_only)
        self.assertTrue(registry.get("sources", "http_json_poll").schema_only)

    async def test_rejects_limits_when_response_or_frame_budget_is_invalid(self) -> None:
        """Given invalid runtime caps; When entering; Then reject without SQLite or adapters."""
        for value in (0, -1, True, 1_048_577):
            with self.subTest(value=value), self.assertRaises(ValueConstraintError):
                async with open_streaming(
                    self.settings, parsed=self.parsed, secrets=self.secrets,
                    reporter=self.reports, stream_reporter=self.stream_reports,
                    registry=self.registry, max_message_bytes=value,
                ):
                    self.fail("invalid frame budget must not yield")
            self.assertFalse(self.path.exists())
        for value in (0, True, 33_554_433):
            with self.subTest(value=value), self.assertRaises(ValueConstraintError):
                async with open_streaming(
                    self.settings, parsed=self.parsed, secrets=self.secrets,
                    reporter=self.reports, stream_reporter=self.stream_reports,
                    registry=self.registry, max_decoded_response_bytes=value,
                ):
                    self.fail("invalid response budget must not yield")
            self.assertFalse(self.path.exists())

    async def test_skips_secret_lookup_when_builtin_ws_is_disabled(self) -> None:
        """Given disabled WS and enabled HTTP; When entering; Then resolve only HTTP headers."""
        parsed = builtin_configuration()
        sources = parsed.config.sources
        parsed = replace(parsed, config=parsed.config.model_copy(update={
            "sources": (sources[0], sources[1].model_copy(update={"enabled": False})),
        }))
        secrets = RecordingSecrets({"HTTP_AUTH": "private"})

        async with open_streaming(
            self.settings, parsed=parsed, secrets=secrets, reporter=self.reports,
            stream_reporter=self.stream_reports,
        ):
            self.assertEqual(secrets.lookups, ["HTTP_AUTH"])
