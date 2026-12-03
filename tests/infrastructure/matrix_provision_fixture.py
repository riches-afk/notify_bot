import os
from unittest.mock import patch
from uuid import uuid4

from relay_engine.domain.matrix_operations import MatrixIdentityReport
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from tests.application.matrix_operator_fixture import ROOT, CliResult, MatrixOperatorFixture
from tests.infrastructure.matrix_provision_harness import (
    PROVISION_REQUEST,
    ProvisionRequest,
    provision_request,
)
from tests.manual.cli_process import ChildLimits, python_child


class MatrixProvisionBackendFixture(MatrixOperatorFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.client_id = parse_matrix_client_id("0")
        self.path = self.layout.crypto_store_path(self.client_id)
        self.settings = MatrixOperatorSettings(
            MatrixOptions(crypto_store_path=str(self.path)), self.connection,
        )
        self.environment["PYTHONPATH"] = os.pathsep.join((str(ROOT), str(ROOT / "src")))

    def request(self, *, resume: bool = False) -> ProvisionRequest:
        return ProvisionRequest(
            str(self.layout.base_path), parse_matrix_client_id(self.client_id),
            self.settings, self.server.room_id, resume,
        )

    async def backend(self, *, resume: bool = False) -> MatrixIdentityReport:
        with patch.dict("os.environ", self.environment, clear=True):
            return await provision_request(self.request(resume=resume))

    async def invoke_backend(self, *, resume: bool = False, gated: bool = False) -> CliResult:
        path = self.root / f"provision-{uuid4().hex}.json"
        path.write_bytes(PROVISION_REQUEST.dump_json(self.request(resume=resume)))
        path.chmod(0o600)
        module = ("tests.application.matrix_operator_local_gate" if gated
                  else "tests.infrastructure.matrix_provision_harness")
        async with python_child(
            ("-m", module, str(path)), cwd=self.root, environment=self.environment,
            limits=ChildLimits(deadline_seconds=15, shutdown_seconds=5),
        ) as child:
            code = await child.wait()
            result = CliResult(code, child.stdout_path.read_text(), child.stderr_path.read_text())
            self.assertFalse(child.forced_kill or child.deadline_expired)
            self.assertEqual(child.signals_sent, 0)
        for private in (self.connection.pickle_key, self.connection.access_token,
                        self.server.url, str(self.path), "Traceback"):
            self.assertNotIn(private, result.stdout + result.stderr)
        self.assertFalse((self.root / "inbox.db").exists())
        return result
