import os
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from relay_engine.application.matrix_identity_guard import stopped_controller
from relay_engine.application.matrix_identity_signals import identity_signals
from relay_engine.contracts.matrix_deletion import MatrixDeletionInteraction
from relay_engine.domain.matrix_deletion import (
    MatrixDeletionConfigChange,
    MatrixDeletionError,
    MatrixDeletionFile,
    MatrixDeletionPlan,
    MatrixDeletionResult,
    MatrixIdentityDeletion,
)
from relay_engine.domain.matrix_lifecycle import MatrixDeletionBinding
from relay_engine.domain.matrix_storage import MatrixClientId, MatrixStorageLayout
from relay_engine.infrastructure.config_schema import MatrixConfig
from relay_engine.infrastructure.matrix_deletion_console import MatrixDeletionConsole
from relay_engine.infrastructure.matrix_deletion_files import (
    MatrixFileManifest,
    capture_matrix_files,
    cleanup_matrix_files,
    validate_matrix_deletion_paths,
)
from relay_engine.infrastructure.matrix_storage import MatrixRootLease, open_matrix_root
from relay_engine.infrastructure.matrix_yaml import (
    MatrixYamlCapture,
    MatrixYamlEdit,
    capture_matrix_yaml,
    publish_matrix_yaml,
)
from relay_engine.infrastructure.runtime_codec import physical_io
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner


@dataclass(frozen=True, slots=True)
class _DeletionWork:
    capture: MatrixYamlCapture
    edit: MatrixYamlEdit
    manifest: MatrixFileManifest
    binding: MatrixDeletionBinding
    plan: MatrixDeletionPlan


def _prepare(
    root: MatrixRootLease, capture: MatrixYamlCapture, client_id: MatrixClientId,
) -> _DeletionWork | None:
    state = root.read()
    config = capture.document.config
    clients = tuple(client for client in config.clients if client.id == client_id)
    if any(client.plugin != 'matrix_e2ee' for client in clients):
        raise MatrixDeletionError(client_id, 'binding')
    pending = next((item for item in state.pending_deletions if item.client_id == client_id), None)
    if pending is not None and (pending.root_path != str(root.layout.base_path)
                                or pending.config_path != str(capture.path)):
        raise MatrixDeletionError(client_id, 'binding')
    known = client_id in (*state.reserved_ids, *state.retired_ids)
    if not clients and not known:
        raise MatrixDeletionError(client_id, 'unknown')
    edit = capture.document.prepare_deletion(client_id, allow_missing=known)
    manifest = capture_matrix_files(root, client_id)
    if client_id in state.retired_ids and pending is None:
        if manifest.entries or edit.text != edit.original:
            raise MatrixDeletionError(client_id, 'retired')
        return None
    preview = edit.preview
    changes = [MatrixDeletionConfigChange(('clients', client_id), (client_id,))] if clients else []
    changes.extend(MatrixDeletionConfigChange(('targets', target), (target,))
                   for target in preview.target_ids)
    changes.extend(MatrixDeletionConfigChange(
        ('routes', route.route_id, 'target_ids') if route.new_target_ids else
        ('routes', route.route_id), route.old_target_ids, route.new_target_ids,
    ) for route in preview.routes)
    if preview.client_rate_limit_removed:
        changes.append(MatrixDeletionConfigChange(
            ('workers', 'delivery_client_rate_limits', client_id),
            (str(config.workers.delivery_client_rate_limits[client_id]),),
        ))
    changes.extend(MatrixDeletionConfigChange(
        ('workers', 'delivery_target_limits', target),
        (config.workers.delivery_target_limits[target].model_dump_json(exclude_unset=True),),
    ) for target in preview.target_limits_removed)
    binding = pending if pending is not None else MatrixDeletionBinding(
        client_id=client_id, root_path=str(root.layout.base_path), config_path=str(capture.path),
        config_digest=sha256(capture.document.text.encode()).hexdigest(),
        edited_config_digest=sha256(edit.text.encode()).hexdigest(),
        manifest_digest=manifest.digest,
    )
    plan = MatrixDeletionPlan(
        client_id, tuple(MatrixDeletionFile(entry.relative_path, entry.is_directory)
                         for entry in manifest.entries), tuple(changes), pending is not None,
        config_path=capture.path, root_path=root.layout.base_path,
    )
    return _DeletionWork(capture, edit, manifest, binding, plan)


def _delete(root: MatrixRootLease, work: _DeletionWork) -> None:
    fresh = capture_matrix_yaml(work.capture.path)
    if (fresh != work.capture
            or fresh.metadata.st_mtime_ns != work.capture.metadata.st_mtime_ns
            or fresh.metadata.st_ctime_ns != work.capture.metadata.st_ctime_ns
            or capture_matrix_files(root, work.plan.client_id) != work.manifest):
        raise MatrixDeletionError(work.plan.client_id, 'changed')
    root.begin_delete(work.binding)
    if work.edit.text != work.edit.original:
        publish_matrix_yaml(work.capture, work.edit)
    cleanup_matrix_files(root, work.manifest)
    root.finish_delete(work.plan.client_id)


async def delete_identity(
    request: MatrixIdentityDeletion, interaction: MatrixDeletionInteraction | None = None,
) -> MatrixDeletionResult:
    """Hold stopped-instance leases through preview, confirmation and physically drained cleanup.

    Persist retirement intent before YAML publication and file removal. Failure keeps the
    pending intent for a fresh confirmed retry; publication and cleanup are not one transaction.
    """
    if interaction is None:
        interaction = MatrixDeletionConsole()
    with identity_signals(), stopped_controller(Path.cwd()):
        capture = await physical_io(lambda: capture_matrix_yaml(Path(os.path.abspath(
            request.config_path,
        ))))
        matrix = capture.document.config.matrix or MatrixConfig()
        with open_matrix_root(MatrixStorageLayout(Path(matrix.base_path)), exclusive=True) as root:
            database = validate_matrix_deletion_paths(root.layout, request.client_id, capture)
            async with open_runtime_owner(database):
                work = await physical_io(lambda: _prepare(root, capture, request.client_id))
                if work is None:
                    return MatrixDeletionResult(request.client_id, 'already_removed')
                try:
                    confirmed = await interaction.confirm_deletion(work.plan)
                except (EOFError, KeyboardInterrupt):
                    confirmed = False
                if not confirmed:
                    return MatrixDeletionResult(request.client_id, 'cancelled')
                await physical_io(lambda: _delete(root, work))
                return MatrixDeletionResult(request.client_id, 'deleted')
