from relay_engine.application.matrix_onboarding_verification import verify_matrix_onboarding
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_onboarding import MatrixReady, MatrixVerifying
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_onboarding_sas_resources import onboarding_sas_session
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.matrix_room_schema import migrate_room_tofu
from relay_engine.infrastructure.matrix_room_tofu import (
    RoomTofuBaseline,
    initialize_room_tofu,
    read_room_tofu,
)
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.application.matrix_onboarding_completion_fixture import MatrixOnboardingCompletionFixture


class MatrixOnboardingModeAssuranceTests(MatrixOnboardingCompletionFixture):
    async def test_rejects_coverage_when_an_open_sas_store_acquires_tofu_trust(self) -> None:
        """Given open SAS; When TOFU appears before coverage; Then reject before peer query."""
        retained = await self.login(trust_mode="sas")
        settings = MatrixOperatorSettings(self.binding.options, retained.connection())
        count = self.server.request_count
        async with onboarding_sas_session(settings, self.server.room_id) as session:
            store = session.state.attach_store()
            migrate_room_tofu(store)
            devices = tuple(VerifiedMatrixDevice(
                *pair, peer.peer.identity_keys["ed25519"], peer.peer.identity_keys["curve25519"],
            ) for pair, peer in self.peers.items())
            baseline = RoomTofuBaseline(
                self.server.room_id,
                tuple(sorted({retained.user_id} | {user for user, _ in self.peers})), devices,
            )
            initialize_room_tofu(store, baseline)

            with self.assertRaises(MatrixSessionError):
                await session.coverage()

        self.assertEqual(self.server.request_count, count)

    async def test_rejects_sas_when_counterfeit_v1_ready_points_at_tofu_store(self) -> None:
        """Given real TOFU pins and forged v1; When SAS resumes; Then no proof is inferred."""
        ready = await self.complete()
        legacy = MatrixReady.model_validate({**ready.model_dump(), "schema_version": 1})
        self.credentials.write_text(legacy.model_dump_json())
        with open_matrix_state(ready.connection(), self.crypto) as state:
            store = state.attach_store()
            baseline = read_room_tofu(store, ready.room_id)
            pins = tuple(store.read_pin(*pair) for pair in self.peers)
            identity = state.identity
        inode = (self.crypto / "crypto.db").stat().st_ino

        with self.assertRaises(MatrixSessionError) as raised:
            await self.complete(resume=True, trust_mode="sas")

        self.assertEqual(raised.exception.category, "permanent")
        retained = self.state()
        self.assertIsInstance(retained, MatrixVerifying)
        self.assertEqual(retained.schema_version, 1)
        self.assertEqual(retained.model_dump(exclude={"phase"}),
                         legacy.model_dump(exclude={"phase"}))
        self.assertEqual((self.crypto / "crypto.db").stat().st_ino, inode)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            store = state.attach_store()
            self.assertEqual(state.identity, identity)
            self.assertEqual(read_room_tofu(store, ready.room_id), baseline)
            self.assertEqual(tuple(store.read_pin(*pair) for pair in self.peers), pins)
        self.assertFalse(self.server.verification_records)
        self.assert_passive()

    async def test_rejects_public_sas_session_when_another_room_has_tofu_baseline(self) -> None:
        """Given global TOFU pins for another room; When SAS is opened; Then reject before query."""
        ready = await self.complete()
        settings = MatrixOperatorSettings(self.binding.options, ready.connection())
        count = self.server.request_count
        with open_matrix_state(ready.connection(), self.crypto) as state:
            before = tuple(state.attach_store().database.connection().iterdump())

        with self.assertRaises(MatrixSessionError):
            async with onboarding_sas_session(settings, "!other:example.org"):
                self.fail("TOFU stores cannot enter a public SAS session")

        self.assertEqual(self.server.request_count, count)
        with open_matrix_state(ready.connection(), self.crypto) as state:
            self.assertEqual(tuple(state.attach_store().database.connection().iterdump()), before)

    async def test_rejects_public_verification_when_baseline_is_for_another_room(self) -> None:
        """Given store-global TOFU trust; When coverage targets another room; Then no peer I/O."""
        ready = await self.complete()
        settings = MatrixOperatorSettings(self.binding.options, ready.connection())
        count = self.server.request_count

        with self.assertRaises(MatrixSessionError):
            await verify_matrix_onboarding(settings, "!other:example.org", self.completion_prompts)

        self.assertEqual(self.server.request_count, count)
        self.assertFalse(self.server.verification_records)
