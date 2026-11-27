import asyncio
import traceback

import httpx2
import pytest
from openai import AsyncOpenAI

from relay_engine.domain.llm import LlmError
from relay_engine.infrastructure.llm_service import open_llm_service
from tests.infrastructure.llm_fixture import llm_server, node, resolved, trust_loopback


class FalsyCloseError(RuntimeError):
    def __bool__(self) -> bool:
        return False


@pytest.mark.parametrize("first", [RuntimeError("first-close"), FalsyCloseError("first-close")])
def test_preserves_first_close_failure_when_multiple_native_closers_fail(
    monkeypatch: pytest.MonkeyPatch, first: RuntimeError,
) -> None:
    # Given two real native owners that fail only after physically closing their HTTP clients.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        later = RuntimeError("later-close")
        failures = {"other-key-canary": first, "key-canary": later}
        native_close = AsyncOpenAI.close

        async def close(client: AsyncOpenAI) -> None:
            await native_close(client)
            raise failures[client.api_key]

        monkeypatch.setattr(AsyncOpenAI, "close", close)

        async def exercise() -> None:
            config = resolved({
                "primary": node(server), "alternate": node(server, api_key_env="OTHER_KEY"),
            })
            async with open_llm_service(config):
                pass

        # When both native callbacks raise during one owner exit.
        with pytest.raises(RuntimeError) as raised:
            asyncio.run(exercise())

        # Then all resources close and the first failure wins even when it is falsy.
        assert len(clients) == 2 and all(client.is_closed for client in clients)
        assert raised.value is first


@pytest.mark.parametrize("primary", [
    FalsyCloseError("body-failure"), asyncio.CancelledError("body-cancellation"),
    LlmError("permission_denied", 403),
])
def test_preserves_body_failure_when_native_close_also_fails(
    monkeypatch: pytest.MonkeyPatch, primary: BaseException,
) -> None:
    # Given a body failure and two failing physical close operations.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        native_close = AsyncOpenAI.close

        async def close(client: AsyncOpenAI) -> None:
            await native_close(client)
            raise RuntimeError("secondary-close-failure")

        monkeypatch.setattr(AsyncOpenAI, "close", close)

        async def exercise() -> None:
            async with open_llm_service(resolved({
                "primary": node(server), "alternate": node(server),
            })):
                raise primary

        # When exiting an already-failing body.
        with pytest.raises(type(primary)) as raised:
            asyncio.run(exercise())

        # Then the original primary identity wins after every resource physically closes.
        assert raised.value is primary
        assert raised.value.__context__ is None and raised.value.__cause__ is None
        assert "secondary-close-failure" not in "".join(traceback.format_exception(raised.value))
        assert len(clients) == 2 and all(client.is_closed for client in clients)


def test_closes_each_http_once_when_later_sdk_construction_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given two SDK-owned HTTP clients and a third that cannot transfer to its SDK.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        failure = RuntimeError("third-constructor-failure")
        native_close = httpx2.AsyncClient.aclose
        closed: list[httpx2.AsyncClient] = []
        created: list[AsyncOpenAI] = []

        async def close(client: httpx2.AsyncClient) -> None:
            await native_close(client)
            closed.append(client)

        def factory(
            *, api_key: str, base_url: str, max_retries: int,
            timeout: float, http_client: httpx2.AsyncClient,
        ) -> AsyncOpenAI:
            if len(created) == 2:
                raise failure
            client = AsyncOpenAI(
                api_key=api_key, base_url=base_url, max_retries=max_retries,
                timeout=timeout, http_client=http_client,
            )
            created.append(client)
            return client

        monkeypatch.setattr(httpx2.AsyncClient, "aclose", close)
        monkeypatch.setattr("relay_engine.infrastructure.llm_service.AsyncOpenAI", factory)

        async def exercise() -> None:
            async with open_llm_service(resolved({
                "primary": node(server), "second": node(server), "third": node(server),
            })):
                pytest.fail("construction must fail before entry")

        # When construction fails partway through the configured nodes.
        with pytest.raises(RuntimeError) as raised:
            asyncio.run(exercise())

        # Then earlier SDK ownership and the untransferred HTTP handle are each closed once.
        assert raised.value is failure
        assert len(created) == 2 and len(clients) == 3
        assert closed == list(reversed(clients))
        assert all(client.is_closed for client in clients)


def test_preserves_first_close_failure_when_later_close_receives_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a failed native close followed by another resource still waiting to close.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        first = FalsyCloseError("first-close")
        native_close = AsyncOpenAI.close

        async def exercise() -> None:
            entered, release = asyncio.Event(), asyncio.Event()

            async def close(client: AsyncOpenAI) -> None:
                if client.api_key == "key-canary":
                    entered.set()
                    await release.wait()
                await native_close(client)
                if client.api_key == "other-key-canary":
                    raise first

            monkeypatch.setattr(AsyncOpenAI, "close", close)

            async def own() -> None:
                async with open_llm_service(resolved({
                    "primary": node(server), "alternate": node(server, api_key_env="OTHER_KEY"),
                })):
                    pass

            owner = asyncio.create_task(own())
            try:
                await asyncio.wait_for(entered.wait(), 3)
                # When cancellation arrives after the first failure was already observed.
                owner.cancel("later-cancellation")
                release.set()
                with pytest.raises(FalsyCloseError) as raised:
                    await owner
                # Then the first failure retains identity after every close is drained.
                assert raised.value is first
                assert asyncio.all_tasks() == {asyncio.current_task()}
            finally:
                release.set()
                await asyncio.gather(owner, return_exceptions=True)

        asyncio.run(exercise())
        assert len(clients) == 2 and all(client.is_closed for client in clients)


@pytest.mark.parametrize("primary", [None, FalsyCloseError("body"),
                                     asyncio.CancelledError("body-cancellation")])
def test_drains_native_close_when_owner_receives_repeated_cancellation(
    monkeypatch: pytest.MonkeyPatch, primary: BaseException | None,
) -> None:
    # Given two real native close operations gated before physical completion.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        native_close = AsyncOpenAI.close

        async def exercise() -> None:
            entered: asyncio.Queue[AsyncOpenAI] = asyncio.Queue()
            release = asyncio.Event()
            outward: list[asyncio.CancelledError] = []

            async def close(client: AsyncOpenAI) -> None:
                entered.put_nowait(client)
                await release.wait()
                release.clear()
                await native_close(client)
                raise RuntimeError("secondary-close-failure")

            monkeypatch.setattr(AsyncOpenAI, "close", close)

            async def own() -> None:
                try:
                    async with open_llm_service(resolved({
                        "primary": node(server), "alternate": node(server),
                    })):
                        if primary is not None:
                            raise primary
                except asyncio.CancelledError as error:
                    outward.append(error)
                    raise

            owner = asyncio.create_task(own())
            try:
                await asyncio.wait_for(entered.get(), 3)
                for message in ("first-cancellation", "second-cancellation"):
                    owner.cancel(message)
                    delivered = asyncio.Event()
                    asyncio.get_running_loop().call_soon(delivered.set)
                    await delivered.wait()
                    assert not owner.done()
                release.set()
                await asyncio.wait_for(entered.get(), 3)
                assert not owner.done() and sum(client.is_closed for client in clients) == 1
                owner.cancel("third-cancellation")
                release.set()
                if primary is not None:
                    with pytest.raises(type(primary)) as raised:
                        await owner
                    assert raised.value is primary
                else:
                    with pytest.raises(asyncio.CancelledError) as cancelled:
                        await owner
                    assert cancelled.value is outward[0]
                    assert cancelled.value.args == ("first-cancellation",)
                assert asyncio.all_tasks() == {asyncio.current_task()}
            finally:
                release.set()
                await asyncio.gather(owner, return_exceptions=True)

        # When repeated task.cancel requests arrive while physical close is blocked.
        asyncio.run(exercise())

        # Then every close finishes before exit, preserving the first primary or cancellation.
        assert len(clients) == 2 and all(client.is_closed for client in clients)
