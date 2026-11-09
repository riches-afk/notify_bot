import asyncio
import json
import signal
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_operations import open_operations_reader
from tests.manual.entry_point_fixture import source_entry_point
from tests.manual.loopback_http import https_feed
from tests.manual.loopback_payloads import EventPlan
from tests.manual.loopback_ws import websocket_feed
from tests.manual.receipt_ledger import receipt_ledger
from tests.manual.receipt_sink import receipt_sink

RELAY_PATH = Path(__file__).resolve().parents[2] / "src"


class RuntimeProcessTests(IsolatedAsyncioTestCase):
    async def test_delivers_both_sources_when_real_foreground_bootstrap_runs(self) -> None:
        """Given native HTTPS/WSS and Apprise; When bootstrapped; Then persist and deliver both."""
        async with websocket_feed(EventPlan(total=2)) as websocket:
            with (source_entry_point() as plugin, https_feed(EventPlan(total=2)) as http,
                  receipt_ledger() as ledger, receipt_sink(ledger, "first") as first,
                  receipt_sink(ledger, "second") as second, TemporaryDirectory() as directory):
                path = Path(directory) / "config.yaml"
                database = Path(directory) / "relay.db"
                path.write_text(json.dumps({
                    "schema_version": 1,
                    "storage": {"sqlite_path": str(database)},
                    "sources": [
                        {"id": "http", "plugin": "loopback_http", "interval_seconds": 1,
                         "options": http.options().model_dump(mode="json")},
                        {"id": "ws", "plugin": "ws_json",
                         "options": websocket.options().model_dump(mode="json")},
                    ],
                    "clients": [{"id": "output", "plugin": "apprise"}],
                    "targets": [
                        {"id": "first", "client_id": "output",
                         "destination": {"url_env": "FIRST_URL"}},
                        {"id": "second", "client_id": "output",
                         "destination": {"url_env": "SECOND_URL"}},
                    ],
                    "routes": [{"id": "forward", "source_ids": ["http", "ws"],
                                "processors": [{"plugin": "json_to_text",
                                                "options": {"template": "{receipt}"}}],
                                "target_ids": ["first", "second"]}],
                }), encoding="utf-8")
                environment = plugin.environment(
                    RELAY_PATH, https_ca=http.certificate_path,
                    wss_ca=websocket.server.certificate_path,
                )
                environment.update(FIRST_URL=first.url, SECOND_URL=second.url)
                process = await asyncio.create_subprocess_exec(
                    "timeout", "--kill-after=5s", "35s", sys.executable, "-c",
                    "from pathlib import Path; from relay_engine.bootstrap import run; "
                    "import sys; run(Path(sys.argv[1]))", str(path), cwd=directory,
                    env=environment, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    delivered = await asyncio.to_thread(ledger.wait_for_attempts, 8,
                                                       timeout_seconds=15)
                    process.send_signal(signal.SIGTERM)
                    stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.communicate()

                self.assertTrue(delivered, stderr.decode())
                self.assertEqual(process.returncode, 0, stderr.decode())
                self.assertEqual(stdout, b"")
                self.assertEqual(ledger.counts().deliveries, 8)
                self.assertEqual(ledger.counts().receipts, 4)
                async with open_operations_reader(SqliteSettings(database)) as reader:
                    sample = await reader.sample(1_800_000_000_000)
                self.assertEqual((sample.routed_events, sample.succeeded_deliveries), (4, 8))
                self.assertEqual(sample.pending_events + sample.pending_deliveries
                                 + sample.retry_deliveries + sample.sending_deliveries, 0)
                records = [json.loads(line) for line in stderr.splitlines()]
                self.assertEqual(records[-1]["phase"], "stopped")
                self.assertNotIn(b"synthetic-token", stderr)
                self.assertNotIn(b"https://", stderr)
                self.assertNotIn(b"wss://", stderr)
