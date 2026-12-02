import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Final

import anyio
from pydantic import TypeAdapter

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_operations import MatrixIdentityReport
from relay_engine.domain.matrix_storage import MatrixClientId, MatrixStorageLayout
from relay_engine.infrastructure.matrix_operator_provision import provision_matrix_identity
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings
from relay_engine.infrastructure.matrix_storage import open_matrix_root


@dataclass(frozen=True, slots=True)
class ProvisionRequest:
    root_path: str
    client_id: MatrixClientId
    settings: MatrixOperatorSettings = field(repr=False)
    room_id: str
    resume: bool = False


PROVISION_REQUEST: Final = TypeAdapter(ProvisionRequest)


async def provision_request(request: ProvisionRequest) -> MatrixIdentityReport:
    with open_matrix_root(MatrixStorageLayout(Path(request.root_path))) as root:
        root.require_active(request.client_id)
        return await provision_matrix_identity(
            request.settings, request.room_id, resume=request.resume,
        )


def main() -> None:
    request = PROVISION_REQUEST.validate_json(Path(sys.argv[1]).read_bytes(), strict=True)
    try:
        report = anyio.run(provision_request, request)
    except MatrixSessionError as error:
        print(json.dumps({"result": "failed", "category": error.category}))
        raise SystemExit(1) from None
    print(json.dumps(asdict(report)))


if __name__ == "__main__":
    main()
