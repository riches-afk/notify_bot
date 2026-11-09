import asyncio
import sqlite3
from contextlib import aclosing, closing
from unittest import IsolatedAsyncioTestCase

import httpx

from relay_engine.application.blocking_send_runner import ExecutorBlockingSendRunner
from relay_engine.clients.apprise_client import AppriseClient
from relay_engine.domain.client_options import AppriseOptions
from relay_engine.domain.errors import SendError
from relay_engine.domain.models import DeliveryRequest, TextContent
from relay_engine.infrastructure.sdk_logging import SdkLoggingGuard
from relay_engine.infrastructure.secrets import SecretResolver
from tests.manual.receipt_ledger import receipt_ledger
from tests.manual.receipt_sink import receipt_sink


def request(receipt: str, target: str) -> DeliveryRequest:
    return DeliveryRequest(
        delivery_id="delivery", event_id="event", route_id="route", target_id=target,
        destination={"url_env": target.upper()}, content=TextContent(text=receipt),
    )


class ReceiptSinkTests(IsolatedAsyncioTestCase):
    async def test_counts_distinct_deliveries_when_actual_sdk_duplicates_receipts(self) -> None:
        """Given two real JSON listeners; When SDK sends repeats; Then only counters persist."""
        with receipt_ledger() as ledger, receipt_sink(ledger, "first") as first, receipt_sink(
            ledger, "second",
        ) as second, SdkLoggingGuard():
            runner = ExecutorBlockingSendRunner(2)
            client = AppriseClient(AppriseOptions(timeout_seconds=3), SecretResolver({
                "FIRST": first.url, "SECOND": second.url,
            }), runner)

            async with aclosing(runner), aclosing(client):
                for receipt, target in (("http-00000", "first"), ("http-00000", "second"),
                                        ("http-00000", "first"), ("ws-00000", "second")):
                    await client.send(request(receipt, target))

            counts = ledger.counts()
            self.assertEqual((counts.attempts, counts.deliveries, counts.receipts), (4, 3, 2))
            self.assertEqual(ledger.attempts("http-00000", "first"), 2)
            self.assertEqual(ledger.counts("second").deliveries, 2)
            self.assertEqual(len(ledger.rows(limit=2)), 2)
            with closing(sqlite3.connect(ledger.path)) as connection:
                columns = [row[1] for row in connection.execute("PRAGMA table_info(receipts)")]
            self.assertEqual(columns, ["receipt", "target", "attempts"])
            self.assertEqual((first.request_count, second.request_count), (2, 2))
            self.assertEqual((tuple(first.errors), tuple(second.errors)), ((), ()))
        self.assertFalse(first.thread.is_alive())
        self.assertFalse(second.thread.is_alive())
        self.assertFalse(ledger.path.exists())

    async def test_records_before_release_when_failure_response_is_gated(self) -> None:
        """Given a gated 500; When the SDK enters; Then durable arrival precedes unknown failure."""
        with receipt_ledger() as ledger, receipt_sink(ledger, "first") as sink, SdkLoggingGuard():
            sink.status = 500
            sink.gate.release.clear()
            runner = ExecutorBlockingSendRunner(1)
            client = AppriseClient(AppriseOptions(timeout_seconds=3),
                                   SecretResolver({"FIRST": sink.url}), runner)
            async with aclosing(runner), aclosing(client):
                sending = asyncio.create_task(client.send(request("ws-00001", "first")))
                try:
                    self.assertTrue(await asyncio.to_thread(
                        ledger.wait_for_attempts, 1, timeout_seconds=2,
                    ))
                    self.assertTrue(await asyncio.to_thread(sink.gate.entered.wait, 2))
                    self.assertEqual(ledger.attempts("ws-00001", "first"), 1)
                    self.assertFalse(sending.done())
                finally:
                    sink.gate.release.set()

                with self.assertRaises(SendError) as raised:
                    await sending

                self.assertEqual((raised.exception.category, raised.exception.code),
                                 ("unknown", "send_unknown"))
                self.assertIsNone(raised.exception.retry_after_seconds)
                self.assertTrue(sink.gate.finished.is_set())

    async def test_bounds_errors_when_invalid_or_oversized_notifications_arrive(self) -> None:
        """Given malformed requests; When sent repeatedly; Then reject without retaining bodies."""
        with receipt_ledger() as ledger, receipt_sink(ledger, "first", error_limit=2) as sink:
            async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
                for _ in range(4):
                    response = await client.post(sink.http_url, json={"message": "not-a-receipt"})
                    self.assertEqual(response.status_code, 400)
                response = await client.post(sink.http_url, content=b"x" * 4097)

            self.assertEqual(response.status_code, 413)
            self.assertEqual((sink.error_count, len(sink.errors)), (5, 2))
            self.assertEqual(ledger.counts().attempts, 0)
            self.assertEqual(set(sink.errors), {"notification", "body_limit"})

    async def test_drains_handler_when_context_exits_with_response_gate_held(self) -> None:
        """Given a held response; When the fixture exits; Then release and join its live handler."""
        with receipt_ledger() as ledger:
            async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                with receipt_sink(ledger, "first") as sink:
                    sink.gate.release.clear()
                    sending = asyncio.create_task(client.post(
                        sink.http_url, json={"message": "http-00001"},
                    ))
                    self.assertTrue(await asyncio.to_thread(sink.gate.entered.wait, 2))

                response = await sending

            self.assertEqual(response.status_code, 200)
            self.assertTrue(sink.gate.finished.is_set())
            self.assertFalse(sink.thread.is_alive())
            self.assertEqual(ledger.attempts("http-00001", "first"), 1)
