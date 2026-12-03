import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.application.ctrl_forwarding import SessionSelection
from relay_engine.cli_ctrl import _legacy
from relay_engine.domain.ctrl_state import ControllerRecord, CtrlIntent, CtrlSettings, CtrlState
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from tests.application.ctrl_command_fixture import ControllerCase
from tests.application.ctrl_reload_fixture import running
from tests.application.test_ctrl_command_ownership import execute


class CtrlCommandReloadTests(ControllerCase):
    def test_inherits_recorded_config_when_settings_and_session_select_other_inputs(self) -> None:
        # Given a running recorded config and invalid replacement defaults.
        with open_ctrl_files(self.workspace, create=True) as files, running(files) as (_, old):
            with files.lock() as lock:
                assert isinstance(lock, CtrlLock)
                files.write(CtrlSettings(
                    version=2, workspace=files.workspace,
                    selected_config=str(self.workspace / 'runtime/selected.yaml'),
                ), lock)
            old_intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
            assert old_intent is not None
            # When outer session flags disagree but reload has no command override.
            result = self.invoke('-c', 'runtime/session.yaml', 'reload', '--wait-seconds', '15')
            # Then real replacement readiness uses the recorded configuration.
            self.assertEqual(result.returncode, 0, result.stderr)
            state = files.read(CtrlState)
            assert state is not None
            new = files.read(CtrlIntent, launch_id=state.launch_id)
            assert new is not None
            self.assertNotEqual(state.launch_id, old.state.launch_id)
            self.assertEqual(new.config_path, old_intent.config_path)

    def test_uses_explicit_config_when_session_default_is_unavailable(self) -> None:
        # Given an active record and a distinct candidate using the same database.
        with open_ctrl_files(self.workspace, create=True) as files, running(files) as (_, old):
            intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
            assert intent is not None
            candidate = self.workspace / 'runtime/explicit.json'
            candidate.write_bytes(Path(intent.config_path).read_bytes())
            # When the command explicitly selects replacement YAML.
            result = self.invoke('-c', 'runtime/missing.yaml', 'reload', '-c', str(candidate),
                                 '--wait-seconds', '15')
            # Then actual replacement uses that config, independently of session defaults.
            self.assertEqual(result.returncode, 0, result.stderr)
            state = files.read(CtrlState)
            assert state is not None
            new = files.read(CtrlIntent, launch_id=state.launch_id)
            assert new is not None
            self.assertEqual(new.config_path, str(candidate))

    def test_preserves_old_process_when_preflighted_transaction_is_interrupted(self) -> None:
        # Given a real old child and a valid local replacement config.
        with (open_ctrl_files(self.workspace, create=True) as files,
              running(files) as (processes, old)):
            intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
            assert intent is not None
            commands = ControllerCommands(files, CommandParsers(_legacy),
                                          SessionSelection(Path('runtime/absent.yaml')))
            publish = CtrlFiles.write

            def interrupt(store: CtrlFiles, record: ControllerRecord, lock: CtrlLock) -> None:
                publish(store, record, lock)
                if isinstance(record, CtrlState) and record.operation == 'reload':
                    raise KeyboardInterrupt

            # When interruption occurs after preflight and before any stop request.
            with (patch.object(CtrlFiles, 'write', interrupt), redirect_stdout(StringIO()),
                  self.assertRaises(KeyboardInterrupt)):
                execute(commands, 'reload', '-c', intent.config_path, '--wait-seconds', '15')
            # Then the old process remains physically alive.
            with processes.open(old.state.launch_id) as handle:
                self.assertIsNone(handle.wait(0))

    def test_preserves_old_process_when_config_or_database_binding_is_invalid(self) -> None:
        # Given a ready old child and a different database candidate.
        with (open_ctrl_files(self.workspace, create=True) as files,
              running(files) as (processes, old)):
            bad = self.workspace / 'runtime/other-db.json'
            bad.write_text(json.dumps({
                'schema_version': 1, 'storage': {'sqlite_path': 'runtime/different.db'},
            }))
            invalid = self.workspace / 'runtime/invalid.yaml'
            invalid.write_text('invalid: [')
            cases = ((('-c', str(invalid)), 'configuration'),
                     (('-c', str(bad)), 'binding'))
            # When explicit preflight or binding fails through the real CLI surface.
            for flags, category in cases:
                with self.subTest(category=category):
                    result = self.invoke('reload', *flags, '--wait-seconds', '10')
                    # Then no failed candidate can request old shutdown.
                    self.assertEqual(result.returncode, 1, result.stderr)
                    report = json.loads(result.stderr)
                    self.assertEqual(report['category'], category)
                    diagnostic = report['diagnostic']
                    self.assertEqual(diagnostic['stage'], 'reload_before_stop')
                    self.assertIs(diagnostic['effects']['stop_request_written'], False)
                    self.assertIs(diagnostic['effects']['replacement_started'], False)
                    self.assertNotIn('previous_stopped', diagnostic['effects'])
                    if category == 'configuration':
                        self.assertEqual(diagnostic['detail']['reason'], 'invalid or unsafe YAML')
                    with processes.open(old.state.launch_id) as handle:
                        self.assertIsNone(handle.wait(0))
            self.assertFalse((self.workspace / 'runtime/different.db').exists())
