import json
import os
import select
import signal
import stat
import unittest
from dataclasses import asdict
from pathlib import Path
from tempfile import mkdtemp

from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlState
from relay_engine.domain.ctrl_values import CtrlBusy
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from relay_engine.infrastructure.runtime_identity import process_identity
from tests.application.ctrl_console_fixture import ROOT
from tests.application.ctrl_hangup_fixture import (
    fd_snapshot,
    hangup_console,
    invoke,
    process_facts,
    record_facts,
    subreaper,
)


class ControllingTerminalHangupTests(unittest.TestCase):
    def test_recovers_same_live_launch_when_controlling_terminal_physically_hangs_up(self) -> None:
        # Given the actual source REPL owns a controlling terminal and starts an empty Runtime.
        workspace = Path(mkdtemp(prefix='ctrl-hangup-', dir=ROOT / 'runtime'))
        print(f'Hangup evidence: {workspace.relative_to(ROOT)}', flush=True)
        (workspace / 'runtime').mkdir(mode=0o700)
        (workspace / 'tmp').mkdir(mode=0o700)
        config = workspace / 'runtime/config.yaml'
        config.write_text('schema_version: 1\nstorage: {sqlite_path: runtime/inbox.db}\n')
        config.chmod(0o600)
        descriptors_before = fd_snapshot()
        with subreaper(workspace), hangup_console(workspace) as console:
            terminal = console.terminal
            terminal.prompt()
            controller = process_facts(terminal.process.pid)
            record_facts(workspace, 'controller-before', controller)
            self.assertEqual(controller.session, controller.pid)
            self.assertEqual(controller.group, controller.pid)
            self.assertEqual(controller.tty, os.fstat(console.slave.fileno()).st_rdev,
                             'REPL has no actual controlling terminal')
            self.assertEqual(controller.foreground_group, controller.group)
            self.assertEqual(os.tcgetpgrp(console.master.fileno()), controller.group)
            terminal.command('start --environment-only --wait-seconds 15', b'"ready": true')
            with open_ctrl_files(workspace) as files:
                state = files.read(CtrlState)
                assert state is not None
                registration = files.read(CtrlChild, launch_id=state.launch_id)
                intent = files.read(CtrlIntent, launch_id=state.launch_id)
                assert registration is not None and registration.readiness is not None
                assert intent is not None
                child_pid = registration.identity.pid
                before = process_facts(child_pid)
                record_facts(workspace, 'managed-before', before)
                self.assertEqual(before.parent, controller.pid)
                self.assertEqual(before.session, child_pid)
                self.assertEqual(before.group, child_pid)
                self.assertNotEqual(before.session, controller.session)
                self.assertEqual(before.tty, 0)
                self.assertEqual(before.stdin, '/dev/null')
                output = (workspace / 'runtime/notify_bot_ctrl/launches'
                          / state.launch_id / 'output.log')
                self.assertEqual(before.stdout, str(output))
                self.assertEqual(before.stderr, str(output))
                self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
                (workspace / 'registration-before.json').write_text(
                    registration.model_dump_json(indent=2))
                (workspace / 'intent-before.json').write_text(intent.model_dump_json(indent=2))
                with CtrlProcesses(files).open(state.launch_id) as handle:
                    self.assertEqual(handle.identity, registration.identity)
                    self.assertIsNone(handle.wait(0))
                    # When the sole master is physically closed, the kernel hangs up the TTY.
                    hung_up = select.poll()
                    hung_up.register(console.slave.fileno(), select.POLLHUP)
                    console.disconnect()
                    events = hung_up.poll(5000)
                    self.assertTrue(any(flags & select.POLLHUP for _, flags in events))
                    self.assertEqual(os.read(console.slave.fileno(), 1), b'')
                    controller_code = console.exited()
                    (workspace / 'hangup.json').write_text(json.dumps({
                        'slave_poll_events': events, 'slave_read_eof': True,
                        'actual_controller_returncode': controller_code,
                        'master_closed': console.master.closed,
                    }, indent=2))
                    self.assertEqual(controller_code, -signal.SIGHUP)
                    # Then the identical child/reservation survives and a fresh CLI recovers it.
                    self.assertIsNone(handle.wait(0))
                    self.assertEqual(process_identity(child_pid), registration.identity)
                    after = process_facts(child_pid)
                    record_facts(workspace, 'managed-after-hangup', after)
                    self.assertEqual(after.parent, os.getpid())
                    self.assertEqual(after.session, before.session)
                    self.assertEqual(after.tty, 0)
                    with files.lock('reservation', launch_id=state.launch_id) as held:
                        self.assertEqual(held, CtrlBusy('reservation'))
                    for arguments in (('process', 'status'), ('recover',)):
                        report = invoke(workspace, *arguments)
                        self.assertEqual(report.launch_id, state.launch_id)
                        self.assertEqual(report.process, 'running')
                        self.assertTrue(report.ready)
                        self.assertFalse(report.physical_exit)
                        self.assertFalse(report.reservation_released)
                    self.assertEqual(files.read(CtrlChild, launch_id=state.launch_id), registration)
                    self.assertEqual(files.read(CtrlIntent, launch_id=state.launch_id), intent)
                    self.assertEqual(process_identity(child_pid), registration.identity)
                    report = invoke(workspace, 'stop', '--wait-seconds', '20')
                    self.assertTrue(report.stopped)
                    self.assertTrue(report.physical_exit)
                    self.assertTrue(report.reservation_released)
                    self.assertEqual(report.exit_code, 'unknown')
                    self.assertIsNotNone(handle.wait(20))
                with files.lock('reservation', launch_id=state.launch_id) as released:
                    assert isinstance(released, CtrlLock)
                    self.assertEqual(released.identity, registration.reservation)
                database = Path(intent.database_path).stat()
                self.assertEqual(asdict(registration.readiness.database),
                                 {'device': database.st_dev, 'inode': database.st_ino})
                self.assertEqual(len(tuple(output.parent.parent.iterdir())), 1)
        descriptors_after = fd_snapshot()
        (workspace / 'cleanup.json').write_text(json.dumps({
            'fds_before': descriptors_before, 'fds_after': descriptors_after,
            'controller_proc_exists': Path(f'/proc/{controller.pid}').exists(),
            'managed_proc_exists': Path(f'/proc/{child_pid}').exists(),
            'master_closed': console.master.closed, 'slave_closed': console.slave.closed,
        }, indent=2))
        self.assertEqual(descriptors_after, descriptors_before)
        self.assertFalse(Path(f'/proc/{controller.pid}').exists())
        self.assertFalse(Path(f'/proc/{child_pid}').exists())
        self.assertTrue(console.master.closed)
        self.assertTrue(console.slave.closed)
