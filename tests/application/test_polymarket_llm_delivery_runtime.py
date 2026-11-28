import asyncio
import json
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml

from relay_engine.application.runtime import Runtime
from tests.application.polling_fixture import GatedScheduler
from tests.application.polymarket_llm_delivery_data import (
    ALEX_QUESTION,
    CAMILLE_QUESTION,
    COMPACT_TEXT,
    IDENTITY,
    ORIGINAL_TEXT,
    PARENT_TITLE,
    election_page,
)
from tests.application.polymarket_llm_delivery_fixture import PolymarketLlmDeliveryFixture
from tests.sources.polymarket_fixture import response


class PolymarketLlmDeliveryRuntimeTests(PolymarketLlmDeliveryFixture):
    async def test_delivers_compact_summary_when_default_runtime_owns_the_service(self) -> None:
        # Given the actual default Runtime composition and a real-contract service context.
        import relay_engine.application.llm as llm
        from relay_engine.contracts.llm import LlmService

        path = self.root / "relay.yaml"
        path.write_text(self.configuration_text(), encoding="utf-8")
        self.configure()
        scheduler = GatedScheduler()
        entries: list[tuple[Path, Mapping[str, str] | None]] = []
        closed = asyncio.Event()

        @asynccontextmanager
        async def service_context(
            config_path: Path, *, environment: Mapping[str, str] | None = None,
        ) -> AsyncIterator[LlmService]:
            entries.append((config_path, environment))
            try:
                yield self.service
            finally:
                closed.set()

        runtime = Runtime(path)
        self.server.enqueue(response(election_page()))
        with (patch.dict(os.environ, {
                  "OUTPUT_URL": "fake://loopback", "LLM_LOOPBACK_KEY": "private-key-canary",
              }), patch.object(llm, "open_llm", service_context),
              patch("relay_engine.application.streaming.ApsPollingScheduler", scheduler.factory),
              patch("sys.stderr", StringIO())):
            # When Runtime opens its default session and the native scheduled poll executes.
            running = asyncio.create_task(runtime.run())
            try:
                await asyncio.wait_for(scheduler.started.wait(), 5)
                self.assertEqual(self.service.calls, [])
                self.assertFalse(closed.is_set())
                await asyncio.wait_for(scheduler.jobs[0].operation(), 5)
                request = await asyncio.wait_for(self.clients.clients[-1].requests.get(), 5)
            finally:
                runtime.stop()
                await asyncio.wait_for(running, 5)
                await runtime.aclose()
        # Then stored compact content is delivered, and Runtime releases its owned context.
        self.assert_durable(request, COMPACT_TEXT, identity=IDENTITY)
        self.assertEqual(len(self.service.calls), 1)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], path)
        self.assertIs(entries[0][1], os.environ)
        self.assertTrue(closed.is_set())
        self.assertEqual(self.server.records.qsize(), 1)

    async def test_logs_safe_fallback_when_default_runtime_uses_each_sink_and_level(self) -> None:
        # Given INFO, ERROR and DEBUG with both owned-file and stderr sinks.
        import relay_engine.application.llm as llm
        from relay_engine.contracts.llm import LlmService
        from relay_engine.domain.llm_errors import LlmError

        @asynccontextmanager
        async def service_context(
            config_path: Path, *, environment: Mapping[str, str] | None = None,
        ) -> AsyncIterator[LlmService]:
            yield self.service

        self.service.text = "private-output-canary{"
        for level in ("INFO", "ERROR", "DEBUG"):
            for file_output, provider in ((False, False), (True, False), (True, True)):
                with self.subTest(level=level, file_output=file_output, provider=provider):
                    self.path = self.root / f"logs-{level}-{file_output}-{provider}.db"
                    self.service.error = (LlmError(
                        code="rate_limited", status_code=429, attempts=1, retryable=True,
                        stop_reason="attempts_exhausted", last_error_code="rate_limited",
                        retry_after_seconds=1.5,
                    ) if provider else None)
                    self.configure()
                    path = self.path.with_suffix(".yaml")
                    log_file = self.path.with_suffix(".jsonl")
                    document = yaml.safe_load(self.configuration_text())
                    document["engine"].update({"log_level": level,
                                               "log_file": str(log_file) if file_output else None})
                    path.write_text(json.dumps(document), encoding="utf-8")
                    stderr = StringIO()
                    scheduler = GatedScheduler()
                    runtime = Runtime(path)
                    self.server.enqueue(response(election_page()))
                    with (patch.dict(os.environ, {
                              "OUTPUT_URL": "fake://loopback",
                              "LLM_LOOPBACK_KEY": "private-key-canary",
                          }), patch.object(llm, "open_llm", service_context),
                          patch("sys.stderr", stderr),
                          patch("relay_engine.application.streaming.ApsPollingScheduler",
                                scheduler.factory)):
                        # When the native fallback commits and Runtime drains its selected sink.
                        running = asyncio.create_task(runtime.run())
                        try:
                            await asyncio.wait_for(scheduler.started.wait(), 5)
                            await asyncio.wait_for(scheduler.jobs[0].operation(), 5)
                            request = await asyncio.wait_for(
                                self.clients.clients[-1].requests.get(), 5,
                            )
                        finally:
                            runtime.stop()
                            await asyncio.wait_for(running, 5)
                            await runtime.aclose()
                    # Then exactly one bounded ERROR identifies the cause without private text.
                    self.assert_durable(request, ORIGINAL_TEXT, identity=IDENTITY)
                    output = (log_file.read_text(encoding="utf-8") if file_output
                              else stderr.getvalue())
                    if file_output:
                        self.assertEqual(stderr.getvalue(), "")
                    else:
                        self.assertFalse(log_file.exists())
                    records = [json.loads(line) for line in output.splitlines()]
                    fallbacks = [record for record in records
                                 if record.get("code") == "summary_shortening_fallback"]
                    self.assertEqual(len(fallbacks), 1)
                    report = fallbacks[0]
                    failure_code = "llm_error" if provider else "invalid_json"
                    self.assertEqual((report["level"], report["source_id"], report["fallback"],
                                      report["error_code"]), ("ERROR", "feed", True, failure_code))
                    detail = report["detail"]
                    self.assertEqual((detail["failure_code"], detail["parent_count"],
                                      detail["child_count"]), (failure_code, 1, 2))
                    if provider:
                        self.assertEqual((detail["stage"], detail["code"], detail["status_code"],
                                          detail["attempts"], detail["retryable"],
                                          detail["stop_reason"], detail["last_error_code"],
                                          detail["retry_after_seconds"]),
                                         ("call", "rate_limited", 429, 1, True,
                                          "attempts_exhausted", "rate_limited", 1.5))
                    else:
                        self.assertEqual((detail["stage"], detail["json_line"],
                                          detail["json_column"]), ("json", 1, 1))
                    self.assertLessEqual(len(json.dumps(report).encode()), 2048)
                    for private in (PARENT_TITLE, CAMILLE_QUESTION, ALEX_QUESTION,
                                    "private-output-canary", "private-key-canary",
                                    "private-model-canary", "private-response-canary",
                                    self.server.url, "election-winner", "Traceback", "exc_info"):
                        self.assertNotIn(private, output)
                    services = runtime._services
                    assert services is not None
                    counts = dict(services.telemetry.metric_counts())
                    self.assertEqual((counts["source_fetch_success_total"],
                                      counts["source_fetch_errors_total"]), (1, 0))
