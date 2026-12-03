import json

from tests.application.ctrl_command_fixture import ControllerCase


class CtrlCommandsTests(ControllerCase):
    def test_uses_fixed_workspace_when_legacy_database_commands_run(self) -> None:
        """Given selected relative config; When migrating/backing up; Then use workspace paths."""
        self.select_config()

        migrated = self.invoke('db', 'migrate')
        backed_up = self.invoke('db', 'backup', '--output', 'runtime/backup with spaces.db')

        self.assertEqual(migrated.returncode, 0, migrated.stderr)
        self.assertEqual(backed_up.returncode, 0, backed_up.stderr)
        self.assertTrue((self.workspace / 'runtime/inbox.db').is_file())
        self.assertTrue((self.workspace / 'runtime/backup with spaces.db').is_file())

    def test_reaches_real_read_handlers_when_database_has_been_migrated(self) -> None:
        """Given real migrated storage; When reading all old leaves; Then retain 0/1 results."""
        self.select_config()
        migrated = self.invoke('db', 'migrate')
        self.assertEqual(migrated.returncode, 0, migrated.stderr)
        cases = ((('config', 'check'), 0), (('status',), 0), (('health',), 1),
                 (('queue', 'list', '--limit', '1000', '--status', 'retry'), 0),
                 (('dlq', 'list', '--limit', '1'), 0),
                 (('dlq', 'show', '--', '-quoted "字" $HOME; touch never'), 1),
                 (('dlq', 'show', '--', '--help'), 1),
                 (('dlq', 'requeue', 'missing'), 1))
        for arguments, expected in cases:
            with self.subTest(command=arguments[:2]):
                result = self.invoke(*arguments)

                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                if arguments[:2] in (('dlq', 'show'), ('dlq', 'requeue')):
                    self.assertEqual(json.loads(result.stdout), {'result': 'not_found'})
        self.assertFalse((self.workspace / 'never').exists())

    def test_preserves_literal_filename_when_selected_path_contains_shell_characters(self) -> None:
        # Given an existing local path whose literal bytes include quotes and shell metacharacters.
        literal = self.config.with_name('配置 "literal" $HOME; never.json')
        self.config.rename(literal)
        self.establish_storage()
        selected = self.invoke('config', 'use', str(literal.relative_to(self.workspace)))
        self.assertEqual(selected.returncode, 0, selected.stderr)

        # When forwarding without reconstructing a command string.
        result = self.invoke('config', 'check')

        # Then the actual parser/handler reads that exact file.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('configuration valid', result.stdout)

    def test_preserves_operator_failure_when_real_matrix_handlers_validate_binding(self) -> None:
        """Given no Matrix client; When each operator is invoked; Then handler fails safely."""
        self.select_config()
        cases = (('provision', '--target-id', 'room', '--resume'), ('inspect',),
                 ('devices', '--target-id', 'room'),
                 ('trust', '--target-id', 'room', '--user-id', '@u:test', '--device-id', 'D',
                  '--ed25519', 'ED', '--curve25519', 'CURVE'),
                 ('untrust', '--user-id', '@u:test', '--device-id', 'D'))
        for arguments in cases:
            with self.subTest(command=arguments[0]):
                result = self.invoke('matrix', *arguments, '--client-id', 'missing')

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(json.loads(result.stdout),
                                 {'result': 'failed', 'category': 'configuration', 'diagnostic': {
                                     'code': 'configuration_invalid',
                                     'summary': ('invalid configuration at client_id: '
                                                 'a canonical Matrix client ID is required'),
                                     'stage': 'foreground', 'operation': 'observe',
                                     'resource': {'kind': 'config_file'}, 'effects': {},
                                     'detail': {
                                         'code': 'configuration_invalid', 'field': 'client_id',
                                         'reason': 'a canonical Matrix client ID is required',
                                     },
                                 }})

    def test_prefers_explicit_config_when_selected_default_is_invalid(self) -> None:
        """Given distinct files; When overriding; Then validate the explicit config."""
        bad = self.workspace / 'runtime/bad.json'
        bad.write_text('invalid: true', encoding='utf-8')
        self.establish_storage()
        selected = self.invoke('config', 'use', 'runtime/bad.json')
        self.assertEqual(selected.returncode, 0, selected.stderr)

        result = self.invoke('config', 'check', '--config=runtime/config.json')

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('configuration valid', result.stdout)

    def test_rejects_invalid_limits_when_defaults_supply_config(self) -> None:
        """Given a selected config; When old limit/status parsing fails; Then preserve exit 2."""
        self.select_config()
        for arguments in (('queue', 'list', '--limit', '0'),
                          ('dlq', 'list', '--limit', '1001'),
                          ('queue', 'list', '--status', 'invalid')):
            with self.subTest(arguments=arguments):
                result = self.invoke(*arguments)

                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse((self.workspace / 'runtime/inbox.db').exists())
