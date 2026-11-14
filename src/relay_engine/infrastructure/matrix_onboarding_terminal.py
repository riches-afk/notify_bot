import asyncio
import os
import sys
import termios
from dataclasses import dataclass
from typing import Literal, TextIO


@dataclass(slots=True)
class MatrixOnboardingTerminalError(Exception):
    reason: Literal["terminal", "busy", "input", "output", "target"]

    def __str__(self) -> str:
        return f"Matrix onboarding terminal failed: {self.reason}"


class MatrixOnboardingTerminal:
    """Borrow a canonical POSIX terminal, exclusively owning input during each read."""

    def __init__(
        self, input_stream: TextIO | None = None, output_stream: TextIO | None = None,
    ) -> None:
        self._input = sys.stdin if input_stream is None else input_stream
        self._output = sys.stderr if output_stream is None else output_stream
        self._reading = False

    async def read_user_id(self) -> str:
        return await self.read_line("Existing Matrix user ID: ")

    async def confirm_homeserver(self, origin: str) -> bool:
        answer = await self.read_line(f"Use homeserver {origin}? [y/N]: ")
        return answer.strip().casefold() in {"y", "yes"}

    async def read_password(self) -> str:
        return await self._read("Password: ", secret=True)

    async def read_room_id(self) -> str:
        return await self.read_line("Existing room ID: ")

    async def read_line(self, prompt: str) -> str:
        return await self._read(prompt, secret=False)

    def choose_target(self, candidates: tuple[str, ...]) -> str:
        """Select an exact candidate ID before starting the event loop; never infer a choice."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            running = False
        else:
            running = True
        if self._reading or running:
            raise MatrixOnboardingTerminalError("busy")
        if not candidates:
            raise MatrixOnboardingTerminalError("target")
        descriptor = self._terminal_fd()
        self._write("Available Matrix targets:\n" + "\n".join(candidates) + "\nTarget ID: ")
        try:
            selected = self._decode(os.read(descriptor, 65536))
        except OSError:
            raise MatrixOnboardingTerminalError("input") from None
        if selected not in candidates:
            raise MatrixOnboardingTerminalError("target")
        return selected

    def _terminal_fd(self) -> int:
        try:
            descriptor = self._input.fileno()
            if not os.isatty(descriptor) or not termios.tcgetattr(descriptor)[3] & termios.ICANON:
                raise MatrixOnboardingTerminalError("terminal")
            return descriptor
        except (OSError, ValueError, termios.error):
            raise MatrixOnboardingTerminalError("terminal") from None

    def _write(self, value: str) -> None:
        try:
            self._output.write(value)
            self._output.flush()
        except (OSError, ValueError):
            raise MatrixOnboardingTerminalError("output") from None

    def _decode(self, line: bytes) -> str:
        if not line.endswith(b"\n"):
            raise EOFError
        try:
            return line[:-1].decode(self._input.encoding or "utf-8")
        except UnicodeError:
            raise MatrixOnboardingTerminalError("input") from None

    async def _read(self, prompt: str, *, secret: bool) -> str:
        if self._reading:
            raise MatrixOnboardingTerminalError("busy")
        self._reading = True
        try:
            descriptor = self._terminal_fd()
            original = termios.tcgetattr(descriptor)
            blocking = os.get_blocking(descriptor)
            loop = asyncio.get_running_loop()
            line: asyncio.Future[bytes] = loop.create_future()

            def readable() -> None:
                if line.done():
                    return
                try:
                    line.set_result(os.read(descriptor, 65536))
                except BlockingIOError:
                    return
                except OSError:
                    line.set_exception(MatrixOnboardingTerminalError("input"))

            try:
                if secret:
                    hidden = original[:]
                    hidden[3] &= ~(termios.ECHO | termios.ECHONL)
                    termios.tcsetattr(descriptor, termios.TCSAFLUSH, hidden)
                os.set_blocking(descriptor, False)
                self._write(prompt)
                loop.add_reader(descriptor, readable)
                try:
                    return self._decode(await line)
                finally:
                    loop.remove_reader(descriptor)
            finally:
                try:
                    os.set_blocking(descriptor, blocking)
                finally:
                    if secret:
                        termios.tcsetattr(descriptor, termios.TCSAFLUSH, original)
                        self._write("\n")
        except (OSError, ValueError, termios.error):
            raise MatrixOnboardingTerminalError("input") from None
        finally:
            self._reading = False
