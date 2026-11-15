import asyncio
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import BaseModel, ConfigDict

from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_server import matrix_server
from tests.manual.matrix_tofu_runtime_fixture import (
    TofuCliDriver,
    initialize_baseline,
    pin_outsider,
    ready_credentials,
)
from tests.manual.phase7_control_io import rows, succeeded, wait_condition
from tests.manual.polymarket_matrix_checks import check_intake
from tests.manual.polymarket_matrix_data import A, B
from tests.manual.polymarket_matrix_fixture import pipeline_fixture
from tests.manual.polymarket_matrix_gamma import gamma_feed
from tests.manual.polymarket_matrix_process import DaemonExit
from tests.manual.polymarket_matrix_trace import matrix_trace


class TofuRuntimeReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    baseline_present: bool
    decrypted: int
    body_sha256: str | None
    shares: int
    room_writes: int
    permanent_attempts: int
    open_dlq: int
    running_after_dlq: bool
    identity_retained: bool
    credentials_retained: bool
    snapshot_sha256: str
    daemon: DaemonExit


async def run_case(relay_path: Path, *, baseline_present: bool) -> TofuRuntimeReport:
    runtime_root = await asyncio.to_thread(os.path.abspath, "runtime")
    relay_root = await asyncio.to_thread(relay_path.resolve)
    previous = os.umask(0o077)
    try:
        with (
            TemporaryDirectory(dir=runtime_root, prefix="matrix-tofu-runtime-") as directory,
            patch("tempfile.tempdir", directory), matrix_logging_scope(),
        ):
            return await _run_case(relay_root, baseline_present=baseline_present)
    finally:
        os.umask(previous)


async def _run_case(relay_path: Path, *, baseline_present: bool) -> TofuRuntimeReport:
    async with asyncio.timeout(40), gamma_feed() as gamma, matrix_server() as server:
        with pipeline_fixture(relay_path, gamma, server) as fixture:
            receiver_id = server.provision("receiver", "RECEIVER")
            async with matrix_peer(server, receiver_id, fixture.root / "receiver") as receiver:
                ready = ready_credentials(fixture)
                driver = TofuCliDriver(fixture, relay_path, ready)
                await driver.matrix("provision", "--target-id", "room")
                await driver.trust("RECEIVER", receiver.identity_keys)
                if baseline_present:
                    outsider_id = server.provision("outsider", "OUTSIDER")
                    async with matrix_peer(server, outsider_id, fixture.root / "outsider") as peer:
                        keys = peer.identity_keys
                    server.members[outsider_id.user_id] = "leave"
                    pin_outsider(ready, VerifiedMatrixDevice(
                        outsider_id.user_id, outsider_id.device_id, keys["ed25519"],
                        keys["curve25519"],
                    ))
                    server.members["@empty:fixture.invalid"] = "join"
                    initialize_baseline(server, ready)
                identity_before = await driver.matrix("inspect")
                crypto_inode = (fixture.root / "crypto" / "crypto.db").stat().st_ino
                credentials_before = driver.credentials.read_bytes()
                body_hash = None
                with matrix_trace(server) as trace:
                    async with driver.daemon() as child:
                        await gamma.first_entered.wait()
                        gamma.first_release.set()
                        await wait_condition(child, lambda: rows(fixture.database,
                            "SELECT COUNT(*) FROM delivery_attempts "
                            "WHERE finished_at_ms IS NOT NULL",
                        ) == ((1,),))
                        if baseline_present:
                            assert succeeded(fixture.database, 1), "baseline_send_failed"
                            response = await receiver.full_sync()
                            events = response.rooms.join[server.room_id].timeline.events
                            assert len(events) == 1 and isinstance(events[0], RoomMessageText)
                            event = events[0]
                            assert event.decrypted and event.body == A.body, "native_decryption"
                            assert receiver.room_key_count == 1
                            body_hash = sha256(event.body.encode()).hexdigest()
                            wire_before = len(trace.shares), len(trace.rooms)
                            server.members["@outsider:fixture.invalid"] = "join"
                            gamma.publish("outsider_joined", B)
                            await wait_condition(child, lambda: rows(fixture.database,
                                "SELECT COUNT(*) FROM dead_letters WHERE state='open'",
                            ) == ((1,),))
                            intake = check_intake(fixture, (A, B))
                        else:
                            wire_before = (0, 0)
                            intake = check_intake(fixture, (A,))
                        assert rows(fixture.database,
                            "SELECT a.outcome,a.error_code,l.reason_code,l.origin_kind "
                            "FROM delivery_attempts a JOIN dead_letters l "
                            "ON l.origin_id=a.delivery_id WHERE l.state='open'",
                        ) == (("dead", "send_permanent", "send_permanent", "delivery"),), (
                            "required_baseline_permanent_dlq",
                            rows(fixture.database, "SELECT status,COUNT(*) FROM deliveries "
                                 "GROUP BY status"), len(trace.shares), len(trace.rooms),
                        )
                        assert (len(trace.shares), len(trace.rooms)) == wire_before, (
                            "trust_gate_wire"
                        )
                        letter = rows(fixture.database, "SELECT origin_id FROM dead_letters")
                        assert letter[0][0] in intake.delivery_ids
                        gamma.publish("alive_after_dlq", B if baseline_present else A)
                        await gamma.wait_phase("alive_after_dlq")
                        child.ensure_running()
                        assert trace.counts["plaintext_room"] == 0
                    identity_after = await driver.matrix("inspect")
                    retained = identity_before == identity_after and crypto_inode == (
                        fixture.root / "crypto" / "crypto.db"
                    ).stat().st_ino
                    assert retained, "identity_changed"
                    assert driver.credentials.read_bytes() == credentials_before
                    assert rows(fixture.database, "SELECT COUNT(*) FROM dead_letters") == ((1,),)
                    return TofuRuntimeReport(
                        baseline_present=baseline_present, decrypted=int(body_hash is not None),
                        body_sha256=body_hash, shares=len(trace.shares),
                        room_writes=len(trace.rooms),
                        permanent_attempts=1, open_dlq=1, running_after_dlq=True,
                        identity_retained=retained, credentials_retained=True,
                        snapshot_sha256=fixture.snapshot.config_hash, daemon=driver.daemons[0],
                    )
