import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from relay_engine.domain.matrix_onboarding import (
    MatrixAuthenticated,
    MatrixLoginPending,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
)
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixEmojiChallenge,
    MatrixSasDecision,
    MatrixVerificationDevice,
)
from relay_engine.domain.matrix_storage import MatrixClientId, MatrixStorageLayout
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding
from relay_engine.infrastructure.matrix_state import create_matrix_state
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from tests.application.matrix_onboarding_login_fixture import LoginPrompts
from tests.manual.matrix_onboarding_nio import matrix_peer
from tests.manual.matrix_onboarding_server import MatrixOnboardingServer, matrix_onboarding_server
from tests.sources.tls_fixture import tls_certificate


def configuration(root: Path) -> Path:
    root.chmod(0o700)
    base = root / "matrix"
    base.mkdir(mode=0o700)
    path = root / "relay.yaml"
    path.write_text(
        f"schema_version: 1\nstorage: {{sqlite_path: {root / 'inbox.db'}}}\n"
        f"matrix: {{base_path: {base}}}\n"
        "sources: [{id: unrelated, plugin: unavailable, "
        "options: {authorization: '${ENV:UNSET_PROVIDER_SECRET}'}}]\n"
        "clients: []\ntargets: []\nroutes: []\n",
        encoding="utf-8",
    )
    return path


@dataclass(frozen=True, slots=True)
class SavedIdentity:
    path: Path
    layout: MatrixStorageLayout
    client_id: MatrixClientId
    ready: MatrixReady


def saved_identity(root: Path) -> SavedIdentity:
    path = configuration(root)
    with open_matrix_root(MatrixStorageLayout(root / "matrix"), exclusive=True) as lease:
        client_id = lease.reserve_id(())
        layout = lease.layout
    pending = MatrixLoginPending(
        schema_version=1, client_id=client_id, target_id="retained_room",
        homeserver="https://matrix.example.org", user_id="@sender:example.org",
        pickle_key="synthetic-pickle-key-" * 3, room_id=None,
        crypto_store_path=str(layout.crypto_store_path(client_id)),
        device_id=None, access_token=None,
    )
    authenticated = MatrixAuthenticated.model_validate({
        **pending.model_dump(), "phase": "authenticated", "device_id": "ENGINE",
        "access_token": "synthetic-private-token",
    })
    provisioning = MatrixProvisioning.model_validate({
        **authenticated.model_dump(), "phase": "provisioning", "room_id": "!room:example.org",
    })
    with create_matrix_state(authenticated.connection(), layout.crypto_store_path(client_id)):
        pass
    verifying = MatrixVerifying.model_validate({**provisioning.model_dump(), "phase": "verifying"})
    ready = MatrixReady.model_validate({**verifying.model_dump(), "phase": "ready"})
    with open_matrix_onboarding(
        layout.credential_path(client_id), layout.crypto_store_path(client_id),
    ) as files:
        for state in (pending, authenticated, provisioning, verifying, ready):
            files.write(state)
    return SavedIdentity(path, layout, client_id, ready)


class RegistrationPrompts(LoginPrompts):
    """Record public identity announcements while exercising real onboarding."""

    client_id: MatrixClientId | None = None
    cancel_at_user = False
    sender: tuple[str, str] | None = None

    async def show_client_id(self, client_id: MatrixClientId) -> None:
        self.client_id = client_id

    async def read_user_id(self) -> str:
        assert self.client_id is not None
        if self.cancel_at_user:
            raise asyncio.CancelledError
        return await super().read_user_id()

    async def show_sender(self, user_id: str, device_id: str) -> None:
        self.sender = user_id, device_id

    async def prepare_device(self, device: MatrixVerificationDevice) -> None:
        raise AssertionError("TOFU must not initiate SAS")

    async def compare_emoji(self, challenge: MatrixEmojiChallenge) -> MatrixSasDecision | None:
        raise AssertionError("TOFU must not compare SAS")


@dataclass(frozen=True, slots=True)
class WireRegistration:
    path: Path
    server: MatrixOnboardingServer
    prompts: RegistrationPrompts


@asynccontextmanager
async def wire_registration(root: Path) -> AsyncIterator[WireRegistration]:
    path = configuration(root)
    with (tls_certificate() as tls,
          patch.dict("os.environ", SSL_CERT_FILE=str(tls.certificate_path))):
        async with matrix_onboarding_server(tls=tls) as server:
            peer = server.provision_device(server.account("receiver"), "PEER")
            async with matrix_peer(server, peer, root / "peer"):
                prompts = RegistrationPrompts(server.account("sender"), server.url, server.room_id)
                yield WireRegistration(path, server, prompts)


def replace_saved(case: SavedIdentity, **changes: str | int | None) -> None:
    path = case.layout.credential_path(case.client_id)
    path.write_text(json.dumps({**case.ready.model_dump(), **changes}), encoding="utf-8")
