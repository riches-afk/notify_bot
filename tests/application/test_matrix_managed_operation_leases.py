from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from unittest.mock import patch

import anyio

from relay_engine.application.matrix_operations import (
    inspect_matrix,
    matrix_devices,
    provision_matrix,
    trust_matrix,
    untrust_matrix,
)
from relay_engine.domain.matrix_lifecycle import MatrixDeletionBinding, MatrixStorageError
from relay_engine.domain.matrix_onboarding import MatrixReady
from relay_engine.domain.matrix_operations import (
    MatrixDeviceReport,
    MatrixDevicesReport,
    MatrixIdentityReport,
    MatrixOperationSelection,
    MatrixTrustProof,
    MatrixUntrustReport,
)
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_state import MatrixState
from relay_engine.infrastructure.matrix_storage import open_matrix_root
from tests.application.matrix_operator_fixture import MatrixOperatorFixture
from tests.infrastructure.matrix_transport_fixture import held_http_close


class MatrixManagedOperationLeaseTests(MatrixOperatorFixture):
    def assert_shared_root(self) -> None:
        with open_matrix_root(self.layout) as sibling:
            sibling.check()
        with self.assertRaises(MatrixStorageError) as raised, open_matrix_root(
            self.layout, exclusive=True,
        ):
            self.fail("exclusive maintenance entered during management")
        self.assertEqual(raised.exception.reason, "locked")

    def test_rejects_retired_identity_when_ready_file_still_exists(self) -> None:
        # Given
        intent = MatrixDeletionBinding(
            client_id=parse_matrix_client_id(self.client_id), root_path=str(self.layout.base_path),
            config_path=str(self.config), config_digest="a" * 64,
            edited_config_digest="b" * 64, manifest_digest="c" * 64,
        )
        with open_matrix_root(self.layout, exclusive=True) as maintenance:
            maintenance.begin_delete(intent)
        # When / Then
        with (patch("relay_engine.application.matrix_credentials.read_matrix_credentials",
                    side_effect=AssertionError("retired identity read Ready")),
              self.assertRaises(MatrixStorageError) as raised):
            inspect_matrix(MatrixOperationSelection(self.config, self.client_id))
        self.assertEqual(raised.exception.reason, "retired")

    def test_holds_shared_root_when_offline_operations_read_ready_and_close_crypto(self) -> None:
        # Given
        selection = MatrixOperationSelection(self.config, self.client_id)
        original_close = MatrixState.close

        def read(path: Path) -> MatrixReady:
            self.assert_shared_root()
            return read_matrix_credentials(path)

        def close(state: MatrixState) -> None:
            try:
                self.assert_shared_root()
            finally:
                original_close(state)

        operations: tuple[
            Callable[[MatrixOperationSelection], MatrixIdentityReport | MatrixUntrustReport], ...
        ] = (inspect_matrix, partial(untrust_matrix, user_id="@peer:fixture.invalid",
                                     device_id="PEER"))
        # When / Then
        for operation in operations:
            with (patch.dict("os.environ", {}, clear=True),
                  patch("relay_engine.application.matrix_credentials.read_matrix_credentials",
                        read),
                  patch.object(MatrixState, "close", close)):
                operation(selection)
            with open_matrix_root(self.layout, exclusive=True) as maintenance:
                maintenance.check(exclusive=True)

    async def test_holds_shared_root_when_online_operations_drain_sdk_after_cancellation(
        self,
    ) -> None:
        # Given
        selection = MatrixOperationSelection(self.config, self.client_id, "room")
        peer = await self.receiver()
        proof = MatrixTrustProof(
            "@receiver:fixture.invalid", "RECEIVER",
            peer.identity_keys["ed25519"], peer.identity_keys["curve25519"],
        )
        operations: tuple[Callable[[MatrixOperationSelection], Awaitable[
            MatrixIdentityReport | MatrixDevicesReport | MatrixDeviceReport,
        ]], ...] = (partial(provision_matrix, resume=True), matrix_devices,
                    partial(trust_matrix, proof=proof))

        async def operate(
            call: Awaitable[MatrixIdentityReport | MatrixDevicesReport | MatrixDeviceReport],
            cancellation: anyio.CancelScope, finished: anyio.Event,
        ) -> None:
            with cancellation:
                await call
            finished.set()

        # When / Then
        with patch.dict("os.environ", self.environment, clear=True):
            await provision_matrix(selection, resume=True)
            for operation in operations:
                cancellation = anyio.CancelScope()
                finished = anyio.Event()

                async with held_http_close() as gate, anyio.create_task_group() as tasks:
                    tasks.start_soon(operate, operation(selection), cancellation, finished)
                    try:
                        with anyio.fail_after(5):
                            await gate.entered.wait()
                        cancellation.cancel()
                        self.assert_shared_root()
                        self.assertFalse(finished.is_set())
                    finally:
                        gate.release.set()
                self.assertTrue(finished.is_set())
                with open_matrix_root(self.layout, exclusive=True) as maintenance:
                    maintenance.check(exclusive=True)
