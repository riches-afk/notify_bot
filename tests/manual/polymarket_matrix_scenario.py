import asyncio
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from tests.manual.cli_process import PythonChild
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_peer import MatrixPeer, matrix_peer
from tests.manual.matrix_server import MatrixServer
from tests.manual.phase7_control_io import JSON_RECORD, rows, succeeded, wait_condition
from tests.manual.polymarket_matrix_checks import STRING, Intake, check_final, check_intake
from tests.manual.polymarket_matrix_data import METADATA, A, B, C, Digest
from tests.manual.polymarket_matrix_gamma import GammaFeed
from tests.manual.polymarket_matrix_process import CliDriver
from tests.manual.polymarket_matrix_trace import MatrixTrace


@dataclass(frozen=True, slots=True)
class Providers:
    gamma: GammaFeed
    matrix: MatrixServer
    receiver: MatrixPeer
    trace: MatrixTrace


def source_failure_reported(stderr_path: Path) -> bool:
    """Select Runtime JSONL without parsing the custom Source's module-owned stderr as JSON."""
    with stderr_path.open("rb") as stream:
        return any(
            JSON_RECORD.validate_json(line).get("code") == "poll_failed"
            for line in stream if line.startswith(b"{") and line.endswith(b"\n")
        )


class Scenario:
    def __init__(self, driver: CliDriver, providers: Providers) -> None:
        self.driver = driver
        self.fixture = driver.fixture
        self.providers = providers
        self.checks: list[str] = []
        self.decrypted: list[str] = []

    async def decrypt(self, digest: Digest) -> None:
        peer = self.providers.receiver
        response = await peer.full_sync()
        events = response.rooms.join[self.providers.matrix.room_id].timeline.events
        assert len(events) == 1, "one_native_receiver_event"
        event = events[0]
        assert isinstance(event, RoomMessageText), "native_decryption_type"
        assert event.decrypted and event.body == digest.body, "native_decryption_body"
        self.decrypted.append(sha256(event.body.encode()).hexdigest())

    async def unchanged(self, child: PythonChild, before: Intake) -> None:
        gamma = self.providers.gamma
        gamma.publish("metadata", METADATA)
        await gamma.wait_phase("metadata")
        assert check_intake(self.fixture, (A,)) == before, "metadata_intake_changed"
        assert succeeded(self.fixture.database, 1), "metadata_delivery_changed"
        self.checks.append("metadata_suppressed")
        gamma.publish("stable", A)
        await gamma.wait_phase("stable")
        assert check_intake(self.fixture, (A,)) == before, "stable_intake_changed"
        assert self.providers.trace.counts["room_send"] == 1, "unchanged_room_send"
        self.checks.append("stable_ids_suppressed")
        gamma.publish("failure", B, status=503)
        await gamma.wait_phase("failure")
        await wait_condition(child, lambda: source_failure_reported(child.stderr_path))
        assert check_intake(self.fixture, (A,)) == before, "failed_source_advanced"
        assert source_failure_reported(child.stderr_path), "known_source_failure"
        self.checks.append("source_failure_preserves_checkpoint")

    async def first_run(self) -> Intake:
        gamma = self.providers.gamma
        async with self.driver.daemon() as child:
            async with asyncio.timeout(10):
                await gamma.first_entered.wait()
            assert gamma.first_at - child.started >= 1, "first_poll_not_delayed"
            assert rows(self.fixture.database, "SELECT COUNT(*) FROM incoming_events") == ((0,),)
            gamma.first_release.set()
            await wait_condition(child, lambda: succeeded(self.fixture.database, 1))
            before = check_intake(self.fixture, (A,))
            await self.decrypt(A)
            assert A.parents[0].detail_failure, "optional_detail_fixture"
            self.checks.extend(("first_delayed_tick", "ten_parent_digest",
                                "optional_detail_title_fallback"))
            await self.unchanged(child, before)
            gamma.publish("before_restart", A)
            await gamma.wait_phase("before_restart")
            assert check_intake(self.fixture, (A,)) == before, "pre_restart_identity"
        return before

    async def retry_change(self, child: PythonChild) -> None:
        gamma, trace = self.providers.gamma, self.providers.trace
        trace.lose_next_ack = True
        gamma.publish("change_b", B)
        await wait_condition(child, lambda: rows(
            self.fixture.database, "SELECT COUNT(*) FROM delivery_attempts WHERE outcome='unknown'",
        ) == ((1,),))
        check_intake(self.fixture, (A, B))
        assert self.providers.matrix.timeline_count == 2, "accepted_ack_loss_missing"
        await wait_condition(child, lambda: succeeded(self.fixture.database, 2))
        assert trace.rooms[1] == trace.rooms[2] and trace.shares[1] != trace.shares[2], "retry_tx"
        assert self.providers.matrix.timeline_count == 2, "server_deduplication"
        await self.decrypt(B)
        self.checks.extend(("ordered_membership_change", "ack_loss_unknown_retry",
                            "stable_room_fresh_share_transactions"))

    async def return_a(self, child: PythonChild) -> None:
        self.providers.gamma.publish("return_a", A)
        await wait_condition(child, lambda: succeeded(self.fixture.database, 3))
        intake = check_intake(self.fixture, (A, B, A))
        assert len(set(intake.event_ids)) == 3, "a_b_a_occurrences"
        await self.decrypt(A)
        self.checks.append("a_b_a_revision")

    async def recover(self, child: PythonChild) -> None:
        server, gamma, trace = (self.providers.matrix, self.providers.gamma, self.providers.trace)
        identity = server.provision("receiver", "EXTRA")
        async with matrix_peer(server, identity, self.fixture.root / "extra") as extra:
            wire_before = len(trace.rooms), len(trace.shares)
            histories = rows(self.fixture.database, "SELECT * FROM delivery_attempts "
                             "ORDER BY id LIMIT 7")
            gamma.publish("untrusted_c", C)
            await wait_condition(child, lambda: rows(
                self.fixture.database, "SELECT COUNT(*) FROM dead_letters WHERE state='open'",
            ) == ((1,),))
            baseline = check_intake(self.fixture, (A, B, A, C))
            await gamma.wait_phase("untrusted_c")
            assert (len(trace.rooms), len(trace.shares)) == wire_before, "untrusted_device_send"
            letter = rows(self.fixture.database, "SELECT id, origin_id, reason_code, origin_kind "
                          "FROM dead_letters LIMIT 2")
            assert len(letter) == 1 and letter[0][2:] == ("send_permanent", "delivery")
            letter_id = STRING.validate_python(letter[0][0])
            delivery_id = STRING.validate_python(letter[0][1])
            assert delivery_id in baseline.delivery_ids, "dlq_delivery_identity"
            self.checks.append("untrusted_device_dlq")
            await self.driver.trust(identity.device_id, extra.identity_keys)
            assert (await self.driver.requeue(letter_id))["result"] == "requeued", "requeue"
            await wait_condition(child, lambda: succeeded(self.fixture.database, 4))
            assert check_intake(self.fixture, (A, B, A, C)) == baseline, "requeue_intake_changed"
            assert rows(self.fixture.database, "SELECT * FROM delivery_attempts "
                        "WHERE delivery_id!=? ORDER BY id LIMIT 7", (delivery_id,)) == histories, (
                "succeeded_history_resent"
            )
            assert (await self.driver.requeue(letter_id))["result"] == "already_requeued"
            gamma.publish("final_guard", C)
            await gamma.wait_phase("final_guard")
            assert check_intake(self.fixture, (A, B, A, C)) == baseline, "post_requeue_intake"
            assert rows(self.fixture.database, "SELECT id, origin_id, state, requeue_count "
                        "FROM dead_letters LIMIT 2") == ((letter_id, delivery_id, "requeued", 1),)
            await self.decrypt(C)
            self.checks.extend(("explicit_trust_requeue", "old_dlq_noop"))

    async def execute(self) -> None:
        provisioned = await self.driver.matrix("provision", "--target-id", "room", "--resume")
        assert await self.driver.matrix("inspect") == provisioned, "operator_identity"
        await self.driver.matrix("devices", "--target-id", "room")
        await self.driver.trust("RECEIVER", self.providers.receiver.identity_keys)
        assert self.providers.matrix.timeline_count == 0 and not self.providers.trace.shares
        before = await self.first_run()
        self.providers.gamma.publish("restart", A)
        async with self.driver.daemon() as child:
            await self.providers.gamma.wait_phase("restart")
            assert check_intake(self.fixture, (A,)) == before, "restart_intake_changed"
            assert self.providers.trace.counts["room_send"] == 1, "restart_resent"
            self.checks.append("restart_suppressed")
            await self.retry_change(child)
            await self.return_a(child)
            await self.recover(child)
            check_final(self.fixture, self.providers.trace)
            remotes = rows(self.fixture.database, "SELECT remote_message_id FROM deliveries "
                           "ORDER BY remote_message_id LIMIT 5")
            assert set(remotes) == {
                (item.event.event_id,) for item in self.providers.matrix.timeline
            }, "remote_receipt_reconciliation"
            assert self.providers.gamma.errors == 0, "gamma_query"
            self.checks.extend(("historical_snapshot", "independent_olm_decryption"))
        check_final(self.fixture, self.providers.trace)
        for path in self.fixture.root.rglob("*"):
            assert path.stat().st_mode & 0o077 == 0, "private_state_permissions"
        self.checks.extend(("private_output", "clean_shutdown", "artifact_origins"))
