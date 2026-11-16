from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_room_tofu import initialize_room_tofu, require_sas_store
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.infrastructure.matrix_fixture import MatrixFixture
from tests.infrastructure.test_matrix_room_fixture import RoomTofuFixture


class MatrixSasStoreGuardTests(RoomTofuFixture):
    def test_allows_manual_pins_when_v2_schema_has_no_tofu_rows(self) -> None:
        """Given additive schema and manual pins; When SAS checks; Then read without mutation."""
        self.store.pin_device(self.peer_device)
        before = self.snapshot()

        require_sas_store(self.store)

        self.assertEqual(self.snapshot(), before)

    def test_rejects_all_rooms_when_any_tofu_baseline_exists(self) -> None:
        """Given persisted TOFU; When SAS checks store-global pins; Then reject without mutation."""
        initialize_room_tofu(self.store, self.baseline)
        before = self.snapshot()

        with self.assertRaises(MatrixSessionError):
            require_sas_store(self.store)

        self.assertEqual(self.snapshot(), before)


class MatrixLegacySasStoreGuardTests(MatrixFixture):
    def test_allows_manual_pins_when_legacy_store_has_no_tofu_schema(self) -> None:
        """Given legacy manual trust; When SAS checks; Then never migrate or replace its pins."""
        self.provision()
        with open_matrix_state(self.connection, self.path) as state:
            store = state.attach_store()
            store.pin_device(self.peer())
            before = tuple(store.database.connection().iterdump())

            require_sas_store(store)

            self.assertEqual(tuple(store.database.connection().iterdump()), before)
