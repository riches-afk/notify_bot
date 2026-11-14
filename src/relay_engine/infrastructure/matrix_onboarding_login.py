import os
from pathlib import Path

from pydantic import ValidationError

from relay_engine.domain.matrix_onboarding import (
    MatrixAuthenticated,
    MatrixLoginPending,
    MatrixOnboardingError,
)
from relay_engine.domain.network import Socks5Proxy
from relay_engine.infrastructure.matrix_onboarding_auth import (
    MatrixOnboardingAuthConfig,
    require_onboarding_origin,
)
from relay_engine.infrastructure.matrix_onboarding_transport import MatrixOnboardingAuthClient


def onboarding_crypto_path(value: str, *, fresh: bool) -> Path:
    path = Path(os.path.abspath(value))
    if fresh and path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise MatrixOnboardingError("state")
    return path


def onboarding_auth_config(
    user_id: str, timeout_seconds: int, proxy: Socks5Proxy | None,
) -> MatrixOnboardingAuthConfig:
    MatrixLoginPending.require_user(user_id)
    return MatrixOnboardingAuthConfig(
        "https://" + user_id.partition(":")[2], user_id,
        timeout_seconds=timeout_seconds, proxy=proxy,
    )


async def discover_homeserver(client: MatrixOnboardingAuthClient) -> str:
    response = await client.discovery_info()
    return require_onboarding_origin(response.homeserver_url)


async def require_password_flow(client: MatrixOnboardingAuthClient) -> None:
    response = await client.login_info()
    if "m.login.password" not in response.flows:
        raise MatrixOnboardingError("state")


async def login_retained_account(
    client: MatrixOnboardingAuthClient, pending: MatrixLoginPending, password: str,
) -> MatrixAuthenticated:
    response = await client.login(password, device_name="relay-engine")
    if response.user_id != pending.user_id:
        raise MatrixOnboardingError("binding")
    try:
        return MatrixAuthenticated.model_validate({
            **pending.model_dump(), "phase": "authenticated",
            "device_id": response.device_id, "access_token": response.access_token,
        })
    except ValidationError:
        raise MatrixOnboardingError("state") from None
