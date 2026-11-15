import asyncio
import signal
from unittest.mock import patch

from aiohttp import web

from relay_engine.domain.matrix_onboarding import MatrixProvisioning, MatrixReady, MatrixVerifying
from relay_engine.infrastructure.matrix_onboarding_files import (
    read_matrix_credentials,
    read_matrix_onboarding_state,
)
from relay_engine.infrastructure.matrix_room_tofu import read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_onboard_fixture import OnboardScenario
from tests.manual.matrix_onboard_process import onboard_process
from tests.manual.matrix_state import MatrixIdentity, RequestKind


async def complete_tofu(
    fixture: OnboardScenario, *, resume: bool = False, migrate_tofu: bool = False,
) -> MatrixReady:
    async with onboard_process(
        fixture.arguments(resume=resume, migrate_tofu=migrate_tofu, trust_mode="tofu"),
        fixture.environment(),
    ) as child:
        if not resume:
            await fixture.login(child)
        assert await child.finish() == 0
        fixture.assert_private_output(child)
        fixture.assert_passive()
    ready = read_matrix_credentials(fixture.credentials)
    assert ready.schema_version == 2
    with open_matrix_state(ready.connection(), fixture.crypto) as state:
        store = state.attach_store()
        baseline = read_room_tofu(store, ready.room_id)
        assert baseline is not None
        assert set(baseline.joined_users) == {
            user for user, membership in fixture.server.members.items() if membership == "join"
        }
        assert {(device.user_id, device.device_id) for device in baseline.devices} == {
            (peer.identity.user_id, peer.identity.device_id) for peer in fixture.peers
        }
        for device in baseline.devices:
            cached = store.load_device_keys()[device.user_id][device.device_id]
            assert cached.verified and store.is_device_verified(cached)
    return ready


async def interrupted_resume(
    fixture: OnboardScenario, *, after_commit: bool = True,
) -> MatrixReady:
    entered, release = asyncio.Event(), asyncio.Event()
    original = fixture.server._dispatch
    syncs = 0

    async def dispatch(request: web.Request, identity: MatrixIdentity,
                       kind: RequestKind) -> web.Response:
        nonlocal syncs
        if kind == "sync":
            syncs += 1
            if syncs == (2 if after_commit else 1):
                entered.set()
                await release.wait()
        return await original(request, identity, kind)

    with patch.object(fixture.server, "_dispatch", dispatch):
        async with onboard_process(
            fixture.arguments(trust_mode="tofu"), fixture.environment(),
        ) as child:
            try:
                await fixture.login(child)
                async with asyncio.timeout(5):
                    await entered.wait()
                retained = read_matrix_onboarding_state(fixture.credentials)
                assert isinstance(retained, MatrixVerifying if after_commit else MatrixProvisioning)
                child.interrupt(signal.SIGTERM)
                child.interrupt(signal.SIGINT)
                assert await child.finish() == 1
                fixture.assert_private_output(child)
                fixture.assert_passive()
            finally:
                release.set()
    assert retained.room_id is not None
    with open_matrix_state(retained.connection(), fixture.crypto) as state:
        identity_before = state.identity
        baseline = read_room_tofu(state.attach_store(), retained.room_id)
        assert (baseline is not None) == after_commit
    inode = (fixture.crypto / "crypto.db").stat().st_ino
    ready = await complete_tofu(fixture, resume=True)
    assert ready.model_dump(exclude={"phase"}) == retained.model_dump(exclude={"phase"})
    assert fixture.server.login_count == 1
    with open_matrix_state(ready.connection(), fixture.crypto) as reopened:
        assert reopened.identity == identity_before
        if after_commit:
            assert read_room_tofu(reopened.attach_store(), ready.room_id) == baseline
    assert (fixture.crypto / "crypto.db").stat().st_ino == inode
    assert await complete_tofu(fixture, resume=True, migrate_tofu=True) == ready
    assert fixture.server.login_count == 1
    return ready


async def legacy_conversion(fixture: OnboardScenario) -> MatrixReady:
    fault_entered, fault_release = asyncio.Event(), asyncio.Event()
    original = fixture.server._dispatch

    async def dispatch(request: web.Request, identity: MatrixIdentity,
                       kind: RequestKind) -> web.Response:
        if kind == "sync":
            fault_entered.set()
            await fault_release.wait()
        return await original(request, identity, kind)

    with patch.object(fixture.server, "_dispatch", dispatch):
        async with onboard_process(
            fixture.arguments(trust_mode="tofu"), fixture.environment(),
        ) as child:
            try:
                await fixture.login(child)
                async with asyncio.timeout(5):
                    await fault_entered.wait()
                child.interrupt(signal.SIGTERM)
                assert await child.finish() == 1
                fixture.assert_private_output(child)
            finally:
                fault_release.set()
    retained = read_matrix_onboarding_state(fixture.credentials)
    assert isinstance(retained, MatrixProvisioning)
    legacy = MatrixReady.model_validate({
        **retained.model_dump(), "schema_version": 1, "phase": "ready",
    })
    fixture.credentials.write_text(legacy.model_dump_json())
    before = fixture.credentials.read_bytes()
    count = fixture.server.request_count
    async with onboard_process(
        fixture.arguments(resume=True, trust_mode="tofu"), fixture.environment(),
    ) as child:
        assert await child.finish() == 1
        fixture.assert_private_output(child)
    assert fixture.credentials.read_bytes() == before
    assert fixture.server.request_count == count
    ready = await complete_tofu(fixture, resume=True, migrate_tofu=True)
    assert ready.connection() == legacy.connection()
    assert fixture.server.login_count == 1
    return ready
