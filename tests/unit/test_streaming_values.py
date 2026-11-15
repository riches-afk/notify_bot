from dataclasses import FrozenInstanceError, fields, replace
from unittest import TestCase

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import ContentWindowDedup, DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import MAX_EVENT_BYTES
from relay_engine.domain.source_mapping import JsonEventMapping
from relay_engine.domain.streaming import StreamBinding, StreamPolicy


class JsonEventMappingTests(TestCase):
    def test_uses_event_limit_when_optional_mapping_fields_are_omitted(self) -> None:
        """Given required mapping fields; When composing; Then retain bounded defaults."""
        mapping = JsonEventMapping("payload", "json")

        self.assertEqual((mapping.content_path, mapping.content_kind), ("payload", "json"))
        self.assertEqual((mapping.external_id_path, mapping.occurred_at_path,
                          mapping.max_event_bytes), (None, None, MAX_EVENT_BYTES))

    def test_retains_mapping_when_optional_paths_and_lower_limit_are_bound(self) -> None:
        """Given already bound paths and a lower cap; When composing; Then retain every value."""
        mapping = JsonEventMapping("body", "text", "event.id", "event.at", 1)

        self.assertEqual(mapping, JsonEventMapping(
            content_path="body", content_kind="text", external_id_path="event.id",
            occurred_at_path="event.at", max_event_bytes=1,
        ))

    def test_rejects_event_limit_when_not_a_supported_positive_integer(self) -> None:
        """Given unusable event caps; When composing a mapping; Then reject each cap."""
        mapping = JsonEventMapping("payload", "json")

        for limit in (0, -1, True, 1.5, MAX_EVENT_BYTES + 1):
            with self.subTest(limit=limit):
                self.assertRaises(ValueConstraintError, replace, mapping, max_event_bytes=limit)


class StreamingValueTests(TestCase):
    def test_defaults_to_gap_risk_when_policy_does_not_declare_replay(self) -> None:
        """Given no replay declaration; When binding a stream; Then retain no-replay policy."""
        binding = StreamBinding("feed", "a" * 64, ExternalIdDedup())

        self.assertEqual((binding.policy.replay, binding.policy.reconnect_max_seconds),
                         ("none", 60))

    def test_preserves_policies_when_stream_binding_is_composed(self) -> None:
        """Given either dedup policy and explicit replay; When binding; Then preserve identity."""
        policies: tuple[DedupPolicy, ...] = (ExternalIdDedup(), ContentWindowDedup(30))
        stream_policy = StreamPolicy("checkpoint", 17)

        for policy in policies:
            binding = StreamBinding("feed", "a" * 64, policy, stream_policy)

            self.assertIs(binding.dedup_policy, policy)
            self.assertIs(binding.policy, stream_policy)
            self.assertEqual((binding.source_id, binding.config_hash), ("feed", "a" * 64))

    def test_accepts_reconnect_cap_when_a_positive_integer_is_selected(self) -> None:
        """Given positive reconnect caps; When composing; Then preserve the selected cap."""
        for cap in (1, 60, 61, 120, 180):
            with self.subTest(cap=cap):
                policy = StreamPolicy(reconnect_max_seconds=cap)

                self.assertEqual(policy.reconnect_max_seconds, cap)

    def test_rejects_reconnect_cap_when_not_a_positive_integer(self) -> None:
        """Given invalid reconnect caps; When composing; Then reject before any streaming."""
        policy = StreamPolicy()

        for cap in (0, -1, True, False, 1.0, 1.5, "60", None):
            with self.subTest(cap=cap):
                self.assertRaises(ValueConstraintError, replace, policy, reconnect_max_seconds=cap)

    def test_rejects_assignment_when_mapping_or_stream_values_are_frozen(self) -> None:
        """Given composed values; When assigning fields; Then retain frozen slotted values."""
        values = (JsonEventMapping("body", "text"), StreamPolicy(),
                  StreamBinding("feed", "a" * 64, ExternalIdDedup()))

        for value in values:
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, fields(value)[0].name, None)
            self.assertFalse(hasattr(value, "__dict__"))
