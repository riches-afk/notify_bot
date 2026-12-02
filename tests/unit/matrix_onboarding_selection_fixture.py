from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final
from unittest import TestCase

from relay_engine.infrastructure.config_schema import (
    ClientConfig,
    MatrixConfig,
    ProcessorConfig,
    RelayConfig,
    RouteConfig,
    SourceConfig,
    StorageConfig,
    TargetConfig,
)

COLD_SELECTION: Final = """
import sys
from collections.abc import Iterator, Mapping
from unittest.mock import patch
from pathlib import Path
from pydantic import BaseModel

class PublicSettingsOnly(Mapping[str, str]):
    def __getitem__(self, key: str) -> str:
        if key == 'PYDANTIC_DISABLE_PLUGINS':
            return '__all__'
        raise AssertionError('configuration must not read secret values')

    def __iter__(self) -> Iterator[str]:
        return iter(('PYDANTIC_DISABLE_PLUGINS',))

    def __len__(self) -> int:
        return 1

blocked = dict.fromkeys((
    'nio', 'apprise', 'relay_engine.infrastructure.registry',
    'relay_engine.infrastructure.matrix_state', 'relay_engine.infrastructure.secrets',
))
with (
    patch.dict(sys.modules, blocked),
    patch('os.environ', PublicSettingsOnly()),
    patch('importlib.metadata.entry_points', side_effect=AssertionError('discovery')),
    patch('sqlite3.connect', side_effect=AssertionError('database')),
    patch('socket.create_connection', side_effect=AssertionError('network')),
    patch('socket.socket.connect', side_effect=AssertionError('network')),
    patch.object(Path, 'mkdir', side_effect=AssertionError('directory write')),
    patch.object(Path, 'write_text', side_effect=AssertionError('file write')),
    patch.object(Path, 'write_bytes', side_effect=AssertionError('file write')),
):
    from relay_engine.application.matrix_onboarding_selection import select_matrix_onboarding_target
    selected = select_matrix_onboarding_target(Path(sys.argv[1]))
    print(selected.client_id, selected.target_id, selected.room_env)
"""


class MatrixOnboardingSelectionFixture(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory(dir="/tmp/opencode", prefix="matrix-onboarding-selection-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "relay.json"
        self.config = RelayConfig(
            schema_version=1,
            matrix=MatrixConfig(base_path=str(self.root / "managed")),
            storage=StorageConfig(sqlite_path=str(self.root / "inbox.db")),
            sources=(SourceConfig(id="source", plugin="uninstalled-source", options={
                "headers": {"Authorization": "${ENV:UNSET_SOURCE_AUTH}"},
            }),),
            clients=(
                ClientConfig(id="other", plugin="uninstalled-client", options={"custom": True}),
                ClientConfig(id="18446744073709551615", plugin="matrix_e2ee", options={
                    "access_token_env": "SELECTED_MATRIX_TOKEN",
                }),
            ),
            targets=(
                TargetConfig(id="other_room", client_id="other", destination={"url_env": "UNSET"}),
                TargetConfig(id="room", client_id="18446744073709551615",
                             destination={"url_env": "ROOM_ENV"}),
            ),
            routes=(RouteConfig(
                id="route", source_ids=("source",), target_ids=("room",),
                processors=(ProcessorConfig(plugin="uninstalled-processor"),),
            ),),
        )

    def write_config(self) -> None:
        self.path.write_text(self.config.model_dump_json(), encoding="utf-8")

    def add_second_target(self) -> None:
        self.config = self.config.model_copy(update={
            "clients": (*self.config.clients, ClientConfig(
                id="0", plugin="matrix_e2ee", options={"access_token_env": "SECOND_TOKEN"},
            )),
            "targets": (*self.config.targets, TargetConfig(
                id="second_room", client_id="0", destination={"url_env": "SECOND_ROOM"},
            )),
        })
