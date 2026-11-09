import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import FrozenInstanceError, fields, replace
from typing import Literal
from unittest import IsolatedAsyncioTestCase, TestCase

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.runtime_status import (
    FileIdentity,
    OperationCount,
    ProcessIdentity,
    RepositoryOperation,
    RepositoryOutcome,
    RuntimeSnapshot,
    RuntimeStateError,
    SessionObservation,
    SourceStatus,
    TelemetrySample,
)


def runtime_snapshot() -> RuntimeSnapshot:
    identity = ProcessIdentity("boot", 123, 10, FileIdentity(1, 2), FileIdentity(1, 3))
    telemetry = TelemetrySample(100, (OperationCount("commit_batch", 2, 3),),
                                (SourceStatus("feed", None),))
    return RuntimeSnapshot(1, "run", identity, FileIdentity(2, 4), "a" * 64,
                           "running", 101, 500, telemetry)


class RuntimeStatusValueTests(TestCase):
    def test_round_trips_snapshot_when_strict_json_is_used(self) -> None:
        """Given a snapshot; When JSON is decoded strictly; Then retain immutable values."""
        snapshot = runtime_snapshot()
        adapter = TypeAdapter(RuntimeSnapshot)

        restored = adapter.validate_json(adapter.dump_json(snapshot), strict=True)

        self.assertEqual(restored, snapshot)
        self.assertIsInstance(restored.telemetry.operations, tuple)
        self.assertIsInstance(restored.telemetry.sources, tuple)
        self.assertIsNone(restored.telemetry.sources[0].last_success_at_ms)

    def test_rejects_malformed_snapshot_when_json_types_or_fields_are_invalid(self) -> None:
        """Given malformed nested JSON; When decoding strictly; Then reject coercion and extras."""
        valid = TypeAdapter(RuntimeSnapshot).dump_json(runtime_snapshot())
        patches: tuple[tuple[tuple[str, ...], str | int | float | bool | None], ...] = (
            (("version",), 2), (("version",), True), (("version",), 1.0), (("phase",), "idle"),
            (("sampled_at_ms",), "101"), (("sampled_at_ms",), True),
            (("sampled_boottime_ns",), -1), (("run_id",), " "),
            (("config_hash",), "g" * 64), (("identity", "pid"), "123"),
            (("identity", "start_ticks"), 1.5), (("identity", "pid"), 0),
            (("identity", "boot_id"), ""), (("database", "inode"), -1),
            (("identity", "time_namespace", "inode"), True),
            (("telemetry", "as_of_ms"), -1), (("telemetry", "operations"), None),
            (("unexpected",), "private"), (("identity", "unexpected"), "private"),
            (("database", "unexpected"), "private"),
            (("identity", "pid_namespace", "unexpected"), "private"),
            (("telemetry", "unexpected"), "private"),
        )

        for path, invalid in patches:
            data = TypeAdapter(dict[str, JsonValue]).validate_json(valid)
            parent = data
            for part in path[:-1]:
                child = parent[part]
                assert isinstance(child, dict)
                parent = child
            parent[path[-1]] = invalid
            with self.subTest(path=path, invalid=invalid), self.assertRaises(ValidationError):
                TypeAdapter(RuntimeSnapshot).validate_json(json.dumps(data), strict=True)

    def test_rejects_nested_telemetry_when_json_fields_are_unknown_or_coerced(self) -> None:
        """Given invalid nested counters/source data; When decoding JSON; Then fail closed."""
        valid = TypeAdapter(RuntimeSnapshot).dump_json(runtime_snapshot())

        for collection, name, invalid in (
            ("operations", "calls", "2"), ("operations", "affected", -1),
            ("operations", "operation", "other"), ("operations", "payload", "private"),
            ("sources", "last_success_at_ms", True), ("sources", "source_id", ""),
            ("sources", "url", "private"),
        ):
            data = TypeAdapter(dict[str, JsonValue]).validate_json(valid)
            telemetry = data["telemetry"]
            assert isinstance(telemetry, dict)
            entries = telemetry[collection]
            assert isinstance(entries, list)
            entry = entries[0]
            assert isinstance(entry, dict)
            entry[name] = invalid
            with self.subTest(collection=collection, name=name), self.assertRaises(ValidationError):
                TypeAdapter(RuntimeSnapshot).validate_json(json.dumps(data), strict=True)

    def test_rejects_negative_values_when_runtime_measurements_are_composed(self) -> None:
        """Given negative measurements; When composing local values; Then reject each bound."""
        snapshot = runtime_snapshot()
        cases = (
            (snapshot.database, "device"), (snapshot.database, "inode"),
            (snapshot.identity, "start_ticks"), (snapshot, "sampled_at_ms"),
            (snapshot, "sampled_boottime_ns"), (snapshot.telemetry, "as_of_ms"),
            (OperationCount("commit_batch", 1, 0), "calls"),
            (OperationCount("commit_batch", 1, 0), "affected"),
            (SourceStatus("feed", None), "last_success_at_ms"),
            (RepositoryOutcome("finish_success", 0), "affected"),
        )

        for value, name in cases:
            with self.subTest(value=type(value).__name__, name=name):
                self.assertRaises(ValueConstraintError, replace, value, **{name: -1})

    def test_counts_duplicates_when_commit_is_normally_acknowledged(self) -> None:
        """Given an acknowledged mixed batch; When recording its outcome; Then derive duplicates."""
        outcome = RepositoryOutcome("commit_batch", 2, source_id="feed", offered=5)

        self.assertEqual(outcome.duplicates, 3)
        self.assertEqual(RepositoryOutcome("commit_batch", 0, offered=0).duplicates, 0)
        self.assertIsNone(RepositoryOutcome("finish_success", 0).duplicates)

    def test_rejects_offered_count_when_inconsistent_with_operation_or_inserted(self) -> None:
        """Given inconsistent batch accounting; When recording; Then prevent false duplicates."""
        cases: tuple[tuple[RepositoryOperation, int, int], ...] = (
            ("commit_batch", 2, 1), ("commit_batch", 0, -1), ("finish_success", 1, 1),
        )

        for operation, affected, offered in cases:
            with self.subTest(operation=operation), self.assertRaises(ValueConstraintError):
                replace(RepositoryOutcome("commit_batch", 0),
                        operation=operation, affected=affected, offered=offered)

    def test_retains_safe_correlation_when_acknowledged_delivery_is_logged(self) -> None:
        """Given safe delivery metadata; When recording failure; Then retain IDs without payload."""
        outcome = RepositoryOutcome(
            "finish_failure", 1, event_id="event", source_id="feed", route_id="route",
            target_id="target", delivery_id="delivery", attempt_no=2, error_code="send_timeout",
        )

        adapter = TypeAdapter(RepositoryOutcome)
        restored = adapter.validate_json(adapter.dump_json(outcome), strict=True)

        self.assertEqual(restored, outcome)

    def test_rejects_unsafe_correlation_when_ids_or_attempt_ordinal_are_invalid(self) -> None:
        """Given unsafe IDs/ordinals; When recording; Then reject raw URLs and invalid attempts."""
        outcome = RepositoryOutcome("finish_success", 1)

        for name in ("event_id", "source_id", "route_id", "target_id", "delivery_id"):
            for invalid in ("", " ", "https://private.example/token", "line\nbreak"):
                with self.subTest(name=name, invalid=invalid):
                    self.assertRaises(ValueConstraintError, replace, outcome, **{name: invalid})
        with self.assertRaises(ValueConstraintError):
            replace(outcome, attempt_no=0)

    def test_rejects_telemetry_when_inventory_or_counts_are_duplicated_or_mutable(self) -> None:
        """Given duplicate/mutable collections; When sampling; Then reject ambiguous ownership."""
        sample = runtime_snapshot().telemetry

        for name, invalid in (("sources", sample.sources * 2),
                              ("operations", sample.operations * 2),
                              ("sources", list(sample.sources)),
                              ("operations", list(sample.operations))):
            with self.subTest(name=name):
                self.assertRaises(ValueConstraintError, replace, sample, **{name: invalid})

    def test_preserves_error_reference_when_session_observation_is_local(self) -> None:
        """Given a falsy fatal error; When observing a drained session; Then preserve identity."""
        class FalsyError(RuntimeError):
            def __bool__(self) -> bool:
                return False

        error = FalsyError("private")

        observation = SessionObservation("failed", error, True)

        self.assertIs(observation.error, error)
        self.assertTrue(observation.drained)

    def test_rejects_assignment_when_runtime_values_are_shared(self) -> None:
        """Given shared runtime values; When assigning; Then retain frozen slotted ownership."""
        snapshot = runtime_snapshot()
        values = (snapshot, snapshot.identity, snapshot.database, snapshot.telemetry,
                  snapshot.telemetry.operations[0], snapshot.telemetry.sources[0],
                  RepositoryOutcome("commit_batch", 0), SessionObservation("starting", None, False))

        for value in values:
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, fields(value)[0].name, None)
            self.assertFalse(hasattr(value, "__dict__"))

    def test_preserves_error_when_contextlib_restores_traceback(self) -> None:
        """Given a typed mutable runtime error; When crossing contextlib; Then retain identity."""
        @contextmanager
        def managed() -> Iterator[None]:
            yield

        error = RuntimeStateError("ownership")

        with self.assertRaises(RuntimeStateError) as raised, managed():
            raise error

        self.assertIs(raised.exception, error)

    def test_excludes_private_details_when_runtime_error_is_formatted(self) -> None:
        """Given private exception args; When formatting each category; Then use fixed summaries."""
        categories: tuple[Literal["ownership", "identity", "snapshot", "publication"], ...] = (
            "ownership", "identity", "snapshot", "publication",
        )

        for category in categories:
            error = RuntimeStateError(category)
            error.args = ("private URL payload credentials",)

            self.assertEqual(str(error), f"runtime state operation failed: {category}")


class RuntimeErrorAsyncTests(IsolatedAsyncioTestCase):
    async def test_preserves_error_when_async_contextlib_restores_traceback(self) -> None:
        """Given a typed runtime error; When crossing async contextlib; Then retain identity."""
        @asynccontextmanager
        async def managed() -> AsyncIterator[None]:
            yield

        error = RuntimeStateError("publication")

        with self.assertRaises(RuntimeStateError) as raised:
            async with managed():
                raise error

        self.assertIs(raised.exception, error)
