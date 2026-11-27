import io
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from hashlib import sha256
from pathlib import Path
from time import monotonic_ns
from unittest import TestCase
from unittest.mock import patch

import anyio

from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.cli_ctrl import main
from relay_engine.contracts.ctrl_process import ProcessExit
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState
from relay_engine.infrastructure import ctrl_spawn
from relay_engine.infrastructure.ctrl_files import CtrlFiles, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import OwnedChild
from tests.application.ctrl_console_fixture import ConsoleLaunch, console_process
from tests.application.ctrl_stop_fixture import ready_gate
from tests.manual.ctrl_acceptance_fixture import (
    CHECKPOINT,
    EXTERNAL_ID,
    SOURCE,
    acceptance_workspace,
    persist_pending,
)
from tests.manual.ctrl_acceptance_matrix import create_current_matrix, matrix_files
from tests.manual.ctrl_acceptance_state import inbox_changes, observe_inbox


class CtrlAcceptanceTests(TestCase):
    def test_resumes_persisted_work_when_reload_replaces_a_physically_exited_runtime(self) -> None:
        # Given a real drained Runtime held inside its existing interpreter finalizer.
        with acceptance_workspace() as workspace:
            matrix = create_current_matrix(workspace)
            retained_matrix = matrix_files(matrix)
            descriptors = set(Path('/proc/self/fd').iterdir())
            database = workspace / 'runtime/inbox.db'
            replacements: list[OwnedChild] = []
            with open_ctrl_files(workspace, create=True) as files, ready_gate(files) as gate:
                old = files.read(CtrlChild, launch_id=gate.result.state.launch_id)
                assert old is not None and old.readiness is not None
                original_spawn = ctrl_spawn.spawn

                def spawn_after_exit(current: CtrlFiles, launch_id: str) -> subprocess.Popen[bytes]:
                    exited = gate.child.wait(0)
                    self.assertEqual(exited, ProcessExit(0), 'replacement overlaps old process')
                    assert exited is not None
                    observed_exit = monotonic_ns()
                    child = original_spawn(current, launch_id)
                    replacements.append(OwnedChild(child))
                    (workspace / 'spawn.json').write_text(json.dumps({
                        'old_pid': gate.child.pid, 'old_exit_code': exited.exit_code,
                        'old_exit_observed_ns': observed_exit,
                        'replacement_spawn_returned_ns': monotonic_ns(), 'new_pid': child.pid,
                    }))
                    return child

                def reload_command() -> int:
                    output, errors = io.StringIO(), io.StringIO()
                    try:
                        with (redirect_stdout(output), redirect_stderr(errors),
                              patch.object(ctrl_spawn, 'spawn', spawn_after_exit)):
                            return main(('--workspace', str(workspace), 'reload',
                                         '--wait-seconds', '15'))
                    finally:
                        (workspace / 'reload.stdout').write_text(output.getvalue())
                        (workspace / 'reload.stderr').write_text(errors.getvalue())

                try:
                    with console_process(ConsoleLaunch(workspace)) as console:
                        console.prompt()
                        console.command('config use runtime/config.yaml', b'selection saved')
                        console.command('config preflight --environment-only',
                                        b'local preflight passed')
                        console.command('process status', b'"process": "running"')
                        self.assertEqual(console.finish(), 0)

                    # When the real source CLI reload stops old before launching the fixed child.
                    with (inbox_changes(database) as changes,
                          ThreadPoolExecutor(max_workers=1) as pool):
                        reloaded = pool.submit(reload_command)
                        try:
                            self.assertEqual(gate.channel.recv(1), b'F')
                            self.assertIsNone(gate.child.wait(0))
                            pending = anyio.run(persist_pending, database)
                            before = observe_inbox(database)
                            before.save(workspace / 'pending.json')
                            self.assertEqual(before.statuses,
                                             ((pending.message.id, 'pending', 0, None),))
                            self.assertEqual(before.events[0][1:3], (SOURCE, EXTERNAL_ID))
                            self.assertEqual(tuple(row[:2] for row in before.checkpoints),
                                             ((SOURCE, CHECKPOINT),))
                            self.assertIn(
                                (pending.snapshot.config_hash, pending.snapshot.rules_json),
                                tuple(row[:2] for row in before.snapshots),
                            )
                            self.assertEqual(len(before.snapshots), 2)
                            self.assertEqual(replacements, [])
                            gate.channel.sendall(b'Q')
                            self.assertEqual(gate.channel.recv(1), b'A')
                            held = observe_inbox(database)
                            held.save(workspace / 'held-finalizer.json')
                            self.assertEqual(held, before)
                        finally:
                            if gate.child.wait(0) is None:
                                gate.channel.sendall(b'X')
                        self.assertEqual(reloaded.result(timeout=20), 0,
                                         (workspace / 'reload.stderr').read_text())

                        # Then independent cold rows prove this exact event was really routed.
                        after = changes.routed(pending.message.id, timeout=5)
                    after.save(workspace / 'routed.json')
                    self.assertEqual(after.events, before.events)
                    self.assertEqual(after.snapshots, before.snapshots)
                    self.assertEqual(after.checkpoints, before.checkpoints)
                    self.assertEqual((after.deliveries, after.dead_letters), (0, 0))
                    self.assertEqual(len(replacements), 1)
                    state = files.read(CtrlState)
                    assert state is not None
                    self.assertEqual(state.previous_launch_id, old.launch_id)
                    replacement = files.read(CtrlChild, launch_id=state.launch_id)
                    assert replacement is not None and replacement.readiness is not None
                    self.assertNotEqual(replacement.identity.pid, old.identity.pid)
                    self.assertNotEqual(replacement.readiness.run_id, old.readiness.run_id)
                    self.assertEqual(replacement.readiness.database, old.readiness.database)
                    command = Path(f'/proc/{replacement.identity.pid}/cmdline').read_bytes()
                    (workspace / 'replacement.cmdline').write_bytes(command)
                    self.assertEqual(command.split(b'\0')[1:4],
                                     [b'-P', b'-m', b'relay_engine.cli_ctrl_child'])
                    with console_process(ConsoleLaunch(workspace)) as reopened:
                        reopened.prompt()
                        reopened.command('process status', b'"process": "running"')
                        reopened.command('stop --wait-seconds 10', b'"physical_exit": true')
                        self.assertEqual(reopened.finish(), 0)
                    self.assertEqual(observe_inbox(database), after)
                    self.assertEqual(matrix_files(matrix), retained_matrix)
                    (workspace / 'matrix-preserved.json').write_text(json.dumps({
                        item.name: {'device': item.device, 'inode': item.inode, 'mode': item.mode,
                                    'sha256': sha256(item.content).hexdigest()}
                        for item in retained_matrix
                    }))
                finally:
                    if gate.child.wait(0) is None:
                        gate.channel.sendall(b'X')
                    stopped = anyio.run(partial(ManagedStop(files).stop, wait_seconds=15))
                    self.assertTrue(stopped.stopped)
                    for child in replacements:
                        self.assertEqual(child.wait(15), ProcessExit(0))
            self.assertEqual(set(Path('/proc/self/fd').iterdir()), descriptors)
            (workspace / 'cleanup.json').write_text(json.dumps({
                'old_reaped': gate.child.wait(0) == ProcessExit(0),
                'replacement_reaped': [child.wait(0) == ProcessExit(0) for child in replacements],
                'parent_descriptors_restored': True,
                'controller_processes_reaped_by_console_context': True,
            }))
