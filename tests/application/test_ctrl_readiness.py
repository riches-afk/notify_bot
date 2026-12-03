import asyncio
import os
from dataclasses import replace
from pathlib import Path
from time import CLOCK_BOOTTIME, clock_gettime_ns
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.application.ctrl_child import ManagedChild
from relay_engine.application.ctrl_readiness import read_start_readiness
from relay_engine.application.ctrl_start import ManagedStart, StartRequest
from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic, ObservationDetail
from relay_engine.domain.ctrl_state import CtrlChild, ReadinessBinding
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.runtime_status import RuntimeSnapshot, TelemetrySample
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from relay_engine.infrastructure.runtime_identity import database_identity, process_identity
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.infrastructure.sqlite_maintenance import migrate_database
from tests.application.ctrl_start_fixture import minimal_config, prepared_launch


@pytest.mark.parametrize('age,ready', [(-1, False), (0, True), (15_000_000_000, True),
                                       (15_000_000_001, False)])
def test_requires_inclusive_freshness_when_exact_child_is_running(
    tmp_path: Path, age: int, ready: bool,
) -> None:
    async def scenario() -> None:
        # Given a real database/owner and its exact registered reservation holder.
        with open_ctrl_files(tmp_path, create=True) as files:
            intent = prepared_launch(files)
            database = Path(intent.database_path)
            with files.lock('reservation', launch_id=intent.launch_id) as reservation:
                assert isinstance(reservation, CtrlLock)
                managed = ManagedChild(files, intent, reservation)
                managed.register()
                await migrate_database(SqliteSettings(database))
                async with open_runtime_owner(database) as owner:
                    snapshot = RuntimeSnapshot(
                        1, owner.run_id, owner.identity, await database_identity(database),
                        'a' * 64, 'running', 1, clock_gettime_ns(CLOCK_BOOTTIME),
                        TelemetrySample(1, (), ()),
                    )
                    await owner.publish(snapshot)
                    await managed.on_running(snapshot)
                    # When status uses an exact controlled CLOCK_BOOTTIME age.
                    with patch('relay_engine.application.operations.clock_gettime_ns',
                               return_value=snapshot.sampled_boottime_ns + age):
                        child = await read_start_readiness(files, CtrlProcesses(files),
                                                            intent.launch_id)
                        from relay_engine.application.ctrl_readiness import observe_start_readiness

                        observed = await observe_start_readiness(
                            files, CtrlProcesses(files), intent.launch_id,
                        )
                    # Then only the inclusive 0..15s interval is ready.
                    assert (child is not None) is ready
                    match observed:
                        case CtrlChild():
                            assert ready
                        case CtrlDiagnostic(detail=ObservationDetail() as detail):
                            assert not ready
                            assert detail.code == ('observation_inconsistent' if age < 0
                                                   else 'observation_stale')
                            assert detail.age_ms == (None if age < 0 else age // 1_000_000)
                            assert detail.budget_ms == 15_000
                        case CtrlDiagnostic():
                            pytest.fail('freshness was not explained by an observation')
                        case unreachable:
                            assert_never(unreachable)
    asyncio.run(scenario())


@pytest.mark.parametrize('case', [
    ('run_id', 'record_binding_mismatch', 'observation'),
    ('process', 'observation_unavailable', 'observation'),
    ('database', 'record_binding_mismatch', 'database'),
    ('phase', 'readiness_pending', 'observation'),
    ('bytes', 'observation_unavailable', 'observation'),
])
def test_rejects_false_readiness_when_sidecar_or_database_is_forged(
    tmp_path: Path,
    case: tuple[Literal['run_id', 'process', 'database', 'phase', 'bytes'], str, str],
) -> None:
    damage, code, resource = case
    async def scenario() -> None:
        # Given the real child-only ready writer bound to one engine run.
        with open_ctrl_files(tmp_path, create=True) as files:
            intent = prepared_launch(files)
            database = Path(intent.database_path)
            with files.lock('reservation', launch_id=intent.launch_id) as reservation:
                assert isinstance(reservation, CtrlLock)
                managed = ManagedChild(files, intent, reservation)
                managed.register()
                await migrate_database(SqliteSettings(database))
                async with open_runtime_owner(database) as owner:
                    snapshot = RuntimeSnapshot(
                        1, owner.run_id, owner.identity, await database_identity(database),
                        'a' * 64, 'running', 1, clock_gettime_ns(CLOCK_BOOTTIME),
                        TelemetrySample(1, (), ()),
                    )
                    await owner.publish(snapshot)
                    await managed.on_running(snapshot)
                    sidecar = database.parent / f'.{database.name}.runtime/snapshot.json'
                    # When previously valid evidence is changed independently.
                    match damage:
                        case 'run_id':
                            sidecar.write_bytes(sidecar.read_bytes().replace(
                                owner.run_id.encode(), b'wrong-run',
                            ))
                        case 'process':
                            sidecar.write_bytes(sidecar.read_bytes().replace(
                                f'"start_ticks":{owner.identity.start_ticks}'.encode(),
                                f'"start_ticks":{owner.identity.start_ticks + 1}'.encode(),
                            ))
                        case 'database':
                            replacement = database.parent / 'replacement.db'
                            await migrate_database(SqliteSettings(replacement))
                            replacement.replace(database)
                        case 'phase':
                            await owner.publish(replace(snapshot, phase='starting'))
                        case 'bytes':
                            sidecar.write_bytes(b'not-json')
                        case unreachable:
                            assert_never(unreachable)
                    result = await read_start_readiness(
                        files, CtrlProcesses(files), intent.launch_id,
                    )
                    from relay_engine.application.ctrl_readiness import observe_start_readiness

                    observed = await observe_start_readiness(
                        files, CtrlProcesses(files), intent.launch_id,
                    )
                    # Then untrusted observations never grant readiness and retain the reason.
                    assert result is None
                    assert isinstance(observed, CtrlDiagnostic)
                    assert (observed.code, observed.resource.kind) == (code, resource)
    asyncio.run(scenario())


def test_does_not_bind_new_run_when_child_already_published_ready(tmp_path: Path) -> None:
    async def scenario() -> None:
        # Given an already pinned run_id for this exact child and database.
        with open_ctrl_files(tmp_path, create=True) as files:
            intent = prepared_launch(files)
            database = Path(intent.database_path)
            with files.lock('reservation', launch_id=intent.launch_id) as reservation:
                assert isinstance(reservation, CtrlLock)
                managed = ManagedChild(files, intent, reservation)
                managed.register()
                await migrate_database(SqliteSettings(database))
                async with open_runtime_owner(database) as owner:
                    snapshot = RuntimeSnapshot(
                        1, owner.run_id, owner.identity, await database_identity(database),
                        'a' * 64, 'running', 1, clock_gettime_ns(CLOCK_BOOTTIME),
                        TelemetrySample(1, (), ()),
                    )
                    await owner.publish(snapshot)
                    await managed.on_running(snapshot)
                    registered = files.read(CtrlChild, launch_id=intent.launch_id)
                    assert registered is not None
                    sidecar = database.parent / f'.{database.name}.runtime/snapshot.json'
                    sidecar.write_bytes(sidecar.read_bytes().replace(
                        owner.run_id.encode(), b'other-run',
                    ))
                    # When a different engine run asks the child writer to rebind readiness.
                    with pytest.raises(CtrlError):
                        await managed.on_running(replace(snapshot, run_id='other-run'))
                    # Then the original binding remains immutable at the child writer boundary.
                    assert files.read(CtrlChild, launch_id=intent.launch_id) == registered
    asyncio.run(scenario())


def test_rejects_healthy_other_process_when_ready_metadata_claims_its_run(tmp_path: Path) -> None:
    async def scenario() -> None:
        # Given an independently live healthy Runtime and another registered reservation owner.
        with open_ctrl_files(tmp_path, create=True) as files:
            processes = CtrlProcesses(files)
            actual = await ManagedStart(files, processes).start(
                StartRequest(minimal_config(tmp_path), wait_seconds=15),
            )
            try:
                assert actual.ready and actual.child is not None
                other = tmp_path / 'other-controller'
                other.mkdir(mode=0o700)
                with open_ctrl_files(other, create=True) as foreign:
                    intent = prepared_launch(foreign, database=tmp_path / 'runtime/inbox.db')
                    with foreign.lock('reservation', launch_id=intent.launch_id) as reservation:
                        assert isinstance(reservation, CtrlLock)
                        managed = ManagedChild(foreign, intent, reservation)
                        managed.register()
                        child = foreign.read(CtrlChild, launch_id=intent.launch_id)
                        assert child is not None
                        foreign.write(child.model_copy(update={
                            'status': 'ready', 'readiness': actual.child.readiness,
                        }), reservation)
                        # When metadata borrows a different healthy process's DB and run_id.
                        observed = await read_start_readiness(
                            foreign, CtrlProcesses(foreign), intent.launch_id,
                        )
                        # Then successful probes and freshness still cannot substitute its identity.
                        assert observed is None
                        from relay_engine.application.ctrl_readiness import observe_start_readiness

                        explained = await observe_start_readiness(
                            foreign, CtrlProcesses(foreign), intent.launch_id,
                        )
                        assert isinstance(explained, CtrlDiagnostic)
                        assert explained.code == 'process_identity_mismatch'
            finally:
                with processes.open(actual.state.launch_id) as handle:
                    handle.terminate()
                    assert handle.wait(15) is not None
                processes.reap()
    asyncio.run(scenario())


def test_refuses_controller_writer_when_ready_record_is_published(tmp_path: Path) -> None:
    # Given a valid-shaped ready record without the child's reservation capability.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        child = CtrlChild(
            version=2, workspace=files.workspace, launch_id=intent.launch_id,
            identity=process_identity(os.getpid()), effective_uid=os.geteuid(),
            reservation=files.workspace.identity, status='ready', registered_at_ms=1,
            readiness=ReadinessBinding(run_id='invented', database=files.workspace.identity),
        )
        # When the controller attempts to publish readiness itself.
        with files.lock() as controller, pytest.raises(CtrlError) as raised:
            assert isinstance(controller, CtrlLock)
            files.write(child, controller)
        # Then T1's reservation-only writer boundary stays intact.
        assert raised.value.category == 'lock'
