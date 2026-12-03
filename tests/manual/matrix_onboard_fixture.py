import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, assert_never
from unittest.mock import patch

from relay_engine.domain.matrix_onboarding import MatrixVerifying
from relay_engine.domain.matrix_storage import (
    MatrixClientId,
    MatrixStorageLayout,
    parse_matrix_client_id,
)
from relay_engine.infrastructure.config_schema import (
    MatrixConfig,
    RelayConfig,
    StorageConfig,
)
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_onboarding_state
from relay_engine.infrastructure.matrix_yaml import MatrixYamlDocument
from tests.manual.matrix_onboard_peer import NativeSasPeer
from tests.manual.matrix_onboard_process import OnboardProcess
from tests.manual.matrix_onboarding_nio import matrix_peer
from tests.manual.matrix_onboarding_server import MatrixOnboardingServer, matrix_onboarding_server
from tests.manual.matrix_onboarding_wire import VERIFICATION_TYPES
from tests.sources.tls_fixture import tls_certificate


@dataclass(frozen=True, slots=True)
class OnboardScenario:
    root: Path
    server: MatrixOnboardingServer
    certificate: Path
    config_path: Path
    peers: tuple[NativeSasPeer, ...]

    @property
    def layout(self) -> MatrixStorageLayout:
        return MatrixStorageLayout(self.root / "matrix")

    @property
    def config(self) -> RelayConfig:
        return MatrixYamlDocument.parse(self.config_path.read_text(encoding="utf-8")).config

    @property
    def credential_files(self) -> tuple[Path, ...]:
        """Observe incomplete state without registering or manufacturing an identity."""
        return tuple(self.layout.base_path.joinpath("credential").glob("*.json"))

    @property
    def client_id(self) -> MatrixClientId:
        files = self.credential_files
        assert len(files) == 1, "Expected exactly one CLI-created credential checkpoint"
        return parse_matrix_client_id(files[0].stem)

    @property
    def credentials(self) -> Path:
        return self.layout.credential_path(self.client_id)

    @property
    def crypto(self) -> Path:
        return self.layout.crypto_store_path(self.client_id)

    def environment(self) -> dict[str, str]:
        return {
            "PATH": os.defpath, "PWD": str(self.root), "TMPDIR": str(self.root),
            "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "PYTHONUNBUFFERED": "1",
            "SSL_CERT_FILE": str(self.certificate),
        }

    def arguments(
        self, *, resume: bool = False,
        trust_mode: Literal["sas", "tofu"] | None = "tofu",
    ) -> tuple[str, ...]:
        return ("matrix", "resume" if resume else "login", "-c", str(self.config_path),
                *(("--client-id", self.client_id) if resume else ("--target-id", "room")),
                *(("--trust-mode", trust_mode) if trust_mode is not None else ()))

    async def login(self, child: OnboardProcess) -> None:
        account = self.server.account("sender")
        await child.expect(b"user ID: ")
        assert f"--client-id '{child.client_id}'" in child.output
        child.send(account.user_id + "\n")
        await child.expect(b"[y/N]: ")
        child.send("yes\n")
        await child.expect(b"Password: ")
        child.send(account.password + "\n")
        await child.expect(b"room ID: ")
        child.send(self.server.room_id + "\n")

    async def comparison(self, child: OnboardProcess, peer: NativeSasPeer) -> asyncio.Task[None]:
        await child.expect(b"Peer: ")
        retained = read_matrix_onboarding_state(self.credentials)
        assert isinstance(retained, MatrixVerifying)
        assert retained.schema_version == 1
        assert retained.client_id == child.client_id == self.client_id
        assert retained.crypto_store_path == str(self.crypto)
        task = asyncio.create_task(peer.verify(retained.user_id, retained.device_id))
        try:
            await child.expect(b"[y/yes, n/no, cancel]: ")
            async with asyncio.timeout(5):
                await peer.emoji_ready.wait()
            assert len(peer.emoji) == 7
            for emoji, label in peer.emoji:
                assert f"{emoji}  {label}" in child.output
            assert retained.user_id in child.output and retained.device_id in child.output
            assert peer.identity.user_id in child.output and peer.identity.device_id in child.output
            return task
        except (AssertionError, TimeoutError, asyncio.CancelledError):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise

    def assert_passive(self) -> None:
        assert not (self.root / "inbox.db").exists()
        assert not self.config.routes
        assert self.server.timeline_count == 0
        assert all(peer.peer.room_key_count == 0 for peer in self.peers)
        assert not any(record.kind in {"claim", "room_send", "plaintext_room", "unknown"}
                       for record in self.server.records)
        schema_version = (read_matrix_onboarding_state(self.credentials).schema_version
                          if self.credential_files else 2)
        match schema_version:
            case 2:
                assert not self.server.to_device
                assert not self.server.verification_records
            case 1:
                assert all(queued.event.type in VERIFICATION_TYPES
                           for queued in self.server.to_device)
                assert all(record.event_type in VERIFICATION_TYPES
                           for record in self.server.verification_records)
            case unreachable:
                assert_never(unreachable)

    def assert_private_output(self, child: OnboardProcess) -> None:
        canaries = [self.server.account("sender").password, "M_UNKNOWN", "M_FORBIDDEN",
                    "Synthetic fixture failure", "access_token", "pickle_key",
                    "/_matrix/", "/.well-known/"]
        for device in self.server.device_keys.values():
            canaries.extend(device.keys.values())
        if self.credential_files:
            state = read_matrix_onboarding_state(self.credentials)
            canaries.append(state.pickle_key)
            if state.access_token is not None:
                canaries.append(state.access_token)
        assert all(value not in child.output for value in canaries)


@asynccontextmanager
async def onboard_scenario(*, peers: int = 1) -> AsyncIterator[OnboardScenario]:
    async with AsyncExitStack() as stack:
        directory = stack.enter_context(TemporaryDirectory(
            prefix="matrix-onboard-",
        ))
        root = Path(directory)
        (root / "matrix").mkdir(mode=0o700)
        with patch("tests.sources.tls_fixture.TemporaryDirectory",
                   partial(TemporaryDirectory, dir=root)):
            certificate = stack.enter_context(tls_certificate())
        server = await stack.enter_async_context(matrix_onboarding_server(tls=certificate))
        server.account("sender")
        remotes: list[NativeSasPeer] = []
        for index in range(peers):
            account = server.account("receiver" if index == 0 else "sender")
            identity = server.provision_device(account, f"PEER{index}")
            peer = await stack.enter_async_context(matrix_peer(
                server, identity, root / f"p{index}",
            ))
            remotes.append(NativeSasPeer(peer, identity))
        config = RelayConfig(
            schema_version=1, storage=StorageConfig(sqlite_path=str(root / "inbox.db")),
            matrix=MatrixConfig(base_path=str(root / "matrix")),
        )
        config_path = root / "config.yaml"
        config_path.write_text(config.model_dump_json(), encoding="utf-8")
        config_path.chmod(0o600)
        yield OnboardScenario(
            root, server, certificate.certificate_path, config_path, tuple(remotes),
        )
