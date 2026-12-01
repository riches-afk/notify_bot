import asyncio
from io import StringIO
from typing import Unpack

import pytest
from anyio import CancelScope
from openai.resources.chat.completions import AsyncCompletions
from openai.types.chat import ChatCompletion
from openai.types.chat.completion_create_params import CompletionCreateParamsNonStreaming

from relay_engine.infrastructure.json_logging import open_json_logger
from relay_engine.infrastructure.llm_service import open_llm_service
from tests.infrastructure.llm_debug_fixture import debug_records
from tests.infrastructure.llm_fixture import (
    Gate,
    Response,
    completion,
    entered,
    llm_server,
    node,
    resolved,
    trust_loopback,
)


class GatedStream(StringIO):
    def __init__(self, gate: Gate) -> None:
        super().__init__()
        self.gate = gate

    def write(self, value: str) -> int:
        if not self.gate.entered.is_set():
            self.gate.entered.set()
            assert self.gate.release.wait(3), "diagnostic sink was not released"
        return super().write(value)


@pytest.mark.parametrize("scoped", [False, True], ids=["native-repeated", "level-scope"])
def test_drains_full_records_when_native_or_level_cancellation_interrupts_a_call(
    monkeypatch: pytest.MonkeyPatch, scoped: bool,
) -> None:
    # Given a real request awaiting response and the actual JSON writer blocked in its executor.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        wire_gate, log_gate = Gate(), Gate()
        server.enqueue(Response(completion(), gate=wire_gate))
        stream = GatedStream(log_gate)
        cancellations: list[asyncio.CancelledError] = []
        create = AsyncCompletions.create

        async def observed_create(
            resource: AsyncCompletions, **parameters: Unpack[CompletionCreateParamsNonStreaming],
        ) -> ChatCompletion:
            try:
                return await create(resource, **parameters)
            except asyncio.CancelledError as error:
                cancellations.append(error)
                raise

        monkeypatch.setattr(AsyncCompletions, "create", observed_create)

        async def exercise() -> None:
            async with (open_json_logger("ERROR", stream=stream) as writer,
                        open_llm_service(resolved({"primary": node(server)}, debug=True),
                                         debug_sink=writer) as svc):
                scopes: list[CancelScope] = []
                outward: list[asyncio.CancelledError] = []

                async def scoped_call() -> None:
                    with CancelScope() as scope:
                        scopes.append(scope)
                        with pytest.raises(asyncio.CancelledError) as raised:
                            await svc.complete("cancelled-prompt")
                        outward.append(raised.value)

                active = asyncio.create_task(scoped_call() if scoped
                                             else svc.complete("cancelled-prompt"))
                try:
                    await entered(wire_gate)
                    if scoped:
                        scopes[0].cancel()
                    else:
                        active.cancel("native-first")
                    await entered(log_gate)
                    for message in ("later-second", "later-third"):
                        if not scoped:
                            active.cancel(message)
                        delivered = asyncio.Event()
                        asyncio.get_running_loop().call_soon(delivered.set)
                        await delivered.wait()
                        assert not active.done()
                        if scoped:
                            assert active.cancelling() == 1
                    assert all(not client.is_closed for client in clients)
                    log_gate.release.set()
                    # When cancellation recurs during physical log drain.
                    if scoped:
                        await active
                    else:
                        with pytest.raises(asyncio.CancelledError) as raised:
                            await active
                        outward.append(raised.value)
                    # Then the original SDK cancellation wins after every record is written.
                    assert outward[0] is cancellations[0]
                    if not scoped:
                        assert outward[0].args == ("native-first",)
                finally:
                    wire_gate.release.set()
                    log_gate.release.set()
                    await asyncio.gather(active, return_exceptions=True)

        asyncio.run(exercise())
        records = debug_records(stream.getvalue())
        assert [record.stage for record in records] == ["call", "request", "result"]
        assert records[-1].outcome == "cancelled"
        assert all(client.is_closed for client in clients)
