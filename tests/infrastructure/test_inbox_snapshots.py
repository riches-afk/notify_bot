import json
import sqlite3
from dataclasses import replace
from hashlib import sha256

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.inbox import RoutingSnapshot, StorageError
from relay_engine.domain.models import JsonValue
from tests.infrastructure.inbox_fixture import InboxFixture


class InboxSnapshotTests(InboxFixture):
    async def test_rejects_snapshot_when_hash_does_not_identify_the_canonical_rules(self) -> None:
        """Given a forged hash; When persisting; Then reject rather than alias another ruleset."""
        forged = replace(self.snapshot, config_hash="f" * 64)

        with self.assertRaises(ValueConstraintError):
            await self.repository.persist_snapshot(forged)

        self.assertIsNone(await self.repository.load_snapshot(forged.config_hash))

    async def test_rejects_snapshot_when_projection_contains_a_secret_destination(self) -> None:
        """Given a full secret URL; When persisting a forged projection; Then reject it."""
        raw = json.loads(self.snapshot.rules_json)
        raw["targets"][0]["destination"] = {"url": "https://secret/token"}
        rules = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        forged = RoutingSnapshot(sha256(rules.encode()).hexdigest(), rules)

        with self.assertRaises(ValueConstraintError):
            await self.repository.persist_snapshot(forged)

        self.assertIsNone(await self.repository.load_snapshot(forged.config_hash))

    async def test_is_idempotent_when_the_same_snapshot_is_persisted_twice(self) -> None:
        """Given an existing hash; When persisting identical rules; Then preserve creation time."""
        self.now += 100

        await self.repository.persist_snapshot(self.snapshot)

        self.assertEqual(self.scalar("SELECT count(*) FROM routing_snapshots"), 1)
        self.assertEqual(self.scalar("SELECT created_at_ms FROM routing_snapshots"),
                         self.now - 100)

    async def test_rejects_snapshot_when_rule_json_is_nonfinite_or_too_deep(self) -> None:
        """Given unsafe rule operands; When persisting; Then reject before saving the snapshot."""
        deep: JsonValue = {}
        for _ in range(70):
            deep = {"child": deep}
        for value in (float("nan"), deep):
            raw = json.loads(self.snapshot.rules_json)
            raw["routes"][0]["when"] = {
                "content_kind": None,
                "json_field": {"path": "test", "operator": "equals", "value": value}
            }
            rules = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            forged = RoutingSnapshot(sha256(rules.encode()).hexdigest(), rules)

            with self.subTest(value_type=type(value)), self.assertRaises(ValueConstraintError):
                await self.repository.persist_snapshot(forged)

            self.assertIsNone(await self.repository.load_snapshot(forged.config_hash))

    async def test_rejects_update_when_snapshot_mapping_is_modified_directly(self) -> None:
        """Given persisted routing history; When updating rules through SQL; Then reject it."""
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE routing_snapshots SET rules_json = '{}'")

        self.assertEqual(
            await self.repository.load_snapshot(self.snapshot.config_hash), self.snapshot
        )

    async def test_refuses_overwrite_when_an_existing_hash_has_different_rules(self) -> None:
        """Given corrupt historic hash mapping; When saving correct rules; Then signal conflict."""
        self.sql("DROP TRIGGER routing_snapshots_immutable;"
                 "UPDATE routing_snapshots SET rules_json = '{}';")

        with self.assertRaises(StorageError) as failure:
            await self.repository.persist_snapshot(self.snapshot)

        self.assertEqual(failure.exception.category, "snapshot_conflict")
        self.assertEqual(self.scalar("SELECT rules_json FROM routing_snapshots"), "{}")
