import os
import runpy
import socket
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.infrastructure.matrix_state import MatrixState, create_matrix_state
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient


def run_cli() -> None:
    """Delay/delegate native creation and physical cleanup in this CLI child only."""
    original_close = MatrixState.close
    original_http_close = GuardedMatrixClient.close
    with socket.create_connection(("127.0.0.1", int(os.environ["MATRIX_LOCAL_GATE_PORT"])),
                                  timeout=5) as channel:
        def create(connection: MatrixConnection, directory: Path) -> MatrixState:
            state = create_matrix_state(connection, directory)
            delegated = False
            try:
                channel.sendall(b"S\n")
                held = monotonic()
                assert channel.recv(1) == b"R", "Local store gate release missing"
                channel.sendall(f"R {monotonic() - held:.9f}\n".encode("ascii"))
                delegated = True
                return state
            finally:
                if not delegated:
                    original_close(state)

        async def close_http(client: GuardedMatrixClient) -> None:
            session = client.client_session
            await original_http_close(client)
            assert session is None or session.closed, "Native HTTP close did not drain"
            if client.olm is not None:
                channel.sendall(b"H\n")

        def close_state(state: MatrixState) -> None:
            try:
                channel.sendall(b"C\n")
                assert channel.recv(1) == b"R", "State close gate release missing"
            finally:
                original_close(state)
            channel.sendall(b"F\n")

        with (patch("relay_engine.infrastructure.matrix_operator_provision.create_matrix_state",
                    create), patch.object(GuardedMatrixClient, "close", close_http),
              patch.object(MatrixState, "close", close_state)):
            runpy.run_module("relay_engine", run_name="__main__")


if __name__ == "__main__":
    run_cli()
