import json
import os
from io import StringIO
from unittest.mock import patch

import anyio
import pytest

from relay_engine.application.runtime import Runtime
from tests.application.polling_fixture import GatedScheduler
from tests.application.polymarket_llm_delivery_data import (
    COMPACT_REPLY,
    COMPACT_TEXT,
    IDENTITY,
    PARENT_TITLE,
    election_page,
)
from tests.application.polymarket_llm_delivery_fixture import PolymarketLlmDeliveryFixture
from tests.infrastructure.llm_debug_fixture import debug_records, diagnostic_text
from tests.infrastructure.llm_fixture import (
    Response,
    choice,
    completion,
    llm_server,
    trust_loopback,
)
from tests.sources.polymarket_fixture import response


class PolymarketLlmDebugRuntimeTests(PolymarketLlmDeliveryFixture):
    async def test_uses_selected_sink_when_native_debug_ignores_engine_threshold(self) -> None:
        # Given default Runtime composition, real SDK calls, and file/stderr logging at both levels.
        cases = ((None, "DEBUG", False), (False, "DEBUG", True), (True, "ERROR", False),
                 (True, "ERROR", True), (True, "DEBUG", True))
        for debug, level, file_output in cases:
            with self.subTest(debug=debug, level=level, file_output=file_output):
                self.path = self.root / f"debug-{debug}-{level}-{file_output}.db"
                self.configure()
                path, log_file = self.path.with_suffix(".yaml"), self.path.with_suffix(".jsonl")
                scheduler, stderr = GatedScheduler(), StringIO()
                with llm_server() as server, pytest.MonkeyPatch.context() as monkeypatch:
                    clients = trust_loopback(monkeypatch, server)
                    text = self.configuration_text().replace(
                        self.server.url + "/v1", server.url + "/v1",
                    ).replace("engine:\n", f"engine:\n  log_level: {level}\n")
                    if debug is not None:
                        text = text.replace("llm:\n", f"llm:\n  debug: {str(debug).lower()}\n")
                    if file_output:
                        text = text.replace("engine:\n", "engine:\n  log_file: " +
                                            json.dumps(str(log_file)) + "\n")
                    path.write_text(text, encoding="utf-8")
                    server.enqueue(Response(completion(
                        choices=choice(message={"role": "assistant", "content": COMPACT_REPLY}),
                        provider_extra={"trace": "native-debug-extra-" + "x" * 9000},
                    )))
                    self.server.enqueue(response(election_page()))
                    runtime = Runtime(path)
                    with (patch.dict(os.environ, {
                              "OUTPUT_URL": "fake://loopback",
                              "LLM_LOOPBACK_KEY": "private-key-canary",
                          }), patch("sys.stderr", stderr),
                          patch("relay_engine.application.streaming.ApsPollingScheduler",
                                scheduler.factory)):
                        # When Runtime schedules acquisition, persists/delivers and drains its sink.
                        async with anyio.create_task_group() as tasks:
                            tasks.start_soon(runtime.run)
                            try:
                                with anyio.fail_after(5):
                                    await scheduler.started.wait()
                                    await scheduler.jobs[0].operation()
                                    request = await self.clients.clients[-1].requests.get()
                            finally:
                                runtime.stop()
                        await runtime.aclose()

                    # Then root debug follows the selected sink even at ERROR.
                    self.assert_durable(request, COMPACT_TEXT, identity=IDENTITY)
                    output = (log_file.read_text(encoding="utf-8") if file_output
                              else stderr.getvalue())
                    records = debug_records(output)
                    if debug is True:
                        self.assertTrue(records, "native Runtime emitted no full LLM diagnostics")
                        texts = diagnostic_text(records)
                        self.assertTrue(any(PARENT_TITLE in item for item in texts))
                        self.assertIn(COMPACT_REPLY, texts)
                        self.assertIn("native-debug-extra-" + "x" * 9000, texts)
                        self.assertEqual({record.node for record in records}, {"summary"})
                        self.assertEqual(len({record.call_id for record in records}), 1)
                    else:
                        self.assertEqual(records, ())
                        self.assertNotIn(PARENT_TITLE, output)
                        self.assertNotIn("native-debug-extra-", output)
                    self.assertNotIn("private-key-canary", output)
                    if level == "ERROR":
                        self.assertEqual({
                            record["component"] for record in (
                                json.loads(line) for line in output.splitlines()
                            ) if record["level"] == "DEBUG"
                        }, {"llm"})
                    if file_output:
                        self.assertEqual(stderr.getvalue(), "")
                    else:
                        self.assertFalse(log_file.exists())
                    self.assertEqual(len(server.records), 1)
                    self.assertTrue(all(client.is_closed for client in clients))
