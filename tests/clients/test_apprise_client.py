import threading
from unittest.mock import patch

from relay_engine.clients.apprise_api import Apprise, NotifyBase, NotifyFormat, PersistentStoreMode
from relay_engine.domain.client_options import ClientExecutionPolicy
from relay_engine.domain.errors import SendError
from relay_engine.domain.models import JsonContent, SendResult, TextContent
from tests.clients.apprise_fixture import AppriseFixture, request
from tests.clients.sdk_fixture import RequestException, transport_request


class AppriseClientTests(AppriseFixture):
    async def test_rejects_permanently_when_text_body_is_empty(self) -> None:
        """Given an empty body; When sending; Then reject permanently without an HTTP request."""
        with self.assertRaises(SendError) as raised:
            await self.client.send(request(TextContent(text="")))

        self.assertEqual(
            (raised.exception.category, raised.exception.code), ("permanent", "send_permanent"),
        )
        self.assertEqual(self.server.records.qsize(), 0)

    async def test_posts_once_when_loopback_accepts_message(self) -> None:
        """Given a loopback target; When sending; Then use only the direct notifier API."""
        with (
            patch.object(Apprise, "notify", side_effect=AssertionError("top-level notify")),
            patch.object(Apprise, "async_notify", side_effect=AssertionError("async notify")),
            patch.object(NotifyBase, "async_notify", side_effect=AssertionError("SDK worker")),
        ):
            result = await self.client.send(request())

        self.assertEqual(result, SendResult())
        self.assertEqual(self.server.records.qsize(), 1)
        self.assertEqual(self.server.payload()["message"], "synthetic message")

    async def test_maps_unknown_when_http_status_is_failure(self) -> None:
        """Given an HTTP failure; When sending once; Then expose unknown without retry."""
        self.server.status = 500
        self.environment["TEST_DESTINATION"] += "?retry=5&cto=900&rto=900"

        with self.assertRaises(SendError) as raised:
            await self.client.send(request())

        self.assertEqual((raised.exception.category, raised.exception.code),
                         ("unknown", "send_unknown"))
        self.assertIsNone(raised.exception.retry_after_seconds)
        self.assertEqual(self.server.records.qsize(), 1)

    async def test_maps_unknown_when_sdk_catches_request_exception(self) -> None:
        """Given a transport exception; When SDK returns False; Then expose a safe unknown."""
        with (
            patch("apprise.plugins.custom_json.requests.request",
                  side_effect=RequestException("synthetic-secret-exception")) as transport,
            self.assertRaises(SendError) as raised,
        ):
            await self.client.send(request())

        self.assertEqual(raised.exception.code, "send_unknown")
        self.assertNotIn("synthetic-secret", str(raised.exception))
        self.assertEqual(transport.call_count, 1)

    async def test_forces_policy_when_url_overrides_transport_limits(self) -> None:
        """Given hostile URL policy; When sending; Then force timeout and zero SDK retries."""
        self.environment["TEST_DESTINATION"] += "?retry=5&cto=900&rto=0"
        seen: list[tuple[int, tuple[float, float], PersistentStoreMode, bool]] = []
        original = NotifyBase.notify

        def observe(notifier: NotifyBase, *, body: str, title: str,
                    body_format: NotifyFormat) -> bool:
            seen.append((notifier.retry, notifier.request_timeout,
                         notifier.asset.storage_mode, notifier.asset.async_mode))
            return original(notifier, body=body, title=title, body_format=body_format)

        with (
            patch.object(NotifyBase, "notify", new=observe),
            patch("apprise.plugins.custom_json.requests.request", wraps=transport_request) as http,
        ):
            await self.client.send(request())

        self.assertEqual(seen, [(0, (3.0, 3.0), PersistentStoreMode.MEMORY, False)])
        http.assert_called_once()
        self.assertEqual(http.call_args.kwargs["timeout"], (3.0, 3.0))
        self.assertEqual(self.client.execution_policy, ClientExecutionPolicy(3.0, 2))

    async def test_preserves_text_when_crossing_sdk_boundary(self) -> None:
        """Given trailing whitespace; When sending; Then adapter preserves it, SDK normalizes."""
        text = "  synthetic Unicode \u96ea\n\t "
        seen: list[tuple[str, str, NotifyFormat]] = []
        original = NotifyBase.notify

        def observe(notifier: NotifyBase, *, body: str, title: str,
                    body_format: NotifyFormat) -> bool:
            seen.append((body, title, body_format))
            return original(notifier, body=body, title=title, body_format=body_format)

        with patch.object(NotifyBase, "notify", new=observe):
            await self.client.send(request(TextContent(text=text)))

        self.assertEqual(seen, [(text, "", NotifyFormat.TEXT)])
        self.assertEqual(self.server.payload()["message"], text.rstrip())

    async def test_renders_canonical_json_when_content_is_json(self) -> None:
        """Given nested Unicode JSON; When sending; Then sort keys without ASCII escaping."""
        content = JsonContent(value={"z": [True, None], "a": {"\u96ea": 2, "b": 1}})

        await self.client.send(request(content))

        self.assertEqual(self.server.payload()["message"],
                         '{"a":{"b":1,"\u96ea":2},"z":[true,null]}')

    async def test_resolves_fresh_secret_when_validating_then_sending(self) -> None:
        """Given changed synthetic secret mapping; When sending; Then don't reuse validation URL."""
        await self.client.validate_destination({"url_env": "TEST_DESTINATION"})
        self.assertEqual(self.server.records.qsize(), 0)
        self.environment["TEST_DESTINATION"] = "not-a-url"

        with self.assertRaises(SendError) as raised:
            await self.client.send(request())

        self.assertEqual(raised.exception.code, "destination_invalid")
        self.assertEqual(self.server.records.qsize(), 0)

    async def test_runs_secret_lookup_in_worker_when_validating(self) -> None:
        """Given an injected provider; When validating; Then resolve only in physical worker."""
        threads: list[int] = []
        original = self.client._secrets.get

        def get(name: str) -> str:
            threads.append(threading.get_ident())
            return original(name)

        with patch.object(self.client._secrets, "get", new=get):
            await self.client.validate_destination({"url_env": "TEST_DESTINATION"})

        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], threading.get_ident())
        self.assertEqual(self.server.records.qsize(), 0)
