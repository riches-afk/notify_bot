from __future__ import annotations

import asyncio
from time import time
from typing import TYPE_CHECKING, Final, assert_never

from relay_engine.contracts.matrix_onboarding_verification import MatrixVerificationPrompts
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixEmojiChallenge,
    MatrixVerificationCancelCode,
    MatrixVerificationDevice,
    MatrixVerificationError,
)
from relay_engine.infrastructure.matrix_onboarding_control import (
    MatrixVerificationDone,
    MatrixVerificationRequest,
)
from relay_engine.infrastructure.matrix_sas_api import (
    KeyVerificationEvent,
    KeyVerificationKey,
    SasState,
    ToDeviceMessage,
)

if TYPE_CHECKING:
    from relay_engine.infrastructure.matrix_onboarding_sas_driver import MatrixSasDriver

READY_TIMEOUT_SECONDS: Final = 30
DONE_TIMEOUT_SECONDS: Final = 30


class MatrixSasExchange:
    def __init__(self, driver: MatrixSasDriver) -> None:
        self.driver = driver
        self.client = driver.client

    async def wait(self, event: asyncio.Event, seconds: float) -> None:
        try:
            async with asyncio.timeout(seconds):
                await event.wait()
        except TimeoutError:
            await self.driver._cancel(reject=False, timed_out=True)
            raise MatrixVerificationError(
                "timeout", self.driver.phase, "local", MatrixVerificationCancelCode.TIMEOUT,
            ) from None

    async def run(
        self, device: MatrixVerificationDevice, prompts: MatrixVerificationPrompts,
    ) -> None:
        driver, client = self.driver, self.client
        flow, peer, transaction = client.flow, client.intended, client.transaction_id
        assert flow is not None and peer is not None and transaction is not None
        await prompts.prepare_device(device)
        driver.phase = "request"
        await driver._send(ToDeviceMessage(
            "m.key.verification.request", peer.user_id, peer.device_id,
            MatrixVerificationRequest(
                from_device=client.device_id, transaction_id=transaction,
                methods=["m.sas.v1"], timestamp=int(time() * 1000),
            ).model_dump(),
        ))
        driver.phase = "ready"
        driver.initiated.set()
        await self.wait(flow.ready, READY_TIMEOUT_SECONDS)
        async with driver.sending:
            driver.phase = "start"
            if flow.selected is None:
                start = await client.initiate_sas(peer, transaction_id=transaction)
                flow.selected = client.key_verifications[transaction]
                await driver._send_message(start)
                driver.phase = "accept"
            elif not flow.selected.we_started_it:
                flow.frozen = True
                await driver._send_message(flow.selected.accept_verification())
                driver.phase = "key"
        while True:
            event = await driver.events.get()
            match event:
                case KeyVerificationKey():
                    break
                case KeyVerificationEvent():
                    pass
                case unexpected_event:
                    assert_never(unexpected_event)
            async with driver.sending:
                selected = flow.selected
                assert selected is not None
                if (not flow.frozen and not selected.we_started_it
                        and selected.state is SasState.started):
                    flow.frozen = True
                    await driver._send_message(selected.accept_verification())
                    driver.phase = "key"
        async with driver.sending:
            flow.frozen = True
            prompt = await client.sas_prompt(transaction)
        if prompt.peer != peer or len(prompt.emoji) != 7:
            raise MatrixSessionError("permanent")
        driver.phase = "human_confirmation"
        decision = await prompts.compare_emoji(MatrixEmojiChallenge(
            device, prompt.transaction_id, prompt.emoji,
        ))
        match decision:
            case "confirm":
                driver.phase = "mac"
                await driver._confirm(prompt)
            case "reject":
                await driver._cancel(reject=True)
                raise MatrixVerificationError(
                    "rejected", driver.phase, "local", MatrixVerificationCancelCode.MISMATCHED_SAS,
                )
            case "cancel" | None:
                await driver._cancel(reject=False)
                raise MatrixVerificationError(
                    "canceled", driver.phase, "local", MatrixVerificationCancelCode.USER,
                )
            case unreachable:
                assert_never(unreachable)
        sas = flow.selected
        assert sas is not None
        while not sas.verified:
            await driver.events.get()
        if (client.key_verifications.get(transaction) is not sas or sas.canceled
                or not sas.sas_accepted or set(sas.verified_devices) != {device.device_id}):
            raise MatrixSessionError("permanent")
        driver.phase = "done"
        await driver._send(ToDeviceMessage(
            "m.key.verification.done", peer.user_id, peer.device_id,
            MatrixVerificationDone(transaction_id=transaction).model_dump(),
        ))
        await self.wait(flow.done, DONE_TIMEOUT_SECONDS)
