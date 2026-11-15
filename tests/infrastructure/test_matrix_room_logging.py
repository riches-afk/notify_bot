import logging

from relay_engine.infrastructure.matrix_room_schema import migrate_room_tofu
from relay_engine.infrastructure.matrix_room_tofu import initialize_room_tofu
from tests.infrastructure.test_matrix_room_fixture import RoomTofuFixture


class MatrixRoomLoggingTests(RoomTofuFixture):
    def test_hides_sdk_sql_when_baseline_initializes(self) -> None:
        """Given DEBUG handlers; When TOFU uses SDK storage; Then only application logs escape."""
        with self.assertLogs(level="DEBUG") as captured:
            initialize_room_tofu(self.store, self.baseline)
            logging.getLogger("application.matrix").info("visible")
        self.assertEqual(captured.output, ["INFO:application.matrix:visible"])

    def test_hides_transaction_sql_when_migration_runs(self) -> None:
        """Given DEBUG handlers; When migration opens a transaction; Then its SQL stays private."""
        with self.assertLogs(level="DEBUG") as captured:
            migrate_room_tofu(self.store)
            logging.getLogger("application.matrix").info("visible")
        self.assertEqual(captured.output, ["INFO:application.matrix:visible"])
