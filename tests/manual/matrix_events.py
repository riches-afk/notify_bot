import re

from aiohttp import web
from pydantic import JsonValue

from tests.manual.matrix_state import MatrixIdentity, MatrixState, QueuedEvent
from tests.manual.matrix_wire import MegolmContent, ToDeviceSend, WireEvent, matrix_error


class MatrixEvents:
    def __init__(self, state: MatrixState) -> None:
        self.state = state

    def sync(self, request: web.Request, identity: MatrixIdentity) -> web.Response:
        since = int(request.query.get("since", "0"))
        pair = (identity.user_id, identity.device_id)
        self.state.to_device[:] = [item for item in self.state.to_device
                                   if item.recipient != pair or item.sequence > since]
        to_device = [item.event.json_value() for item in self.state.to_device
                     if item.recipient == pair and item.sequence > since]
        timeline: list[JsonValue] = [item.event.json_value() for item in self.state.timeline
                                    if item.sequence > since]
        joined: dict[str, JsonValue] = {}
        if self.state.members.get(identity.user_id) == "join":
            joined[self.state.room_id] = {
                "state": {"events": [event.json_value() for event in self.state.state_events()]},
                "timeline": {"events": timeline, "limited": False},
            }
        return web.json_response({
            "next_batch": str(self.state.advance()), "rooms": {"join": joined},
            "to_device": {"events": to_device},
            "device_lists": {"changed": list(self.state.members), "left": []},
            "device_one_time_keys_count": {
                "signed_curve25519": len(self.state.one_time_keys.get(pair, {})),
            },
        })

    def joined_members(self) -> web.Response:
        return web.json_response({"joined": {
            user: {"display_name": None, "avatar_url": None}
            for user, membership in self.state.members.items() if membership == "join"
        }})

    def encryption(self) -> web.Response:
        if not self.state.encrypted:
            return matrix_error(404, "M_NOT_FOUND")
        return web.json_response({"algorithm": self.state.encryption_algorithm})

    async def to_device(self, request: web.Request, identity: MatrixIdentity) -> web.Response:
        payload = ToDeviceSend.model_validate_json(await request.read())
        transaction = request.match_info["transaction"]
        self._transaction(transaction)
        key = (identity.user_id, identity.device_id, request.path.rsplit("/", 1)[0], transaction)
        if key in self.state.transactions:
            return web.json_response({})
        events = [
            (user_id, device_id, content)
            for user_id, devices in payload.messages.items()
            for device_id, content in devices.items()
        ]
        if len(self.state.to_device) + len(events) > self.state.limit or self._full():
            return self._capacity()
        known = {(item.user_id, item.device_id) for item in self.state.identities.values()}
        if any((user, device) not in known for user, device, _ in events):
            return matrix_error(404, "M_NOT_FOUND")
        for user_id, device_id, content in events:
            self.state.to_device.append(QueuedEvent(
                self.state.advance(), WireEvent(
                    type="m.room.encrypted", sender=identity.user_id, content=content.model_dump(),
                ), (user_id, device_id),
            ))
        self.state.transactions[key] = ""
        return web.json_response({})

    async def room_send(self, request: web.Request, identity: MatrixIdentity) -> web.Response:
        transaction = request.match_info["transaction"]
        self._transaction(transaction)
        key = (identity.user_id, identity.device_id, request.path.rsplit("/", 1)[0], transaction)
        if key in self.state.transactions:
            return web.json_response({"event_id": self.state.transactions[key]})
        payload = MegolmContent.model_validate_json(await request.read())
        if len(self.state.timeline) >= self.state.limit or self._full():
            return self._capacity()
        sequence = self.state.advance()
        event_id = f"$fixture-{sequence}"
        self.state.timeline.append(QueuedEvent(sequence, WireEvent(
            type="m.room.encrypted", sender=identity.user_id, event_id=event_id,
            origin_server_ts=sequence, content=payload.model_dump(),
        )))
        self.state.transactions[key] = event_id
        return web.json_response({"event_id": event_id})

    def _full(self) -> bool:
        return len(self.state.transactions) >= self.state.limit * 2

    @staticmethod
    def _transaction(value: str) -> None:
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value) is None:
            raise web.HTTPBadRequest(text='{"errcode":"M_BAD_JSON"}',
                                     content_type="application/json")

    @staticmethod
    def _capacity() -> web.Response:
        return matrix_error(507, "M_RESOURCE_LIMIT_EXCEEDED")
