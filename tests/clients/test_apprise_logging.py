import asyncio
import logging
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from relay_engine.clients.apprise_api import NotifyBase, NotifyFormat
from relay_engine.clients.apprise_client import AppriseClient
from relay_engine.domain.client_options import AppriseOptions
from relay_engine.domain.errors import SendError, ValueConstraintError
from relay_engine.domain.models import SendResult, TextContent
from relay_engine.infrastructure.sdk_logging import SdkLoggingGuard
from tests.application.blocking_fixture import turn
from tests.clients.apprise_fixture import AppriseFixture, request
from tests.clients.logging_fixture import capture_debug, transport_loggers
from tests.clients.sdk_fixture import RequestException, transport_request


class AppriseLoggingTests(AppriseFixture):
    async def test_filters_emitters_when_sdk_worker_logs_transport_secrets(self) -> None:
        """Given direct DEBUG handlers; When the worker logs; Then suppress actual emitters."""
        def emit() -> SendResult:
            for name in ("apprise", *transport_loggers()):
                logging.getLogger(name).debug("synthetic-secret-transport", exc_info=True)
            return SendResult()

        with capture_debug() as captured:
            await self.runner.run(emit)
            await asyncio.to_thread(
                transport_request, "POST",
                self.server.url.replace("json://", "http://") + "/outside-sdk-HTTP-marker",
                timeout=3.0,
            )
            logging.getLogger("relay_sdk_test").debug("application-marker")

        self.assertNotIn("synthetic-secret-transport", captured.getvalue())
        self.assertIn("outside-sdk-HTTP-marker", captured.getvalue())
        self.assertIn("application-marker", captured.getvalue())

    async def test_hides_sdk_data_when_parsing_sending_and_transport_fails(self) -> None:
        """Given SDK DEBUG output; When parse and transport fail; Then retain no sensitive data."""
        self.environment["TEST_DESTINATION"] += "?+Authorization=synthetic-auth-marker"
        self.server.status = 500
        with capture_debug() as captured:
            with self.assertRaises(SendError):
                await self.client.send(request(TextContent(text="synthetic-body-marker")))
            with (
                patch("apprise.plugins.custom_json.requests.request",
                      side_effect=RequestException("synthetic-exception-marker")),
                self.assertRaises(SendError),
            ):
                await self.client.send(request())
            self.environment["TEST_DESTINATION"] = "unknown://synthetic-parse-marker"
            with self.assertRaises(SendError):
                await self.client.validate_destination({"url_env": "TEST_DESTINATION"})
            logging.getLogger("apprise").debug("synthetic-outside-SDK-marker")
            logging.getLogger("relay_sdk_test").debug("application-marker")

        for marker in ("synthetic-token", "synthetic-auth-marker", "synthetic-body-marker",
                       "synthetic-response-marker", "synthetic-exception-marker",
                       "synthetic-parse-marker", "synthetic-outside-SDK-marker"):
            self.assertNotIn(marker, captured.getvalue())
        self.assertIn("application-marker", captured.getvalue())

    async def test_keeps_guard_when_cancelled_physical_tail_logs(self) -> None:
        """Given a blocked notifier; When cancelled repeatedly; Then guard its physical tail."""
        entered = asyncio.Event()
        release = Event()
        loop = asyncio.get_running_loop()

        def notify(notifier: NotifyBase, *, body: str, title: str,
                   body_format: NotifyFormat) -> bool:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("test privacy gate timed out")
            logging.getLogger("requests_oauthlib.oauth2_session").exception(
                "synthetic-tail-secret",
            )
            return True

        with capture_debug() as captured, patch.object(NotifyBase, "notify", new=notify):
            task = asyncio.create_task(self.client.send(request()))
            try:
                await entered.wait()
                task.cancel()
                await turn()
                task.cancel()
                await turn()
                self.assertFalse(task.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        self.assertNotIn("synthetic-tail-secret", captured.getvalue())

    async def test_keeps_application_logs_when_clients_send_concurrently(self) -> None:
        """Given two SDK workers; When sending concurrently; Then only SDK context is hidden."""
        other = AppriseClient(AppriseOptions(), self.client._secrets, self.runner)
        with capture_debug() as captured:
            try:
                await asyncio.gather(self.client.send(request()), other.send(request()))
                logging.getLogger("relay_sdk_test").debug("concurrent-application-marker")
            finally:
                await other.aclose()

        self.assertEqual(self.server.records.qsize(), 2)
        self.assertNotIn("synthetic-token", captured.getvalue())
        self.assertNotIn("synthetic message", captured.getvalue())
        self.assertIn("concurrent-application-marker", captured.getvalue())


class SdkGuardOwnershipTests(TestCase):
    def test_rejects_overlap_when_another_guard_owns_shared_filters(self) -> None:
        """Given a guard owner; When another enters; Then reject without disturbing filters."""
        with SdkLoggingGuard(), self.assertRaises(ValueConstraintError), SdkLoggingGuard():
            self.fail("overlapping SDK guard was accepted")

    def test_restores_own_filters_when_scope_closes(self) -> None:
        """Given existing filters; When guard scope closes; Then preserve only user's state."""
        sdk = logging.getLogger("apprise")
        previous = tuple(sdk.filters)
        user_filter = logging.Filter()
        with SdkLoggingGuard():
            sdk.addFilter(user_filter)

        try:
            self.assertEqual(tuple(sdk.filters), (*previous, user_filter))
        finally:
            sdk.removeFilter(user_filter)

    def test_keeps_handlers_and_levels_when_scope_is_installed(self) -> None:
        """Given application logger state; When entering guard; Then never hijack handlers."""
        root = logging.getLogger()
        sdk = logging.getLogger("apprise")
        before = (tuple(root.handlers), root.level, tuple(sdk.handlers), sdk.level)

        with SdkLoggingGuard():
            actual = (tuple(root.handlers), root.level, tuple(sdk.handlers), sdk.level)

        self.assertEqual(actual, before)
