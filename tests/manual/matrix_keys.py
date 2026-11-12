from aiohttp import web

from tests.manual.matrix_state import MatrixIdentity, MatrixState
from tests.manual.matrix_wire import KeyClaim, KeyQuery, KeyUpload, matrix_error


class MatrixKeys:
    def __init__(self, state: MatrixState) -> None:
        self.state = state

    async def upload(self, request: web.Request, identity: MatrixIdentity) -> web.Response:
        payload = KeyUpload.model_validate_json(await request.read())
        pair = (identity.user_id, identity.device_id)
        keys = self.state.one_time_keys.get(pair, {})
        if len(keys.keys() | payload.one_time_keys.keys()) > 100:
            return matrix_error(507, "M_RESOURCE_LIMIT_EXCEEDED")
        if payload.device_keys is not None:
            if (payload.device_keys.user_id, payload.device_keys.device_id) != pair:
                return matrix_error(403, "M_FORBIDDEN")
            self.state.device_keys[pair] = payload.device_keys
        self.state.one_time_keys[pair] = keys | payload.one_time_keys
        return web.json_response({"one_time_key_counts": {
            "signed_curve25519": len(self.state.one_time_keys[pair]),
        }})

    async def query(self, request: web.Request) -> web.Response:
        payload = KeyQuery.model_validate_json(await request.read())
        return web.json_response({"device_keys": {
            user_id: {
                device_id: keys.model_dump()
                for (user, device_id), keys in self.state.device_keys.items()
                if user == user_id and (not devices or device_id in devices)
                and (user, device_id) not in self.state.hidden_devices
            } for user_id, devices in payload.device_keys.items()
        }, "failures": {}})

    async def claim(self, request: web.Request) -> web.Response:
        payload = KeyClaim.model_validate_json(await request.read())
        result: dict[str, dict[str, dict[str, dict[str, str | dict[str, dict[str, str]]]]]] = {}
        for user_id, devices in payload.one_time_keys.items():
            result[user_id] = {}
            for device_id in devices:
                keys = self.state.one_time_keys.get((user_id, device_id), {})
                if keys:
                    key_id = next(iter(keys))
                    key = keys.pop(key_id)
                    result[user_id][device_id] = {key_id: {
                        "key": key.key, "signatures": key.signatures,
                    }}
        return web.json_response({"one_time_keys": result, "failures": {}})
