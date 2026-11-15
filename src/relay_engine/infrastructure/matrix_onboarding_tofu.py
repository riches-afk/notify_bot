import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.infrastructure.matrix_api import AsyncClientConfig, SyncResponse
from relay_engine.infrastructure.matrix_lifecycle import MatrixResources, drain_matrix_task
from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_operations import device_report
from relay_engine.infrastructure.matrix_operator_observation import observe_matrix_candidates
from relay_engine.infrastructure.matrix_operator_resources import (
    MatrixOperatorSettings,
    operator_deadline,
)
from relay_engine.infrastructure.matrix_room_schema import migrate_room_tofu
from relay_engine.infrastructure.matrix_room_tofu import (
    RoomTofuBaseline,
    initialize_room_tofu,
    read_room_tofu,
    require_room_tofu,
)
from relay_engine.infrastructure.matrix_state import MatrixState, open_matrix_state
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient, MatrixTransportConfig
from relay_engine.infrastructure.matrix_transport_policy import MatrixTransportPolicy


class MatrixTofuClient(GuardedMatrixClient):
    async def _handle_to_device(self, response: SyncResponse) -> None:
        return None


@dataclass(frozen=True, slots=True)
class MatrixTofuSession:
    state: MatrixState
    client: MatrixTofuClient

    async def coverage(self, *, initialize: bool = False) -> RoomTofuBaseline:
        observed = await observe_matrix_candidates(
            self.client, self.state, self.client.settings.connection,
            allow_empty_users=True,
        )
        identity = self.state.identity
        baseline = RoomTofuBaseline(
            self.client.policy.room_id, observed.joined_users,
            tuple(device for device in observed.devices
                  if (device.user_id, device.device_id) != (identity.user_id, identity.device_id)),
        )
        store = self.state.attach_store()
        if initialize:
            migrate_room_tofu(store)
            if read_room_tofu(store, baseline.room_id) is None:
                initialize_room_tofu(store, baseline)
            else:
                require_room_tofu(store, baseline, required=True)
        else:
            require_room_tofu(store, baseline, required=True)
        olm = self.client.olm
        assert olm is not None
        olm.device_store = store.load_device_keys()
        if not all(device_report(device, self.state, self.client).authorized
                   for device in baseline.devices):
            raise MatrixSessionError("permanent")
        await self.client.receive_response(observed.response)
        if not all(device_report(device, self.state, self.client).authorized
                   for device in baseline.devices):
            raise MatrixSessionError("permanent")
        return baseline


@asynccontextmanager
async def onboarding_tofu_session(
    settings: MatrixOperatorSettings, room_id: str,
) -> AsyncIterator[MatrixTofuSession]:
    with matrix_logging_scope():
        async with operator_deadline(settings.options.timeout_seconds):
            state = open_matrix_state(settings.connection, Path(settings.options.crypto_store_path))
            resources = MatrixResources(state)
            try:
                client = MatrixTofuClient(MatrixTransportConfig(
                    settings.connection, settings.options.timeout_seconds,
                    store_path=settings.options.crypto_store_path, proxy=settings.proxy,
                    sdk_config=AsyncClientConfig(
                        store=state.store_factory, store_name="crypto.db",
                        pickle_key=settings.connection.pickle_key, store_sync_tokens=True,
                    ),
                ), MatrixTransportPolicy(room_id))
                resources.client = client
                client.restore_login(settings.connection.user_id, settings.connection.device_id,
                                     settings.connection.access_token)
                yield MatrixTofuSession(state, client)
            finally:
                primary = sys.exception()
                cleanup = asyncio.create_task(resources.close())
                cancellation = await drain_matrix_task(cleanup)
                if primary is None:
                    cleanup.result()
                    if cancellation is not None:
                        raise cancellation
                elif isinstance(primary, (
                    asyncio.CancelledError, MatrixSessionError, MatrixOnboardingError,
                )):
                    error = None if cleanup.cancelled() else cleanup.exception()
                    if error is not None and not isinstance(error, (
                        asyncio.CancelledError, MatrixSessionError,
                    )):
                        raise error
