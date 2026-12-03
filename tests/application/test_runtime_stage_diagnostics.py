import asyncio
import json
from dataclasses import replace
from unittest.mock import patch

from relay_engine.domain.errors import ConfigurationError
from tests.application.dispatcher_fixture import DispatchClient, dispatch_snapshot
from tests.application.runtime_clock_fixture import ManualClock
from tests.application.runtime_fixture import RuntimeFixture
from tests.application.test_runtime_failures import FalsyFailure


class PrivateFailure(FalsyFailure):
    def __str__(self) -> str:
        raise AssertionError("exception text must not be read")

    def __repr__(self) -> str:
        raise AssertionError("exception repr must not be read")


class RuntimeStageDiagnosticsTests(RuntimeFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        config = self.parsed.config.model_copy(update={
            "engine": self.parsed.config.engine.model_copy(update={"log_level": "DEBUG"}),
        })
        self.parsed = replace(self.parsed, config=config, snapshot=dispatch_snapshot(config))
        self.check.return_value = self.parsed
        self.clock = ManualClock()
        self.runtime._settings = self.clock.settings()

    async def test_measures_entry_and_sdk_cleanup_when_physical_tails_are_gated(self) -> None:
        """Given gated session entry/SDK close; When released; Then measure the actual stages."""
        self.entry_release.clear()
        entered, release = asyncio.Event(), asyncio.Event()
        original = DispatchClient.aclose

        async def close(client: DispatchClient) -> None:
            entered.set()
            await release.wait()
            await original(client)

        with patch.object(DispatchClient, "aclose", close):
            running = asyncio.create_task(self.runtime.run())
            try:
                await asyncio.wait_for(self.entered.wait(), 5)
                self.clock.elapsed = 2
                self.entry_release.set()
                await asyncio.wait_for(self.scheduler.started.wait(), 5)
                await asyncio.wait_for(self.clock.heartbeats.get(), 5)
                self.runtime.stop()
                await asyncio.wait_for(entered.wait(), 5)
                self.assertFalse(running.done())
                self.assertNotIn('"stage":"drained"', self.log.getvalue())
                self.clock.elapsed += 3
            finally:
                self.entry_release.set()
                release.set()
                await asyncio.wait_for(running, 5)

        stages = [json.loads(line) for line in self.log.getvalue().splitlines()
                  if json.loads(line)["component"] == "lifecycle"]
        measured = [(item["stage"], item["duration_ms"]) for item in stages
                    if item["stage"] in ("session", "cleanup", "drained")
                    and item["outcome"] == "succeeded"]
        self.assertEqual(measured, [("session", 2000), ("cleanup", 3000), ("drained", 3000)])

    async def test_reports_fatal_without_text_when_first_failure_is_falsy(self) -> None:
        """Given a falsy fatal and later cleanup fault; When draining; Then keep identity."""
        failure = PrivateFailure("https://user:password@private.invalid/?token=secret")
        with (patch.object(self.scheduler, "start", side_effect=failure),
              patch.object(DispatchClient, "aclose", side_effect=LookupError("later-private")),
              self.assertRaises(PrivateFailure) as raised):
            await asyncio.wait_for(self.runtime.run(), 5)

        self.assertIs(raised.exception, failure)
        stages = [json.loads(line) for line in self.log.getvalue().splitlines()
                  if json.loads(line)["component"] == "lifecycle"]
        self.assertEqual([(item["stage"], item["outcome"], item["reason"]) for item in stages
                          if item["stage"] in ("stopping", "drained")],
                         [("stopping", "started", "fatal"), ("drained", "failed", "fatal")])
        for private in ("password", "private.invalid", "secret", "later-private", "PrivateFailure"):
            self.assertNotIn(private, self.log.getvalue())

    async def test_omits_preflight_success_when_session_entry_fails(self) -> None:
        """Given failed destination preflight; When entry fails; Then report no invented success."""
        failure = FalsyFailure("private-preflight")
        with (patch.object(DispatchClient, "validate_destination", side_effect=failure),
              self.assertRaises(FalsyFailure)):
            await asyncio.wait_for(self.runtime.run(), 5)

        stages = [json.loads(line) for line in self.log.getvalue().splitlines()
                  if json.loads(line)["component"] == "lifecycle"]
        self.assertEqual([(item["stage"], item["outcome"]) for item in stages], [
            ("beginning", "started"), ("configuration", "succeeded"), ("session", "started"),
            ("stopping", "started"), ("session", "failed"), ("cleanup", "started"),
            ("cleanup", "succeeded"), ("drained", "failed"),
        ])
        self.assertFalse(self.path.exists())
        self.assertNotIn("private-preflight", self.log.getvalue())

    async def test_opens_no_logger_when_configuration_or_network_preflight_fails(self) -> None:
        """Given early rejection; When run is attempted; Then leave sanitized stderr to CLI."""
        for boundary in ("check_configuration_text", "preflight_network"):
            with self.subTest(boundary=boundary):
                from relay_engine.application.runtime import Runtime

                runtime = Runtime(self.config_path, session_factory=self.factory)
                with (patch(f"relay_engine.application.runtime.{boundary}",
                            side_effect=ConfigurationError("network", "private")),
                      patch("relay_engine.application.runtime_services.open_json_logger") as logger,
                      self.assertRaises(ConfigurationError)):
                    await runtime.run()
                logger.assert_not_called()
        self.assertEqual(self.log.getvalue(), "")

    async def test_preserves_fixed_metrics_when_readonly_probe_succeeds(self) -> None:
        """Given DEBUG and SQLite; When metrics probe returns; Then trace its actual result."""
        running = await self.start_runtime()
        try:
            for _ in range(13):
                interval = await asyncio.wait_for(self.clock.heartbeats.get(), 5)
                self.clock.advance(interval)
            await asyncio.wait_for(self.clock.heartbeats.get(), 5)
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)

        records = [json.loads(line) for line in self.log.getvalue().splitlines()]
        detail = [item for item in records if item.get("stage") == "metrics"]
        self.assertEqual(len(detail), 1)
        self.assertEqual((detail[0]["outcome"], detail[0]["duration_ms"]), ("succeeded", 0))
        aggregates = [item for item in records if item["component"] == "metrics"]
        self.assertEqual(len(aggregates), 1)
        self.assertEqual(aggregates[0]["counts"]["inbound_pending"], 0)

    async def test_uses_runtime_collector_when_retention_returns_zero(self) -> None:
        """Given the real maintenance loop; When an empty batch returns; Then use Runtime DEBUG."""
        running = await self.start_runtime()
        try:
            interval = await asyncio.wait_for(self.clock.retentions.get(), 5)
            self.clock.advance(interval)
            await asyncio.wait_for(self.clock.retentions.get(), 5)
        finally:
            self.runtime.stop()
            await asyncio.wait_for(running, 5)

        records = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertEqual([(item["outcome"], item["item_count"]) for item in records
                          if item.get("stage") == "retention"],
                         [("started", 100), ("succeeded", 0)])

    async def test_emits_no_metrics_success_when_readonly_probe_fails(self) -> None:
        """Given a failed gauge probe; When metrics are due; Then preserve fatal without ACK."""
        failure = FalsyFailure("https://user:secret@private.invalid/")
        with patch("relay_engine.application.runtime_monitoring.open_operations_reader",
                   side_effect=failure):
            running = await self.start_runtime()
            try:
                for _ in range(12):
                    interval = await asyncio.wait_for(self.clock.heartbeats.get(), 5)
                    self.clock.advance(interval)
                with self.assertRaises(FalsyFailure) as raised:
                    await asyncio.wait_for(running, 5)
            finally:
                self.runtime.stop()
                await asyncio.gather(running, return_exceptions=True)

        self.assertIs(raised.exception, failure)
        records = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertFalse(any(item.get("stage") == "metrics" for item in records))
        self.assertNotIn("secret", self.log.getvalue())
