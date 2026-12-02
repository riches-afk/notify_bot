import asyncio
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

import pytest

from relay_engine.application.matrix_identity_deletion import delete_identity
from relay_engine.domain.matrix_deletion import MatrixDeletionPlan, MatrixIdentityDeletion
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_storage import MatrixStorageLayout, parse_matrix_client_id
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.infrastructure.matrix_onboarding_terminal_fixture import turn


@dataclass(frozen=True, slots=True)
class DeletionCase:
    config: Path
    layout: MatrixStorageLayout
    request: MatrixIdentityDeletion

    def owned_bytes(self) -> dict[str, bytes]:
        return {str(path.relative_to(self.layout.base_path)): path.read_bytes()
                for directory in ('credential', 'crypto')
                for path in (self.layout.base_path / directory).rglob('*') if path.is_file()}


def deletion_case(root: Path) -> DeletionCase:
    root.chmod(0o700)
    base = root / 'matrix'
    base.mkdir(mode=0o700)
    layout = MatrixStorageLayout(base)
    with open_matrix_root(layout, exclusive=True):
        pass
    for client_id in ('7', '8'):
        crypto = base / 'crypto' / client_id
        crypto.mkdir(mode=0o700)
        for path, data in ((base / 'credential' / f'{client_id}.json', b'{broken-secret'),
                           (base / 'credential' / f'.{client_id}.json.onboarding.lock', b''),
                           (crypto / 'crypto.db', b'opaque-crypto'), (crypto / 'owner.lock', b'')):
            path.write_bytes(data)
            path.chmod(0o600)
    config = root / 'relay.yaml'
    config.write_text(
        f'schema_version: 1\nmatrix: {{base_path: {base}}}\n'
        f'storage: {{sqlite_path: {root / "inbox.db"}}}\n'
        'sources: [{id: source, plugin: unavailable}]\n'
        "clients: [{id: '7', plugin: matrix_e2ee}, {id: '8', plugin: matrix_e2ee}]\n"
        "targets: [{id: room, client_id: '7', destination: {url_env: MISSING}}, "
        "{id: sibling, client_id: '8', destination: {url_env: ALSO_MISSING}}]\n"
        'routes: [{id: mixed, source_ids: [source], target_ids: [room, sibling]}, '
        '{id: empty, source_ids: [source], target_ids: [room]}]\n'
        "workers: {delivery_client_rate_limits: {'7': 2, '8': 3}, "
        'delivery_target_limits: {room: {max_concurrency: 2}, sibling: {max_concurrency: 3}}}\n',
        encoding='utf-8',
    )
    return DeletionCase(config, layout, MatrixIdentityDeletion(config, parse_matrix_client_id('7')))


@dataclass(slots=True)
class DeletionInteraction:
    """A human decision port; all storage and YAML behavior remains real."""

    confirmed: bool = True
    action: Callable[[], None] | None = None
    plans: list[MatrixDeletionPlan] = field(default_factory=list)

    async def confirm_deletion(self, plan: MatrixDeletionPlan) -> bool:
        self.plans.append(plan)
        if self.action is not None:
            self.action()
        return self.confirmed


@dataclass(slots=True)
class LeaseCheckingInteraction:
    case: DeletionCase
    checked: bool = False

    async def confirm_deletion(self, plan: MatrixDeletionPlan) -> bool:
        with pytest.raises(MatrixStorageError, match='locked'), open_matrix_root(
            self.case.layout, exclusive=True,
        ):
            pytest.fail('root gate not retained through confirmation')
        with pytest.raises(RuntimeStateError, match='ownership'):
            async with open_runtime_owner(self.case.config.parent / 'inbox.db'):
                pytest.fail('inbox ownership not retained through confirmation')
        self.checked = True
        return False


async def cancel_during_unlink(case: DeletionCase, monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), Event()
    unlink = os.unlink

    def held_unlink(path: str | bytes | os.PathLike[str] | os.PathLike[bytes], *,
                    dir_fd: int | None = None) -> None:
        if path == 'crypto.db':
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(3), 'test did not release the physical unlink'
        unlink(path, dir_fd=dir_fd)

    with monkeypatch.context() as fault:
        fault.setattr(os, 'unlink', held_unlink)
        task = asyncio.create_task(delete_identity(case.request, DeletionInteraction()))
        try:
            async with asyncio.timeout(3):
                await entered.wait()
            task.cancel()
            await turn()
            task.cancel()
            await turn()
            assert not task.done()
            with pytest.raises(MatrixStorageError, match='locked'), open_matrix_root(
                case.layout, exclusive=True,
            ):
                pytest.fail('root gate released before physical unlink completed')
            with pytest.raises(RuntimeStateError, match='ownership'):
                async with open_runtime_owner(case.config.parent / 'inbox.db'):
                    pytest.fail('inbox ownership released before physical unlink completed')
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
