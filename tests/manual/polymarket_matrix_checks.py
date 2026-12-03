from dataclasses import dataclass
from hashlib import sha256
from typing import Final

from pydantic import TypeAdapter

from relay_engine.domain.models import InboundMessage, TextContent
from relay_engine.domain.polymarket import PolymarketCheckpoint
from tests.manual.phase7_control_io import JSON_RECORD, SqlRows, rows
from tests.manual.polymarket_matrix_data import A, B, C, Digest
from tests.manual.polymarket_matrix_fixture import PipelineFixture
from tests.manual.polymarket_matrix_trace import MatrixTrace

STRING: Final = TypeAdapter(str)


@dataclass(frozen=True, slots=True)
class Intake:
    event_ids: tuple[str, ...]
    delivery_ids: tuple[str, ...]
    checkpoint: SqlRows


def check_intake(fixture: PipelineFixture, digests: tuple[Digest, ...]) -> Intake:
    snapshot = fixture.snapshot
    snapshots = rows(fixture.database,
                     "SELECT config_hash, rules_json FROM routing_snapshots LIMIT 2")
    assert snapshots == (
        (snapshot.config_hash, snapshot.rules_json),
    ), "historical_snapshot"
    events = rows(fixture.database, "SELECT id, source_id, external_id, dedup_key, payload_json, "
                  "route_config_hash, status FROM incoming_events ORDER BY external_id LIMIT 5")
    assert len(events) == len(digests), "intake_event_count"
    event_ids = []
    for revision, (record, digest) in enumerate(zip(events, digests, strict=True), 1):
        identifier, source, external, dedup, payload, config_hash, status = record
        assert source == "top10" and external == dedup == digest.external_id(revision), "event_id"
        assert config_hash == snapshot.config_hash and status == "routed", "event_snapshot"
        message = InboundMessage.model_validate_json(STRING.validate_python(payload))
        assert message.content == digest.content, "input_digest_body"
        assert (message.id, message.source_id, message.dedup_key, message.route_config_hash) == (
            identifier, source, dedup, config_hash,
        ), "payload_identity"
        event_ids.append(STRING.validate_python(identifier))
    assert len(set(event_ids)) == len(digests), "distinct_durable_occurrences"
    checkpoint = rows(fixture.database, "SELECT source_id, checkpoint_json, updated_at_ms "
                      "FROM source_state LIMIT 2")
    assert len(checkpoint) == 1 and checkpoint[0][0] == "top10", "checkpoint_source"
    parsed = PolymarketCheckpoint.model_validate_json(STRING.validate_python(checkpoint[0][1]))
    assert parsed == PolymarketCheckpoint(
        version=1, revision=len(digests), last_signature=digests[-1].signature,
    ), "checkpoint_revision"
    deliveries = rows(fixture.database, "SELECT id, event_id, route_id, target_id, client_id, "
                      "content_json, destination_json FROM deliveries ORDER BY event_id LIMIT 5")
    expected = dict(zip(event_ids, digests, strict=True))
    assert len(deliveries) == len(digests), "delivery_count"
    delivery_ids = []
    for identifier, event_id, route, target, client, content, destination in deliveries:
        assert (route, target, client) == (
            "digest", "room", fixture.ready.client_id,
        ), "delivery_binding"
        body = TextContent.model_validate_json(STRING.validate_python(content))
        assert body == expected[STRING.validate_python(event_id)].content, "delivery_body"
        assert JSON_RECORD.validate_json(STRING.validate_python(destination)) == {
            "url_env": "MATRIX_ROOM",
        }, "delivery_destination"
        delivery_ids.append(STRING.validate_python(identifier))
    return Intake(tuple(event_ids), tuple(delivery_ids), checkpoint)


def check_final(fixture: PipelineFixture, trace: MatrixTrace) -> None:
    intake = check_intake(fixture, (A, B, A, C))
    assert rows(fixture.database, "SELECT status, COUNT(*) FROM deliveries GROUP BY status") == (
        ("succeeded", 4),
    ), "settled_deliveries"
    records = rows(fixture.database, "SELECT e.external_id, a.attempt_no, a.outcome, a.error_code "
                   "FROM delivery_attempts a JOIN deliveries d ON d.id=a.delivery_id "
                   "JOIN incoming_events e ON e.id=d.event_id ORDER BY e.external_id, a.attempt_no "
                   "LIMIT 7")
    assert records == (
        (A.external_id(1), 1, "success", None),
        (B.external_id(2), 1, "unknown", "send_unknown"),
        (B.external_id(2), 2, "success", None),
        (A.external_id(3), 1, "success", None),
        (C.external_id(4), 1, "dead", "send_permanent"),
        (C.external_id(4), 2, "success", None),
    ), "durable_attempt_history"
    assert rows(fixture.database, "SELECT COUNT(*) FROM delivery_attempts "
                "WHERE finished_at_ms IS NULL") == ((0,),), "unfinished_attempt"
    assert rows(fixture.database, "SELECT state, requeue_count FROM dead_letters LIMIT 2") == (
        ("requeued", 1),
    ), "dlq_history"
    transactions = {"relay-" + sha256(identifier.encode()).hexdigest()
                    for identifier in intake.delivery_ids}
    assert set(trace.rooms) == transactions and len(trace.rooms) == 5, "durable_room_transactions"
    repeated = "relay-" + sha256(STRING.validate_python(rows(
        fixture.database, "SELECT d.id FROM deliveries d JOIN incoming_events e ON e.id=d.event_id "
        "WHERE e.external_id=?", (B.external_id(2),),
    )[0][0]).encode()).hexdigest()
    assert trace.rooms.count(repeated) == 2, "same_retry_transaction"
    assert len(trace.shares) == len(set(trace.shares)) == 5, "fresh_share_transactions"
    assert trace.lost_acks == 1 and trace.counts["plaintext_room"] == 0, "encrypted_only"
