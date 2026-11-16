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
from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    RelayConfig,
    StorageConfig,
    TargetConfig,
)
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_onboarding_state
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
    config: RelayConfig
    config_path: Path
    credentials: Path
    peers: tuple[NativeSasPeer, ...]

    @property
    def crypto(self) -> Path:
        return self.root / "crypto"

    def environment(self) -> dict[str, str]:
        return {**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1",
                "SSL_CERT_FILE": str(self.certificate)}

    def arguments(
        self, *, resume: bool = False, migrate_tofu: bool = False,
        trust_mode: Literal["sas", "tofu"] | None = "tofu",
    ) -> tuple[str, ...]:
        return ("-c", str(self.config_path), "--credentials", str(self.credentials),
                *(("--resume",) if resume else ()),
                *(("--migrate-tofu",) if migrate_tofu else ()),
                *(("--trust-mode", trust_mode) if trust_mode is not None else ()))

    async def login(self, child: OnboardProcess) -> None:
        account = self.server.account("sender")
        await child.expect(b"user ID: ")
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
        assert self.server.timeline_count == 0
        assert all(peer.peer.room_key_count == 0 for peer in self.peers)
        assert not any(record.kind in {"claim", "room_send", "plaintext_room", "unknown"}
                       for record in self.server.records)
        schema_version = (read_matrix_onboarding_state(self.credentials).schema_version
                          if self.credentials.exists() else 2)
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
        if self.credentials.exists():
            state = read_matrix_onboarding_state(self.credentials)
            canaries.append(state.pickle_key)
            if state.access_token is not None:
                canaries.append(state.access_token)
        assert all(value not in child.output for value in canaries)


@asynccontextmanager
async def onboard_scenario(*, peers: int = 1) -> AsyncIterator[OnboardScenario]:
    async with AsyncExitStack() as stack:
        directory = stack.enter_context(TemporaryDirectory(dir="runtime", prefix="matrix-onboard-"))
        root = Path(directory)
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
            clients=(ClientConfig(id="matrix", plugin="matrix_e2ee", options={
                "crypto_store_path": str(root / "crypto"), "timeout_seconds": 5,
            }),),
            targets=(TargetConfig(id="room", client_id="matrix",
                                  destination={"url_env": "MATRIX_ONBOARD_TEST_ROOM"}),),
        )
        config_path = root / "config.json"
        config_path.write_text(config.model_dump_json(), encoding="utf-8")
        yield OnboardScenario(root, server, certificate.certificate_path, config, config_path,
                              root / "credentials.json", tuple(remotes))
