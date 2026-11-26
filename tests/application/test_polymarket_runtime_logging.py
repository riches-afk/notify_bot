import asyncio
import json
from collections.abc import Callable
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.application.runtime import Runtime
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.json_log_format import LogLevel
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polling_fixture import GatedScheduler
from tests.application.polymarket_fixture import polymarket_config
from tests.sources.test_polymarket_parse_logging import fallback_parent


class PolymarketRuntimeLoggingTests(IsolatedAsyncioTestCase):
    async def test_reaches_selected_sink_when_default_runtime_reports_fallback(
        self,
    ) -> None:
        """Given a selected sink; When a fallback poll commits; Then it alone receives ERROR."""
        cases: tuple[tuple[LogLevel, bool], ...] = (
            ("INFO", False), ("INFO", True), ("ERROR", False), ("ERROR", True),
        )
        for level, file_output in cases:
            with (self.subTest(level=level, file_output=file_output),
                  TemporaryDirectory() as directory):
                root = Path(directory)
                config = root / "relay.yaml"
                log_file = root / "relay.jsonl"
                config.write_text(json.dumps({
                    "schema_version": 1,
                    "engine": {"log_level": level,
                               "log_file": str(log_file) if file_output else None},
                    "storage": {"sqlite_path": str(root / "relay.db")},
                    "sources": [polymarket_config()],
                }), encoding="utf-8")
                scheduler = GatedScheduler()
                stderr = StringIO()
                runtime = Runtime(config)

                def native(
                    settings: PolymarketSettings, *,
                    on_parse_fallback: Callable[[int], None] | None = None,
                    exclude_tag_ids: frozenset[str] = frozenset(),
                ) -> PolymarketTop10Source:
                    return PolymarketTop10Source(
                        settings, on_parse_fallback=on_parse_fallback,
                        exclude_tag_ids=exclude_tag_ids,
                        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(
                            lambda request: httpx.Response(200, json=[fallback_parent()]),
                        )),
                    )

                with (patch("sys.stderr", stderr),
                      patch("relay_engine.application.streaming.ApsPollingScheduler",
                            scheduler.factory),
                      patch("relay_engine.application.polymarket_factory.PolymarketTop10Source",
                            native)):
                    running = asyncio.create_task(runtime.run())
                    try:
                        await asyncio.wait_for(scheduler.started.wait(), 5)
                        await scheduler.jobs[0].operation()
                    finally:
                        runtime.stop()
                        await asyncio.wait_for(running, 5)

                output = (
                    log_file.read_text(encoding="utf-8") if file_output else stderr.getvalue()
                )
                if file_output:
                    self.assertEqual(stderr.getvalue(), "")
                else:
                    self.assertFalse(log_file.exists())
                self.assertFalse(stderr.closed)
                records = [json.loads(line) for line in output.splitlines()]
                fallbacks = [record for record in records
                             if record.get("code") == "parent_parse_fallback"]
                self.assertEqual(len(fallbacks), 1)
                self.assertEqual((fallbacks[0]["source_id"], fallbacks[0]["level"],
                                  fallbacks[0]["error_code"], fallbacks[0]["parent_ordinal"]),
                                 ("top10", "ERROR", "optional_details_invalid", 1))
                self.assertNotIn("private", output)
                self.assertNotIn("Traceback", output)
                self.assertFalse(any(record.get("code") == "poll_failed" for record in records))
                services = runtime._services
                assert services is not None
                counts = dict(services.telemetry.metric_counts())
                self.assertEqual(counts["source_fetch_success_total"], 1)
                self.assertEqual(counts["source_fetch_errors_total"], 0)
