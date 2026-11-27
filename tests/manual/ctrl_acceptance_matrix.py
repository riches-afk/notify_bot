"""Real local Matrix identity and manual pin state, unrelated to the minimal engine."""

from dataclasses import dataclass
from pathlib import Path

from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmAccount, OlmDevice
from tests.infrastructure.matrix_onboarding_fixture import MatrixOnboardingFixture


@dataclass(frozen=True, slots=True)
class MatrixFile:
    name: str
    device: int
    inode: int
    mode: int
    content: bytes


def matrix_files(directory: Path) -> tuple[MatrixFile, ...]:
    result = []
    for path in sorted(directory.rglob('*')):
        if path.is_file():
            status = path.stat()
            result.append(MatrixFile(str(path.relative_to(directory)), status.st_dev,
                                     status.st_ino, status.st_mode, path.read_bytes()))
    return tuple(result)


def create_current_matrix(workspace: Path) -> Path:
    """Create and reopen locally valid credentials, crypto identity, dual pins and SDK trust.

    This reuses synthetic credential transitions and explicit manual trust, without a
    remote login, SAS ceremony, key upload or provider-validity claim.
    """
    directory = workspace / 'runtime/matrix-current'
    directory.mkdir(mode=0o700)
    fixture = MatrixOnboardingFixture()
    fixture.path = directory / 'onboarding/credentials.json'
    fixture.crypto = directory / 'crypto'
    fixture.persist('ready')
    ready = read_matrix_credentials(fixture.path)
    connection = ready.connection()
    peer = OlmDevice('@peer:example.org', 'PEER', OlmAccount().identity_keys)
    with create_matrix_state(connection, fixture.crypto) as state:
        identity = state.identity
        state.attach_store().pin_device(peer)
    with open_matrix_state(connection, fixture.crypto) as reopened:
        store = reopened.attach_store()
        restored = store.load_device_keys()[peer.user_id][peer.id]
        pin = store.read_pin(peer.user_id, peer.id)
        assert pin is not None and not pin.revoked
        assert (pin.ed25519, pin.curve25519) == (peer.ed25519, peer.curve25519)
        assert store.is_device_verified(restored)
        assert reopened.identity == identity
    return directory
