import asyncio
import os
from pathlib import Path
from typing import Literal, assert_never

import pytest

from relay_engine.application.matrix_identity_deletion import delete_identity
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.matrix_deletion import MatrixDeletionError, MatrixIdentityDeletion
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.matrix_yaml import capture_matrix_yaml
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.application.matrix_identity_deletion_fixture import (
    DeletionInteraction,
    LeaseCheckingInteraction,
    cancel_during_unlink,
    deletion_case,
)
from tests.application.test_matrix_identity_guard import publish_phase
from tests.infrastructure.ctrl_process_fixture import prepare


@pytest.mark.parametrize('credential', ['missing', 'corrupt'])
def test_removes_only_selected_state_when_credentials_cannot_be_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, credential: str,
) -> None:
    # Given broken credentials and an unrelated identity with shared routing.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    if credential == 'missing':
        case.layout.credential_path(case.request.client_id).unlink()
    sibling = {key: data for key, data in case.owned_bytes().items() if '8' in key}
    prompts = DeletionInteraction()
    # When deleting through the public application service.
    result = asyncio.run(delete_identity(case.request, prompts))
    # Then YAML references/limits and files are removed without opening an inbox or secrets.
    assert result.status == 'deleted'
    assert case.owned_bytes() == sibling
    config = capture_matrix_yaml(case.config).document.config
    assert [client.id for client in config.clients] == ['8']
    assert [target.id for target in config.targets] == ['sibling']
    assert [(route.id, route.target_ids) for route in config.routes] == [('mixed', ('sibling',))]
    assert config.workers.delivery_client_rate_limits == {'8': 3}
    assert set(config.workers.delivery_target_limits) == {'sibling'}
    assert not (tmp_path / 'inbox.db').exists()
    plan = prompts.plans[0]
    assert {file.relative_path for file in plan.files} == {
        'credential/.7.json.onboarding.lock', 'crypto/7', 'crypto/7/crypto.db',
        'crypto/7/owner.lock', *(['credential/7.json'] if credential == 'corrupt' else []),
    }
    assert next(change for change in plan.config_changes if change.key == (
        'routes', 'mixed', 'target_ids',
    )).new_values == ('sibling',)
    with open_matrix_root(case.layout, exclusive=True) as root:
        assert root.read().retired_ids == (case.request.client_id,)
        assert root.read().pending_deletions == ()
        with pytest.raises(MatrixStorageError, match='retired'):
            root.require_active(case.request.client_id)
    assert (case.layout.base_path / '.maintenance.lock').exists()


@pytest.mark.parametrize('cancel', [False, True])
def test_preserves_identity_when_confirmation_is_declined_or_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool,
) -> None:
    # Given a complete preview that the user does not authorize.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    before, yaml = case.owned_bytes(), case.config.read_bytes()

    def interrupt() -> None:
        raise asyncio.CancelledError

    prompts = DeletionInteraction(False, interrupt if cancel else None)
    # When declining or interrupting the confirmation.
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(delete_identity(case.request, prompts))
    else:
        assert asyncio.run(delete_identity(case.request, prompts)).status == 'cancelled'
    # Then only common coordination metadata may exist; identity and retirement stay untouched.
    assert case.owned_bytes() == before
    assert case.config.read_bytes() == yaml
    with open_matrix_root(case.layout, exclusive=True) as root:
        state = root.read()
        assert state.retired_ids == ()
        assert state.pending_deletions == ()


@pytest.mark.parametrize('drift', ['yaml', 'replacement', 'files'])
def test_rejects_confirmed_plan_when_captured_state_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drift: Literal['yaml', 'replacement', 'files'],
) -> None:
    # Given external edits made while the user reviews the exact preview.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)

    def change() -> None:
        match drift:
            case 'yaml':
                case.config.write_text(case.config.read_text() + '# external edit\n')
            case 'replacement':
                replacement = tmp_path / 'replacement.yaml'
                replacement.write_bytes(case.config.read_bytes())
                replacement.replace(case.config)
            case 'files':
                path = case.layout.crypto_store_path(case.request.client_id) / 'new-file'
                path.write_bytes(b'x')
                path.chmod(0o600)
            case unreachable:
                assert_never(unreachable)

    # When the user confirms a stale plan.
    with pytest.raises(MatrixDeletionError, match='changed'):
        asyncio.run(delete_identity(case.request, DeletionInteraction(action=change)))
    # Then no retirement intent or deletion has been committed.
    assert case.layout.credential_path(case.request.client_id).exists()
    with open_matrix_root(case.layout, exclusive=True) as root:
        assert root.read().retired_ids == ()


def test_rejects_before_prompt_when_inbox_owner_is_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a foreground instance holding inbox admission without a SQLite file.
    monkeypatch.chdir(tmp_path)
    case, prompts = deletion_case(tmp_path), DeletionInteraction()

    async def attempt() -> None:
        async with open_runtime_owner(tmp_path / 'inbox.db'):
            with pytest.raises(RuntimeStateError, match='ownership'):
                await delete_identity(case.request, prompts)

    # When requesting deletion; Then busy ownership prevents even confirmation.
    asyncio.run(attempt())
    assert prompts.plans == []
    assert case.layout.credential_path(case.request.client_id).exists()


def test_rejects_before_prompt_when_controller_launch_is_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a controller whose launch cannot prove physical exit.
    monkeypatch.chdir(tmp_path)
    case, prompts = deletion_case(tmp_path), DeletionInteraction()
    with open_ctrl_files(tmp_path, create=True) as files:
        prepare(files)
        publish_phase(files, 'prepared')
    # When requesting deletion; Then no auto-stop or prompt occurs.
    with pytest.raises(CtrlError, match='binding'):
        asyncio.run(delete_identity(case.request, prompts))
    assert prompts.plans == []


def test_retries_remaining_cleanup_when_unlink_failed_after_yaml_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a failure after one real unlink, with YAML already atomically changed.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    unlink = os.unlink

    def fail_crypto(path: str | bytes | os.PathLike[str] | os.PathLike[bytes], *,
                    dir_fd: int | None = None) -> None:
        if path == 'crypto.db':
            raise PermissionError('injected unlink failure')
        unlink(path, dir_fd=dir_fd)

    with monkeypatch.context() as failure:
        failure.setattr(os, 'unlink', fail_crypto)
        with pytest.raises(MatrixStorageError, match='filesystem'):
            asyncio.run(delete_identity(case.request, DeletionInteraction()))
    assert not case.layout.credential_path(case.request.client_id).exists()
    config = capture_matrix_yaml(case.config).document.config
    assert [client.id for client in config.clients] == ['8']
    with open_matrix_root(case.layout, exclusive=True) as root:
        original = root.read().pending_deletions[0]
    other = tmp_path / 'other.yaml'
    other.write_bytes(case.config.read_bytes())
    with pytest.raises(MatrixDeletionError, match='binding'):
        asyncio.run(delete_identity(MatrixIdentityDeletion(other, case.request.client_id),
                                    DeletionInteraction()))
    # When explicitly retrying with a fresh human confirmation of only remaining work.
    prompts = DeletionInteraction()
    result = asyncio.run(delete_identity(case.request, prompts))
    # Then the original binding is reused and retirement remains permanent.
    assert result.status == 'deleted'
    assert 'credential/7.json' not in {file.relative_path for file in prompts.plans[0].files}
    assert prompts.plans[0].pending
    assert prompts.plans[0].config_changes == ()
    with open_matrix_root(case.layout, exclusive=True) as root:
        assert root.read().pending_deletions == ()
        assert original.client_id in root.read().retired_ids
    repeated = asyncio.run(delete_identity(case.request, DeletionInteraction()))
    assert repeated.status == 'already_removed'


@pytest.mark.parametrize('kind', ['unknown', 'nonmatrix'])
def test_rejects_unowned_id_when_no_managed_identity_authorizes_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    # Given either an unknown canonical ID or a non-Matrix binding with the selected ID.
    monkeypatch.chdir(tmp_path)
    case, prompts = deletion_case(tmp_path), DeletionInteraction()
    request = MatrixIdentityDeletion(case.config, parse_matrix_client_id('9'))
    if kind == 'nonmatrix':
        case.config.write_text(case.config.read_text().replace("id: '7', plugin: matrix_e2ee",
                                                             "id: '7', plugin: custom"))
        request = case.request
    # When deleting; Then no plan or state mutation is authorized by stray files alone.
    with pytest.raises(MatrixDeletionError):
        asyncio.run(delete_identity(request, prompts))
    assert prompts.plans == []


def test_cleans_reserved_id_when_no_yaml_client_was_ever_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a reserved identity with corrupt credentials and unpublished YAML registration.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    with open_matrix_root(case.layout, exclusive=True) as root:
        reserved = root.reserve_id((case.request.client_id, parse_matrix_client_id('8')))
    credential = case.layout.credential_path(reserved)
    credential.write_bytes(b'{broken')
    credential.chmod(0o600)
    request = MatrixIdentityDeletion(case.config, reserved)
    # When explicitly deleting its ledger-owned namespace.
    result = asyncio.run(delete_identity(request, DeletionInteraction()))
    # Then unpublished state is cleaned and the ID cannot be admitted again.
    assert result.status == 'deleted'
    assert not credential.exists()
    with open_matrix_root(case.layout, exclusive=True) as root:
        assert reserved not in root.read().reserved_ids
        assert reserved in root.read().retired_ids


def test_drains_cleanup_when_owner_receives_repeated_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a confirmed deletion with a physical unlink paused in its worker thread.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    # When repeatedly cancelling; Then root/inbox exclusion lasts until cleanup physically exits.
    asyncio.run(cancel_during_unlink(case, monkeypatch))
    assert not case.layout.crypto_store_path(case.request.client_id).exists()
    with open_matrix_root(case.layout, exclusive=True) as root:
        assert root.read().pending_deletions == ()
        assert case.request.client_id in root.read().retired_ids


def test_retains_ownership_when_user_is_reviewing_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a stopped instance and a human interaction that probes independent owners.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    interaction = LeaseCheckingInteraction(case)
    # When the plan is reviewed; Then root and inbox owners are excluded throughout the prompt.
    assert asyncio.run(delete_identity(case.request, interaction)).status == 'cancelled'
    assert interaction.checked


def test_rejects_before_prompt_when_matrix_root_does_not_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a configuration whose root was moved out of the configured namespace.
    monkeypatch.chdir(tmp_path)
    case, prompts = deletion_case(tmp_path), DeletionInteraction()
    case.layout.base_path.rename(tmp_path / 'retained-matrix')
    # When deletion is requested; Then the missing root is never recreated.
    with pytest.raises(MatrixStorageError, match='filesystem'):
        asyncio.run(delete_identity(case.request, prompts))
    assert not case.layout.base_path.exists()
    assert prompts.plans == []
