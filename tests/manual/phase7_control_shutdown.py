import asyncio
import signal
from pathlib import Path

from tests.manual.phase7_control_fixture import control_fixture
from tests.manual.phase7_control_io import (
    JSON_RECORD,
    ControlReport,
    log_records,
    rows,
    scan_private_output,
    wait_condition,
    wait_gate,
)


async def repeated_signals_control(relay_path: Path) -> ControlReport:
    async with control_fixture(relay_path, grace_seconds=1) as fixture:
        gate = fixture.config.sinks[1].gate
        gate.release.clear()
        try:
            async with fixture.running() as child:
                await wait_condition(child, gate.entered.is_set)
                await wait_condition(child, lambda: rows(fixture.database,
                    "SELECT COUNT(*) FROM deliveries WHERE target_id='first' "
                    "AND status='succeeded'") == ((2,),))
                child.send_signal(signal.SIGTERM)
                try:
                    async with asyncio.timeout(1.25):
                        await child.wait()
                except TimeoutError:
                    child.ensure_running()
                else:
                    raise AssertionError("CLI exited before the gated physical send drained")
                child.send_signal(signal.SIGINT)
                stopping = await fixture.status(health=True)
                assert not stopping.healthy and stopping.runtime is not None
                assert stopping.runtime.phase == "stopping"
                assert stopping.runtime.identity.pid == child.pid
                assert stopping.database.sending_deliveries == 1
                migration = await fixture.command(("db", "migrate"))
                assert migration.returncode == 1
                assert migration.stdout == b""
                assert migration.stderr == b"runtime state operation failed: ownership\n"
                scan_private_output(child, fixture.canaries)
                assert not gate.finished.is_set()
                child.ensure_running()
                gate.release.set()
                assert await child.wait() == 0
                await wait_gate(gate.finished)
                scan_private_output(child, fixture.canaries)
                records = tuple(log_records(child))
                assert any(record.get("source_id") == "stream"
                           and record.get("code") == "gap_risk"
                           and record.get("error_code") == "shutdown" for record in records)
                assert [record["phase"] for record in records if "phase" in record][-2:] == [
                    "stopping", "stopped",
                ]
        finally:
            gate.release.set()
        assert rows(fixture.database, "SELECT outcome, error_code, finished_at_ms "
                    "FROM delivery_attempts a JOIN deliveries d ON a.delivery_id=d.id "
                    "WHERE d.status='sending'") == (("started", None, None),)
        assert rows(fixture.database, "SELECT COUNT(*) FROM delivery_attempts "
                    "WHERE error_code='send_cancelled'") == ((0,),)
        cold = await fixture.status(health=True)
        assert not cold.healthy and cold.runtime is None
        assert cold.database.sending_deliveries == 1 and cold.database.succeeded_deliveries == 2
        sidecar = fixture.database.parent / f".{fixture.database.name}.runtime" / "snapshot.json"
        await asyncio.to_thread(sidecar.write_bytes, b"invalid-test-sidecar")
        invalid = await fixture.status()
        assert not invalid.healthy and invalid.runtime is None
        assert (invalid.database.sending_deliveries,
                invalid.database.succeeded_deliveries) == (1, 2)
        migration = await fixture.command(("db", "migrate"))
        assert migration.returncode == 0
        assert JSON_RECORD.validate_json(migration.stdout) == {"result": "completed"}
        assert fixture.ledger.counts().deliveries == 3
        return fixture.report("repeated_signals_shared_grace_owner", (child,))
