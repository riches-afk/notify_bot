import asyncio
import sys
from typing import assert_never
from uuid import uuid4

from relay_engine.contracts.matrix_onboarding_verification import MatrixVerificationPrompts
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixEmojiChallenge,
    MatrixVerificationDevice,
    MatrixVerificationError,
)
from relay_engine.infrastructure.matrix_api import SyncResponse, ToDeviceResponse
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_lifecycle import drain_matrix_task
from relay_engine.infrastructure.matrix_onboarding_policy import MatrixSasScope
from relay_engine.infrastructure.matrix_onboarding_sas_client import MatrixVerificationClient
from relay_engine.infrastructure.matrix_query import require_response
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationAccept,
    KeyVerificationCancel,
    KeyVerificationEvent,
    KeyVerificationKey,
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
        client.add_to_device_callback(self._event, KeyVerificationEvent)

    def _event(self, event: ToDeviceEvent) -> None:
        if not isinstance(event, KeyVerificationEvent):
            raise MatrixSessionError("permanent")
        if isinstance(event, KeyVerificationCancel):
            raise MatrixVerificationError("peer_canceled")
        self.events.put_nowait(event)

    def _scope(self) -> MatrixSasScope:
        peer, transaction = self.client.intended, self.client.transaction_id
        if peer is None or transaction is None:
            raise MatrixSessionError("permanent")
        return MatrixSasScope(peer.user_id, peer.device_id, transaction, uuid4().hex)

    async def _send(self, message: ToDeviceMessage) -> None:
        async with self.sending:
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

    async def _cancel(self, *, reject: bool) -> None:
        async with self.sending:
            scope = self._scope()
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
            for message in tuple(olm.outgoing_to_device_messages):
                await self._send(message)
            transaction = self.client.transaction_id
            if transaction is not None:
                sas = self.client.key_verifications.get(transaction)
                if sas is None or sas.canceled or sas.timed_out:
                    raise MatrixVerificationError("peer_canceled")

    async def _interact(
        self, device: MatrixVerificationDevice, prompts: MatrixVerificationPrompts,
    ) -> None:
        await prompts.prepare_device(device)
        async with self.sending:
            peer = self.client.intended
            assert peer is not None
            start = await self.client.initiate_sas(peer)
            transaction = start.content["transaction_id"]
            if not isinstance(transaction, str):
                raise MatrixSessionError("permanent")
            self.client.transaction_id = transaction
        await self._send(start)
        self.initiated.set()
        accepted = await self.events.get()
        if not isinstance(accepted, KeyVerificationAccept):
            raise MatrixSessionError("permanent")
        key = await self.events.get()
        if not isinstance(key, KeyVerificationKey):
            raise MatrixSessionError("permanent")
        async with self.sending:
            prompt = await self.client.sas_prompt(transaction)
        if prompt.peer != self.client.intended or len(prompt.emoji) != 7:
            raise MatrixSessionError("permanent")
        decision = await prompts.compare_emoji(MatrixEmojiChallenge(
            device, prompt.transaction_id, prompt.emoji,
        ))
        match decision:
            case "confirm":
                await self._confirm(prompt)
            case "reject":
                await self._cancel(reject=True)
                raise MatrixVerificationError("rejected")
            case "cancel" | None:
                await self._cancel(reject=False)
                raise MatrixVerificationError("canceled")
            case unreachable:
                assert_never(unreachable)
        sas = self.client.key_verifications[transaction]
        while not sas.verified:
            await self.events.get()
        if (sas.canceled or not sas.sas_accepted
                or set(sas.verified_devices) != {device.device_id}):
            raise MatrixSessionError("permanent")

    async def verify(
        self, device: MatrixVerificationDevice, prompts: MatrixVerificationPrompts,
    ) -> None:
        self.client.intended = VerifiedMatrixDevice(
            device.user_id, device.device_id, device.ed25519, device.curve25519,
        )
        self.client.transaction_id = None
        self.events = asyncio.Queue(maxsize=32)
        self.initiated = asyncio.Event()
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
            if failure is not None and (
                primary is None
                or not isinstance(failure, (MatrixSessionError, MatrixVerificationError))
            ):
                raise failure
            if cancellation is not None and primary is None:
                raise cancellation
