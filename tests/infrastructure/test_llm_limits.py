import asyncio

import pytest

from relay_engine.domain.llm import LlmError, LlmReply
from relay_engine.infrastructure.llm_service import open_llm_service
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


@pytest.mark.parametrize(("total", "phase", "code"), [
    (0.15, 3, "total_timeout"), (3, 0.15, "request_timeout"),
])
def test_distinguishes_timeout_when_total_or_native_phase_budget_expires(
    monkeypatch: pytest.MonkeyPatch, total: float, phase: float, code: str,
) -> None:
    # Given a server that withholds its response until after the caller has timed out.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        gate = Gate()
        server.enqueue(Response(completion(), gate=gate))

        async def exercise() -> LlmError:
            configured = node(server, timeout_seconds=total, request_timeout_seconds=phase)
            async with open_llm_service(resolved({"primary": configured})) as service:
                with pytest.raises(LlmError) as raised:
                    await service.complete("prompt")
                return raised.value

        # When one of the independent budgets expires during actual SDK I/O.
        error = asyncio.run(exercise())

        # Then only the owned logical deadline maps to total_timeout.
        assert error.code == code and len(server.records) == 1
        assert error.__context__ is None


def test_includes_retry_backoff_when_total_budget_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a retryable response whose native Retry-After exceeds the logical budget.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(b"{}", 500, (("retry-after", "2"),)))
        server.enqueue(Response(completion()))

        async def exercise() -> LlmError:
            configured = node(server, timeout_seconds=0.2, max_retries=2)
            async with open_llm_service(resolved({"primary": configured})) as service:
                with pytest.raises(LlmError) as raised:
                    await service.complete("prompt")
                return raised.value

        # When the outer deadline expires inside the SDK's own retry wait.
        error = asyncio.run(exercise())

        # Then the wrapper cancels the logical call without starting a second attempt.
        assert error.code == "total_timeout" and len(server.records) == 1


def test_includes_queue_wait_when_another_call_holds_the_only_permit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given queued work loses budget while the first call performs a native retry.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        gate = Gate()
        server.enqueue(Response(b"{}", 500, (("retry-after-ms", "150"),), gate))
        server.enqueue(Response(completion()))
        server.enqueue(Response(b"{}", 500, (("retry-after-ms", "200"),)))
        server.enqueue(Response(completion()))

        async def exercise() -> LlmError:
            configured = node(server, timeout_seconds=0.3, max_retries=2, max_concurrency=1)
            async with open_llm_service(resolved({"primary": configured})) as service:
                async def call(text: str) -> LlmError:
                    with pytest.raises(LlmError) as raised:
                        await service.complete(text)
                    return raised.value

                first = asyncio.create_task(service.complete("first"))
                try:
                    await entered(gate)
                    queued = asyncio.create_task(call("queued"))
                    gate.release.set()
                    await first
                    return await queued
                finally:
                    gate.release.set()
                    await asyncio.gather(first, return_exceptions=True)

        # When the second call spends its budget waiting behind the full SDK invocation.
        queued = asyncio.run(exercise())

        # Then the second native retry cannot spend a fresh total budget after queueing.
        assert queued.code == "total_timeout"
        assert len(server.records) == 3


def test_holds_permit_across_retries_when_another_node_can_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given primary blocks on a retry and alternate has an independent semaphore.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        retry_gate, first_gate = Gate(), Gate()
        server.enqueue(Response(b"{}", 500, (("retry-after-ms", "100"),), first_gate))
        server.enqueue(Response(completion(), gate=retry_gate))
        server.enqueue(Response(completion()))
        server.enqueue(Response(completion()))

        async def exercise() -> None:
            config = resolved({
                "primary": node(server, max_concurrency=1, max_retries=1),
                "alternate": node(server, max_concurrency=1),
            })
            async with open_llm_service(config) as service:
                first = asyncio.create_task(service.complete("first"))
                queued: asyncio.Task[LlmReply] | None = None
                try:
                    await entered(first_gate)
                    queued = asyncio.create_task(service.complete("queued"))
                    first_gate.release.set()
                    await entered(retry_gate)
                    alternate = await service.complete("independent", node="alternate")
                    assert alternate.node == "alternate" and not queued.done()
                    retry_gate.release.set()
                    await first
                    await queued
                finally:
                    first_gate.release.set()
                    retry_gate.release.set()
                    await asyncio.gather(first, *([queued] if queued is not None else []),
                                         return_exceptions=True)

        # When retry, queued, and independent work overlap in a real native client.
        asyncio.run(exercise())

        # Then the queued request follows the retry while the other node completes first.
        bodies = [record.body for record in server.records]
        assert all(isinstance(body, dict) for body in bodies)
        assert [body["messages"] for body in bodies if isinstance(body, dict)] == [
            [{"role": "user", "content": "first"}], [{"role": "user", "content": "first"}],
            [{"role": "user", "content": "independent"}], [{"role": "user", "content": "queued"}],
        ]
