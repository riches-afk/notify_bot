import errno
import os
from pathlib import Path

import pytest

from relay_engine.domain.matrix_lifecycle import MatrixDeletionBinding, MatrixStorageError
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.infrastructure.matrix_deletion_files import (
    capture_matrix_files,
    cleanup_matrix_files,
)
from relay_engine.infrastructure.matrix_storage import open_matrix_root

CLIENT_ID = parse_matrix_client_id('42')


def private_file(path: Path) -> None:
    path.write_bytes(b'private data')
    path.chmod(0o600)


def intent(layout: MatrixStorageLayout, digest: str) -> MatrixDeletionBinding:
    return MatrixDeletionBinding(
        client_id=CLIENT_ID, root_path=str(layout.base_path),
        config_path=str(layout.base_path.parent / 'relay.yaml'),
        config_digest='a' * 64, edited_config_digest='b' * 64, manifest_digest=digest,
    )


@pytest.fixture
def layout(tmp_path: Path) -> MatrixStorageLayout:
    root = tmp_path / 'matrix'
    root.mkdir(mode=0o700)
    layout = MatrixStorageLayout(root)
    with open_matrix_root(layout, exclusive=True):
        crypto = layout.crypto_store_path(CLIENT_ID)
        crypto.mkdir(mode=0o700)
        (crypto / 'nested').mkdir(mode=0o700)
        for path in (layout.credential_path(CLIENT_ID),
                     root / 'credential' / '.42.json.onboarding.lock',
                     root / 'credential' / f'.42.json.{"a" * 32}.tmp',
                     crypto / 'crypto.db', crypto / 'owner.lock', crypto / 'nested' / 'state'):
            private_file(path)
    return layout


def test_captures_only_exact_names_when_siblings_resemble_identity(
    layout: MatrixStorageLayout,
) -> None:
    # Given similar sibling names; When capturing; Then include only exact managed paths.
    for name in ('142.json', '.142.json.onboarding.lock', '.42.json.not-a-uuid.tmp',
                 'prefix42.json', '.42.json.' + 'A' * 32 + '.tmp'):
        private_file(layout.base_path / 'credential' / name)
    with open_matrix_root(layout, exclusive=True) as lease:
        manifest = capture_matrix_files(lease, CLIENT_ID)
    assert {entry.relative_path for entry in manifest.entries} == {
        'credential/42.json', 'credential/.42.json.onboarding.lock',
        'credential/.42.json.' + 'a' * 32 + '.tmp', 'crypto/42', 'crypto/42/crypto.db',
        'crypto/42/owner.lock', 'crypto/42/nested', 'crypto/42/nested/state',
    }


@pytest.mark.parametrize('unsafe', ['symlink', 'hardlink', 'public_file', 'public_directory'])
def test_rejects_manifest_when_entry_is_unsafe(layout: MatrixStorageLayout, unsafe: str) -> None:
    # Given an unsafe exact subtree entry; When capturing; Then reject before deletion.
    crypto = layout.crypto_store_path(CLIENT_ID)
    entry = crypto / 'nested' / 'state'
    if unsafe == 'symlink':
        entry.unlink()
        entry.symlink_to(layout.credential_path(CLIENT_ID))
    elif unsafe == 'hardlink':
        entry.unlink()
        entry.hardlink_to(layout.credential_path(CLIENT_ID))
    elif unsafe == 'public_file':
        entry.chmod(0o644)
    else:
        entry.parent.chmod(0o755)
    with open_matrix_root(layout, exclusive=True) as lease, pytest.raises(MatrixStorageError):
        capture_matrix_files(lease, CLIENT_ID)


@pytest.mark.parametrize('change', ['content', 'replacement', 'new_file', 'permissions'])
def test_rejects_cleanup_when_manifest_changes_after_capture(
    layout: MatrixStorageLayout, change: str,
) -> None:
    # Given a frozen preview; When metadata/content/tree changes; Then delete nothing.
    with open_matrix_root(layout, exclusive=True) as lease:
        manifest = capture_matrix_files(lease, CLIENT_ID)
        lease.begin_delete(intent(layout, manifest.digest))
        entry = layout.crypto_store_path(CLIENT_ID) / 'crypto.db'
        if change == 'content':
            entry.write_bytes(b'changed data')
        elif change == 'replacement':
            entry.rename(entry.with_name('old.db'))
            private_file(entry)
        elif change == 'new_file':
            private_file(entry.with_name('new.db'))
        else:
            entry.chmod(0o640)
        with pytest.raises(MatrixStorageError):
            cleanup_matrix_files(lease, manifest)
        assert layout.credential_path(CLIENT_ID).read_bytes() == b'private data'


def test_cleans_exact_identity_when_retirement_is_pending(layout: MatrixStorageLayout) -> None:
    # Given durable intent and an unchanged preview; When cleaning; Then preserve root metadata.
    sibling = layout.base_path / 'credential' / '142.json'
    private_file(sibling)
    with open_matrix_root(layout, exclusive=True) as lease:
        manifest = capture_matrix_files(lease, CLIENT_ID)
        lease.begin_delete(intent(layout, manifest.digest))
        gate = (layout.base_path / '.maintenance.lock').stat().st_ino
        cleanup_matrix_files(lease, manifest)
        assert capture_matrix_files(lease, CLIENT_ID).entries == ()
        assert (layout.base_path / '.maintenance.lock').stat().st_ino == gate
        assert lease.read().pending_deletions == (intent(layout, manifest.digest),)
        assert sibling.read_bytes() == b'private data'


def test_resumes_without_dropping_locks_when_data_deletion_fails(
    layout: MatrixStorageLayout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given interrupted cleanup; When retrying a fresh manifest; Then retain intent and locks.
    unlink = os.unlink

    def fail_database(path: str, *, dir_fd: int | None = None) -> None:
        if path == 'crypto.db':
            raise OSError(errno.EIO, 'injected fault')
        unlink(path, dir_fd=dir_fd)

    with open_matrix_root(layout, exclusive=True) as lease:
        manifest = capture_matrix_files(lease, CLIENT_ID)
        lease.begin_delete(intent(layout, manifest.digest))
        with monkeypatch.context() as scoped:
            scoped.setattr(os, 'unlink', fail_database)
            with pytest.raises(MatrixStorageError, match='filesystem'):
                cleanup_matrix_files(lease, manifest)
        assert (layout.crypto_store_path(CLIENT_ID) / 'owner.lock').is_file()
        assert (layout.base_path / 'credential' / '.42.json.onboarding.lock').is_file()
    with open_matrix_root(layout, exclusive=True) as resumed:
        fresh = capture_matrix_files(resumed, CLIENT_ID)
        cleanup_matrix_files(resumed, fresh)
        assert capture_matrix_files(resumed, CLIENT_ID).entries == ()


def test_rejects_cleanup_when_no_durable_retirement_exists(layout: MatrixStorageLayout) -> None:
    # Given preview alone; When cleaning without begin_delete; Then leave identity intact.
    with open_matrix_root(layout, exclusive=True) as lease:
        manifest = capture_matrix_files(lease, CLIENT_ID)
        with pytest.raises(MatrixStorageError, match='retired'):
            cleanup_matrix_files(lease, manifest)
        assert layout.credential_path(CLIENT_ID).exists()


def test_rejects_manifest_when_gate_is_shared(layout: MatrixStorageLayout) -> None:
    # Given an ordinary owner; When preparing terminal cleanup; Then require exclusivity.
    with open_matrix_root(layout) as lease, pytest.raises(MatrixStorageError, match='exclusive'):
        capture_matrix_files(lease, CLIENT_ID)
