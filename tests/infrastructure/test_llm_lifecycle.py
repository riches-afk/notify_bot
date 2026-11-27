import asyncio

import pytest

from relay_engine.domain.llm import LlmError, LlmReply
from relay_engine.infrastructure.llm_service import _NativeLlmService, open_llm_service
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


def test_recovers_permit_when_caller_cancels_and_drains_native_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given one permit occupied by a real SDK request blocked at the TLS origin.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        gate = Gate()
        server.enqueue(Response(completion(), gate=gate))
        server.enqueue(Response(completion()))

        async def exercise() -> None:
            observed: list[asyncio.CancelledError] = []
            config = resolved({"primary": node(server, max_concurrency=1, max_retries=1)})
            async with open_llm_service(config) as service:
                async def call() -> LlmReply:
                    try:
                        return await service.complete("cancelled-prompt")
                    except asyncio.CancelledError as cancellation:
                        observed.append(cancellation)
                        raise

                active = asyncio.create_task(call())
                try:
                    await entered(gate)
                    active.cancel("caller-cancellation")
                    with pytest.raises(asyncio.CancelledError) as raised:
                        await active
                    assert raised.value is observed[0]
                    assert raised.value.args == ("caller-cancellation",)
                    await asyncio.gather(active, return_exceptions=True)
                    reply = await asyncio.wait_for(service.complete("recovered-prompt"), 3)
                    assert reply.text == "reply-canary"
                finally:
                    gate.release.set()
                    active.cancel()
                    await asyncio.gather(active, return_exceptions=True)

        # When the caller cancels, awaits/gathers, then reuses the node before context exit.
        asyncio.run(exercise())

        # Then cancellation is unchanged, no native retry occurs, and the permit is reusable.
        assert len(server.records) == 2
        assert [record.body["messages"] for record in server.records
                if isinstance(record.body, dict)] == [
            [{"role": "user", "content": "cancelled-prompt"}],
            [{"role": "user", "content": "recovered-prompt"}],
        ]
        assert len(clients) == 1 and clients[0].is_closed


def test_rejects_call_when_owner_context_has_exited(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a service retained after its owning context has closed.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                pass
            with pytest.raises(LlmError) as raised:
                await service.complete("late-prompt")
            return raised.value

        # When calling the retained protocol after exit.
        error = asyncio.run(exercise())

        # Then admission fails safely without reaching the closed native client.
        assert error.code == "service_closed" and error.__context__ is None
        assert len(clients) == 1 and clients[0].is_closed and server.records == []


def test_rechecks_closed_when_queued_call_acquires_permit_after_owner_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a test-held project semaphore and a queued call that has never been admitted.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)

        async def exercise() -> LlmError:
            queued: asyncio.Task[LlmReply] | None = None
            try:
                config = resolved({"primary": node(server, max_concurrency=1)})
                async with open_llm_service(config) as service:
                    assert isinstance(service, _NativeLlmService)
                    semaphore = service.nodes["primary"].semaphore
                    await semaphore.acquire()
                    attempted = asyncio.Event()

                    async def call() -> LlmReply:
                        attempted.set()
                        return await service.complete("queued-prompt")

                    queued = asyncio.create_task(call())
                    await asyncio.wait_for(attempted.wait(), 3)
                    assert not queued.done()
                semaphore.release()
                with pytest.raises(LlmError) as raised:
                    await queued
                return raised.value
            finally:
                if queued is not None:
                    queued.cancel()
                    await asyncio.gather(queued, return_exceptions=True)

        # When the owner closes before a queued caller acquires a permit.
        error = asyncio.run(exercise())

        # Then the post-queue closed check prevents any SDK request.
        assert error.code == "service_closed" and error.__context__ is None
        assert server.records == [] and len(clients) == 1 and clients[0].is_closed
