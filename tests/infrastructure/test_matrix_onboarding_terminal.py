import asyncio
import io
import os
import select
import termios
import unittest

from relay_engine.contracts.matrix_onboarding_login import MatrixOnboardingPrompts
from relay_engine.domain.matrix_errors import MatrixOnboardingTerminalError
from relay_engine.infrastructure.matrix_onboarding_terminal import (
    MatrixOnboardingTerminal,
)
from tests.infrastructure.matrix_onboarding_terminal_fixture import terminal_pair, turn


class MatrixOnboardingTerminalTests(unittest.IsolatedAsyncioTestCase):
    async def test_hides_password_when_terminal_echo_is_initially_enabled_or_disabled(self) -> None:
        """Given real PTYs; When entering secrets; Then bytes stay hidden and flags restore."""
        for echo in (True, False):
            with self.subTest(echo=echo), terminal_pair() as tty:
                flags = termios.tcgetattr(tty.input)
                flags[3] = flags[3] | termios.ECHO if echo else flags[3] & ~termios.ECHO
                termios.tcsetattr(tty.input, termios.TCSANOW, flags)
                original = termios.tcgetattr(tty.input)
                terminal = MatrixOnboardingTerminal(tty.input, tty.output)
                prompts: MatrixOnboardingPrompts = terminal
                task = asyncio.create_task(prompts.read_password())
                transcript = await tty.receive()
                self.assertFalse(termios.tcgetattr(tty.input)[3] & termios.ECHO)
                tty.send(b" password-canary-4831 \n")
                async with asyncio.timeout(3):
                    password = await task
                transcript += tty.drain()
                self.assertEqual(password, " password-canary-4831 ")
                self.assertNotIn(b"password-canary-4831", transcript)
                self.assertEqual(termios.tcgetattr(tty.input), original)
                self.assertTrue(os.get_blocking(tty.input.fileno()))
                self.assertFalse(asyncio.get_running_loop().remove_reader(tty.input.fileno()))
                self.assertFalse(tty.input.closed or tty.output.closed)

    async def test_allows_concurrent_work_when_waiting_for_an_incomplete_line(self) -> None:
        """Given pending canonical input; When another task runs; Then input stays cancellable."""
        with terminal_pair() as tty:
            terminal = MatrixOnboardingTerminal(tty.input, tty.output)
            task = asyncio.create_task(terminal.read_line(""))
            await turn()
            tty.send(b"part")
            progress = asyncio.Event()

            async def background() -> None:
                progress.set()

            await asyncio.create_task(background())
            self.assertTrue(progress.is_set())
            self.assertFalse(task.done())
            tty.send(b"ial\n")
            async with asyncio.timeout(3):
                self.assertEqual(await task, "partial")

    async def test_discards_partial_secret_when_password_read_is_cancelled(self) -> None:
        """Given a partial password; When cancelled; Then restore flags and release the reader."""
        with terminal_pair() as tty:
            original = termios.tcgetattr(tty.input)
            terminal = MatrixOnboardingTerminal(tty.input, tty.output)
            task = asyncio.create_task(terminal.read_password())
            transcript = await tty.receive()
            # EOF commits the partial canonical input without completing a password line.
            tty.send(b"cancel-secret-canary\x04")
            self.assertEqual(select.select([tty.input], [], [], 3)[0], [tty.input])
            self.assertFalse(task.done())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(termios.tcgetattr(tty.input), original)
            self.assertFalse(asyncio.get_running_loop().remove_reader(tty.input.fileno()))
            self.assertTrue(os.get_blocking(tty.input.fileno()))
            transcript += tty.drain()
            self.assertNotIn(b"cancel-secret-canary", transcript)
            following = asyncio.create_task(terminal.read_line("next"))
            await tty.receive()
            tty.send(b"fresh\n")
            async with asyncio.timeout(3):
                self.assertEqual(await following, "fresh")

    async def test_preserves_fd_state_when_a_plain_line_read_is_cancelled(self) -> None:
        """Given nonblocking input; When cancelling a line; Then release only the reader."""
        with terminal_pair() as tty:
            os.set_blocking(tty.input.fileno(), False)
            original = termios.tcgetattr(tty.input)
            terminal = MatrixOnboardingTerminal(tty.input, tty.output)
            task = asyncio.create_task(terminal.read_line("line"))
            await tty.receive()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(os.get_blocking(tty.input.fileno()))
            self.assertEqual(termios.tcgetattr(tty.input), original)
            self.assertFalse(asyncio.get_running_loop().remove_reader(tty.input.fileno()))

    async def test_rejects_sync_selection_when_an_event_loop_is_running(self) -> None:
        """Given an active loop; When choosing synchronously; Then fail before blocking input."""
        with terminal_pair() as tty:
            tty.send(b"matrix-primary\n")
            with self.assertRaises(MatrixOnboardingTerminalError):
                MatrixOnboardingTerminal(tty.input, tty.output).choose_target(("matrix-primary",))

    async def test_restores_terminal_when_eof_interrupts_password_input(self) -> None:
        """Given empty or partial secrets; When terminal EOF arrives; Then never accept them."""
        for partial in (b"", b"eof-secret-canary"):
            with self.subTest(partial=bool(partial)), terminal_pair() as tty:
                original = termios.tcgetattr(tty.input)
                terminal = MatrixOnboardingTerminal(tty.input, tty.output)
                task = asyncio.create_task(terminal.read_password())
                transcript = await tty.receive()
                tty.send(partial + b"\x04")
                with self.assertRaises(EOFError):
                    async with asyncio.timeout(3):
                        await task
                self.assertEqual(termios.tcgetattr(tty.input), original)
                self.assertFalse(asyncio.get_running_loop().remove_reader(tty.input.fileno()))
                self.assertNotIn(b"eof-secret-canary", transcript + tty.drain())

    async def test_rejects_password_when_input_is_not_a_terminal(self) -> None:
        """Given redirected secret input; When requesting a password; Then fail without fallback."""
        output = io.StringIO()
        terminal = MatrixOnboardingTerminal(io.StringIO("non-tty-secret-canary\n"), output)
        with self.assertRaises(MatrixOnboardingTerminalError):
            await terminal.read_password()
        self.assertNotIn("non-tty-secret-canary", output.getvalue())

    async def test_releases_terminal_when_prompt_output_fails(self) -> None:
        """Given closed output; When requesting a secret; Then echo and reader state restore."""
        with terminal_pair() as tty:
            original = termios.tcgetattr(tty.input)
            output = io.StringIO()
            output.close()
            terminal = MatrixOnboardingTerminal(tty.input, output)
            with self.assertRaises(MatrixOnboardingTerminalError):
                await terminal.read_password()
            self.assertEqual(termios.tcgetattr(tty.input), original)
            self.assertFalse(asyncio.get_running_loop().remove_reader(tty.input.fileno()))

    async def test_rejects_overlapping_input_when_a_password_reader_owns_the_terminal(self) -> None:
        """Given a secret reader; When another read starts; Then do not replace its callback."""
        with terminal_pair() as tty:
            terminal = MatrixOnboardingTerminal(tty.input, tty.output)
            task = asyncio.create_task(terminal.read_password())
            await tty.receive()
            with self.assertRaises(MatrixOnboardingTerminalError):
                await terminal.read_room_id()
            self.assertFalse(termios.tcgetattr(tty.input)[3] & termios.ECHO)
            tty.send(b"owner-canary\n")
            async with asyncio.timeout(3):
                self.assertEqual(await task, "owner-canary")

    async def test_requires_affirmative_when_confirming_the_discovered_origin(self) -> None:
        """Given a discovered origin; When answering; Then only explicit yes grants consent."""
        for answer, expected in (("yes", True), ("Y", True), ("", False), ("no", False),
                                 ("maybe", False), ("yess", False)):
            with self.subTest(answer=answer), terminal_pair() as tty:
                terminal = MatrixOnboardingTerminal(tty.input, tty.output)
                task = asyncio.create_task(terminal.confirm_homeserver("https://hs.example:8448"))
                transcript = await tty.receive()
                self.assertIn(b"https://hs.example:8448", transcript)
                tty.send(answer.encode() + b"\n")
                async with asyncio.timeout(3):
                    self.assertEqual(await task, expected)

    async def test_returns_ids_when_operator_enters_user_and_room_lines(self) -> None:
        """Given real PTY input; When reading identifiers; Then return exactly the entered IDs."""
        with terminal_pair() as tty:
            terminal = MatrixOnboardingTerminal(tty.input, tty.output)
            for read, value in ((terminal.read_user_id, "@operator:example.org"),
                                (terminal.read_room_id, "!room:example.org")):
                task = asyncio.create_task(read())
                await tty.receive()
                tty.send(value.encode() + b"\n")
                async with asyncio.timeout(3):
                    self.assertEqual(await task, value)

    async def test_sanitizes_input_errors_when_secret_encoding_is_invalid(self) -> None:
        """Given invalid bytes; When reading a secret; Then expose no raw decoding error."""
        with terminal_pair() as tty:
            original = termios.tcgetattr(tty.input)
            terminal = MatrixOnboardingTerminal(tty.input, tty.output)
            task = asyncio.create_task(terminal.read_password())
            transcript = await tty.receive()
            tty.send(b"encoding-secret-canary\xff\n")
            with self.assertRaises(MatrixOnboardingTerminalError) as caught:
                async with asyncio.timeout(3):
                    await task
            self.assertNotIn("encoding-secret-canary", str(caught.exception))
            self.assertNotIn(b"encoding-secret-canary", transcript + tty.drain())
            self.assertEqual(termios.tcgetattr(tty.input), original)


class MatrixOnboardingTargetTerminalTests(unittest.TestCase):
    def test_selects_candidate_when_operator_types_its_exact_id(self) -> None:
        """Given multiple targets; When explicitly selecting one; Then return that candidate."""
        with terminal_pair() as tty:
            terminal = MatrixOnboardingTerminal(tty.input, tty.output)
            tty.send(b"matrix-secondary\n")
            selected = terminal.choose_target(("matrix-primary", "matrix-secondary"))
            self.assertEqual(selected, "matrix-secondary")
            transcript = tty.drain()
            self.assertIn(b"matrix-primary", transcript)
            self.assertIn(b"matrix-secondary", transcript)

    def test_refuses_selection_when_input_does_not_name_a_candidate(self) -> None:
        """Given target candidates; When input is absent or invalid; Then never guess a target."""
        for value in (b"\n", b"1\n", b"matrix\n", b"other\n", b"\x04"):
            with self.subTest(value=value), terminal_pair() as tty:
                terminal = MatrixOnboardingTerminal(tty.input, tty.output)
                tty.send(value)
                with self.assertRaises((MatrixOnboardingTerminalError, EOFError)):
                    terminal.choose_target(("matrix-primary", "matrix-secondary"))

    def test_refuses_selection_when_candidates_are_empty(self) -> None:
        """Given no candidates; When choosing; Then fail rather than read or infer a target."""
        with terminal_pair() as tty, self.assertRaises(MatrixOnboardingTerminalError):
            MatrixOnboardingTerminal(tty.input, tty.output).choose_target(())
