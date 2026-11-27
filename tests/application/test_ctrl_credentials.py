import json
import os
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from relay_engine.cli_ctrl import main
from relay_engine.domain.ctrl_commands import ForegroundCommand
from tests.application.ctrl_command_fixture import ControllerCase


class CtrlCredentialsTests(ControllerCase):
    def ready_credentials(self) -> Path:
        self.config.write_text(json.dumps({
            'schema_version': 1, 'storage': {'sqlite_path': 'runtime/inbox.db'},
            'clients': [{'id': 'matrix', 'plugin': 'matrix_e2ee', 'options': {
                'crypto_store_path': 'runtime/crypto', 'homeserver_env': 'CTRL_SERVER',
                'user_id_env': 'CTRL_USER', 'device_id_env': 'CTRL_DEVICE',
                'access_token_env': 'CTRL_TOKEN', 'pickle_key_env': 'CTRL_PICKLE',
            }}], 'targets': [{'id': 'room', 'client_id': 'matrix',
                             'destination': {'url_env': 'CTRL_ROOM'}}],
        }), encoding='utf-8')
        path = self.workspace / 'runtime/ready.json'
        path.write_text(json.dumps({
            'schema_version': 2, 'phase': 'ready', 'client_id': 'matrix', 'target_id': 'room',
            'homeserver': 'https://matrix.example.org', 'user_id': '@bot:example.org',
            'device_id': 'ENGINE', 'access_token': 'ctrl-private-token',
            'pickle_key': 'ctrl-private-pickle-' * 3, 'room_id': '!room:example.org',
            'crypto_store_path': str(self.workspace / 'runtime/crypto'),
        }), encoding='utf-8')
        path.chmod(0o600)
        path.with_name('.ready.json.onboarding.lock').touch(mode=0o600)
        self.environment = {key: value for key, value in self.environment.items()
                            if not key.startswith('CTRL_')}
        self.select_config()
        selected = self.invoke('credentials', 'use', 'runtime/ready.json')
        self.assertEqual(selected.returncode, 0, selected.stderr)
        return path

    def test_preflights_overlay_when_only_selected_ready_file_supplies_secrets(self) -> None:
        # Given ready v2 credentials and no ambient Matrix names.
        ready = self.ready_credentials()
        before = ready.read_bytes(), dict(os.environ)

        # When the real command performs local startup preparation.
        result = self.invoke('config', 'preflight')

        # Then no provider, inbox, crypto store or global environment is modified.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((ready.read_bytes(), dict(os.environ)), before)
        self.assertFalse((self.workspace / 'runtime/inbox.db').exists())
        self.assertFalse((self.workspace / 'runtime/crypto').exists())
        for value in ('ctrl-private-token', 'ctrl-private-pickle', 'https://matrix.example.org'):
            self.assertNotIn(value, result.stdout + result.stderr)

    def test_uses_override_when_environment_only_or_explicit_file_is_supplied(self) -> None:
        # Given a valid selected overlay and a different invalid explicit file.
        self.ready_credentials()
        bad = self.workspace / 'runtime/bad.json'
        bad.write_text('{}', encoding='utf-8')
        bad.chmod(0o600)
        cases = ((('--environment-only',), 1),
                 (('--matrix-credentials', str(bad)), 1),
                 (('--environment-only', '--matrix-credentials', str(bad)), 2))
        for flags, expected in cases:
            with self.subTest(flags=flags):
                # When overriding only this operation.
                result = self.invoke('config', 'preflight', *flags)

                # Then the selected reference remains unchanged.
                self.assertEqual(result.returncode, expected, result.stderr)
                shown = self.invoke('settings', 'show')
                self.assertEqual(json.loads(shown.stdout)['selected_credentials'],
                                 'runtime/ready.json')

    def test_ignores_selected_overlay_when_ordinary_config_check_requires_environment(self) -> None:
        # Given a ready selected file which would satisfy startup.
        self.ready_credentials()

        # When ordinary config check uses its original environment contract.
        result = self.invoke('config', 'check')

        # Then missing names fail without reading the run overlay.
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn('ctrl-private-token', result.stdout + result.stderr)

    def test_keeps_cold_commands_independent_when_selected_credentials_are_unreadable(self) -> None:
        # Given a selected reference subsequently replaced by a directory.
        self.select_config()
        path = self.workspace / 'runtime/selected.json'
        path.write_text('{}', encoding='utf-8')
        path.chmod(0o600)
        selected = self.invoke('credentials', 'use', 'runtime/selected.json')
        self.assertEqual(selected.returncode, 0, selected.stderr)
        path.unlink()
        path.mkdir(mode=0o700)
        cases = (('status',), ('health',), ('queue', 'list'), ('dlq', 'list'),
                 ('dlq', 'show', 'missing'))
        for words in cases:
            with self.subTest(command=words):
                # When actual cold handlers run with credential/discovery/secret traps.
                output = StringIO()
                with (redirect_stdout(output), redirect_stderr(output),
                      patch('relay_engine.infrastructure.registry.Registry.discover',
                            side_effect=AssertionError('discovery')),
                      patch('relay_engine.infrastructure.secrets.SecretResolver.get',
                            side_effect=AssertionError('secret')),
                      patch('relay_engine.infrastructure.matrix_onboarding_files.read_matrix_credentials',
                            side_effect=AssertionError('credentials')),
                      patch('relay_engine.application.ctrl_commands.run_foreground',
                            side_effect=self.cold_handler)):
                    result = main(('--workspace', str(self.workspace), *words))

                # Then absent storage fails safely without credential access or DB creation.
                self.assertEqual(result, 1, output.getvalue())
                self.assertFalse((self.workspace / 'runtime/inbox.db').exists())
                self.assertFalse((self.workspace / 'runtime/.inbox.db.runtime').exists())

    @staticmethod
    def cold_handler(workspace: Path, command: ForegroundCommand) -> int:
        from contextlib import chdir

        from relay_engine.cli import main as legacy_main

        with chdir(workspace):
            try:
                return legacy_main(command.argv)
            except SystemExit as error:
                assert isinstance(error.code, int)
                return error.code

    def test_clears_only_reference_when_private_selected_file_exists(self) -> None:
        # Given selected credentials containing a private canary.
        path = self.ready_credentials()
        before = path.read_bytes()

        # When clearing the selection.
        cleared = self.invoke('credentials', 'clear')

        # Then the underlying identity/state remains byte-identical.
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertEqual(path.read_bytes(), before)
        shown = self.invoke('settings', 'show')
        self.assertIsNone(json.loads(shown.stdout)['selected_credentials'])

    def test_rejects_reference_when_file_provenance_is_unsafe(self) -> None:
        # Given a private file, a symlink and another hardlink to the same inode.
        safe = self.workspace / 'runtime/private.json'
        safe.write_text('{}', encoding='utf-8')
        safe.chmod(0o600)
        separate = safe.with_name('separate.json')
        separate.write_text('{}', encoding='utf-8')
        separate.chmod(0o600)
        link = safe.with_name('symlink.json')
        link.symlink_to(separate)
        hard = safe.with_name('hardlink.json')
        hard.hardlink_to(safe)
        public = safe.with_name('public.json')
        public.write_text('{}', encoding='utf-8')
        public.chmod(0o644)
        for path in (safe, link, hard, safe.parent, public):
            with self.subTest(name=path.name):
                # When selecting an unsafe reference without reading its contents.
                result = self.invoke('credentials', 'use', str(path))

                # Then the unsafe reference is rejected without publishing settings.
                self.assertEqual(result.returncode, 1, result.stderr)
                shown = self.invoke('settings', 'show')
                self.assertIsNone(json.loads(shown.stdout)['selected_credentials'])
