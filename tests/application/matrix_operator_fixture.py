import asyncio
import json
import os
import sqlite3
import ssl
import sys
from contextlib import AsyncExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_storage import MatrixStorageLayout
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_managed_fixture import managed_matrix_identity
from tests.manual.matrix_peer import MatrixPeer, matrix_peer
from tests.manual.matrix_server import matrix_server

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class CliResult:
    code: int
    stdout: str
    stderr: str


class MatrixOperatorFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        self.addAsyncCleanup(self.stack.aclose)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(
            prefix="matrix-operator-",
        )))
        self.server = await self.stack.enter_async_context(matrix_server())
        self.layout = MatrixStorageLayout(self.root / "matrix")
        self.ready = managed_matrix_identity(
            self.layout, self.server, "operator-private-pickle-canary-" * 2,
        )
        self.client_id = self.ready.client_id
        self.identity = self.server.identities[self.ready.access_token]
        self.path = Path(self.ready.crypto_store_path)
        self.config = self.root / "relay.json"
        self.ca = self.root / "ca.pem"
        certificate = self.server.client_ssl_context.get_ca_certs(binary_form=True)[0]
        self.ca.write_text(ssl.DER_cert_to_PEM_cert(certificate), encoding="ascii")
        self.connection = self.ready.connection()
        self.environment = {
            **os.environ, "PYTHONPATH": str(ROOT / "src"),
            "SSL_CERT_FILE": str(self.ca), "MATRIX_HOMESERVER": self.server.url,
            "MATRIX_USER_ID": self.identity.user_id, "MATRIX_DEVICE_ID": self.identity.device_id,
            "MATRIX_ACCESS_TOKEN": self.identity.access_token,
            "MATRIX_PICKLE_KEY": self.connection.pickle_key, "MATRIX_ROOM": self.server.room_id,
        }
        self.config.write_text(json.dumps({
            "schema_version": 1, "storage": {"sqlite_path": str(self.root / "inbox.db")},
            "matrix": {"base_path": str(self.layout.base_path)},
            "clients": [
                {"id": self.client_id, "plugin": "matrix_e2ee", "options": {}},
                {"id": "unrelated", "plugin": "missing-plugin", "options": {"secret": "UNSET"}},
            ],
            "sources": [{"id": "unrelated", "plugin": "missing-source", "options": {
                "url": "${ENV:OPERATOR_UNSET_SOURCE}",
            }}],
            "targets": [
                {"id": "room", "client_id": self.client_id,
                 "destination": {"url_env": "MATRIX_ROOM"}},
                {"id": "other", "client_id": "unrelated", "destination": {"url_env": "UNSET"}},
            ],
        }), encoding="utf-8")

    async def invoke(
        self, command: str, *arguments: str, launch: str | None = None,
    ) -> CliResult:
        entry = ("-m", "relay_engine") if launch is None else ("-c", launch)
        process = await asyncio.create_subprocess_exec(
            sys.executable, *entry, "matrix", command, "-c", str(self.config),
            "--client-id", self.client_id, *arguments, env=self.environment, cwd=self.root,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(15):
                stdout, stderr = await process.communicate()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        result = CliResult(process.returncode or 0, stdout.decode(), stderr.decode())
        for private in (self.connection.pickle_key, self.connection.access_token,
                        self.server.url, str(self.path), "Traceback"):
            self.assertNotIn(private, result.stdout + result.stderr)
        self.assertFalse((self.root / "inbox.db").exists())
        return result

    async def provision(self) -> CliResult:
        result = await self.invoke("provision", "--target-id", "room", "--resume")
        self.assertEqual(result.code, 0, result.stderr + result.stdout)
        return result

    async def receiver(self, suffix: str = "") -> MatrixPeer:
        identity = self.server.provision("receiver", "RECEIVER")
        return await self.stack.enter_async_context(matrix_peer(
            self.server, identity, self.root / ("receiver" + suffix),
        ))

    def local_keys(self) -> tuple[str, str]:
        with matrix_logging_scope(), open_matrix_state(self.connection, self.path) as state:
            return state.identity.ed25519, state.identity.curve25519

    def trust_rows(self) -> tuple[tuple[tuple[str | int, ...], ...], ...]:
        tables = ("relay_matrix_pins", "devicekeys", "keys", "devicetruststate")
        with closing(sqlite3.connect(self.path / "crypto.db")) as database:
            return tuple(tuple(database.execute(f"SELECT * FROM {table} ORDER BY 1"))
                         for table in tables)

    async def trust(self, peer: MatrixPeer) -> CliResult:
        keys = peer.identity_keys
        return await self.invoke(
            "trust", "--target-id", "room", "--user-id", "@receiver:fixture.invalid",
            "--device-id", "RECEIVER", "--ed25519", keys["ed25519"],
            "--curve25519", keys["curve25519"],
        )

    def assert_no_sends(self) -> None:
        self.assertEqual((self.server.timeline, self.server.to_device), ([], []))
        self.assertFalse(any(record.kind in {"room_send", "to_device", "plaintext_room"}
                             for record in self.server.records))
