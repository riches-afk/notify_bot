import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from relay_engine.application.ctrl_commands import CommandParsers, ControllerCommands
from relay_engine.application.ctrl_forwarding import SessionSelection
from relay_engine.cli_ctrl import _legacy, _onboarding
from relay_engine.domain.ctrl_state import ControllerRecord, CtrlIntent, CtrlSettings, CtrlState
from relay_engine.domain.ctrl_values import EnvironmentCredentials, FileCredentials
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock, open_ctrl_files
from tests.application.ctrl_command_fixture import ControllerCase
from tests.application.ctrl_reload_fixture import matrix_candidate, running
from tests.application.test_ctrl_command_ownership import execute


class CtrlCommandReloadTests(ControllerCase):
    def test_inherits_recorded_binding_when_settings_and_session_select_other_inputs(self) -> None:
        # Given a running recorded environment binding and invalid replacement defaults.
        with open_ctrl_files(self.workspace, create=True) as files, running(files) as (_, old):
            with files.lock() as lock:
                assert isinstance(lock, CtrlLock)
                files.write(CtrlSettings(
                    version=1, workspace=files.workspace,
                    selected_config=str(self.workspace / 'runtime/selected.yaml'),
                    selected_credentials=str(self.workspace / 'runtime/selected.json'),
                ), lock)
            old_intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
            assert old_intent is not None

            # When outer session flags disagree but reload has no explicit command overrides.
            result = self.invoke('-c', 'runtime/session.yaml', '--matrix-credentials',
                                 'runtime/session.json', 'reload', '--wait-seconds', '15')

            # Then real replacement readiness uses the recorded configuration and environment.
            self.assertEqual(result.returncode, 0, result.stderr)
            state = files.read(CtrlState)
            assert state is not None
            new = files.read(CtrlIntent, launch_id=state.launch_id)
            assert new is not None
            self.assertNotEqual(state.launch_id, old.state.launch_id)
            self.assertEqual(new.config_path, old_intent.config_path)
            self.assertEqual(new.credentials, EnvironmentCredentials())

    def test_uses_explicit_environment_when_recorded_credentials_file_is_unavailable(self) -> None:
        # Given an active record whose credential file was removed, plus invalid selected defaults.
        with open_ctrl_files(self.workspace, create=True) as files, running(files) as (_, old):
            intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
            assert intent is not None
            with files.lock() as lock:
                assert isinstance(lock, CtrlLock)
                files.write(intent.model_copy(update={
                    'credentials': FileCredentials(
                        path=str(self.workspace / 'runtime/missing.json'),
                    ),
                }), lock)
            candidate = self.workspace / 'runtime/explicit.json'
            candidate.write_bytes(Path(intent.config_path).read_bytes())

            # When explicit per-command config and environment-only override the recorded binding.
            result = self.invoke('--matrix-credentials', 'runtime/session.json', 'reload',
                                 '-c', 'runtime/explicit.json', '--environment-only',
                                 '--wait-seconds', '15')

            # Then actual replacement has the explicit config and no credential-file dependency.
            self.assertEqual(result.returncode, 0, result.stderr)
            state = files.read(CtrlState)
            assert state is not None
            new = files.read(CtrlIntent, launch_id=state.launch_id)
            assert new is not None
            self.assertEqual(new.config_path, str(candidate))
            self.assertEqual(new.credentials, EnvironmentCredentials())

    def test_validates_recorded_or_explicit_file_when_candidate_precedes_old_stop(self) -> None:
        # Given a real old child and real ready Matrix credentials, without provider startup.
        with (open_ctrl_files(self.workspace, create=True) as files,
              running(files) as (processes, old)):
            candidate, credentials = matrix_candidate(self.workspace)
            commands = ControllerCommands(files, CommandParsers(_legacy, _onboarding),
                                          SessionSelection(Path('runtime/absent.yaml'),
                                                           Path('runtime/absent.json')))
            before = credentials.read_bytes()
            publish = CtrlFiles.write
            intent = files.read(CtrlIntent, launch_id=old.state.launch_id)
            assert intent is not None

            def interrupt(store: CtrlFiles, record: ControllerRecord, lock: CtrlLock) -> None:
                publish(store, record, lock)
                if isinstance(record, CtrlState) and record.operation == 'reload':
                    raise KeyboardInterrupt

            # When real preflight uses each file mode, interruption occurs before stop.
            for explicit in (False, True):
                with self.subTest(explicit=explicit):
                    with files.lock() as lock:
                        assert isinstance(lock, CtrlLock)
                        files.write(intent.model_copy(update={'credentials': (
                            EnvironmentCredentials() if explicit else
                            FileCredentials(path=str(credentials))
                        )}), lock)
                    flags = ('--matrix-credentials', str(credentials)) if explicit else ()
                    with (patch.object(CtrlFiles, 'write', interrupt), redirect_stdout(StringIO()),
                          self.assertRaises(KeyboardInterrupt)):
                        execute(commands, 'reload', '-c', str(candidate), *flags,
                                '--wait-seconds', '15')

            # Then selected/session defaults did not override it and the old process remains alive.
            self.assertEqual(credentials.read_bytes(), before)
            self.assertFalse((self.workspace / 'runtime/crypto').exists())
            with processes.open(old.state.launch_id) as handle:
                self.assertIsNone(handle.wait(0))

    def test_preserves_old_process_when_explicit_file_or_database_binding_is_invalid(self) -> None:
        # Given a ready old child and a different database candidate.
        with (open_ctrl_files(self.workspace, create=True) as files,
              running(files) as (processes, old)):
            bad = self.workspace / 'runtime/other-db.json'
            bad.write_text(json.dumps({
                'schema_version': 1, 'storage': {'sqlite_path': 'runtime/different.db'},
            }))
            cases = ((('--matrix-credentials', 'runtime/absent.json'), 'configuration'),
                     (('-c', str(bad)), 'binding'))

            # When explicit preflight/binding fails through the real CLI surface.
            for flags, category in cases:
                with self.subTest(category=category):
                    result = self.invoke('reload', *flags, '--wait-seconds', '10')

                    # Then failure is safe and old readiness is untouched by a stop request.
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(json.loads(result.stderr)['category'], category)
                    with processes.open(old.state.launch_id) as handle:
                        self.assertIsNone(handle.wait(0))
            self.assertFalse((self.workspace / 'runtime/different.db').exists())
