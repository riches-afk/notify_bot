import asyncio
import json
import os
from contextlib import redirect_stdout
from io import StringIO
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.application.ctrl_forwarding import SessionSelection
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.cli_ctrl import _legacy, _onboarding
from relay_engine.domain.ctrl_commands import find_command
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_foreground import operation_reservation
from tests.application.ctrl_command_fixture import ControllerCase
from tests.application.ctrl_pty_fixture import controller_pty


def execute(commands: ControllerCommands, *words: str) -> tuple[int, str]:
    command = find_command(words)
    assert command is not None, words
    output = StringIO()
    with redirect_stdout(output):
        result = commands.execute(command, words)
    return result, output.getvalue()


class CtrlCommandOwnershipTests(ControllerCase):
    def test_reaps_owned_children_when_one_session_starts_reloads_and_stops(self) -> None:
        # Given one long-lived command dispatcher and the real process adapter.
        with open_ctrl_files(self.workspace, create=True) as files:
            commands = ControllerCommands(files, CommandParsers(_legacy, _onboarding),
                                          SessionSelection(self.config))
            baseline = len(os.listdir('/proc/self/fd'))
            try:
                started, output = execute(commands, 'start', '--wait-seconds', '10')
                self.assertEqual(started, 0, output)
                old = files.read(CtrlState)
                assert old is not None
                old_child = files.read(CtrlChild, launch_id=old.launch_id)
                assert old_child is not None

                # When the same dispatcher replaces its child and then physically stops it.
                reloaded, output = execute(commands, 'reload', '--wait-seconds', '15')
                self.assertEqual(reloaded, 0, output)
                self.assertEqual(json.loads(output)['previous']['exit_code'], 0)
                self.assertFalse(os.path.exists(f'/proc/{old_child.identity.pid}'))
                current = files.read(CtrlState)
                assert current is not None
                child = files.read(CtrlChild, launch_id=current.launch_id)
                assert child is not None
                stopped, output = execute(commands, 'stop', '--wait-seconds', '10')

                # Then retained wait ownership reports exit 0, reaps both children and closes FDs.
                self.assertEqual(stopped, 0, output)
                self.assertEqual(json.loads(output)['exit_code'], 0)
                self.assertFalse(os.path.exists(f'/proc/{child.identity.pid}'))
                self.assertEqual(len(os.listdir('/proc/self/fd')), baseline)
            finally:
                asyncio.run(ManagedStop(files, commands.processes).stop(wait_seconds=15))
                commands.processes.reap()

    def test_excludes_lifecycle_when_another_foreground_operation_holds_reservation(self) -> None:
        # Given an independent foreground operation holding the real shared reservation.
        with open_ctrl_files(self.workspace, create=True) as files, operation_reservation(files):
            # When lifecycle mutations attempt admission before their application APIs.
            for words in (('start', '-c', str(self.config)), ('reload',), ('stop',),
                          ('wait',), ('recover',)):
                with self.subTest(command=words[0]):
                    result = self.invoke(*words)

                    # Then reject as busy even though the requested no-op would otherwise succeed.
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(json.loads(result.stderr)['category'], 'lock')
            self.assertIsNone(files.read(CtrlState))


class CtrlCommandFinalizerTests(ControllerCase, IsolatedAsyncioTestCase):
    async def test_excludes_all_lifecycle_when_attached_finalizer_retains_reservation(self) -> None:
        # Given a real foreground Runtime held after drain in its interpreter finalizer.
        import signal

        self.select_config()
        async with controller_pty(
            self.workspace, ('run',), self.environment, harness=True,
        ) as child:
            await child.expect(b'"phase":"running"')
            child.interrupt(signal.SIGINT)
            await child.expect(b'foreground finalizer entered')
            try:
                # When each new lifecycle entry attempts admission before physical exit.
                for words in (('stop',), ('reload',), ('recover',), ('wait',)):
                    result = await asyncio.to_thread(self.invoke, *words)

                    # Then the child's independent reservation excludes each operation.
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(json.loads(result.stderr)['category'], 'lock')
                    self.assertIsNone(child.process.returncode)
            finally:
                child.send('release\n')
            self.assertEqual(await child.finish(), 0, child.output)
