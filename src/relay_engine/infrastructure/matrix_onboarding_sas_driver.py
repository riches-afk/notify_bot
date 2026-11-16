import asyncio
import sys
from typing import assert_never
from uuid import uuid4

from relay_engine.contracts.matrix_onboarding_verification import MatrixVerificationPrompts
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixVerificationCancelCode,
    MatrixVerificationDevice,
    MatrixVerificationError,
    MatrixVerificationPhase,
)
from relay_engine.infrastructure.matrix_api import SyncResponse, ToDeviceResponse
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_lifecycle import drain_matrix_task
from relay_engine.infrastructure.matrix_onboarding_exchange import MatrixSasExchange
from relay_engine.infrastructure.matrix_onboarding_flow import MatrixVerificationFlow
from relay_engine.infrastructure.matrix_onboarding_policy import MatrixSasScope
from relay_engine.infrastructure.matrix_onboarding_sas_client import MatrixVerificationClient
from relay_engine.infrastructure.matrix_query import require_response
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationAccept,
    KeyVerificationCancel,
    KeyVerificationEvent,
    KeyVerificationKey,
    KeyVerificationMac,
    ToDeviceEvent,
    ToDeviceMessage,
)
from relay_engine.infrastructure.matrix_sas_proof import SasPrompt


class MatrixSasDriver:
    def __init__(self, client: MatrixVerificationClient) -> None:
        self.client = client
        self.events: asyncio.Queue[KeyVerificationEvent] = asyncio.Queue(maxsize=32)
        self.sending = asyncio.Lock()
        self.initiated = asyncio.Event()
        self.phase: MatrixVerificationPhase = "preparation"
        self.cancellation: MatrixVerificationError | None = None
        client.add_to_device_callback(self._event, KeyVerificationEvent)

    def _event(self, event: ToDeviceEvent) -> None:
        flow = self.client.flow
        if flow is not None and flow.ignored_start is event:
            return
        if not isinstance(event, KeyVerificationEvent):
            raise MatrixSessionError("permanent")
        if isinstance(event, KeyVerificationCancel):
            local = self.client.expired_verification is event
            if self.cancellation is None:
                self.cancellation = MatrixVerificationError(
                    "timeout" if local else "peer_canceled", self.phase,
                    "local" if local else "peer",
                    MatrixVerificationCancelCode.from_native(event.code),
                )
            return
        failure = self._native_failure()
        if failure is not None:
            match event:
                case KeyVerificationAccept():
                    failure.phase = "accept"
                case KeyVerificationKey():
                    failure.phase = "key"
                case KeyVerificationMac():
                    failure.phase = "mac"
                case KeyVerificationEvent():
                    failure.phase = self.phase
                case unreachable:
                    assert_never(unreachable)
            if self.cancellation is None:
                self.cancellation = failure
            return
        self.events.put_nowait(event)
        if isinstance(event, KeyVerificationAccept):
            self.phase = "key"

    def _native_failure(self) -> MatrixVerificationError | None:
        transaction = self.client.transaction_id
        if transaction is None:
            return None
        sas = self.client.key_verifications.get(transaction)
        if sas is None:
            if self.client.flow is not None and self.client.flow.selected is None:
                return None
            return MatrixVerificationError("session_missing", self.phase, "local")
        if sas.canceled:
            code = MatrixVerificationCancelCode.from_native(sas.cancel_code)
            return MatrixVerificationError(
                "timeout" if code == MatrixVerificationCancelCode.TIMEOUT else "protocol_canceled",
                self.phase, "local", code,
            )
        return None

    def _scope(self) -> MatrixSasScope:
        peer, transaction = self.client.intended, self.client.transaction_id
        if peer is None or transaction is None:
            raise MatrixSessionError("permanent")
        return MatrixSasScope(peer.user_id, peer.device_id, transaction, uuid4().hex)

    async def _send(self, message: ToDeviceMessage) -> None:
        async with self.sending:
            await self._send_message(message)

    async def _send_message(self, message: ToDeviceMessage) -> None:
        failure = self._native_failure()
        if failure is not None and message.type != "m.key.verification.cancel":
            raise failure
        flow = self.client.flow
        if flow is not None:
            flow.outbound(message)
        scope = self._scope()
        with self.client.policy.sas(scope):
            require_response(await self.client.to_device(message, tx_id=scope.request_id),
                             ToDeviceResponse)

    async def _confirm(self, prompt: SasPrompt) -> None:
        async with self.sending:
            scope = self._scope()
            with self.client.policy.sas(scope):
                require_response(await self.client.send_sas_confirmation(prompt, scope.request_id),
                                 ToDeviceResponse)

    async def _cancel(self, *, reject: bool, timed_out: bool = False) -> None:
        async with self.sending:
            scope = self._scope()
            sas = self.client.key_verifications.get(scope.transaction_id)
            if sas is None or sas.verified:
                await self._send_message(ToDeviceMessage(
                    "m.key.verification.cancel", scope.peer_user_id, scope.peer_device_id,
                    {"transaction_id": scope.transaction_id,
                     "code": "m.timeout" if timed_out else "m.user",
                     "reason": "Verification timed out" if timed_out else "Verification canceled"},
                ))
                return
            with self.client.policy.sas(scope):
                require_response(await self.client.cancel_key_verification(
                    scope.transaction_id, reject=reject, tx_id=scope.request_id,
                ), ToDeviceResponse)

    async def _pump(self) -> None:
        await self.initiated.wait()
        while True:
            async with self.sending:
                require_response(await self.client.sync(timeout=1000), SyncResponse)
                olm = self.client.olm
                assert olm is not None
                failure = self.cancellation
                if failure is None:
                    failure = self._native_failure()
                for message in tuple(olm.outgoing_to_device_messages):
                    if failure is None or message.type == "m.key.verification.cancel":
                        await self._send_message(message)
                if failure is not None:
                    raise failure

    async def _interact(
        self, device: MatrixVerificationDevice, prompts: MatrixVerificationPrompts,
    ) -> None:
        await MatrixSasExchange(self).run(device, prompts)

    async def verify(
        self, device: MatrixVerificationDevice, prompts: MatrixVerificationPrompts,
    ) -> None:
        self.client.intended = VerifiedMatrixDevice(
            device.user_id, device.device_id, device.ed25519, device.curve25519,
        )
        self.client.transaction_id = uuid4().hex
        self.client.flow = MatrixVerificationFlow(self.client)
        self.events = asyncio.Queue(maxsize=32)
        self.initiated = asyncio.Event()
        self.phase = "preparation"
        self.cancellation = None
        failure: BaseException | None = None

        def finished(task: asyncio.Task[None]) -> None:
            nonlocal failure
            if task.cancelled():
                return
            error = task.exception()
            if error is not None and (
                failure is None or (
                    isinstance(failure, (MatrixSessionError, MatrixVerificationError))
                    and not isinstance(error, (MatrixSessionError, MatrixVerificationError))
                )
            ):
                failure = error

        interaction = asyncio.create_task(self._interact(device, prompts))
        pump = asyncio.create_task(self._pump())
        interaction.add_done_callback(finished)
        pump.add_done_callback(finished)
        try:
            await asyncio.wait((interaction, pump), return_when=asyncio.FIRST_COMPLETED)
            if pump.done():
                pump.result()
            interaction.result()
        except MatrixVerificationError as error:
            if error.phase is None:
                error.phase = self.phase
            raise
        finally:
            primary = sys.exception()
            interaction.cancel()
            pump.cancel()

            async def drain() -> None:
                await asyncio.gather(interaction, pump, return_exceptions=True)

            cleanup = asyncio.create_task(drain())
            cancellation = await drain_matrix_task(cleanup)
            self.client.intended = None
            self.client.transaction_id = None
            self.client.flow = None
            if failure is not None and (
                primary is None
                or not isinstance(failure, (MatrixSessionError, MatrixVerificationError))
            ):
                raise failure
            if cancellation is not None and primary is None:
                raise cancellation
