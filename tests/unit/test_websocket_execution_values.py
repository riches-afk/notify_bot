from dataclasses import FrozenInstanceError, fields, replace
from unittest import TestCase

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import MAX_EVENT_BYTES, JsonValue
from relay_engine.domain.websocket_execution import WebSocketExecutionSettings


class WebSocketExecutionValueTests(TestCase):
    def test_uses_bounded_defaults_when_execution_settings_are_created(self) -> None:
        """Given bound required fields; When composing settings; Then retain bounded defaults."""
        settings = WebSocketExecutionSettings("wss://example.test/feed", "payload", "json")

        self.assertEqual((settings.url, settings.content_path, settings.content_kind),
                         ("wss://example.test/feed", "payload", "json"))
        self.assertEqual((settings.literal_headers, settings.secret_headers, settings.subprotocols),
                         ((), (), ()))
        self.assertEqual((settings.subscription_json, settings.external_id_path), (None, None))
        self.assertEqual((settings.connect_timeout_seconds, settings.heartbeat_seconds,
                          settings.close_timeout_seconds), (10, 25, 5))
        self.assertEqual((settings.max_event_bytes, settings.max_message_bytes,
                          settings.reconnect_max_seconds), (MAX_EVENT_BYTES, 1_048_576, 60))

    def test_retains_bound_values_when_execution_limits_are_lowered(self) -> None:
        """Given operational overrides; When composing settings; Then retain bound controls."""
        settings = WebSocketExecutionSettings(
            "ws://127.0.0.1/feed", "body", "text",
            literal_headers=(("Accept", "application/json"),),
            secret_headers=(("Authorization", "FEED_AUTH"),), subprotocols=("events", "json"),
            subscription_json={"subscribe": ["notices"]}, external_id_path="event.id",
            connect_timeout_seconds=0.5, heartbeat_seconds=0.25, close_timeout_seconds=0.125,
            max_event_bytes=1, max_message_bytes=1, reconnect_max_seconds=1,
        )

        self.assertEqual((settings.url, settings.content_path, settings.content_kind),
                         ("ws://127.0.0.1/feed", "body", "text"))
        self.assertEqual((settings.literal_headers, settings.secret_headers, settings.subprotocols),
                         ((("Accept", "application/json"),), (("Authorization", "FEED_AUTH"),),
                          ("events", "json")))
        self.assertEqual((settings.subscription_json, settings.external_id_path),
                         ({"subscribe": ["notices"]}, "event.id"))
        self.assertEqual((settings.connect_timeout_seconds, settings.heartbeat_seconds,
                          settings.close_timeout_seconds, settings.max_event_bytes,
                          settings.max_message_bytes, settings.reconnect_max_seconds),
                         (0.5, 0.25, 0.125, 1, 1, 1))

    def test_rejects_timeout_when_any_deadline_is_nonpositive_or_nonfinite(self) -> None:
        """Given unusable timeouts; When composing settings; Then reject each deadline."""
        settings = WebSocketExecutionSettings("wss://example.test", "body", "text")

        for field in ("connect_timeout_seconds", "heartbeat_seconds", "close_timeout_seconds"):
            for timeout in (0, -1, float("nan"), float("inf"), -float("inf")):
                with self.subTest(field=field, timeout=timeout):
                    self.assertRaises(ValueConstraintError, replace, settings, **{field: timeout})

    def test_rejects_byte_caps_when_not_supported_positive_integers(self) -> None:
        """Given invalid byte caps; When composing settings; Then reject unsafe limits."""
        settings = WebSocketExecutionSettings("wss://example.test", "body", "text")

        for field, maximum in (("max_event_bytes", MAX_EVENT_BYTES),
                               ("max_message_bytes", 1_048_576)):
            for limit in (0, -1, True, 1.5, maximum + 1):
                with self.subTest(field=field, limit=limit):
                    self.assertRaises(ValueConstraintError, replace, settings, **{field: limit})

    def test_accepts_reconnect_cap_when_a_positive_integer_is_selected(self) -> None:
        """Given positive caps; When composing settings; Then preserve the selected cap."""
        settings = WebSocketExecutionSettings("wss://example.test", "body", "text")

        for cap in (1, 60, 61, 120, 180):
            with self.subTest(cap=cap):
                selected = replace(settings, reconnect_max_seconds=cap)

                self.assertEqual(selected.reconnect_max_seconds, cap)

    def test_rejects_reconnect_cap_when_not_a_positive_integer(self) -> None:
        """Given invalid reconnect caps; When composing settings; Then reject each cap."""
        settings = WebSocketExecutionSettings("wss://example.test", "body", "text")

        for cap in (0, -1, True, False, 1.0, 1.5, "60", None):
            with self.subTest(cap=cap):
                self.assertRaises(ValueConstraintError, replace, settings,
                                  reconnect_max_seconds=cap)

    def test_owns_subscription_when_caller_mutates_nested_input(self) -> None:
        """Given caller-owned nested JSON; When the caller mutates it; Then settings stay intact."""
        channels: list[JsonValue] = ["notices", {"room": [1, None]}]
        subscription: dict[str, JsonValue] = {"subscribe": channels}
        settings = WebSocketExecutionSettings(
            "wss://example.test", "body", "json", subscription_json=subscription,
        )

        channels.append("other")
        subscription["new"] = True

        self.assertEqual(settings.subscription_json,
                         {"subscribe": ["notices", {"room": [1, None]}]})
        self.assertIsNot(settings.subscription_json, subscription)

    def test_isolates_subscription_when_sibling_settings_share_the_original_input(self) -> None:
        """Given settings from shared input; When one nested copy changes; Then isolate siblings."""
        subscription: list[JsonValue] = [{"channels": ["notices"]}]
        first = WebSocketExecutionSettings(
            "wss://example.test", "body", "json", subscription_json=subscription,
        )
        second = replace(first)
        payload = first.subscription_json
        assert isinstance(payload, list)
        nested = payload[0]
        assert isinstance(nested, dict)
        channels = nested["channels"]
        assert isinstance(channels, list)

        channels.append("other")

        self.assertEqual(second.subscription_json, [{"channels": ["notices"]}])
        self.assertEqual(subscription, [{"channels": ["notices"]}])

    def test_retains_json_scalars_when_subscription_is_not_an_object(self) -> None:
        """Given supported JSON scalars; When composing settings; Then preserve their values."""
        subscriptions: tuple[JsonValue, ...] = (None, "subscribe", 0, 1.5, False)

        for subscription in subscriptions:
            settings = WebSocketExecutionSettings(
                "wss://example.test", "body", "json", subscription_json=subscription,
            )

            self.assertEqual(settings.subscription_json, subscription)

    def test_rejects_assignment_when_execution_settings_are_frozen(self) -> None:
        """Given composed settings; When assigning a field; Then retain a frozen slotted value."""
        settings = WebSocketExecutionSettings("wss://example.test", "body", "text")

        with self.assertRaises(FrozenInstanceError):
            setattr(settings, fields(settings)[0].name, "changed")
        self.assertFalse(hasattr(settings, "__dict__"))
