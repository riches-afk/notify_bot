import asyncio
import ssl
from contextlib import AsyncExitStack
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from relay_engine.application.matrix_onboarding_login import login_matrix_onboarding
from relay_engine.application.matrix_onboarding_selection import select_matrix_onboarding_target
from relay_engine.domain.matrix_onboarding import (
    MatrixOnboardingState,
    MatrixProvisioning,
    MatrixVerifying,
)
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    MatrixConfig,
    NetworkConfig,
    ProxyConfig,
    RelayConfig,
    SourceConfig,
    StorageConfig,
    TargetConfig,
)
from relay_engine.infrastructure.matrix_onboarding_config import bind_matrix_onboarding_target
from relay_engine.infrastructure.matrix_onboarding_files import (
    open_matrix_onboarding,
    read_matrix_onboarding_state,
)
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from tests.manual.matrix_onboarding_server import matrix_onboarding_server
from tests.manual.matrix_onboarding_wire import SyntheticAccount


class LoginPrompts:
    def __init__(self, account: SyntheticAccount, origin: str, room_id: str) -> None:
        self.account = account
        self.user_id = account.user_id
        self.origin = origin
        self.room_id = room_id
        self.consent = True
        self.calls: list[str] = []
        self.room_entered = asyncio.Event()
        self.room_release = asyncio.Event()
        self.room_release.set()

    async def read_user_id(self) -> str:
        self.calls.append("user_id")
        return self.user_id

    async def confirm_homeserver(self, origin: str) -> bool:
        if origin != self.origin:
            raise AssertionError("Unexpected discovery origin")
        self.calls.append("confirm")
        return self.consent

    async def read_password(self) -> str:
        self.calls.append("password")
        return self.account.password

    async def read_room_id(self) -> str:
        self.calls.append("room_id")
        self.room_entered.set()
        await self.room_release.wait()
        return self.room_id


class MatrixOnboardingLoginFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        directory = self.stack.enter_context(TemporaryDirectory(
            prefix="matrix-onboarding-login-",
        ))
        self.root = Path(directory)
        self.layout = MatrixStorageLayout(self.root / "managed")
        self.layout.base_path.mkdir(mode=0o700)
        with open_matrix_root(self.layout) as root:
            root.check()
        self.client_id = parse_matrix_client_id("14653128907430852617")
        self.crypto = self.layout.crypto_store_path(self.client_id)
        self.credentials = self.layout.credential_path(self.client_id)
        self.stack.enter_context(patch(
            "tests.sources.tls_fixture.TemporaryDirectory",
            partial(TemporaryDirectory, dir=self.root),
        ))
        self.server = await self.stack.enter_async_context(matrix_onboarding_server())
        self.account = self.server.account("sender")
        certificate = self.server.client_ssl_context.get_ca_certs(binary_form=True)[0]
        self.ca = self.root / "ca.pem"
        self.ca.write_text(ssl.DER_cert_to_PEM_cert(certificate), encoding="ascii")
        self.stack.enter_context(patch.dict("os.environ", SSL_CERT_FILE=str(self.ca)))
        self.config = RelayConfig(
            schema_version=1, storage=StorageConfig(sqlite_path=str(self.root / "inbox.db")),
            matrix=MatrixConfig(base_path=str(self.layout.base_path)),
            sources=(SourceConfig(id="unrelated", plugin="uninstalled-source", options={
                "authorization": "${ENV:UNRELATED_SECRET}",
            }),),
            clients=(ClientConfig(id=self.client_id, plugin="matrix_e2ee", options={
                "timeout_seconds": 3,
            }),),
            targets=(TargetConfig(id="room", client_id=self.client_id,
                                  destination={"url_env": "UNREAD_ROOM_SECRET"}),),
        )
        self.config_path = self.root / "config.json"
        self.config_path.write_text(self.config.model_dump_json(), encoding="utf-8")
        self.binding = select_matrix_onboarding_target(self.config_path)
        self.prompts = LoginPrompts(self.account, self.server.url, self.server.room_id)

    def state(self) -> MatrixOnboardingState:
        return read_matrix_onboarding_state(self.credentials)

    async def login(self, *, resume: bool = False, migrate_tofu: bool = False,
                    trust_mode: Literal["sas", "tofu"] | None = "tofu",
                    ) -> MatrixProvisioning | MatrixVerifying:
        with open_matrix_onboarding(self.credentials, self.crypto) as files:
            return await login_matrix_onboarding(
                self.binding, files, self.prompts, resume=resume, migrate_tofu=migrate_tofu,
                trust_mode=trust_mode,
            )

    def bind_proxy(self, proxy: ProxyConfig, *, supported: bool = True) -> None:
        config = self.config.model_copy(update={
            "network": NetworkConfig(proxy=proxy),
            "sources": () if supported else self.config.sources,
        })
        self.binding = bind_matrix_onboarding_target(config, "room")

    def assert_no_sends(self) -> None:
        self.assertEqual((self.server.timeline, self.server.to_device), ([], []))
        self.assertFalse(self.server.verification_records)
        self.assertFalse(any(record.kind in {
            "room_send", "to_device", "plaintext_room", "claim", "sync", "unknown",
        } for record in self.server.records))
