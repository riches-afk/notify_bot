import json
import os
from functools import partial
from pathlib import Path
from typing import Literal
from unittest.mock import patch

import anyio

from relay_engine.application.ctrl_recovery import ManagedRecovery
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.contracts.ctrl_process import ProcessError, ProcessExit
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_command_fixture import ControllerCase
from tests.application.ctrl_console_fixture import ConsoleLaunch, console_process
from tests.application.ctrl_hangup_fixture import fd_snapshot, subreaper
from tests.application.ctrl_reload_fixture import running
from tests.application.ctrl_stop_fixture import ready_gate


class CtrlExitRecoveryTests(ControllerCase):
    def test_restarts_when_durable_exit_outlives_old_pid_observation(self) -> None:
        # Given a real completed launch with physical exit, owned status and durable settlement.
        descriptors = fd_snapshot()
        with (subreaper(self.workspace), open_ctrl_files(self.workspace, create=True) as files,
              running(files) as (processes, old)):
            stopped = anyio.run(partial(ManagedStop(files, processes).stop, wait_seconds=15))
            self.assertTrue(stopped.stopped)
            self.assertEqual(stopped.exit, ProcessExit(0))
            settled = files.read(CtrlState)
            assert settled is not None
            self.assertEqual(settled.phase, 'exited')

            # When the old numeric PID can no longer be observed as the original birth.
            with patch.object(CtrlProcesses, 'observe_exit', side_effect=ProcessError('identity')):
                recovered = anyio.run(ManagedRecovery(files).recover)

            # Then durable exit survives, status stays unknown, and explicit CLI restart works.
            self.assertTrue(recovered.stopped, recovered)
            self.assertEqual(recovered.exit, ProcessExit(None))
            self.assertEqual(files.read(CtrlState), settled)
            print('B1_DURABLE_EXIT', settled.launch_id, recovered.phase, recovered.exit)
            try:
                restarted = self.invoke('start', '-c', 'runtime/config.yaml',
                                        '--wait-seconds', '15')
                print('B1_DURABLE_RESTART', restarted.returncode, restarted.stdout.strip())
                self.assertEqual(restarted.returncode, 0, restarted.stderr or restarted.stdout)
                self.assertTrue(json.loads(restarted.stdout)['ready'])
                current = files.read(CtrlState)
                assert current is not None
                self.assertNotEqual(current.launch_id, old.state.launch_id)
            finally:
                current = files.read(CtrlState)
                if current is not None and current.launch_id != old.state.launch_id:
                    child = files.read(CtrlChild, launch_id=current.launch_id)
                    cleanup = self.invoke('stop', '--wait-seconds', '15')
                    self.assertEqual(cleanup.returncode, 0, cleanup.stderr or cleanup.stdout)
                    if child is not None:
                        pid, status = os.waitpid(child.identity.pid, 0)
                        self.assertEqual((pid, os.waitstatus_to_exitcode(status)),
                                         (child.identity.pid, 0))
                        print('B1_DURABLE_ORPHAN_REAP', pid, os.waitstatus_to_exitcode(status))
        self.assertEqual(fd_snapshot(), descriptors)

    def test_restarts_once_when_reaped_child_exits_before_fresh_recovery(self) -> None:
        self._journey('recover')

    def test_restarts_once_when_child_exits_after_cli_stop_budget(self) -> None:
        self._journey('wait')

    def _journey(self, reconcile: Literal['recover', 'wait']) -> None:
        # Given a registered Runtime and a real finalizer held beyond controller commands.
        descriptors = fd_snapshot()
        with (subreaper(self.workspace), open_ctrl_files(self.workspace, create=True) as files,
              ready_gate(files) as gate):
            old = gate.result.state.launch_id
            launches = self.workspace / 'runtime/notify_bot_ctrl/launches'
            selected = self.invoke('config', 'use', 'runtime/config.yaml')
            self.assertEqual(selected.returncode, 0, selected.stderr)
            if reconcile == 'wait':
                pending = self.invoke('stop', '--wait-seconds', '0.01')
                self.assertEqual(pending.returncode, 1, pending.stderr)
                self.assertEqual(json.loads(pending.stdout)['process'], 'stopping')
            else:
                with gate.starter.processes.open(old) as handle:
                    self.assertTrue(handle.terminate())
            self.assertEqual(gate.channel.recv(1), b'F')
            if reconcile == 'wait':
                blocked = self.invoke('start', '--wait-seconds', '0.01')
                self.assertEqual(blocked.returncode, 1, blocked.stderr)
                self.assertEqual({path.name for path in launches.iterdir()}, {old})
                gate.channel.sendall(b'Q')
                self.assertEqual(gate.channel.recv(1), b'A')
            gate.channel.sendall(b'X')
            if reconcile == 'recover':
                self.assertEqual(gate.child.wait(15), ProcessExit(0))
            else:
                zombie = os.waitid(os.P_PID, gate.child.pid, os.WEXITED | os.WNOWAIT)
                assert zombie is not None
                self.assertEqual(zombie.si_status, 0)

            # When fresh source CLI commands reconcile physical exit and explicitly restart.
            settled = self.invoke(reconcile)
            print('B1_CLI', reconcile, settled.returncode, settled.stdout.strip(), settled.stderr)
            self.assertEqual(settled.returncode, 0, settled.stderr or settled.stdout)
            report = json.loads(settled.stdout)
            self.assertEqual(report['process'], 'exited')
            self.assertTrue(report['physical_exit'] and report['reservation_released'])
            self.assertEqual(report['exit_code'], 'unknown')
            state = files.read(CtrlState)
            assert state is not None
            self.assertEqual(state.phase, 'exited')
            self.assertEqual(gate.child.wait(15), ProcessExit(0))

            try:
                started = self.invoke('start', '--wait-seconds', '15')
                print('B1_CLI start', started.returncode, started.stdout.strip(), started.stderr)
                self.assertEqual(started.returncode, 0, started.stderr or started.stdout)
                current = files.read(CtrlState)
                assert current is not None
                child = files.read(CtrlChild, launch_id=current.launch_id)
                assert child is not None

                # Then exactly one fixed production child replaces the exited launch.
                self.assertNotEqual(current.launch_id, old)
                self.assertEqual({path.name for path in launches.iterdir()},
                                 {old, current.launch_id})
                command = Path(f'/proc/{child.identity.pid}/cmdline').read_bytes().split(b'\0')
                self.assertEqual(command[1:4], [b'-P', b'-m', b'relay_engine.cli_ctrl_child'])
                self.assertEqual(self.invoke('start', '--wait-seconds', '15').returncode, 0)
                self.assertEqual(files.read(CtrlState), current)
                with console_process(ConsoleLaunch(self.workspace)) as reopened:
                    reopened.prompt()
                    reopened.command('process status', b'"process": "running"')
                    self.assertEqual(reopened.finish(), 0)
            finally:
                current = files.read(CtrlState)
                if current is not None and current.launch_id != old:
                    child = files.read(CtrlChild, launch_id=current.launch_id)
                    stopped = self.invoke('stop', '--wait-seconds', '15')
                    self.assertEqual(stopped.returncode, 0, stopped.stderr or stopped.stdout)
                    if child is not None:
                        pid, status = os.waitpid(child.identity.pid, 0)
                        self.assertEqual((pid, os.waitstatus_to_exitcode(status)),
                                         (child.identity.pid, 0))
                        print('B1_ORPHAN_REAP', pid, os.waitstatus_to_exitcode(status))
        self.assertEqual(fd_snapshot(), descriptors)
