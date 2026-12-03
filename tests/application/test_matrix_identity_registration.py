import asyncio
import signal
from pathlib import Path
from typing import Literal, assert_never
from unittest.mock import patch

import pytest

from relay_engine.application.matrix_identity_registration import register_identity, resume_identity
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.matrix_errors import MatrixYamlError
from relay_engine.domain.matrix_identity import (
    MatrixIdentityError,
    MatrixIdentityRegistration,
    MatrixIdentityResume,
)
from relay_engine.domain.matrix_lifecycle import MatrixDeletionBinding, MatrixStorageError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError, MatrixReady
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.matrix_identity_console import MatrixIdentityConsole
from relay_engine.infrastructure.matrix_lifecycle import MatrixResources
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_onboarding_state
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.matrix_yaml import (
    capture_matrix_yaml,
)
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.application.matrix_identity_registration_fixture import (
    replace_saved,
    saved_identity,
    wire_registration,
)
from tests.infrastructure.matrix_onboarding_terminal_fixture import turn


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def test_registers_after_ready_when_real_onboarding_completes(tmp_path: Path) -> None:
    # Given
    async def scenario() -> None:
        async with wire_registration(tmp_path) as case:
            original = MatrixResources.close

            async def close(resources: MatrixResources) -> None:
                assert not capture_matrix_yaml(case.path).document.config.clients
                await original(resources)

            # When
            with patch.object(MatrixResources, "close", close):
                result = await register_identity(
                    MatrixIdentityRegistration(case.path, trust_mode="tofu"), case.prompts,
                )
            # Then
            config = capture_matrix_yaml(case.path).document.config
            client = config.clients[0]
            assert result.client_id == case.prompts.client_id == client.id
            assert client.options == {}
            assert config.targets[0].id == result.target_id == f"matrix_{result.client_id}_room"
            assert config.targets[0].destination == {"url_env": f"MATRIX_ROOM_{result.client_id}"}
            ready = read_matrix_onboarding_state(
                tmp_path / "matrix" / "credential" / f"{result.client_id}.json",
            )
            assert isinstance(ready, MatrixReady)
            assert case.server.login_count == 1
            assert case.server.timeline_count == 0 and not case.server.verification_records
            assert not (tmp_path / "inbox.db").exists() and config.routes == ()

    asyncio.run(scenario())


def test_publishes_without_onboarding_when_ready_yaml_is_missing(tmp_path: Path) -> None:
    # Given
    case = saved_identity(tmp_path)
    before = case.layout.credential_path(case.client_id).read_bytes()
    store = case.layout.crypto_store_path(case.client_id) / "crypto.db"
    inode = store.stat().st_ino
    # When
    with patch("relay_engine.application.matrix_identity_registration.complete_matrix_onboarding",
               side_effect=AssertionError("Ready publication must not authenticate or verify")):
        result = asyncio.run(resume_identity(
            MatrixIdentityResume(case.path, case.client_id), MatrixIdentityConsole(),
        ))
    # Then
    config = capture_matrix_yaml(case.path).document.config
    assert (result.client_id, result.target_id) == (case.client_id, "retained_room")
    assert config.clients[0].id == case.client_id and config.targets[0].id == "retained_room"
    assert case.layout.credential_path(case.client_id).read_bytes() == before
    assert store.stat().st_ino == inode


@pytest.mark.parametrize("change", ["client_id", "crypto_store_path", "target_conflict"])
def test_preserves_ready_when_binding_is_inconsistent(
    tmp_path: Path, change: Literal["client_id", "crypto_store_path", "target_conflict"],
) -> None:
    # Given
    case = saved_identity(tmp_path)
    match change:
        case "target_conflict":
            text = case.path.read_text().replace("targets: []", "targets: [{id: retained_room, "
                                                "client_id: other, destination: {url_env: OTHER}}]")
            case.path.write_text(text)
        case "client_id":
            replace_saved(case, client_id="0" if case.client_id != "0" else "1")
        case "crypto_store_path":
            replace_saved(case, crypto_store_path=str(tmp_path / "other"))
        case unreachable:
            assert_never(unreachable)
    before = case.layout.credential_path(case.client_id).read_bytes()
    # When / Then
    with pytest.raises((MatrixIdentityError, MatrixOnboardingError)):
        asyncio.run(resume_identity(
            MatrixIdentityResume(case.path, case.client_id), MatrixIdentityConsole(),
        ))
    assert case.layout.credential_path(case.client_id).read_bytes() == before
    assert not capture_matrix_yaml(case.path).document.config.clients


def test_rejects_without_mutation_when_ready_mode_conflicts(tmp_path: Path) -> None:
    # Given
    case = saved_identity(tmp_path)
    before = case.layout.credential_path(case.client_id).read_bytes()
    # When / Then
    with pytest.raises(MatrixOnboardingError, match="transition"):
        asyncio.run(resume_identity(
            MatrixIdentityResume(case.path, case.client_id, trust_mode="tofu"),
            MatrixIdentityConsole(),
        ))
    assert case.layout.credential_path(case.client_id).read_bytes() == before
    assert not capture_matrix_yaml(case.path).document.config.clients


def test_rejects_without_recreating_when_ready_crypto_is_missing(tmp_path: Path) -> None:
    # Given
    case = saved_identity(tmp_path)
    store = case.layout.crypto_store_path(case.client_id) / "crypto.db"
    store.unlink()
    # When / Then
    with pytest.raises(ConfigurationError):
        asyncio.run(resume_identity(
            MatrixIdentityResume(case.path, case.client_id), MatrixIdentityConsole(),
        ))
    assert not store.exists()
    assert not capture_matrix_yaml(case.path).document.config.clients


def test_refuses_login_when_saved_outcome_is_uncertain(tmp_path: Path) -> None:
    # Given
    case = saved_identity(tmp_path)
    replace_saved(case, phase="login_pending", device_id=None, access_token=None)
    # When / Then
    with pytest.raises(MatrixOnboardingError, match="state"):
        asyncio.run(resume_identity(
            MatrixIdentityResume(case.path, case.client_id), MatrixIdentityConsole(),
        ))
    assert not capture_matrix_yaml(case.path).document.config.clients


def test_retains_generated_id_when_operator_cancels_before_auth(tmp_path: Path) -> None:
    # Given
    async def scenario() -> None:
        async with wire_registration(tmp_path) as case:
            case.prompts.cancel_at_user = True
            # When / Then
            with pytest.raises(asyncio.CancelledError):
                await register_identity(MatrixIdentityRegistration(case.path), case.prompts)
            with open_matrix_root(MatrixStorageLayout(tmp_path / "matrix")) as lease:
                assert lease.read().reserved_ids == (case.prompts.client_id,)
            assert case.server.login_count == 0 and not case.prompts.calls
            assert not capture_matrix_yaml(case.path).document.config.clients

    asyncio.run(scenario())


def test_revalidates_without_duplicate_yaml_when_ready_is_registered(tmp_path: Path) -> None:
    # Given
    async def scenario() -> None:
        async with wire_registration(tmp_path) as case:
            identity = await register_identity(
                MatrixIdentityRegistration(case.path, trust_mode="tofu"), case.prompts,
            )
            before, requests = case.path.read_bytes(), case.server.request_count
            # When
            repeated = await resume_identity(
                MatrixIdentityResume(case.path, identity.client_id), case.prompts,
            )
            # Then
            assert repeated == identity and case.path.read_bytes() == before
            assert case.server.login_count == 1 and case.server.request_count > requests

    asyncio.run(scenario())


@pytest.mark.parametrize("retired", [False, True])
def test_refuses_resume_when_id_is_unreserved_or_retired(tmp_path: Path, retired: bool) -> None:
    # Given
    case = saved_identity(tmp_path)
    selected = parse_matrix_client_id("0" if case.client_id != "0" else "1")
    if retired:
        selected = case.client_id
        with open_matrix_root(case.layout, exclusive=True) as lease:
            lease.begin_delete(MatrixDeletionBinding(
                client_id=selected, root_path=str(case.layout.base_path),
                config_path=str(case.path),
                config_digest="0" * 64, edited_config_digest="1" * 64, manifest_digest="2" * 64,
            ))
    # When / Then
    with pytest.raises((MatrixIdentityError, MatrixStorageError)):
        asyncio.run(resume_identity(
            MatrixIdentityResume(case.path, selected), MatrixIdentityConsole(),
        ))
    assert not capture_matrix_yaml(case.path).document.config.clients


@pytest.mark.parametrize("unsafe", [False, True])
def test_refuses_before_auth_when_yaml_or_target_conflicts(tmp_path: Path, unsafe: bool) -> None:
    # Given
    case = saved_identity(tmp_path)
    text = case.path.read_text()
    text = (text.replace("clients: []\ntargets: []", "clients: &shared []\ntargets: *shared")
            if unsafe else text.replace("targets: []", "targets: [{id: retained_room, "
                                        "client_id: other, destination: {url_env: OTHER}}]"))
    case.path.write_text(text)
    # When / Then
    with (patch("relay_engine.application.matrix_identity_registration.complete_matrix_onboarding",
                side_effect=AssertionError("Candidate validation must precede onboarding")),
          pytest.raises(MatrixYamlError)):
        asyncio.run(register_identity(
            MatrixIdentityRegistration(case.path, target_id="retained_room"),
            MatrixIdentityConsole(),
        ))
    assert case.path.read_text() == text


def test_preserves_ready_when_operator_changes_yaml_during_login(tmp_path: Path) -> None:
    # Given
    async def scenario() -> None:
        async with wire_registration(tmp_path) as case:
            original = case.prompts.read_password

            async def password() -> str:
                case.path.write_text(case.path.read_text() + "# operator edit\n")
                return await original()

            # When / Then
            with (patch.object(case.prompts, "read_password", password),
                  pytest.raises(MatrixIdentityError) as raised):
                await register_identity(
                    MatrixIdentityRegistration(case.path, trust_mode="tofu"), case.prompts,
                )
            assert raised.value.client_id == case.prompts.client_id
            assert case.path.read_text().endswith("# operator edit\n")
            assert isinstance(read_matrix_onboarding_state(
                tmp_path / "matrix" / "credential" / f"{case.prompts.client_id}.json",
            ), MatrixReady)

    asyncio.run(scenario())


def test_holds_owners_through_drain_when_signals_repeat(tmp_path: Path) -> None:
    # Given
    async def scenario() -> None:
        async with wire_registration(tmp_path) as case:
            entered, release = asyncio.Event(), asyncio.Event()
            original = MatrixResources.close
            previous = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)

            async def close(resources: MatrixResources) -> None:
                entered.set()
                await release.wait()
                await original(resources)

            with patch.object(MatrixResources, "close", close):
                task = asyncio.create_task(register_identity(
                    MatrixIdentityRegistration(case.path, trust_mode="tofu"), case.prompts,
                ))
                try:
                    async with asyncio.timeout(10):
                        await entered.wait()
                    # When
                    for signum in (signal.SIGINT, signal.SIGINT, signal.SIGTERM):
                        signal.raise_signal(signum)
                        await turn()
                    # Then
                    assert not task.done()
                    with pytest.raises(MatrixStorageError, match="locked"), open_matrix_root(
                        MatrixStorageLayout(tmp_path / "matrix"),
                    ):
                        pytest.fail("Root ownership escaped physical drain")
                    with pytest.raises(RuntimeStateError):
                        async with open_runtime_owner(tmp_path / "inbox.db"):
                            pytest.fail("Inbox ownership escaped physical drain")
                finally:
                    release.set()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            assert previous == (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
            assert not capture_matrix_yaml(case.path).document.config.clients

    asyncio.run(scenario())
