from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

from aiohttp import web

from tests.manual.matrix_server import MatrixServer
from tests.manual.matrix_state import MatrixIdentity, RequestKind


class MatrixTrace:
    def __init__(self) -> None:
        self.counts: Counter[RequestKind] = Counter()
        self.rooms: list[str] = []
        self.shares: list[str] = []
        self.lose_next_ack = False
        self.lost_acks = 0


@contextmanager
def matrix_trace(server: MatrixServer) -> Iterator[MatrixTrace]:
    trace = MatrixTrace()
    original_kind = server._kind
    original_room = server.events.room_send

    def kind(request: web.Request) -> RequestKind:
        selected = original_kind(request)
        trace.counts[selected] += 1
        if selected == "room_send":
            assert len(trace.rooms) < 16, "room_trace_capacity"
            trace.rooms.append(request.match_info["transaction"])
        if selected == "to_device":
            assert len(trace.shares) < 16, "share_trace_capacity"
            trace.shares.append(request.match_info["transaction"])
        return selected

    async def room(request: web.Request, identity: MatrixIdentity) -> web.Response:
        response = await original_room(request, identity)
        if trace.lose_next_ack:
            assert response.status == 200, "ack_loss_requires_acceptance"
            trace.lose_next_ack = False
            trace.lost_acks += 1
            transport = request.transport
            assert transport is not None
            transport.abort()
        return response

    with patch.object(server, "_kind", kind), patch.object(server.events, "room_send", room):
        yield trace
