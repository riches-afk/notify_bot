import asyncio
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import yaml

from relay_engine.domain.matrix_storage import MatrixStorageLayout
from relay_engine.domain.models import DeliveryRequest, TextContent
from relay_engine.domain.repository import DeliveryCandidate
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.registry import builtin_registry
from tests.application.matrix_credentials_fixture import ManagedMatrixCredentialsFixture
from tests.clients.matrix_fixture import MatrixSecrets
from tests.unit.matrix_config_fixture import matrix_text


@contextmanager
def matrix_preflight_guard(*, inbox: bool = True) -> Iterator[None]:
    with ExitStack() as stack:
        stack.enter_context(patch.dict("sys.modules", dict.fromkeys((
            "nio", "vodozemac", "peewee", "aiohttp",
            "relay_engine.infrastructure.matrix_session",
            "relay_engine.infrastructure.matrix_state",
        ))))
        operations: tuple[str, ...] = (
            "socket.create_connection", "socket.socket.connect",
            "socket.socket.connect_ex", "pathlib.Path.mkdir",
        )
        if inbox:
            operations = (*operations, "sqlite3.connect")
        for operation in operations:
            stack.enter_context(patch(operation, side_effect=AssertionError("preflight I/O")))
        yield


class MatrixRegistryWiringFixture(ManagedMatrixCredentialsFixture, IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.directory = self.root
        self.store = self.crypto
        self.database = self.directory / "inbox.db"
        self.config_path = self.directory / "relay.yaml"
        self.secrets = MatrixSecrets()
        with open_matrix_root(MatrixStorageLayout(self.base)):
            pass
        self.ready_files(
            homeserver=self.secrets.values["MATRIX_HOMESERVER"],
            user_id=self.secrets.values["MATRIX_USER_ID"],
            device_id=self.secrets.values["MATRIX_DEVICE_ID"],
            access_token=self.secrets.values["MATRIX_ACCESS_TOKEN"],
            pickle_key=self.secrets.values["MATRIX_PICKLE_KEY"],
            room_id=self.secrets.values["MATRIX_ROOM_ID"],
        )
        self.parsed = parse_configuration(matrix_text({"timeout_seconds": 17}).replace(
            "matrix: {}", f"matrix: {{base_path: {self.base}}}",
        ), builtin_registry(), {})
        self.snapshot = self.parsed.snapshot
        self.config = self.parsed.config.model_copy(update={
            "storage": self.parsed.config.storage.model_copy(update={
                "sqlite_path": str(self.database),
            }),
        })
        self.candidate = DeliveryCandidate(DeliveryRequest(
            delivery_id="delivery", event_id="event", route_id="route", target_id="alerts",
            destination={"url_env": "MATRIX_ROOM_ID"}, content=TextContent(text="synthetic"),
        ), self.client_id, self.snapshot.config_hash)

    def write_config(self) -> None:
        self.config_path.write_text(
            yaml.safe_dump(self.config.model_dump(mode="json")), encoding="utf-8",
        )


def cold_matrix_runtime_probe() -> None:
    fixture = MatrixRegistryWiringFixture()
    fixture.setUp()
    try:
        from relay_engine.application.client_runtime import open_client_runtime
        from relay_engine.clients.matrix_e2ee import MatrixClient

        async def exercise() -> None:
            with (matrix_preflight_guard(), patch.object(
                MatrixClient, "send", side_effect=AssertionError("preflight send"),
            )):
                async with open_client_runtime(fixture.config, secrets=fixture.secrets) as runtime:
                    assert isinstance(runtime.clients[fixture.client_id], MatrixClient)
                    await runtime.bindings.validate_routing_snapshot(fixture.snapshot)
            assert fixture.secrets.lookups == []

        asyncio.run(exercise())
        assert not fixture.database.exists()
    finally:
        fixture.doCleanups()
