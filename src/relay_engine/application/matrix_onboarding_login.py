from secrets import token_urlsafe
from typing import assert_never

from relay_engine.contracts.matrix_onboarding_login import MatrixOnboardingPrompts
from relay_engine.domain.matrix import require_room_id
from relay_engine.domain.matrix_onboarding import (
    MatrixAuthenticated,
    MatrixLoginPending,
    MatrixOnboardingError,
    MatrixOnboardingTrustMode,
    MatrixProvisioning,
    MatrixReady,
    MatrixVerifying,
    select_onboarding_version,
)
from relay_engine.infrastructure.matrix_onboarding_config import MatrixOnboardingTarget
from relay_engine.infrastructure.matrix_onboarding_files import MatrixOnboardingFiles
from relay_engine.infrastructure.matrix_onboarding_login import (
    discover_homeserver,
    login_retained_account,
    onboarding_auth_config,
    onboarding_crypto_path,
    require_password_flow,
)
from relay_engine.infrastructure.matrix_onboarding_transport import MatrixOnboardingAuthClient
from relay_engine.infrastructure.matrix_operator_provision import provision_matrix_identity
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.network_proxy import resolve_proxy, validate_proxy_bindings
from relay_engine.infrastructure.secrets import SecretResolver


async def login_matrix_onboarding(
    binding: MatrixOnboardingTarget, files: MatrixOnboardingFiles, prompts: MatrixOnboardingPrompts,
    *, resume: bool = False, migrate_tofu: bool = False,
    trust_mode: MatrixOnboardingTrustMode | None = None,
) -> MatrixProvisioning | MatrixVerifying:
    if migrate_tofu and not resume:
        raise MatrixOnboardingError("transition")
    state = files.read()
    version = select_onboarding_version(
        None if state is None else state.schema_version, trust_mode, migrate_tofu=migrate_tofu,
    )
    crypto_path = onboarding_crypto_path(
        binding.options.crypto_store_path, fresh=state is None and not resume,
    )
    if state is None:
        if resume:
            raise MatrixOnboardingError("state")
    else:
        if not resume:
            raise MatrixOnboardingError("state")
        if (state.client_id, state.target_id, state.crypto_store_path) != (
            binding.client_id, binding.target_id, str(crypto_path),
        ):
            raise MatrixOnboardingError("binding")
        if migrate_tofu:
            match state.schema_version:
                case 1:
                    state = files.migrate_to_tofu()
                case 2:
                    pass
                case unsupported_version:
                    assert_never(unsupported_version)
        match state:
            case MatrixLoginPending():
                raise MatrixOnboardingError("state")
            case MatrixReady():
                state = MatrixVerifying.model_validate({**state.model_dump(), "phase": "verifying"})
                files.write(state)
            case MatrixAuthenticated() | MatrixProvisioning() | MatrixVerifying():
                pass
            case unreachable:
                assert_never(unreachable)
    validate_proxy_bindings(binding.config)
    proxy = resolve_proxy(binding.proxy, SecretResolver())
    if state is None:
        user_id = await prompts.read_user_id()
        settings = onboarding_auth_config(user_id, binding.options.timeout_seconds, proxy)
        async with MatrixOnboardingAuthClient(settings) as client:
            origin = await discover_homeserver(client)
            if not await prompts.confirm_homeserver(origin):
                raise MatrixOnboardingError("state")
            client.confirm_homeserver(origin)
            await require_password_flow(client)
            password = await prompts.read_password()
            pending = MatrixLoginPending(
                schema_version=version, client_id=binding.client_id, target_id=binding.target_id,
                homeserver=origin, user_id=user_id, pickle_key=token_urlsafe(48),
                room_id=None, crypto_store_path=str(crypto_path), device_id=None, access_token=None,
            )
            files.write(pending)
            state = await login_retained_account(client, pending, password)
            files.write(state)
            del password
    match state:
        case MatrixAuthenticated():
            room_id = state.room_id
            if room_id is None:
                room_id = require_room_id(await prompts.read_room_id())
            provisioning = MatrixProvisioning.model_validate({
                **state.model_dump(), "phase": "provisioning", "room_id": room_id,
            })
            files.write(provisioning)
            await provision_matrix_identity(
                MatrixOperatorSettings(binding.options, provisioning.connection(), proxy), room_id,
            )
        case MatrixProvisioning():
            provisioning = state
            room_id = state.room_id
            if room_id is None:
                room_id = require_room_id(await prompts.read_room_id())
                provisioning = MatrixProvisioning.model_validate({
                    **state.model_dump(), "room_id": room_id,
                })
                files.write(provisioning)
            await provision_matrix_identity(
                MatrixOperatorSettings(binding.options, state.connection(), proxy),
                room_id, resume=True,
            )
        case MatrixVerifying():
            await provision_matrix_identity(
                MatrixOperatorSettings(binding.options, state.connection(), proxy),
                state.room_id, resume=True,
            )
            return state
        case unreachable:
            assert_never(unreachable)
    match version:
        case 1:
            verifying = MatrixVerifying.model_validate({
                **provisioning.model_dump(), "phase": "verifying",
            })
            files.write(verifying)
            return verifying
        case 2:
            return provisioning
        case unsupported_version:
            assert_never(unsupported_version)
