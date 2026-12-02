import asyncio
import io
import os
import signal
from dataclasses import replace
from pathlib import Path

import pytest

from relay_engine.application.matrix_identity_signals import identity_signals
from relay_engine.domain.matrix_deletion import (
    MatrixDeletionConfigChange,
    MatrixDeletionFile,
    MatrixDeletionPlan,
)
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.infrastructure.matrix_deletion_console import MatrixDeletionConsole
from relay_engine.infrastructure.matrix_onboarding_terminal import MatrixOnboardingTerminalError
from tests.infrastructure.matrix_onboarding_terminal_fixture import terminal_pair


def plan() -> MatrixDeletionPlan:
    return MatrixDeletionPlan(
        parse_matrix_client_id('7'),
        (MatrixDeletionFile('crypto/7/spoof\nDelete everything\x1b[2J', False),),
        (MatrixDeletionConfigChange(('routes', 'route\nspoof', 'target_ids'),
                                    ('room', 'sibling'), ('sibling',)),),
        pending=False,
        config_path=Path('operator/relay.yaml'), root_path=Path('managed-matrix'),
    )


@pytest.mark.parametrize('answer,expected', [
    (b'y\n', True), (b' y \n', True), (b'yes\n', False), (b'Y\n', False),
    (b'\n', False), (b'no\n', False), (b'\x04', False),
])
def test_requires_exact_lowercase_y_when_real_terminal_confirms(
    answer: bytes, expected: bool,
) -> None:
    # Given a real canonical terminal and untrusted filenames/route identifiers.
    async def attempt() -> None:
        with terminal_pair() as tty:
            console = MatrixDeletionConsole(tty.input, tty.output)
            task = asyncio.create_task(console.confirm_deletion(plan()))
            transcript = await tty.receive()
            # When an operator answers the single prompt after its complete preview.
            tty.send(answer)
            async with asyncio.timeout(3):
                result = await task
            # Then only lowercase y authorizes and control characters cannot spoof entries.
            assert result is expected
            assert b'spoof\\nDelete everything\\u001b[2J' in transcript
            assert b'route\\nspoof' in transcript
            assert b'"room", "sibling"' in transcript
            assert b'-> ["sibling"]' in transcript
            assert b'"operator/relay.yaml"' in transcript
            assert b'"managed-matrix"' in transcript
            assert transcript.count(b'[y/N]') == 1
    asyncio.run(attempt())


def test_raises_terminal_error_when_confirmation_input_is_redirected() -> None:
    # Given redirected input, even containing the otherwise valid answer.
    console = MatrixDeletionConsole(io.StringIO('y\n'), io.StringIO())
    # When confirming; Then no noninteractive bypass is available.
    with pytest.raises(MatrixOnboardingTerminalError, match='terminal'):
        asyncio.run(console.confirm_deletion(plan()))


def test_previews_relative_paths_when_selected_bindings_are_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given absolute bindings, including a Matrix root outside the current workspace.
    monkeypatch.chdir(tmp_path)
    preview = replace(plan(), config_path=tmp_path / 'operator.yaml',
                      root_path=tmp_path.parent / 'managed-matrix')

    async def attempt() -> None:
        with terminal_pair() as tty:
            # When the real console renders the exact scope before asking for confirmation.
            task = asyncio.create_task(MatrixDeletionConsole(tty.input, tty.output)
                                       .confirm_deletion(preview))
            transcript = await tty.receive()
            tty.send(b'no\n')
            assert not await task
            # Then the selected YAML and root are unambiguous without absolute path output.
            assert b'"operator.yaml"' in transcript
            assert b'"../managed-matrix"' in transcript
            assert str(tmp_path).encode() not in transcript

    asyncio.run(attempt())


def test_cancels_without_hanging_when_sigint_arrives_during_terminal_read() -> None:
    # Given the shared cancellation context and a pending real terminal prompt.
    async def attempt() -> None:
        with identity_signals(), terminal_pair() as tty:
            task = asyncio.current_task()
            assert task is not None

            async def interrupt() -> None:
                await tty.receive()
                os.kill(os.getpid(), signal.SIGINT)

            sender = asyncio.create_task(interrupt())
            # When SIGINT cancels the owner; Then async input releases its reader promptly.
            with pytest.raises(asyncio.CancelledError):
                async with asyncio.timeout(3):
                    await MatrixDeletionConsole(tty.input, tty.output).confirm_deletion(plan())
            await sender
            assert os.get_blocking(tty.input.fileno())
            assert not asyncio.get_running_loop().remove_reader(tty.input.fileno())
    asyncio.run(attempt())
