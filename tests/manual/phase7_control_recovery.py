import signal
import sqlite3
from contextlib import closing
from functools import partial
from pathlib import Path
from time import CLOCK_BOOTTIME, clock_gettime_ns

from pydantic import TypeAdapter

from relay_engine.domain.runtime_status import FileIdentity, RuntimeSnapshot
from tests.manual.phase7_control_fixture import control_fixture
from tests.manual.phase7_control_io import (
    JSON_RECORD,
    ControlReport,
    assert_checkpoints,
    checkpoints,
    identities,
    rows,
    scan_private_output,
    succeeded,
    wait_condition,
    wait_gate,
)


def expire_persisted_send_lease(database: Path) -> None:
    """TEST CLOCK INJECTION: expire only persisted send leases, never IDs/payloads/graphs."""
    with closing(sqlite3.connect(database)) as connection, connection:
        changed = connection.execute(
            "UPDATE deliveries SET lease_until_ms=1 WHERE status='sending'",
        ).rowcount
        assert changed == 1


def physical_identity(database: Path) -> FileIdentity:
    info = database.stat()
    return FileIdentity(info.st_dev, info.st_ino)


async def crash_backup_control(relay_path: Path) -> ControlReport:
    async with control_fixture(relay_path) as fixture:
        original = fixture.database
        backup = original.with_name("online-backup.sqlite3")
        gate = fixture.config.sinks[1].gate
        gate.release.clear()
        try:
            async with fixture.running() as crashed:
                await wait_condition(crashed, gate.entered.is_set)
                await wait_condition(crashed, lambda: rows(original,
                    "SELECT target_id, status, COUNT(*) FROM deliveries "
                    "GROUP BY target_id, status ORDER BY target_id, status") == (
                        ("first", "succeeded", 2), ("second", "pending", 1),
                        ("second", "sending", 1),
                    ))
                await wait_condition(crashed, lambda: fixture.config.http.request_count >= 1)
                old_ids, old_checkpoint = identities(original), checkpoints(original)
                assert_checkpoints(original)
                held = rows(original, "SELECT id FROM deliveries WHERE status='sending'")[0][0]
                assert isinstance(held, str)
                status = await fixture.status(health=True)
                assert status.healthy and status.runtime is not None
                old_runtime = status.runtime
                assert old_runtime.identity.pid == crashed.pid
                backup_output = await fixture.command(("db", "backup", "--output", str(backup)))
                assert backup_output.returncode == 0
                assert JSON_RECORD.validate_json(backup_output.stdout) == {"result": "completed"}
                assert identities(backup) == old_ids and checkpoints(backup) == old_checkpoint
                assert physical_identity(backup) != physical_identity(original)
                lock = original.parent / f".{original.name}.runtime" / "owner.lock"
                lock_identity = physical_identity(lock)
                crashed.send_signal(signal.SIGKILL)
                assert await crashed.wait() == -signal.SIGKILL
                scan_private_output(crashed, fixture.canaries)
                dead = await fixture.status(health=True)
                assert not dead.healthy and dead.runtime is None
                assert dead.database.sending_deliveries == 1
                snapshot_path = original.parent / f".{original.name}.runtime" / "snapshot.json"
                snapshot = TypeAdapter(RuntimeSnapshot).validate_json(snapshot_path.read_bytes())
                assert snapshot.identity.pid == crashed.pid and snapshot.phase == "running"
                assert 0 <= clock_gettime_ns(CLOCK_BOOTTIME) - snapshot.sampled_boottime_ns < (
                    15_000_000_000
                ), "dead PID must fail health even with a fresh sidecar"
        finally:
            gate.release.set()
        await wait_gate(gate.finished)
        assert fixture.ledger.counts("first").attempts == 2
        assert fixture.ledger.counts("second").attempts == 1
        children = [crashed]
        for database in (original, backup):
            config = fixture.read_config()
            fixture.write_config(config.model_copy(update={
                "storage": config.storage.model_copy(update={"sqlite_path": str(database)}),
            }))
            if database == backup:
                assert not (database.parent / f".{database.name}.runtime").exists()
                cold = await fixture.status(health=True)
                assert not cold.healthy and cold.runtime is None
                assert cold.database.sending_deliveries == 1
            expire_persisted_send_lease(database)
            assert identities(database) == old_ids and checkpoints(database) == old_checkpoint
            previous_requests = fixture.config.http.request_count
            previous_connections = fixture.config.ws.producer.connections

            def acquired_new_source_io(
                requests: int = previous_requests, connections: int = previous_connections,
            ) -> bool:
                return (fixture.config.http.request_count > requests
                        and fixture.config.ws.producer.connections > connections)

            async with fixture.running() as recovered:
                children.append(recovered)
                await wait_condition(recovered, partial(succeeded, database, 4))
                await wait_condition(recovered, acquired_new_source_io)
                assert fixture.config.http.records[-1].cursor == 1
                assert identities(database) == old_ids
                assert_checkpoints(database)
                assert rows(database, "SELECT attempt_no, outcome, error_code "
                            "FROM delivery_attempts "
                            "WHERE delivery_id=? ORDER BY attempt_no", (held,)) == (
                                (1, "unknown", "lease_expired"), (2, "success", None),
                            )
                assert rows(database, "SELECT COUNT(*) FROM dead_letters") == ((0,),)
                live = await fixture.status(health=True)
                assert live.healthy and live.runtime is not None
                assert live.runtime.identity.pid == recovered.pid
                assert live.runtime.run_id != old_runtime.run_id
                assert live.runtime.database == physical_identity(database)
                if database == original:
                    assert physical_identity(lock) == lock_identity
                assert fixture.ledger.counts("first").attempts == 2
                await fixture.stop(recovered)
            assert not (await fixture.status(health=True)).healthy
        assert fixture.ledger.counts().deliveries == 4
        assert fixture.ledger.counts("second").attempts == 5
        assert identities(original) == identities(backup) == old_ids
        assert succeeded(original, 4) and succeeded(backup, 4)
        return fixture.report("sigkill_lease_backup_restore", tuple(children))
