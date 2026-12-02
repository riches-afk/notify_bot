import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest

from relay_engine.application.matrix_identity_registration import resume_identity
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_identity import MatrixIdentityResume
from relay_engine.infrastructure.matrix_identity_console import MatrixIdentityConsole
from tests.application.matrix_identity_registration_fixture import replace_saved, saved_identity


@pytest.mark.parametrize("schema_version", [1, 2])
def test_rejects_offline_publication_when_ready_owner_lock_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, schema_version: int,
) -> None:
    # Given
    monkeypatch.chdir(tmp_path)
    case = saved_identity(tmp_path)
    replace_saved(case, schema_version=schema_version)
    lock = case.layout.crypto_store_path(case.client_id) / "owner.lock"
    lock.unlink()
    configuration = case.path.read_bytes()
    credentials = case.layout.credential_path(case.client_id).read_bytes()

    # When / Then
    with (
        patch("relay_engine.application.matrix_identity_registration.complete_matrix_onboarding",
              side_effect=AssertionError("Ready publication must remain offline")),
        patch("sqlite3.connect", side_effect=AssertionError("Ready publication opened SQLite")),
        patch("socket.socket.connect",
              side_effect=AssertionError("Ready publication used network")),
        pytest.raises(ConfigurationError) as raised,
    ):
        asyncio.run(resume_identity(
            MatrixIdentityResume(case.path, case.client_id), MatrixIdentityConsole(),
        ))
    assert raised.value.path == "matrix_credentials"
    assert not lock.exists()
    assert case.path.read_bytes() == configuration
    assert case.layout.credential_path(case.client_id).read_bytes() == credentials
