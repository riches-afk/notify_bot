from hashlib import sha256

from relay_engine.domain.errors import SendError, SendErrorCategory
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.models import JsonContent, TextContent, TextPresentation, TextSpan
from tests.clients.matrix_fixture import MatrixFixture, request


class FalsyFault(RuntimeError):
    def __bool__(self) -> bool:
        return False


class MatrixClientTests(MatrixFixture):
    async def test_uses_encrypted_port_when_sending_text(self) -> None:
        """Given an encrypted-only session; When sending; Then preserve text and return receipt."""
        body = "  synthetic \u96ea\n\t "

        result = await self.client.send(request(TextContent(text=body)))

        self.assertEqual(result.remote_message_id, "$synthetic-event")
        self.assertEqual(result.metadata, {})
        self.assertEqual(len(self.sessions.calls), 1)
        self.assertEqual(len(self.session.messages), 1)
        self.assertEqual(self.session.messages[0].body, body)
        self.assertEqual(self.session.messages[0].room_id, "!room:example.invalid")

    async def test_rejects_content_when_json_or_empty_text_is_supplied(self) -> None:
        """Given unsupported content; When sending; Then fail without opening a session."""
        for content in (JsonContent(value={"private": "body"}), TextContent(text="")):
            with self.subTest(content=content.kind), self.assertRaises(SendError) as raised:
                await self.client.send(request(content))
            self.assertEqual(raised.exception.category, "permanent")
        self.assertEqual(self.sessions.calls, [])
        self.assertEqual(self.session.messages, [])

    async def test_preserves_transaction_when_delivery_is_retried(self) -> None:
        """Given a transient failure; When caller retries; Then reuse one stable transaction."""
        content = TextContent(text="62.5%", presentation=TextPresentation(spans=(
            TextSpan(text="62.5%", bold=True),
        )))
        delivery = request(content, delivery_id="delivery/retry")
        self.session.failure = MatrixSessionError("transient")
        with self.assertRaises(SendError):
            await self.client.send(delivery)
        self.assertEqual(len(self.session.messages), 1)
        self.session.failure = None

        await self.client.send(delivery)

        expected = "relay-" + sha256(b"delivery/retry").hexdigest()
        self.assertEqual([message.transaction_id for message in self.session.messages],
                         [expected, expected])
        self.assertEqual([(message.body, message.formatted_body)
                          for message in self.session.messages],
                         [("62.5%", "<strong>62.5%</strong>")] * 2)
        self.assertEqual(len(self.sessions.calls), 1)

    async def test_distinguishes_transaction_when_delivery_ids_differ(self) -> None:
        """Given distinct deliveries; When sending each; Then avoid transaction collisions."""
        for delivery_id in ("one", "two"):
            await self.client.send(request(delivery_id=delivery_id))

        self.assertEqual([message.transaction_id for message in self.session.messages], [
            "relay-" + sha256(b"one").hexdigest(), "relay-" + sha256(b"two").hexdigest(),
        ])

    async def test_maps_expected_failure_when_session_rejects_send(self) -> None:
        """Given safe session failures; When sending; Then preserve categories without retries."""
        categories: tuple[SendErrorCategory, ...] = (
            "transient", "rate_limited", "permanent", "unknown",
        )
        for index, category in enumerate(categories, 1):
            self.session.failure = MatrixSessionError(category, 4.5)

            with self.subTest(category=category), self.assertRaises(SendError) as raised:
                await self.client.send(request())

            self.assertEqual((raised.exception.category, raised.exception.retry_after_seconds),
                             (category, 4.5))
            self.assertIsNone(raised.exception.__cause__)
            self.assertEqual(len(self.session.messages), index)

    async def test_maps_expected_failure_when_session_factory_rejects_creation(self) -> None:
        """Given a safe constructor failure; When sending; Then map it without retry or raw text."""
        self.sessions.failure = MatrixSessionError("permanent")

        with self.assertRaises(SendError) as raised:
            await self.client.send(request())

        self.assertEqual(raised.exception.category, "permanent")
        self.assertEqual(len(self.sessions.calls), 1)
        self.assertEqual(self.session.messages, [])

    async def test_propagates_fault_when_session_or_factory_is_buggy(self) -> None:
        """Given unexpected falsy faults; When sending; Then preserve their original identity."""
        for factory_failure in (False, True):
            fault = FalsyFault("synthetic bug")
            self.sessions.failure = fault if factory_failure else None
            self.session.failure = None if factory_failure else fault
            client = self.factory.create(self.factory.options_schema())
            try:
                with self.subTest(factory=factory_failure), self.assertRaises(FalsyFault) as raised:
                    await client.send(request())
                self.assertIs(raised.exception, fault)
            finally:
                await client.aclose()

    async def test_rejects_changed_key_when_session_already_exists(self) -> None:
        """Given an opened session; When its key changes; Then never reuse stale crypto state."""
        await self.client.send(request())
        self.secrets.values["MATRIX_PICKLE_KEY"] += "changed"

        with self.assertRaises(SendError) as raised:
            await self.client.send(request())

        self.assertEqual(raised.exception.code, "client_incompatible")
        self.assertEqual(len(self.session.messages), 1)
        self.assertEqual(len(self.sessions.calls), 1)
