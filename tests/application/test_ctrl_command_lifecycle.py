import asyncio
import json

from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from tests.application.ctrl_command_fixture import ControllerCase


class CtrlCommandLifecycleTests(ControllerCase):
    def test_retains_pending_launch_when_start_observation_budget_expires(self) -> None:
        # Given a valid selection and a budget too small to observe actual child readiness.
        self.select_config()
        with open_ctrl_files(self.workspace) as files:
            try:
                # When source-mode start reaches its observation deadline.
                result = self.invoke('start', '--wait-seconds', '0.000001')

                # Then a real reserved launch remains pending instead of a false success or kill.
                self.assertEqual(result.returncode, 1, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report['process'], 'pending')
                self.assertFalse(report['ready'])
                self.assertEqual(report['next_action'], 'wait')
                state = files.read(CtrlState)
                assert state is not None
                self.assertEqual(report['launch_id'], state.launch_id)
            finally:
                self.assertTrue(asyncio.run(ManagedStop(files).stop(wait_seconds=15)).stopped)

    def test_completes_lifecycle_when_source_entrypoint_is_reopened(self) -> None:
        # Given the real source entrypoint and a provider-free selected configuration.
        self.select_config()
        with open_ctrl_files(self.workspace) as files:
            try:
                started = self.invoke('start', '--wait-seconds', '10')
                self.assertEqual(started.returncode, 0, started.stderr)
                old = files.read(CtrlState)
                assert old is not None
                old_child = files.read(CtrlChild, launch_id=old.launch_id)
                assert old_child is not None

                # When independent one-shot controllers inspect, reload, stop and reconcile.
                commands = (('process', 'status'), ('wait', '--wait-seconds', '10'),
                            ('reload', '--wait-seconds', '10'), ('recover',),
                            ('stop', '--wait-seconds', '10'), ('wait', '--wait-seconds', '10'),
                            ('stop', '--wait-seconds', '10'))
                reports = []
                for words in commands:
                    result = self.invoke(*words)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    report = json.loads(result.stdout)
                    reports.append(report)
                    print('CLI', ' '.join(words), result.returncode, result.stdout.strip())

                # Then readiness/physical stop are real and reopened wait statuses remain unknown.
                self.assertEqual([report['process'] for report in reports],
                                 ['running'] * 4 + ['exited'] * 3)
                self.assertNotEqual(reports[2]['launch_id'], old.launch_id)
                self.assertTrue(reports[4]['stopped'])
                self.assertTrue(reports[4]['physical_exit'])
                self.assertTrue(reports[4]['reservation_released'])
                self.assertEqual(reports[4]['exit_code'], 'unknown')
                current = files.read(CtrlState)
                assert current is not None
                child = files.read(CtrlChild, launch_id=current.launch_id)
                assert child is not None and child.readiness is not None
                self.assertNotEqual(child.readiness, old_child.readiness)
            finally:
                stopped = asyncio.run(ManagedStop(files).stop(wait_seconds=15))
                self.assertTrue(stopped.stopped)

    def test_manages_recorded_process_when_yaml_and_selected_credentials_are_deleted(self) -> None:
        # Given a real launch, followed by unavailable current config and selected credentials.
        self.select_config()
        with open_ctrl_files(self.workspace) as files:
            try:
                started = self.invoke('start', '--wait-seconds', '10')
                self.assertEqual(started.returncode, 0, started.stderr)
                credentials = self.workspace / 'runtime/deleted.json'
                credentials.write_text('{}')
                credentials.chmod(0o600)
                selected = self.invoke('credentials', 'use', 'runtime/deleted.json')
                self.assertEqual(selected.returncode, 0, selected.stderr)
                credentials.unlink()
                self.config.unlink()

                # When status/recover/wait/stop use the recorded process and database binding.
                for words in (('process', 'status'), ('recover',), ('wait', '--wait-seconds', '10'),
                              ('stop', '--wait-seconds', '10')):
                    result = self.invoke(*words)

                    # Then neither unavailable input blocks observation or physical stop.
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertNotIn('Traceback', result.stderr)
            finally:
                self.assertTrue(asyncio.run(ManagedStop(files).stop(wait_seconds=15)).stopped)

    def test_preserves_child_when_start_requests_conflicting_binding(self) -> None:
        # Given an existing launch and another valid configuration reference.
        self.select_config()
        other = self.config.with_name('other.json')
        other.write_bytes(self.config.read_bytes())
        with open_ctrl_files(self.workspace) as files:
            try:
                self.assertEqual(self.invoke('start', '--wait-seconds', '10').returncode, 0)
                before = files.read(CtrlState)

                # When requesting a different binding through the real parser/handler.
                result = self.invoke('start', '-c', 'runtime/other.json', '--wait-seconds', '1')

                # Then fail specifically without replacing or signaling the recorded child.
                self.assertEqual(result.returncode, 1)
                self.assertEqual(json.loads(result.stderr)['category'], 'binding')
                self.assertEqual(files.read(CtrlState), before)
                status = self.invoke('process', 'status')
                self.assertEqual(json.loads(status.stdout)['process'], 'running')
            finally:
                self.assertTrue(asyncio.run(ManagedStop(files).stop(wait_seconds=15)).stopped)

    def test_reports_safe_record_failure_when_metadata_contains_private_input(self) -> None:
        # Given corrupt durable metadata with a secret and terminal-control canary.
        self.select_config()
        state = self.workspace / 'runtime/notify_bot_ctrl/state.json'
        canary = 'https://private.invalid/token\u001b[31m'
        state.write_text(json.dumps({'private': canary}))
        state.chmod(0o600)
        before = state.read_bytes()

        # When each lifecycle entry encounters the same invalid record boundary.
        for words in (('start',), ('reload',), ('stop',), ('wait',), ('recover',),
                      ('process', 'status')):
            with self.subTest(command=words):
                result = self.invoke(*words)

                # Then typed record failure blocks mutation without raw diagnostics or cleanup.
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(json.loads(result.stderr)['category'], 'record')
                self.assertIn('preserve', json.loads(result.stderr)['next_action'])
                self.assertNotIn(canary, result.stdout + result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertEqual(state.read_bytes(), before)

    def test_validates_wait_values_when_lifecycle_is_called_without_a_launch(self) -> None:
        # Given absent state; When parsing invalid observation budgets; Then return safe usage 2.
        for name in ('start', 'reload', 'stop', 'wait'):
            for value in ('0', '-1', 'nan', 'inf'):
                with self.subTest(command=name, value=value):
                    result = self.invoke(name, '--wait-seconds', value)
                    self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse((self.workspace / 'runtime/inbox.db').exists())

    def test_keeps_help_cold_when_lifecycle_catalog_is_requested(self) -> None:
        # Given no controller storage; When requesting both help spellings; Then expose real usage.
        from relay_engine.domain.ctrl_commands import COMMANDS

        for command in COMMANDS:
            if command.kind not in ('start', 'stop', 'wait', 'recover', 'process_status', 'reload'):
                continue
            with self.subTest(command=command.path):
                for words in (('help', *command.path), (*command.path, '--help')):
                    result = self.invoke(*words)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('usage: notify_bot_ctrl ' + ' '.join(command.path), result.stdout)
                    self.assertIn('Example:', result.stdout)
                    self.assertIn('Effects:', result.stdout)
        self.assertFalse((self.workspace / 'runtime/notify_bot_ctrl').exists())
