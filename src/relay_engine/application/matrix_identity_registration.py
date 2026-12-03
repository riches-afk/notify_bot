from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import assert_never

from relay_engine.application.matrix_identity_guard import stopped_controller
from relay_engine.application.matrix_identity_signals import identity_signals
from relay_engine.application.matrix_onboarding import complete_matrix_onboarding
from relay_engine.contracts.matrix_identity import MatrixIdentityInteraction
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.matrix_errors import MatrixYamlError
from relay_engine.domain.matrix_identity import (
    MatrixIdentity,
    MatrixIdentityError,
    MatrixIdentityRegistration,
    MatrixIdentityResume,
)
from relay_engine.domain.matrix_onboarding import (
    MatrixAuthenticated,
    MatrixLoginPending,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
    select_onboarding_version,
)
from relay_engine.domain.matrix_storage import (
    MatrixClientId,
    MatrixStorageLayout,
    parse_matrix_client_id,
)
from relay_engine.infrastructure.config_schema import MatrixConfig, RelayConfig
from relay_engine.infrastructure.matrix_identity_console import MatrixIdentityConsole
from relay_engine.infrastructure.matrix_managed_config import validate_matrix_storage
from relay_engine.infrastructure.matrix_onboarding_config import (
    MatrixOnboardingTarget,
    bind_matrix_onboarding_target,
)
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_onboarding_state
from relay_engine.infrastructure.matrix_storage import MatrixRootLease, open_matrix_root
from relay_engine.infrastructure.matrix_yaml import (
    MatrixRegistration,
    MatrixYamlCapture,
    MatrixYamlDocument,
    MatrixYamlEdit,
    capture_matrix_yaml,
    publish_matrix_yaml,
)
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner


@contextmanager
def _identity_root(config_path: Path) -> Iterator[tuple[MatrixYamlCapture, MatrixRootLease]]:
    with identity_signals(), stopped_controller(Path.cwd()):
        capture = capture_matrix_yaml(config_path)
        matrix = capture.document.config.matrix or MatrixConfig()
        with open_matrix_root(MatrixStorageLayout(Path(matrix.base_path)), exclusive=True) as root:
            yield capture, root


def _registered_ids(config: RelayConfig) -> frozenset[MatrixClientId]:
    registered: set[MatrixClientId] = set()
    for client in config.clients:
        try:
            registered.add(parse_matrix_client_id(client.id))
        except ValueConstraintError:
            continue
    return frozenset(registered)


def _draft(
    capture: MatrixYamlCapture, registration: MatrixRegistration,
) -> tuple[MatrixOnboardingTarget, MatrixYamlEdit]:
    edit = capture.document.prepare_registration(registration)
    config = MatrixYamlDocument.parse(edit.text).config
    return bind_matrix_onboarding_target(config, registration.resolved_target_id), edit


def _publish(capture: MatrixYamlCapture, edit: MatrixYamlEdit, identity: MatrixIdentity) -> None:
    try:
        publish_matrix_yaml(capture, edit)
    except MatrixYamlError:
        raise MatrixIdentityError(identity.client_id, identity.target_id, "publication") from None


async def register_identity(
    request: MatrixIdentityRegistration, prompts: MatrixIdentityInteraction | None = None,
) -> MatrixIdentity:
    """Reserve and announce a new ID, complete onboarding, then publish its prepared YAML."""
    if prompts is None:
        prompts = MatrixIdentityConsole()
    with _identity_root(request.config_path) as (capture, root):
        async with open_runtime_owner(Path(capture.document.config.storage.sqlite_path)):
            client_id = root.reserve_id(_registered_ids(capture.document.config))
            await prompts.show_client_id(client_id)
            registration = MatrixRegistration(
                client_id, f"MATRIX_ROOM_{client_id}", target_id=request.target_id,
            )
            binding, edit = _draft(capture, registration)
            identity = MatrixIdentity(client_id, binding.target_id)
            await complete_matrix_onboarding(
                binding, root.layout.credential_path(client_id), prompts,
                trust_mode=request.trust_mode,
            )
            root.check(exclusive=True)
            _publish(capture, edit, identity)
            return identity


async def resume_identity(
    request: MatrixIdentityResume, prompts: MatrixIdentityInteraction | None = None,
) -> MatrixIdentity:
    """Publish unregistered Ready state offline; registered Ready resumes fresh verification."""
    if prompts is None:
        prompts = MatrixIdentityConsole()
    with _identity_root(request.config_path) as (capture, root):
        async with open_runtime_owner(Path(capture.document.config.storage.sqlite_path)):
            client_id = request.client_id
            root.require_active(client_id)
            if (client_id not in root.read().reserved_ids
                    and client_id not in _registered_ids(capture.document.config)):
                raise MatrixIdentityError(client_id, None, "unreserved")
            await prompts.show_client_id(client_id)
            state = read_matrix_onboarding_state(root.layout.credential_path(client_id))
            select_onboarding_version(state.schema_version, request.trust_mode)
            identity = MatrixIdentity(client_id, state.target_id)
            if (state.client_id != client_id
                    or state.crypto_store_path != str(root.layout.crypto_store_path(client_id))):
                raise MatrixIdentityError(client_id, state.target_id, "binding")
            config = capture.document.config
            edit: MatrixYamlEdit | None = None
            if any(client.id == client_id for client in config.clients):
                binding = bind_matrix_onboarding_target(config, state.target_id)
                if binding.client_id != client_id:
                    raise MatrixIdentityError(client_id, state.target_id, "binding")
            else:
                try:
                    binding, edit = _draft(capture, MatrixRegistration(
                        client_id, f"MATRIX_ROOM_{client_id}", target_id=state.target_id,
                    ))
                except MatrixYamlError:
                    raise MatrixIdentityError(client_id, state.target_id, "binding") from None
            match state:
                case MatrixReady() if edit is not None:
                    validate_matrix_storage(root.layout, client_id)
                case (MatrixReady() | MatrixLoginPending() | MatrixAuthenticated()
                      | MatrixProvisioning() | MatrixVerifying()):
                    await complete_matrix_onboarding(
                        binding, root.layout.credential_path(client_id), prompts,
                        resume=True, trust_mode=request.trust_mode,
                    )
                case unreachable:
                    assert_never(unreachable)
            root.check(exclusive=True)
            if edit is not None:
                _publish(capture, edit, identity)
            return identity
