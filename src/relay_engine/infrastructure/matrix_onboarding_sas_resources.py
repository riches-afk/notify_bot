import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.domain.matrix_operations import MatrixDeviceReport
from relay_engine.infrastructure.matrix_api import AsyncClientConfig
from relay_engine.infrastructure.matrix_lifecycle import MatrixResources, drain_matrix_task
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_onboarding_policy import MatrixOnboardingPolicy
from relay_engine.infrastructure.matrix_onboarding_sas_client import MatrixVerificationClient
from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver
from relay_engine.infrastructure.matrix_operations import device_report
from relay_engine.infrastructure.matrix_operator_observation import observe_matrix_candidates
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.matrix_room_tofu import require_sas_store
from relay_engine.infrastructure.matrix_state import MatrixState, open_matrix_state
from relay_engine.infrastructure.matrix_transport import MatrixTransportConfig


@dataclass(frozen=True, slots=True)
class MatrixSasSession:
    state: MatrixState
    client: MatrixVerificationClient
    driver: MatrixSasDriver

    async def coverage(self) -> tuple[MatrixDeviceReport, ...]:
        require_sas_store(self.state.attach_store())
        observed = await observe_matrix_candidates(self.client, self.state,
                                                   self.client.settings.connection)
        before = tuple(device_report(device, self.state, self.client)
                       for device in observed.devices)
        if any(device.pin == "changed" or device.sdk_trust == "changed" for device in before):
            raise MatrixSessionError("permanent")
        await self.client.receive_response(observed.response)
        identity = self.state.identity
        reports = tuple(
            device_report(device, self.state, self.client) for device in observed.devices
            if (device.user_id, device.device_id) != (identity.user_id, identity.device_id)
        )
        if any(device.pin == "changed" or device.sdk_trust in {"changed", "absent", "deleted"}
               for device in reports):
            raise MatrixSessionError("permanent")
        return reports


@asynccontextmanager
async def onboarding_sas_session(
    settings: MatrixOperatorSettings, room_id: str,
) -> AsyncIterator[MatrixSasSession]:
    with matrix_logging_scope():
        state = open_matrix_state(settings.connection, Path(settings.options.crypto_store_path))
        resources = MatrixResources(state)
        try:
            require_sas_store(state.attach_store())

            async def save_account() -> None:
                client = resources.client
                assert client is not None and client.olm is not None
                state.attach_store().save_account(client.olm.account)

            client = MatrixVerificationClient(MatrixTransportConfig(
                settings.connection, settings.options.timeout_seconds,
                store_path=settings.options.crypto_store_path, proxy=settings.proxy,
                sdk_config=AsyncClientConfig(
                    store=state.store_factory, store_name="crypto.db",
                    pickle_key=settings.connection.pickle_key, store_sync_tokens=True,
                ),
            ), MatrixOnboardingPolicy(room_id, save_account=save_account))
            resources.client = client
            client.restore_login(settings.connection.user_id, settings.connection.device_id,
                                 settings.connection.access_token)
            client.enable_sas_proofs()
            yield MatrixSasSession(state, client, MatrixSasDriver(client))
        finally:
            primary = sys.exception()
            cleanup = asyncio.create_task(resources.close())
            cancellation = await drain_matrix_task(cleanup)
            if primary is None:
                cleanup.result()
                if cancellation is not None:
                    raise cancellation
            elif isinstance(primary, (
                asyncio.CancelledError, MatrixSessionError, MatrixVerificationError,
            )):
                error = None if cleanup.cancelled() else cleanup.exception()
                if error is not None and not isinstance(error, (
                    asyncio.CancelledError, MatrixSessionError, MatrixVerificationError,
                )):
                    raise error
