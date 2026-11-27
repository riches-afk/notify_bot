import asyncio
import json
import signal
import sys
from unittest import IsolatedAsyncioTestCase

from relay_engine.application.ctrl_start import StartRequest
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from tests.application.ctrl_command_fixture import ControllerCase
from tests.application.ctrl_gated_fixture import gated_start
from tests.application.ctrl_stop_fixture import ready_gate


class CtrlCommandObservationTests(ControllerCase):
    def test_preserves_unknown_when_selected_database_has_no_live_runtime_evidence(self) -> None:
        # Given real durable storage without a managed launch or live process observation.
        self.select_config()
        migrated = self.invoke('db', 'migrate')
        self.assertEqual(migrated.returncode, 0, migrated.stderr)

        # When optional external inspection cannot prove any process lifetime.
        result = self.invoke('process', 'status')

        # Then absence of an observation is not reported as proven physical stop.
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['process'], 'unknown')
        self.assertFalse(report['stopped'])
        self.assertFalse(report['physical_exit'])
        self.assertIsNone(report['launch_id'])

    def test_reports_readiness_when_recorded_phase_has_not_settled(self) -> None:
        # Given actual readiness after a timed-out startup, without parent phase publication.
        with open_ctrl_files(self.workspace, create=True) as files, ready_gate(files):
            state = files.read(CtrlState)
            assert state is not None
            self.assertEqual(state.phase, 'starting')

            # When the command reads live process/DB evidence instead of trusting state.phase.
            result = self.invoke('process', 'status')

            # Then report verified running without implicitly reconciling the durable phase.
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report['process'], 'running')
            self.assertTrue(report['ready'])
            self.assertEqual(files.read(CtrlState), state)

    def test_reports_unknown_when_reserved_child_has_not_registered(self) -> None:
        # Given a real child held before registration with an inherited reservation.
        with (open_ctrl_files(self.workspace, create=True) as files,
              gated_start(files, StartRequest(self.config, wait_seconds=0.01)) as gate):
            # When observing/reconciling without inventing registration or readiness.
            for words in (('process', 'status'), ('recover',)):
                result = self.invoke(*words)

                # Then unresolved evidence stays unknown and no duplicate child is created.
                self.assertEqual(result.returncode, 1, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report['process'], 'unknown')
                self.assertFalse(report['ready'])
                self.assertFalse(report['reservation_released'])
                self.assertIsNone(gate.child.wait(0))

    def test_reports_stopping_when_real_interpreter_finalizer_outlives_stop_budget(self) -> None:
        # Given an exact ready child with a controlled physical-exit gate.
        with open_ctrl_files(self.workspace, create=True) as files, ready_gate(files) as gate:
            # When stop expires after Runtime drains and repeated observation cannot finish.
            first = self.invoke('stop', '--wait-seconds', '0.1')
            self.assertEqual(gate.channel.recv(1), b'F')
            results = [first]
            results.extend(self.invoke(*words) for words in (
                ('process', 'status'), ('recover',), ('wait', '--wait-seconds', '0.1'),
                ('stop', '--wait-seconds', '0.1'),
            ))

            # Then every result stays incomplete, repeated stop preserves the live finalizer.
            for result in results:
                self.assertEqual(result.returncode, 1, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report['process'], 'stopping')
                self.assertFalse(report['stopped'])
                self.assertFalse(report['physical_exit'])
                self.assertFalse(report['reservation_released'])
                self.assertEqual(report['next_action'], 'wait')
            gate.channel.sendall(b'Q')
            self.assertEqual(gate.channel.recv(1), b'A')
            self.assertIsNone(gate.child.wait(0))


class CtrlCommandExternalTests(ControllerCase, IsolatedAsyncioTestCase):
    async def test_observes_without_adopting_when_external_runtime_is_active(self) -> None:
        # Given a real external Runtime with no managed launch or foreground reservation.
        self.select_config()
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'relay_engine', 'run', '-c', str(self.config),
            cwd=self.workspace, env=self.environment, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            assert process.stdout is not None
            async with asyncio.timeout(15):
                while b'"phase":"running"' not in await process.stdout.readline():
                    self.assertIsNone(process.returncode)

            # When cold process status observes it and managed start hits real engine ownership.
            status = await asyncio.to_thread(self.invoke, 'process', 'status')
            start = await asyncio.to_thread(self.invoke, 'start', '--wait-seconds', '10')
            print('EXTERNAL', status.stdout.strip(), 'START', start.stdout.strip(),
                  'EXTERNAL_EXIT', process.returncode)

            # Then external remains external/alive; no signal or adoption follows the observation.
            self.assertEqual(status.returncode, 0, status.stderr)
            report = json.loads(status.stdout)
            self.assertEqual(report['process'], 'external')
            self.assertIsNone(report['launch_id'])
            self.assertIn('external', report['next_action'])
            self.assertEqual(start.returncode, 1, start.stdout + start.stderr)
            self.assertIsNone(process.returncode)
            with open_ctrl_files(self.workspace) as files:
                state = files.read(CtrlState)
                assert state is not None
                self.assertEqual(state.phase, 'exited')
        finally:
            with open_ctrl_files(self.workspace) as files:
                await ManagedStop(files).stop(wait_seconds=15)
            if process.returncode is None:
                process.send_signal(signal.SIGINT)
            async with asyncio.timeout(20):
                self.assertEqual(await process.wait(), 0)
