import json
from typing import Final

from pydantic import JsonValue
from vodozemac import Account

ALGORITHMS: Final = ["m.olm.v1.curve25519-aes-sha2", "m.megolm.v1.aes-sha2"]
USER: Final = "@peer:fixture.invalid"
DEVICE: Final = "PEER"


class SignedDevice:
    """Real native keys with a mutable wire body for signature-tampering tests."""

    def __init__(self, user_id: str = USER, device_id: str = DEVICE) -> None:
        self.user_id = user_id
        self.device_id = device_id
        self.account = Account()
        self.keys: dict[str, JsonValue] = {
            f"ed25519:{device_id}": self.account.ed25519_key.to_base64(),
            f"curve25519:{device_id}": self.account.curve25519_key.to_base64(),
        }
        self.payload: dict[str, JsonValue] = {
            "user_id": user_id, "device_id": device_id,
            "algorithms": list(ALGORITHMS), "keys": self.keys,
            "org.example.signed": {"z": [True, None, 7], "a": "\u96ea"},
        }
        self.resign()

    def resign(self, signer: Account | None = None) -> None:
        signed = {key: value for key, value in self.payload.items()
                  if key not in {"signatures", "unsigned"}}
        canonical = json.dumps(signed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        account = self.account if signer is None else signer
        signature = account.sign(canonical.encode()).to_base64()
        self.payload["signatures"] = {self.user_id: {f"ed25519:{self.device_id}": signature}}


def query_response(*devices: SignedDevice) -> dict[str, JsonValue]:
    users: dict[str, JsonValue] = {}
    for device in devices:
        entries = users.setdefault(device.user_id, {})
        assert isinstance(entries, dict)
        entries[device.device_id] = device.payload
    return {"device_keys": users, "failures": {}}
