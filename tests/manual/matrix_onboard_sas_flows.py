import asyncio
import signal
from collections.abc import Sequence

from relay_engine.domain.matrix_onboarding import MatrixReady, MatrixVerifying
from relay_engine.infrastructure.matrix_onboarding_files import (
    read_matrix_credentials,
    read_matrix_onboarding_state,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_onboard_fixture import OnboardScenario
from tests.manual.matrix_onboard_peer import NativeSasPeer
from tests.manual.matrix_onboard_process import onboard_process


async def complete_native(
    fixture: OnboardScenario, peers: Sequence[NativeSasPeer], *, resume: bool = False,
) -> MatrixReady:
    tasks: list[asyncio.Task[None]] = []
    before = len(fixture.server.verification_records)
    async with onboard_process(
        fixture.arguments(resume=resume, trust_mode="sas"), fixture.environment(),
    ) as child:
        try:
            if not resume:
                await fixture.login(child)
            for peer in peers:
                tasks.append(await fixture.comparison(child, peer))
                retained = read_matrix_onboarding_state(fixture.credentials)
                assert isinstance(retained, MatrixVerifying)
                child.send("yes\n")
            assert await child.finish() == 0
            await asyncio.gather(*tasks)
            fixture.assert_private_output(child)
            fixture.assert_passive()
            retained = read_matrix_credentials(fixture.credentials)
            assert retained.schema_version == 1
            assert [record.recipient
                    for record in list(fixture.server.verification_records)[before:]
                    if record.sender == (retained.user_id, retained.device_id)
                     and record.event_type == "m.key.verification.request"] == [
                        (peer.identity.user_id, peer.identity.device_id) for peer in peers
                    ]
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    return read_matrix_credentials(fixture.credentials)


async def interrupted_sas_resume(fixture: OnboardScenario) -> MatrixReady:
    first, second = fixture.peers
    tasks: list[asyncio.Task[None]] = []
    async with onboard_process(
        fixture.arguments(trust_mode="sas"), fixture.environment(),
    ) as child:
        try:
            await fixture.login(child)
            tasks.append(await fixture.comparison(child, first))
            child.send("yes\n")
            tasks.append(await fixture.comparison(child, second))
            retained = read_matrix_onboarding_state(fixture.credentials)
            assert isinstance(retained, MatrixVerifying)
            child.interrupt(signal.SIGTERM)
            child.interrupt(signal.SIGINT)
            assert await child.finish() == 1
            fixture.assert_private_output(child)
            fixture.assert_passive()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    with open_matrix_state(retained.connection(), fixture.crypto) as state:
        identity = state.identity
        store = state.attach_store()
        first_pin = store.read_pin(first.identity.user_id, first.identity.device_id)
        second_pin = store.read_pin(second.identity.user_id, second.identity.device_id)
        assert first_pin is not None and not first_pin.revoked
        assert second_pin is None
    assert [record.recipient for record in fixture.server.verification_records
            if record.sender == (retained.user_id, retained.device_id)
             and record.event_type == "m.key.verification.request"] == [
                (first.identity.user_id, first.identity.device_id),
                (second.identity.user_id, second.identity.device_id),
            ]
    ready = await complete_native(fixture, (second,), resume=True)
    assert ready.model_dump(exclude={"phase"}) == retained.model_dump(exclude={"phase"})
    assert fixture.server.login_count == 1
    with open_matrix_state(ready.connection(), fixture.crypto) as reopened:
        assert reopened.identity == identity
    assert await complete_native(fixture, (), resume=True) == ready
    assert fixture.server.login_count == 1
    return ready
