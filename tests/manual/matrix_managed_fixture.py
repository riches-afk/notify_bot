from pathlib import Path
from typing import Final

from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.infrastructure.matrix_onboarding_files import encode_onboarding_state
from relay_engine.infrastructure.matrix_state import create_matrix_state
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from tests.manual.matrix_server import MatrixServer

MATRIX_CLIENT_ID: Final = parse_matrix_client_id("14653128907430852617")


def write_fixture_ready(layout: MatrixStorageLayout, ready: MatrixReady) -> Path:
    """Supply a delivery-test precondition, without claiming an onboarding result."""
    path = layout.credential_path(parse_matrix_client_id(ready.client_id))
    path.write_bytes(encode_onboarding_state(ready))
    path.chmod(0o600)
    path.with_name(f".{path.name}.onboarding.lock").touch(mode=0o600, exist_ok=True)
    return path


def managed_matrix_identity(
    layout: MatrixStorageLayout, server: MatrixServer, pickle_key: str,
) -> MatrixReady:
    """Initialize managed local state; scenarios retain real SDK upload and trust steps."""
    layout.base_path.mkdir(mode=0o700)
    identity = server.provision("sender", "SENDER")
    ready = MatrixReady(
        schema_version=1, client_id=MATRIX_CLIENT_ID, target_id="room",
        homeserver=server.url, user_id=identity.user_id, device_id=identity.device_id,
        access_token=identity.access_token, pickle_key=pickle_key, room_id=server.room_id,
        crypto_store_path=str(layout.crypto_store_path(MATRIX_CLIENT_ID)),
    )
    with open_matrix_root(layout, exclusive=True), create_matrix_state(
        ready.connection(), Path(ready.crypto_store_path),
    ) as state:
        state.attach_store()
        write_fixture_ready(layout, ready)
    return ready
