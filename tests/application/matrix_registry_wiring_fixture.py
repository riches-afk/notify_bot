import asyncio
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import yaml

from relay_engine.domain.models import DeliveryRequest, TextContent
from relay_engine.domain.repository import DeliveryCandidate
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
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


class MatrixRegistryWiringFixture(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.store = self.directory / "missing-crypto"
        self.database = self.directory / "inbox.db"
        self.config_path = self.directory / "relay.yaml"
        self.secrets = MatrixSecrets()
        self.parsed = parse_configuration(matrix_text({
            "crypto_store_path": str(self.store), "timeout_seconds": 17,
        }), builtin_registry(), self.secrets.values)
        self.snapshot = self.parsed.snapshot
        self.config = self.parsed.config.model_copy(update={
            "storage": self.parsed.config.storage.model_copy(update={
                "sqlite_path": str(self.database),
            }),
        })
        self.candidate = DeliveryCandidate(DeliveryRequest(
            delivery_id="delivery", event_id="event", route_id="route", target_id="alerts",
            destination={"url_env": "MATRIX_ROOM_ID"}, content=TextContent(text="synthetic"),
        ), "notices", self.snapshot.config_hash)

    def write_config(self) -> None:
        self.config_path.write_text(
            yaml.safe_dump(self.config.model_dump(mode="json")), encoding="utf-8",
        )


def cold_matrix_runtime_probe() -> None:
    with TemporaryDirectory() as directory, matrix_preflight_guard():
        from relay_engine.application.client_runtime import open_client_runtime
        from relay_engine.clients.matrix_e2ee import MatrixClient

        secrets = MatrixSecrets()
        parsed = parse_configuration(matrix_text({
            "crypto_store_path": str(Path(directory) / "missing-crypto"),
        }), builtin_registry(), secrets.values)

        async def exercise() -> None:
            with patch.object(MatrixClient, "send", side_effect=AssertionError("preflight send")):
                async with open_client_runtime(parsed.config, secrets=secrets) as runtime:
                    assert isinstance(runtime.clients["notices"], MatrixClient)
                    assert secrets.lookups == []
                    await runtime.bindings.validate_routing_snapshot(parsed.snapshot)
            assert set(secrets.lookups) == set(secrets.values)

        asyncio.run(exercise())
        assert list(Path(directory).iterdir()) == []
