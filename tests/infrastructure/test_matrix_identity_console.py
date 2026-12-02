import asyncio
import termios

from relay_engine.contracts.matrix_identity import MatrixIdentityInteraction
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.infrastructure.matrix_identity_console import MatrixIdentityConsole
from tests.infrastructure.matrix_onboarding_terminal_fixture import terminal_pair


def test_displays_id_and_hides_password_when_using_identity_console() -> None:
    # Given
    async def scenario() -> None:
        with terminal_pair() as tty:
            prompts: MatrixIdentityInteraction = MatrixIdentityConsole(tty.input, tty.output)
            original = termios.tcgetattr(tty.input)
            # When
            await prompts.show_client_id(parse_matrix_client_id("18446744073709551615"))
            transcript = await tty.receive()
            password = asyncio.create_task(prompts.read_password())
            transcript += await tty.receive()
            tty.send(b"identity-secret-canary\n")
            async with asyncio.timeout(3):
                result = await password
            transcript += tty.drain()
            # Then
            assert b"18446744073709551615" in transcript
            assert result == "identity-secret-canary" and result.encode() not in transcript
            assert termios.tcgetattr(tty.input) == original

    asyncio.run(scenario())
