from typing import Final

from pydantic import JsonValue

from tests.infrastructure.test_matrix_onboarding_transport_sas import SCOPE

CONTROL_CONTENTS: Final[dict[str, dict[str, JsonValue]]] = {
    "m.key.verification.request": {
        "from_device": "NEW", "transaction_id": SCOPE.transaction_id,
        "methods": ["m.sas.v1", "m.qr_code.show.v1", "org.example.future"],
        "timestamp": 1_794_700_800_000,
    },
    "m.key.verification.ready": {
        "from_device": "NEW", "transaction_id": SCOPE.transaction_id,
        "methods": ["m.sas.v1", "m.qr_code.scan.v1", "org.example.future"],
    },
    "m.key.verification.done": {"transaction_id": SCOPE.transaction_id},
}
