import os
from pathlib import Path
from stat import S_IMODE, S_ISDIR

import pytest

from relay_engine.domain.matrix_errors import MatrixYamlError
from relay_engine.infrastructure.matrix_yaml import (
    MatrixRegistration,
    MatrixYamlDocument,
    capture_matrix_yaml,
    publish_matrix_yaml,
)


def test_capture_normalizes_path_when_config_reference_contains_parent_components(
    tmp_path: Path,
) -> None:
    # Given an existing config referenced through a local parent-directory component.
    directory = tmp_path / 'configs'
    directory.mkdir()
    path = tmp_path / 'relay.yaml'
    path.write_text('schema_version: 1\n')
    # When capturing the reference for registration or durable deletion binding.
    capture = capture_matrix_yaml(directory / '..' / path.name)
    # Then the durable binding receives one canonical absolute path without parent components.
    assert capture.path == path


def test_publication_preserves_mode_when_original_capture_matches(tmp_path: Path) -> None:
    # Given a real owned configuration with deliberate group-readable permissions.
    path = tmp_path / 'relay.yaml'
    path.write_bytes(b'# header\r\nschema_version: 1\r\n')
    path.chmod(0o640)
    capture = capture_matrix_yaml(path)
    edit = capture.document.prepare_registration(MatrixRegistration('8', 'ROOM'))
    # When publishing the prepared edit.
    publish_matrix_yaml(capture, edit)
    # Then the complete new document replaces the old inode, preserving mode and line endings.
    assert path.read_bytes() == edit.text.encode()
    assert S_IMODE(path.stat().st_mode) == 0o640
    assert path.stat().st_ino != capture.identity.inode
    assert b'\n' not in path.read_bytes().replace(b'\r\n', b'')
    assert sorted(child.name for child in tmp_path.iterdir()) == ['relay.yaml']


@pytest.mark.parametrize('change', ['content', 'inode', 'mode', 'missing'])
def test_publication_refuses_conflict_when_original_file_changes(
    tmp_path: Path, change: str,
) -> None:
    # Given a capture and a concurrent operator edit after preparation.
    path = tmp_path / 'relay.yaml'
    original = b'schema_version: 1\n'
    path.write_bytes(original)
    capture = capture_matrix_yaml(path)
    edit = capture.document.prepare_registration(MatrixRegistration('8', 'ROOM'))
    if change == 'content':
        path.write_bytes(b'schema_version: 1 # externally changed\n')
    elif change == 'inode':
        replacement = tmp_path / 'replacement'
        replacement.write_bytes(original)
        replacement.replace(path)
    elif change == 'mode':
        path.chmod(0o600)
    else:
        path.unlink()
    expected = path.read_bytes() if path.exists() else None
    # When publication checks the captured identity, bytes and permissions.
    with pytest.raises(MatrixYamlError) as raised:
        publish_matrix_yaml(capture, edit)
    # Then the newer file is never replaced, and failed temporary files are removed.
    assert raised.value.code == 'conflict'
    assert (path.read_bytes() if path.exists() else None) == expected
    assert all(child.name == 'relay.yaml' for child in tmp_path.iterdir())


@pytest.mark.parametrize('link', ['symbolic', 'hard'])
def test_capture_rejects_alias_when_config_has_an_unsafe_filesystem_binding(
    tmp_path: Path, link: str,
) -> None:
    # Given an aliased configuration pathname.
    path = tmp_path / 'real.yaml'
    path.write_text('schema_version: 1\n')
    alias = tmp_path / 'alias.yaml'
    if link == 'symbolic':
        alias.symlink_to(path)
    else:
        os.link(path, alias)
    # When capture opens without following filesystem aliases.
    with pytest.raises(MatrixYamlError) as raised:
        capture_matrix_yaml(alias)
    # Then the failure reveals no filesystem path.
    assert raised.value.code == 'filesystem'
    assert str(tmp_path) not in str(raised.value)


def test_publication_refuses_unbound_edit_when_prepared_from_another_document(
    tmp_path: Path,
) -> None:
    # Given a valid capture but a prepared edit from different source bytes.
    path = tmp_path / 'relay.yaml'
    path.write_text('schema_version: 1\n')
    capture = capture_matrix_yaml(path)
    edit = MatrixYamlDocument.parse('# other\nschema_version: 1\n').prepare_registration(
        MatrixRegistration('8', 'ROOM'),
    )
    # When attempting publication.
    with pytest.raises(MatrixYamlError) as raised:
        publish_matrix_yaml(capture, edit)
    # Then staged source identity cannot be mixed between operations.
    assert raised.value.code == 'conflict'
    assert path.read_text() == 'schema_version: 1\n'


@pytest.mark.parametrize('failure', ['temp_fsync', 'parent_fsync', 'replace'])
def test_publication_reports_durability_when_filesystem_operation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    # Given a captured file and a filesystem failure at an actual publication boundary.
    path = tmp_path / 'relay.yaml'
    original = b'schema_version: 1\n'
    path.write_bytes(original)
    capture = capture_matrix_yaml(path)
    edit = capture.document.prepare_registration(MatrixRegistration('8', 'ROOM'))
    fsync = os.fsync
    replace = os.replace

    def failing_fsync(descriptor: int) -> None:
        directory = S_ISDIR(os.fstat(descriptor).st_mode)
        if (directory and failure == 'parent_fsync') or (not directory and failure == 'temp_fsync'):
            raise OSError('private-filesystem-detail')
        fsync(descriptor)

    def failing_replace(
        source: str, destination: str, *, src_dir_fd: int, dst_dir_fd: int,
    ) -> None:
        if failure == 'replace':
            raise OSError('private-filesystem-detail')
        replace(source, destination, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(os, 'fsync', failing_fsync)
    monkeypatch.setattr(os, 'replace', failing_replace)
    # When publication encounters the failure.
    with pytest.raises(MatrixYamlError) as raised:
        publish_matrix_yaml(capture, edit)
    # Then replacement uncertainty is explicit and no incomplete tempfile survives.
    assert raised.value.code == 'publication'
    assert raised.value.published == (failure == 'parent_fsync')
    assert path.read_bytes() == (edit.text.encode() if failure == 'parent_fsync' else original)
    assert [child.name for child in tmp_path.iterdir()] == ['relay.yaml']
    assert 'private-filesystem-detail' not in str(raised.value)


def test_publication_refuses_late_edit_when_operator_writes_during_temp_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an operator change after the first comparison but before atomic replace.
    path = tmp_path / 'relay.yaml'
    path.write_text('schema_version: 1\n')
    capture = capture_matrix_yaml(path)
    edit = capture.document.prepare_registration(MatrixRegistration('8', 'ROOM'))
    fsync = os.fsync

    def operator_edits(descriptor: int) -> None:
        fsync(descriptor)
        path.write_text('schema_version: 1 # operator change\n')

    monkeypatch.setattr(os, 'fsync', operator_edits)
    # When publication rechecks the original after staging the durable tempfile.
    with pytest.raises(MatrixYamlError) as raised:
        publish_matrix_yaml(capture, edit)
    # Then the operator's edit survives and publication does not occur.
    assert raised.value.code == 'conflict'
    assert not raised.value.published
    assert path.read_text() == 'schema_version: 1 # operator change\n'
    assert [child.name for child in tmp_path.iterdir()] == ['relay.yaml']
