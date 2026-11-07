from unittest.mock import patch

from relay_engine.clients.apprise_api import Apprise, AppriseImproperlyConfigured, NotifyBase
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.models import JsonValue, SendResult
from tests.clients.apprise_fixture import AppriseFixture, request
from tests.clients.sdk_fixture import NotifyJSON


class AppriseDestinationTests(AppriseFixture):
    async def test_rejects_destination_when_reference_shape_is_invalid(self) -> None:
        """Given malformed references; When validating; Then reject without SDK construction."""
        destinations: tuple[dict[str, JsonValue], ...] = (
            {}, {"url_env": ""}, {"url_env": "bad name"}, {"url_env": "9BAD"},
            {"url_env": 42}, {"url_env": "TEST_DESTINATION", "url": "synthetic"},
        )
        with patch.object(Apprise, "instantiate") as instantiate:
            for destination in destinations:
                with self.subTest(destination=destination), self.assertRaises(SendError) as raised:
                    await self.client.validate_destination(destination)
                self.assertEqual(raised.exception.code, "destination_invalid")

        instantiate.assert_not_called()

    async def test_rejects_url_when_invalid_disabled_or_multiple(self) -> None:
        """Given invalid targets; When validating locally; Then return permanent safe errors."""
        urls = (
            "", "not-a-url", "unknown://synthetic", "json://localhost?method=BAD",
            "json://localhost json://localhost", "json://localhost\njson://localhost",
            "json://localhost,json://localhost", '["json://localhost"]',
            "tgram://123456789:synthetic-token/111/222?retry=4",
        )
        for url in urls:
            self.environment["TEST_DESTINATION"] = url
            with self.subTest(url=url), self.assertRaises(SendError) as raised:
                await self.client.validate_destination({"url_env": "TEST_DESTINATION"})
            self.assertEqual((raised.exception.category, raised.exception.code),
                             ("permanent", "destination_invalid"))
        self.assertEqual(self.server.records.qsize(), 0)

    async def test_rejects_disabled_service_when_sdk_plugin_is_disabled(self) -> None:
        """Given a disabled public plugin; When validating; Then reject before network."""
        with patch.object(NotifyJSON, "enabled", False), self.assertRaises(SendError) as raised:
            await self.client.validate_destination({"url_env": "TEST_DESTINATION"})

        self.assertEqual(raised.exception.code, "destination_invalid")

    async def test_accepts_nested_uri_when_single_url_contains_one_in_query(self) -> None:
        """Given a single URL with nested URI data; When validating; Then don't invent a ban."""
        self.environment["TEST_DESTINATION"] += "?-callback=https://example.invalid/path"

        await self.client.validate_destination({"url_env": "TEST_DESTINATION"})

        self.assertEqual(self.server.records.qsize(), 0)

    async def test_maps_missing_secret_when_provider_rejects_reference(self) -> None:
        """Given no synthetic secret; When sending; Then expose only a safe permanent code."""
        self.environment.clear()

        with self.assertRaises(SendError) as raised:
            await self.client.send(request())

        self.assertEqual((raised.exception.category, raised.exception.code),
                         ("permanent", "secret_missing"))
        self.assertIsNone(raised.exception.__cause__)

    async def test_propagates_defect_when_constructor_raises_unexpected_error(self) -> None:
        """Given an SDK constructor bug; When validating; Then don't disguise it as a target."""
        for defect in (ValueError("synthetic defect"), TypeError("synthetic defect")):
            with (
                self.subTest(defect=type(defect)),
                patch.object(Apprise, "instantiate", side_effect=defect),
                self.assertRaises(type(defect)),
            ):
                await self.client.validate_destination({"url_env": "TEST_DESTINATION"})

    async def test_maps_known_configuration_error_when_sdk_rejects_constructor(self) -> None:
        """Given a documented SDK configuration error; When validating; Then sanitize it."""
        with (
            patch.object(Apprise, "instantiate",
                         side_effect=AppriseImproperlyConfigured("synthetic-secret-marker")),
            self.assertRaises(SendError) as raised,
        ):
            await self.client.validate_destination({"url_env": "TEST_DESTINATION"})

        self.assertEqual(raised.exception.code, "destination_invalid")
        self.assertNotIn("synthetic-secret-marker", str(raised.exception))

    async def test_rejects_manager_when_single_notifier_cannot_be_added(self) -> None:
        """Given a rejected SDK add; When validating; Then don't proceed with an empty manager."""
        with patch.object(Apprise, "add", return_value=False), self.assertRaises(SendError):
            await self.client.validate_destination({"url_env": "TEST_DESTINATION"})

    async def test_avoids_notify_when_destination_is_only_validated(self) -> None:
        """Given valid local construction; When validating; Then don't notify or preflight."""
        with patch.object(NotifyBase, "notify", side_effect=AssertionError("validation notify")):
            await self.client.validate_destination({"url_env": "TEST_DESTINATION"})

        self.assertEqual(self.server.records.qsize(), 0)

    async def test_rejects_work_when_client_is_closed(self) -> None:
        """Given a closed client; When validating or sending; Then reject without closing runner."""
        await self.client.aclose()
        with self.assertRaises(ValueConstraintError):
            await self.client.validate_destination({"url_env": "TEST_DESTINATION"})
        with self.assertRaises(ValueConstraintError):
            await self.client.send(request())

        result = await self.runner.run(SendResult)

        self.assertIsNone(result.remote_message_id)
