import asyncio
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from typing import Literal, assert_never

import pytest

from relay_engine.application.matrix_identity_deletion import delete_identity
from relay_engine.domain.matrix_deletion import MatrixDeletionError, MatrixIdentityDeletion
from relay_engine.domain.matrix_lifecycle import MatrixDeletionBinding, MatrixLifecycleState
from relay_engine.infrastructure.matrix_deletion_files import capture_matrix_files
from relay_engine.infrastructure.matrix_lifecycle_files import publish_matrix_lifecycle
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.matrix_yaml import capture_matrix_yaml, publish_matrix_yaml
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.application.matrix_identity_deletion_fixture import (
    DeletionCase,
    DeletionInteraction,
    deletion_case,
)


def snapshot(root: Path) -> tuple[tuple[Path, int, bytes | None], ...]:
    return tuple((path.relative_to(root), path.stat().st_ino,
                  path.read_bytes() if path.is_file() else None)
                 for path in sorted(root.rglob('*')))


def remove_registration(case: DeletionCase, *, pending: bool) -> None:
    capture = capture_matrix_yaml(case.config)
    edit = capture.document.prepare_deletion(case.request.client_id)
    with open_matrix_root(case.layout, exclusive=True) as root:
        if pending:
            root.begin_delete(MatrixDeletionBinding(
                client_id=case.request.client_id, root_path=str(case.layout.base_path),
                config_path=str(capture.path),
                config_digest=sha256(capture.document.text.encode()).hexdigest(),
                edited_config_digest=sha256(edit.text.encode()).hexdigest(),
                manifest_digest=capture_matrix_files(root, case.request.client_id).digest,
            ))
        else:
            publish_matrix_lifecycle(root, MatrixLifecycleState(
                version=1, reserved_ids=(case.request.client_id,), retired_ids=(),
                pending_deletions=(),
            ), root.read())
        publish_matrix_yaml(capture, edit)


@pytest.mark.parametrize('phase', ['registered', 'orphan', 'pending'])
def test_preserves_sqlite_history_when_configured_inbox_is_inside_deleted_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    phase: Literal['registered', 'orphan', 'pending'],
) -> None:
    # Given actual private WAL SQLite history and a stable inbox owner inside the ID tree.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    database = case.layout.crypto_store_path(case.request.client_id) / 'inbox.db'
    case.config.write_text(case.config.read_text().replace(str(tmp_path / 'inbox.db'),
                                                         str(database)))

    async def reserve() -> None:
        async with open_runtime_owner(database):
            pass

    with closing(sqlite3.connect(database)) as connection:
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('CREATE TABLE history (body BLOB NOT NULL)')
        connection.execute('INSERT INTO history VALUES (?)', (b'persisted\x00history',))
        connection.commit()
        for path in (database, Path(f'{database}-wal'), Path(f'{database}-shm')):
            path.chmod(0o600)
        asyncio.run(reserve())
        match phase:
            case 'registered':
                pass
            case 'orphan' | 'pending':
                remove_registration(case, pending=phase == 'pending')
            case unreachable:
                assert_never(unreachable)
        before = snapshot(tmp_path)
        prompts = DeletionInteraction()
        # When requesting deletion, including a retry after the client was removed from YAML.
        with pytest.raises(MatrixDeletionError) as caught:
            asyncio.run(delete_identity(case.request, prompts))
        # Then refusal precedes preview and leaves bytes, inodes, config and ledger unchanged.
        assert caught.value.reason == 'protected'
        assert str(tmp_path) not in str(caught.value)
        assert prompts.plans == []
        assert snapshot(tmp_path) == before
        assert connection.execute('SELECT body FROM history').fetchall() == [
            (b'persisted\x00history',),
        ]


@pytest.mark.parametrize('relative', [
    'crypto/7/missing/inbox.db', 'crypto/8/../7/missing/inbox.db',
    'crypto', 'crypto/7', 'credential', 'credential/7.json/nested/inbox.db', 'credential/7.json',
    'credential/.7.json.onboarding.lock', 'credential/.7.json.' + 'a' * 32 + '.tmp',
])
def test_rejects_before_sidecar_creation_when_configured_inbox_overlaps_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str,
) -> None:
    # Given a protected configured path, whether or not a database already exists there.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    database = case.layout.base_path / relative
    case.config.write_text(case.config.read_text().replace(str(tmp_path / 'inbox.db'),
                                                         str(database)))
    before, prompts = snapshot(tmp_path), DeletionInteraction()
    # When requesting deletion; Then even missing ID-local ownership paths are never created.
    with pytest.raises(MatrixDeletionError) as caught:
        asyncio.run(delete_identity(case.request, prompts))
    assert caught.value.reason == 'protected'
    assert prompts.plans == []
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize('relative', [
    'crypto/7/relay.yaml', 'crypto/8/../7/relay.yaml',
    'credential/7.json', 'credential/.7.json.onboarding.lock',
    'credential/.7.json.' + 'a' * 32 + '.tmp',
])
@pytest.mark.parametrize('pending', [False, True])
def test_preserves_selected_config_when_yaml_is_inside_deleted_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str, pending: bool,
) -> None:
    # Given the selected YAML occupying a crypto/credential path, possibly after publication.
    monkeypatch.chdir(tmp_path)
    original = deletion_case(tmp_path)
    config = original.layout.base_path / relative
    original.config.replace(config)
    config.chmod(0o600)
    case = DeletionCase(config, original.layout,
                        MatrixIdentityDeletion(config, original.request.client_id))
    if pending:
        remove_registration(case, pending=True)
    before, prompts = snapshot(tmp_path), DeletionInteraction()
    # When requesting initial or pending cleanup; Then the selected config cannot be deleted.
    with pytest.raises(MatrixDeletionError) as caught:
        asyncio.run(delete_identity(case.request, prompts))
    assert caught.value.reason == 'protected'
    assert str(config) not in str(caught.value)
    assert prompts.plans == []
    assert snapshot(tmp_path) == before


def test_rejects_before_preview_when_identity_is_descendant_of_inbox_owner_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an inbox outside the ID tree whose ownership directory contains that tree.
    monkeypatch.chdir(tmp_path)
    sidecar = tmp_path / '.inbox.db.runtime'
    sidecar.mkdir(mode=0o700)
    case = deletion_case(sidecar)
    case.config.write_text(case.config.read_text().replace(str(sidecar / 'inbox.db'),
                                                         str(tmp_path / 'inbox.db')))
    before, prompts = snapshot(tmp_path), DeletionInteraction()
    # When requesting deletion; Then protecting only the owner.lock filename is insufficient.
    with pytest.raises(MatrixDeletionError) as caught:
        asyncio.run(delete_identity(case.request, prompts))
    assert caught.value.reason == 'protected'
    assert prompts.plans == []
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize('relative', [
    'crypto/8/relay.yaml', 'crypto/7/../8/relay.yaml',
    'credential/8.json', 'credential/.8.json.onboarding.lock',
    'credential/.7.json.not-a-uuid.tmp', 'credential/.7.json.' + 'A' * 32 + '.tmp',
    'credential/.17.json.' + 'a' * 32 + '.tmp', 'credential/prefix7.json',
])
def test_deletes_selected_id_when_config_name_only_resembles_protected_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str,
) -> None:
    # Given a selected config belonging to a sibling ID or outside the exact temp family.
    monkeypatch.chdir(tmp_path)
    case = deletion_case(tmp_path)
    config = case.layout.base_path / relative
    case.config.replace(config)
    config.chmod(0o600)
    sibling_crypto = (case.layout.base_path / 'crypto/8/crypto.db').read_bytes()
    # When confirming deletion; Then exact namespace matching preserves config and sibling.
    result = asyncio.run(delete_identity(
        MatrixIdentityDeletion(config, case.request.client_id), DeletionInteraction(),
    ))
    assert result.status == 'deleted'
    assert [client.id for client in capture_matrix_yaml(config).document.config.clients] == ['8']
    assert (case.layout.base_path / 'crypto/8/crypto.db').read_bytes() == sibling_crypto
