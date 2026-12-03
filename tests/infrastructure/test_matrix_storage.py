import os
from pathlib import Path

import pytest

from relay_engine.domain.matrix_lifecycle import MatrixDeletionBinding, MatrixStorageError
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.infrastructure.matrix_storage import open_matrix_root, validate_matrix_root


@pytest.fixture
def layout(tmp_path: Path) -> MatrixStorageLayout:
    root = tmp_path / 'matrix'
    root.mkdir(mode=0o700)
    return MatrixStorageLayout(root)


def binding(layout: MatrixStorageLayout) -> MatrixDeletionBinding:
    return MatrixDeletionBinding(
        client_id=parse_matrix_client_id('42'), root_path=str(layout.base_path),
        config_path=str(layout.base_path.parent / 'relay.yaml'),
        config_digest='a' * 64, edited_config_digest='b' * 64, manifest_digest='c' * 64,
    )


def test_validates_readonly_when_root_is_empty(layout: MatrixStorageLayout) -> None:
    # Given an existing private root; When validating; Then leave it empty.
    validate_matrix_root(layout)
    assert list(layout.base_path.iterdir()) == []


@pytest.mark.parametrize('mode', [0o755, 0o750, 0o770])
def test_rejects_root_when_permissions_are_not_private(
    layout: MatrixStorageLayout, mode: int,
) -> None:
    # Given unsafe existing permissions; When opening; Then reject without chmod.
    layout.base_path.chmod(mode)
    with pytest.raises(MatrixStorageError), open_matrix_root(layout):
        pytest.fail('unsafe root accepted')
    assert layout.base_path.stat().st_mode & 0o777 == mode


def test_rejects_root_when_missing_or_symlinked(tmp_path: Path) -> None:
    # Given absent or aliased roots; When opening; Then never create the base.
    missing = tmp_path / 'missing'
    alias = tmp_path / 'alias'
    alias.symlink_to(missing)
    for root in (missing, alias):
        with pytest.raises(MatrixStorageError), open_matrix_root(MatrixStorageLayout(root)):
            pytest.fail('invalid root accepted')
    assert not missing.exists()


def test_initializes_only_top_level_when_shared_startup_opens(layout: MatrixStorageLayout) -> None:
    # Given first startup; When leasing twice; Then share the stable gate and no ID stores.
    with open_matrix_root(layout) as first, open_matrix_root(layout) as second:
        first.check()
        second.check()
        assert first.read().reserved_ids == ()
        assert list((layout.base_path / 'crypto').iterdir()) == []
        with (
            pytest.raises(MatrixStorageError, match='locked'),
            open_matrix_root(layout, exclusive=True),
        ):
            pytest.fail('exclusive gate accepted shared owners')
    for path in layout.base_path.iterdir():
        assert path.stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)


def test_excludes_all_openers_when_exclusive_lease_is_held(layout: MatrixStorageLayout) -> None:
    # Given maintenance ownership; When another opener enters; Then fail immediately.
    with open_matrix_root(layout, exclusive=True):
        for exclusive in (False, True):
            with (
                pytest.raises(MatrixStorageError, match='locked'),
                open_matrix_root(layout, exclusive=exclusive),
            ):
                pytest.fail('contended gate accepted')


@pytest.mark.parametrize('which', ['root', 'lock'])
def test_detects_replacement_when_checking_live_lease(
    layout: MatrixStorageLayout, which: str,
) -> None:
    # Given a held descriptor; When its path is replaced; Then check rejects a forked gate.
    with open_matrix_root(layout) as lease:
        path = layout.base_path if which == 'root' else layout.base_path / '.maintenance.lock'
        path.rename(path.with_name(path.name + '.old'))
        if which == 'root':
            path.mkdir(mode=0o700)
        else:
            path.touch(mode=0o600)
        with pytest.raises(MatrixStorageError):
            lease.check()


@pytest.mark.parametrize('child', ['credential', 'crypto'])
def test_rejects_child_when_existing_directory_is_public(
    layout: MatrixStorageLayout, child: str,
) -> None:
    # Given an existing nonprivate child; When initializing; Then do not repair it silently.
    (layout.base_path / child).mkdir(mode=0o755)
    with pytest.raises(MatrixStorageError), open_matrix_root(layout):
        pytest.fail('unsafe child accepted')
    assert (layout.base_path / child).stat().st_mode & 0o777 == 0o755


def test_rejects_mutation_when_lease_is_shared(layout: MatrixStorageLayout) -> None:
    # Given shared ownership; When attempting each mutation; Then leave lifecycle unchanged.
    with open_matrix_root(layout) as lease:
        with pytest.raises(MatrixStorageError, match='exclusive'):
            lease.reserve_id(frozenset())
        with pytest.raises(MatrixStorageError, match='exclusive'):
            lease.begin_delete(binding(layout))
        with pytest.raises(MatrixStorageError, match='exclusive'):
            lease.finish_delete(parse_matrix_client_id('42'))
        assert lease.read().retired_ids == ()


def test_reserves_durably_when_candidates_collide(
    layout: MatrixStorageLayout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given registered, reserved, retired and actual namespace collisions; When allocating;
    # Then skip every collision, persist the new ID, and never initialize crypto.
    candidates = iter([42, 42, 43, 44, 45, 46, 47, 48])

    def random_bytes(length: int) -> bytes:
        assert length == 8
        return next(candidates).to_bytes(8, 'big')

    monkeypatch.setattr('relay_engine.infrastructure.matrix_storage.secrets.token_bytes',
                        random_bytes)
    with open_matrix_root(layout, exclusive=True) as lease:
        assert lease.reserve_id(frozenset()) == '42'
        lease.begin_delete(binding(layout))
        (layout.base_path / 'credential' / '44.json').touch(mode=0o600)
        (layout.base_path / 'crypto' / '45').mkdir(mode=0o700)
        (layout.base_path / 'credential' / '.46.json.onboarding.lock').touch(mode=0o600)
        (layout.base_path / 'credential' / f'.47.json.{"0" * 32}.tmp').touch(mode=0o600)
        result = lease.reserve_id(frozenset({parse_matrix_client_id('43')}))
    with open_matrix_root(layout) as reopened:
        assert result == '48'
        assert reopened.read().reserved_ids == (result,)
        assert not layout.crypto_store_path(result).exists()


def test_preserves_pending_intent_when_reopening_after_config_removal(
    layout: MatrixStorageLayout,
) -> None:
    # Given durable retirement before external edits; When reopening; Then retry needs no YAML.
    intent = binding(layout)
    with open_matrix_root(layout, exclusive=True) as lease:
        lease.begin_delete(intent)
    with open_matrix_root(layout, exclusive=True) as resumed:
        assert resumed.read().pending_deletions == (intent,)
        with pytest.raises(MatrixStorageError, match='retired'):
            resumed.require_active(intent.client_id)
        resumed.begin_delete(intent)
        resumed.finish_delete(intent.client_id)
    with open_matrix_root(layout) as finished:
        assert finished.read().pending_deletions == ()
        assert finished.read().retired_ids == (intent.client_id,)


@pytest.mark.parametrize('field', ['root_path', 'config_path'])
def test_rejects_rebinding_when_deletion_is_pending(
    layout: MatrixStorageLayout, field: str,
) -> None:
    # Given a pending identity; When the requested root/config differs; Then retain intent.
    intent = binding(layout)
    changed = MatrixDeletionBinding.model_validate({**intent.model_dump(), field: '/different'})
    with open_matrix_root(layout, exclusive=True) as lease:
        lease.begin_delete(intent)
        with pytest.raises(MatrixStorageError, match='binding'):
            lease.begin_delete(changed)
        assert lease.read().pending_deletions == (intent,)


@pytest.mark.parametrize('raw', [
    b'{',
    b'{"version":2,"reserved_ids":[],"retired_ids":[],"pending_deletions":[]}',
    b'{"version":true,"reserved_ids":[],"retired_ids":[],"pending_deletions":[]}',
    b'{"version":1,"version":1,"reserved_ids":[],"retired_ids":[],"pending_deletions":[]}',
    b'{"version":1,"reserved_ids":["00"],"retired_ids":[],"pending_deletions":[]}',
    b'{"version":1,"reserved_ids":["42"],"retired_ids":["42"],"pending_deletions":[]}',
])
def test_preserves_ledger_when_record_is_invalid(layout: MatrixStorageLayout, raw: bytes) -> None:
    # Given a damaged or unsupported record; When reopening; Then reject, never overwrite.
    with open_matrix_root(layout):
        pass
    record = layout.base_path / '.lifecycle.json'
    record.write_bytes(raw)
    with pytest.raises(MatrixStorageError, match='state'), open_matrix_root(layout):
        pytest.fail('invalid ledger accepted')
    assert record.read_bytes() == raw


def test_rejects_reinitialization_when_initialized_ledger_is_lost(
    layout: MatrixStorageLayout,
) -> None:
    # Given initialized coordination; When the ledger disappears; Then do not reset history.
    with open_matrix_root(layout):
        pass
    os.unlink(layout.base_path / '.lifecycle.json')
    with pytest.raises(MatrixStorageError), open_matrix_root(layout):
        pytest.fail('lost ledger recreated')


def test_rejects_new_gate_when_initialized_root_loses_lock(layout: MatrixStorageLayout) -> None:
    # Given initialized state; When its stable gate disappears; Then never fork ownership.
    with open_matrix_root(layout):
        pass
    (layout.base_path / '.maintenance.lock').unlink()
    with pytest.raises(MatrixStorageError), open_matrix_root(layout):
        pytest.fail('lost gate recreated')


def test_rejects_record_when_required_state_fields_are_missing(layout: MatrixStorageLayout) -> None:
    # Given incomplete durable history; When opening; Then never infer empty collections.
    with open_matrix_root(layout):
        pass
    (layout.base_path / '.lifecycle.json').write_bytes(b'{"version":1}')
    with pytest.raises(MatrixStorageError, match='state'), open_matrix_root(layout):
        pytest.fail('incomplete history accepted')


def test_initializes_when_first_opener_left_empty_stable_gate(layout: MatrixStorageLayout) -> None:
    # Given interruption before ledger publication; When reopening; Then finish initialization.
    (layout.base_path / '.maintenance.lock').touch(mode=0o600)
    with open_matrix_root(layout) as lease:
        assert lease.read().reserved_ids == ()


def test_skips_reserved_id_when_external_onboarding_has_not_started(
    layout: MatrixStorageLayout, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an ID reserved without files; When allocating again; Then never reuse the reservation.
    candidates = iter([0, 0, (1 << 64) - 1])

    def random_bytes(length: int) -> bytes:
        return next(candidates).to_bytes(length, 'big')

    monkeypatch.setattr('relay_engine.infrastructure.matrix_storage.secrets.token_bytes',
                        random_bytes)
    with open_matrix_root(layout, exclusive=True) as lease:
        first = lease.reserve_id(frozenset())
        second = lease.reserve_id(frozenset())
        assert lease.read().reserved_ids == (parse_matrix_client_id('0'),
                                            parse_matrix_client_id('18446744073709551615'))
        assert first != second
