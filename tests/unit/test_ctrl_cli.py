from tests.application.ctrl_command_fixture import ControllerCase


class CtrlCliTests(ControllerCase):
    def test_rejects_credential_selection_when_removed_command_is_requested(self) -> None:
        # Given the removed global credential selection command.
        # When invoking the public controller entry point.
        result = self.invoke('credentials', 'clear')
        # Then reject it without creating controller state.
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse((self.workspace / 'runtime/notify_bot_ctrl').exists())

    def test_reports_capability_when_real_pidfd_preflight_is_unavailable(self) -> None:
        # Given a failed operating-system capability probe with private raw error text.
        import json
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from unittest.mock import patch

        from relay_engine.cli_ctrl import main

        output = StringIO()
        self.establish_storage()
        canary = 'https://private.invalid/capability-token'
        with (redirect_stdout(output), redirect_stderr(output),
              patch('os.pidfd_open', side_effect=OSError(canary))):
            # When the actual application preflight rejects managed startup before spawn.
            result = main(('--workspace', str(self.workspace), 'start', '-c', str(self.config)))

        # Then retain the typed category and safe next action, with no launch or raw OS output.
        self.assertEqual(result, 1)
        self.assertEqual(json.loads(output.getvalue())['category'], 'process_capability')
        self.assertNotIn(canary, output.getvalue())
        self.assertFalse((self.workspace / 'runtime/inbox.db').exists())
        self.assertEqual(tuple((self.workspace / 'runtime/notify_bot_ctrl/launches').iterdir()), ())

    def test_keeps_help_cold_when_workspace_has_no_controller_state(self) -> None:
        """Given no settings; When help is requested; Then no runtime state is created."""
        result = self.invoke('--help')

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('start', result.stdout)
        self.assertFalse((self.workspace / 'runtime/notify_bot_ctrl').exists())

    def test_requires_command_when_input_is_not_a_terminal(self) -> None:
        # Given non-TTY input; When no command is supplied; Then return usage 2.
        result = self.invoke()

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_suppresses_user_text_when_any_parser_rejects_syntax(self) -> None:
        """Given pasted secrets/ANSI; When usage is invalid; Then report 2 without echoing it."""
        canary = 'private-https://provider.invalid/token\x1b[31m'
        cases = ((canary,), ('queue', 'list', '--limit', canary),
                 ('start', '--wait-seconds', canary),
                 ('matrix', 'login', '--client-id', canary),
                 ('--workspace', canary, 'settings', 'show'))
        for arguments in cases:
            with self.subTest(command=arguments[0]):
                result = self.invoke(*arguments)

                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn(canary, result.stdout + result.stderr)
                self.assertNotIn('\x1b', result.stdout + result.stderr)
                self.assertNotIn('Traceback', result.stderr)

    def test_reuses_existing_help_when_each_legacy_leaf_is_requested(self) -> None:
        """Given catalog leaves; When help routes them; Then the real parser exposes usage."""
        from relay_engine.domain.ctrl_commands import COMMANDS

        for command in COMMANDS:
            if command.kind != 'legacy':
                continue
            with self.subTest(command=command.path):
                result = self.invoke('help', *command.path)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('usage: relayctl', result.stdout)
                self.assertIn('--config', result.stdout)
                self.assertFalse((self.workspace / 'runtime/notify_bot_ctrl').exists())

    def test_requires_start_when_reload_has_no_active_launch(self) -> None:
        # Given no launch/defaults; When reloading; Then return action start without engine I/O.
        import json

        self.establish_storage()
        result = self.invoke('reload')

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)['next_action'], 'start')
        self.assertFalse((self.workspace / 'runtime/inbox.db').exists())
