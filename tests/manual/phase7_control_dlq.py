import asyncio
from pathlib import Path
from typing import Final

from pydantic import TypeAdapter

from relay_engine.domain.models import JsonValue
from tests.manual.phase7_control_fixture import control_fixture
from tests.manual.phase7_control_io import (
    BODY_CANARY,
    JSON_RECORD,
    ControlReport,
    assert_checkpoints,
    identities,
    log_records,
    rows,
    scan_private_output,
    succeeded,
    wait_condition,
)

LETTERS: Final = TypeAdapter(list[dict[str, JsonValue]])
SUMMARY_KEYS: Final = frozenset({
    "id", "origin_kind", "origin_id", "reason_code", "error_summary", "state", "created_at_ms",
    "requeued_at_ms", "requeue_count",
})
DETAIL_KEYS: Final = SUMMARY_KEYS | {
    "origin_status", "route_attempts", "total_attempts", "latest_attempt_count", "omitted_attempts",
    "attempts_truncated", "attempts",
}
ATTEMPT_KEYS: Final = {
    "attempt_no", "outcome", "error_code", "error_summary", "started_at_ms", "finished_at_ms",
}


async def dlq_privacy_control(relay_path: Path) -> ControlReport:
    async with control_fixture(relay_path, rejected_frame=True) as fixture:
        config = fixture.read_config()
        fixture.write_config(config.model_copy(update={
            "retry": config.retry.model_copy(update={"delivery_max_attempts": 1}),
        }))
        fixture.config.sinks[1].status = 500
        async with fixture.running() as initial:
            await asyncio.wait_for(fixture.config.ws.producer.completed.wait(), 5)
            assert await asyncio.to_thread(fixture.ledger.wait_for_attempts, 4)
            await wait_condition(initial, lambda: rows(fixture.database,
                "SELECT target_id, status, COUNT(*) FROM deliveries "
                "GROUP BY target_id, status ORDER BY target_id") == (
                    ("first", "succeeded", 2), ("second", "dead", 2),
                ))
            original_ids = identities(fixture.database)
            assert_checkpoints(fixture.database)
            assert rows(fixture.database, "SELECT COUNT(*) FROM incoming_events "
                        "WHERE instr(payload_json, ?) > 0", (BODY_CANARY,)) == ((2,),)
            await wait_condition(initial, lambda: any(
                record.get("code") == "frame_rejected" for record in log_records(initial)
            ))
            scan_private_output(initial, fixture.canaries)
            status = await fixture.status(health=True)
            assert status.healthy and status.database.open_delivery_dlq == 2
            assert (await fixture.command(("config", "check"))).returncode == 0
            listing = await fixture.command(("dlq", "list"))
            assert listing.returncode == 0 and listing.stderr == b""
            letters = LETTERS.validate_json(listing.stdout)
            assert len(letters) == 2
            for letter in letters:
                assert set(letter) == SUMMARY_KEYS
                assert (letter["origin_kind"], letter["reason_code"], letter["state"]) == (
                    "delivery", "send_unknown", "open",
                )
                origin = letter["origin_id"]
                assert isinstance(origin, str)
                assert rows(fixture.database, "SELECT target_id FROM deliveries WHERE id=?",
                            (origin,)) == (("second",),)
                identity = letter["id"]
                assert isinstance(identity, str)
                detail_output = await fixture.command(("dlq", "show", identity))
                assert detail_output.returncode == 0
                detail = JSON_RECORD.validate_json(detail_output.stdout)
                assert set(detail) == DETAIL_KEYS
                assert detail["origin_status"] == "dead" and detail["total_attempts"] == 1
                attempts = detail["attempts"]
                assert isinstance(attempts, list) and len(attempts) == 1
                attempt = attempts[0]
                assert isinstance(attempt, dict) and set(attempt) == ATTEMPT_KEYS
                assert (attempt["outcome"], attempt["error_code"]) == ("unknown", "send_unknown")
            await fixture.stop(initial)
            records = tuple(log_records(initial))
            failed = tuple(record for record in records
                           if record.get("operation") == "finish_failure")
            assert len(failed) == 2
            assert {record["delivery_id"] for record in failed} == {
                letter["origin_id"] for letter in letters
            }
            event_ids = {item[0] for item in original_ids}
            assert all(record["event_id"] in event_ids and record["target_id"] == "second"
                       and record["error_code"] == "send_unknown" for record in failed)
        before = fixture.ledger.rows()
        fixture.config.sinks[1].status = 200
        for letter in letters:
            identity = letter["id"]
            assert isinstance(identity, str)
            result = await fixture.command(("dlq", "requeue", identity))
            assert result.returncode == 0
            assert JSON_RECORD.validate_json(result.stdout) == {"result": "requeued"}
        assert fixture.ledger.rows() == before, "requeue sent network traffic"
        queue_output = await fixture.command(("queue", "list"))
        assert queue_output.returncode == 0
        queue = LETTERS.validate_json(queue_output.stdout)
        assert {item["id"] for item in queue} == {letter["origin_id"] for letter in letters}
        assert all(item["status"] == "pending" for item in queue)
        async with fixture.running() as restarted:
            await wait_condition(restarted, lambda: succeeded(fixture.database, 4))
            assert identities(fixture.database) == original_ids
            assert_checkpoints(fixture.database)
            assert fixture.ledger.counts().deliveries == 4
            for receipt in ("http-00000", "ws-00001"):
                assert fixture.ledger.attempts(receipt, "first") == 1
                assert fixture.ledger.attempts(receipt, "second") == 2
            for letter in letters:
                origin = letter["origin_id"]
                identity = letter["id"]
                assert isinstance(origin, str) and isinstance(identity, str)
                assert rows(fixture.database, "SELECT attempt_no, outcome, error_code "
                            "FROM delivery_attempts WHERE delivery_id=? ORDER BY attempt_no",
                            (origin,)) == ((1, "unknown", "send_unknown"), (2, "success", None))
                result = await fixture.command(("dlq", "requeue", identity))
                assert result.returncode == 0
                assert JSON_RECORD.validate_json(result.stdout) == {"result": "already_requeued"}
                final_detail = await fixture.command(("dlq", "show", identity))
                assert final_detail.returncode == 0
                final_state = JSON_RECORD.validate_json(final_detail.stdout)
                assert final_state["origin_status"] == "succeeded"
            assert fixture.ledger.counts("first").attempts == 2
            assert fixture.ledger.counts("second").attempts == 4
            await fixture.stop(restarted)
        assert not (await fixture.status(health=True)).healthy
        assert rows(fixture.database, "SELECT requeue_count, state FROM dead_letters") == (
            (1, "requeued"), (1, "requeued"),
        )
        assert rows(fixture.database, "SELECT COUNT(*) FROM deliveries "
                    "WHERE remote_message_id IS NOT NULL") == ((0,),)
        return fixture.report("dlq_requeue_debug_privacy", (initial, restarted))
