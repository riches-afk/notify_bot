import anyio
import pytest

from relay_engine.infrastructure.llm_service import open_llm_service
from tests.infrastructure.llm_debug_fixture import debug_records, diagnostic_text
from tests.infrastructure.llm_fixture import (
    Gate,
    Response,
    choice,
    completion,
    entered,
    llm_server,
    node,
    resolved,
    trust_loopback,
)


def test_correlates_overlapping_calls_when_second_response_finishes_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given two concurrent native calls with deliberately reversed response completion.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        gate = Gate()
        server.enqueue(Response(completion(choices=choice(message={
            "role": "assistant", "content": "first-output",
        })), gate=gate))
        server.enqueue(Response(completion(choices=choice(message={
            "role": "assistant", "content": "second-output",
        }))))
        replies: dict[str, str] = {}

        async def exercise() -> None:
            second_finished = anyio.Event()
            async with open_llm_service(resolved({"primary": node(server)}, debug=True)) as svc:
                async def call(prompt: str) -> None:
                    replies[prompt] = (await svc.complete(prompt)).text
                    if prompt == "second-prompt":
                        second_finished.set()

                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(call, "first-prompt")
                    try:
                        await entered(gate)
                        tasks.start_soon(call, "second-prompt")
                        with anyio.fail_after(3):
                            await second_finished.wait()
                    finally:
                        gate.release.set()

        # When the second invocation completes while the first is still on the wire.
        anyio.run(exercise)

        # Then each request, response and terminal result belongs to its own invocation.
        assert replies == {"first-prompt": "first-output", "second-prompt": "second-output"}
        records = debug_records(capsys.readouterr().err)
        ids = {record.call_id for record in records}
        assert len(ids) == 2
        pairs = set()
        for call_id in ids:
            owned = tuple(record for record in records if record.call_id == call_id)
            texts = diagnostic_text(owned)
            pairs.add(tuple(text for text in ("first-prompt", "first-output", "second-prompt",
                                             "second-output") if text in texts))
            assert [record.outcome for record in owned if record.stage == "result"] == ["succeeded"]
        assert pairs == {("first-prompt", "first-output"), ("second-prompt", "second-output")}
        assert all(client.is_closed for client in clients)


def test_reports_cancellation_without_inventing_response_when_request_is_interrupted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a request accepted by the loopback origin before response headers arrive.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        gate = Gate()
        server.enqueue(Response(completion(), gate=gate))

        async def exercise() -> None:
            scopes: list[anyio.CancelScope] = []
            finished = anyio.Event()
            async with open_llm_service(resolved({"primary": node(server)}, debug=True)) as svc:
                async def call() -> None:
                    with anyio.CancelScope() as scope:
                        scopes.append(scope)
                        try:
                            with pytest.raises(anyio.get_cancelled_exc_class()):
                                await svc.complete("cancelled-prompt")
                        finally:
                            finished.set()

                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(call)
                    try:
                        await entered(gate)
                        scopes[0].cancel()
                        with anyio.fail_after(3):
                            await finished.wait()
                    finally:
                        gate.release.set()

        # When caller cancellation propagates through the actual native HTTP operation.
        anyio.run(exercise)

        # Then diagnostics retain the request and cancelled outcome without a fabricated reply.
        assert len(server.records) == 1 and all(client.is_closed for client in clients)
        records = debug_records(capsys.readouterr().err)
        assert [record.attempt_no for record in records if record.stage == "request"] == [1]
        assert [record for record in records if record.stage == "response"] == []
        assert [(record.outcome, record.error_code) for record in records
                if record.stage == "result"] == [("cancelled", None)]
        assert len({record.call_id for record in records}) == 1
