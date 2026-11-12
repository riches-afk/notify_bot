from pathlib import Path

from relay_engine.domain.matrix import MatrixConnection, MatrixMessage
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmDevice
from tests.manual.matrix_peer import MatrixPeer
from tests.manual.matrix_server import MatrixServer


def sender_state(server: MatrixServer, path: Path) -> tuple[MatrixOptions, MatrixConnection]:
    identity = server.provision("sender", "SENDER")
    connection = MatrixConnection(
        server.url, identity.user_id, identity.device_id, identity.access_token,
        "session-private-pickle-key-" * 2,
    )
    with create_matrix_state(connection, path):
        pass
    return MatrixOptions(crypto_store_path=str(path), timeout_seconds=3), connection


def pin_receiver(connection: MatrixConnection, path: Path, receiver: MatrixPeer) -> None:
    with open_matrix_state(connection, path) as state:
        state.attach_store().pin_device(OlmDevice(
            "@receiver:fixture.invalid", "RECEIVER", receiver.identity_keys,
        ))


def message(server: MatrixServer, transaction: str = "stable-delivery") -> MatrixMessage:
    return MatrixMessage(server.room_id, "private exact receiver payload", transaction)
