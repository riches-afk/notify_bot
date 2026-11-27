from tests.application.ctrl_command_fixture import ControllerCase


class CtrlCliTests(ControllerCase):
    def test_keeps_help_cold_when_workspace_has_no_controller_state(self) -> None:
        """Given no settings; When help is requested; Then no runtime state is created."""
        result = self.invoke('--help')

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('start', result.stdout)
        self.assertFalse((self.workspace / 'runtime/notify_bot_ctrl').exists())

    def test_requires_command_when_repl_is_not_implemented(self) -> None:
        """Given a one-shot increment; When no command is supplied; Then return usage 2."""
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

    def test_keeps_lifecycle_unadvertised_when_only_t6a_is_available(self) -> None:
        """Given T4/T5 are unwired; When calling reload; Then reject without a stub handler."""
        result = self.invoke('reload')

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse((self.workspace / 'runtime/notify_bot_ctrl').exists())
