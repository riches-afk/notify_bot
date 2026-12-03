import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from relay_engine.cli_ctrl import main
from relay_engine.domain.ctrl_commands import ForegroundCommand
from tests.application.ctrl_command_fixture import ControllerCase


class CtrlConfigurationTests(ControllerCase):
    def test_rejects_credential_overrides_when_yaml_only_commands_are_requested(self) -> None:
        # Given selected YAML and secret-bearing removed command options.
        self.select_config()
        canary = 'https://private.invalid/token'
        commands = (('start',), ('reload',), ('run',), ('config', 'preflight'))
        # When each entry point receives a removed override.
        for words in commands:
            for flags in (('--matrix-credentials', canary), ('--environment-only',)):
                with self.subTest(command=words, flag=flags[0]):
                    result = self.invoke(*words, *flags)
                    # Then reject safely before any runtime or credential work.
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertNotIn(canary, result.stdout + result.stderr)
        self.assertFalse((self.workspace / 'runtime/inbox.db').exists())

    def test_keeps_cold_commands_independent_when_secret_access_is_trapped(self) -> None:
        # Given selected YAML and absent storage.
        self.select_config()
        cases = (('status',), ('health',), ('queue', 'list'), ('dlq', 'list'),
                 ('dlq', 'show', 'missing'))
        for words in cases:
            with self.subTest(command=words):
                output = StringIO()
                # When real cold handlers run with discovery and secret traps.
                with (redirect_stdout(output), redirect_stderr(output),
                      patch('relay_engine.infrastructure.registry.Registry.discover',
                            side_effect=AssertionError('discovery')),
                      patch('relay_engine.infrastructure.secrets.SecretResolver.get',
                            side_effect=AssertionError('secret')),
                      patch('relay_engine.application.ctrl_commands.run_foreground',
                            side_effect=self.cold_handler)):
                    result = main(('--workspace', str(self.workspace), *words))
                # Then storage absence fails without secret access or database creation.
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

    def test_rejects_config_reference_when_file_provenance_is_unsafe(self) -> None:
        # Given symlink, hardlink and nonregular config references.
        safe = self.workspace / 'runtime/private.json'
        safe.write_text('{}', encoding='utf-8')
        link = safe.with_name('symlink.json')
        link.symlink_to(safe)
        hard = safe.with_name('hardlink.json')
        hard.hardlink_to(safe)
        self.establish_storage()
        # When selecting unsafe references without reading contents.
        for path in (safe, link, hard, safe.parent):
            with self.subTest(name=path.name):
                result = self.invoke('config', 'use', str(path))
                # Then no selection is published for an unsafe reference.
                self.assertEqual(result.returncode, 1, result.stderr)
                shown = self.invoke('settings', 'show')
                self.assertIsNone(json.loads(shown.stdout)['selected_config'])
