import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from relay_engine.infrastructure.plugin_schemas import WebSocketOptions
from tests.manual.loopback_payloads import EventPlan
from tests.manual.workload_stages import StageGate
from tests.sources.ws_fixture import WssServer, wss_server


class WssProducer:
    def __init__(self, plan: EventPlan, stage_gate: StageGate | None = None) -> None:
        self.plan = plan
        self.stage_gate = stage_gate
        self.connections = 0
        self.sent = 0
        self.disconnects = 0
        self.completed = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()

    async def __call__(self, connection: ServerConnection) -> None:
        self.connections += 1
        try:
            for index in range(self.plan.total):
                if self.stage_gate is not None:
                    async with asyncio.TaskGroup() as tasks:
                        admitted = tasks.create_task(self.stage_gate.wait_before(index))
                        closed = tasks.create_task(connection.wait_closed())
                        done, pending = await asyncio.wait(
                            (admitted, closed), return_when=asyncio.FIRST_COMPLETED,
                        )
                        for waiting in pending:
                            waiting.cancel()
                    if closed in done or not admitted.result():
                        return
                await connection.send(self.plan.frame(index))
                self.sent += 1
                await asyncio.sleep(0)
            self.completed.set()
            async with asyncio.TaskGroup() as tasks:
                released = tasks.create_task(self.release.wait())
                closed = tasks.create_task(connection.wait_closed())
                _, pending = await asyncio.wait(
                    (released, closed), return_when=asyncio.FIRST_COMPLETED,
                )
                for waiting in pending:
                    waiting.cancel()
        except ConnectionClosed:
            self.disconnects += 1
        finally:
            self.finished.set()


@dataclass(frozen=True, slots=True)
class WssFeed:
    server: WssServer
    producer: WssProducer

    def options(self) -> WebSocketOptions:
        return WebSocketOptions(
            url=self.server.url, external_id_path="id", content_path="body", content_kind="json",
            connect_timeout_seconds=2,
        )


@asynccontextmanager
async def websocket_feed(
    plan: EventPlan, *, stage_gate: StageGate | None = None,
) -> AsyncIterator[WssFeed]:
    producer = WssProducer(plan, stage_gate)
    async with wss_server(producer) as server:
        try:
            yield WssFeed(server, producer)
        finally:
            if stage_gate is not None:
                stage_gate.close()
            producer.release.set()
