import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Final
from unittest import TestCase

from pydantic import Field, TypeAdapter

from relay_engine.domain.matrix_onboarding import MatrixOnboardingState
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.matrix_onboarding_files import open_matrix_onboarding

STATE: Final = TypeAdapter(Annotated[MatrixOnboardingState, Field(discriminator="phase")])
PHASES: Final = ("login_pending", "authenticated", "provisioning", "verifying", "ready")


class MatrixOnboardingFixture(TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory(prefix="onboarding-state-", dir="runtime")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).absolute()
        self.path = self.root / "onboarding" / "credentials.json"
        self.crypto = self.root / "matrix"
        self.lock = self.path.with_name(f".{self.path.name}.onboarding.lock")

    def payload(self, stage: str = "login_pending", **updates: JsonValue) -> bytes:
        values: dict[str, JsonValue] = {
            "schema_version": 1, "phase": stage, "client_id": "matrix-client",
            "target_id": "matrix-target", "homeserver": "https://matrix.example.org",
            "user_id": "@bot:example.org", "device_id": None, "access_token": None,
            "pickle_key": "private-pickle-key-" * 3, "room_id": None,
            "crypto_store_path": str(self.crypto),
        }
        if stage != "login_pending":
            values.update(device_id="ENGINE", access_token="private-access-token")
        if stage in ("verifying", "ready"):
            values["room_id"] = "!room:example.org"
        values.update(updates)
        return json.dumps(values).encode()

    def state(self, phase: str = "login_pending", **updates: JsonValue) -> MatrixOnboardingState:
        return STATE.validate_json(self.payload(phase, **updates), strict=True)

    def persist(self, phase: str) -> None:
        with open_matrix_onboarding(self.path, self.crypto) as store:
            for step in PHASES[:PHASES.index(phase) + 1]:
                store.write(self.state(step))

    def raw_file(self, raw: bytes) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.write_bytes(raw)
        self.path.chmod(0o600)
        self.lock.touch(mode=0o600, exist_ok=True)
