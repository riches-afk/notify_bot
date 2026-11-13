import asyncio
import errno
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from tests.application.blocking_fixture import turn
from tests.manual.socks5_proxy import SocksConnect, SocksProxy, socks5_proxy
from tests.unit.test_socks5_proxy_fixture import greeting, request, wire


@dataclass(frozen=True, slots=True)
class CloseGate:
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    completions: list[Callable[[], None]] = field(default_factory=list)

    def release(self) -> None:
        for complete in self.completions:
            complete()
        self.completions.clear()


@contextmanager
def held_close(proxy: SocksProxy) -> Iterator[CloseGate]:
    gate = CloseGate()
    original = asyncio.StreamReaderProtocol.connection_lost

    def connection_lost(protocol: asyncio.StreamReaderProtocol, error: Exception | None) -> None:
        if any(writer.transport.get_protocol() is protocol for writer in proxy._writers):
            gate.completions.append(partial(original, protocol, error))
            gate.entered.set()
        else:
            original(protocol, error)

    with patch.object(asyncio.StreamReaderProtocol, "connection_lost", connection_lost):
        try:
            yield gate
        finally:
            gate.release()


class SocksProxyTeardownTests(IsolatedAsyncioTestCase):
    async def test_counts_io_failure_when_half_close_raises_enotconn(self) -> None:
        """Given a real tunnel; When half-close loses its socket; Then drain without aborting."""
        async with asyncio.TaskGroup() as tasks:
            async def origin(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    await reader.read()
                finally:
                    writer.close()
                    await writer.wait_closed()

            async with await asyncio.start_server(
                lambda reader, writer: tasks.create_task(origin(reader, writer)), "127.0.0.1", 0,
            ) as server, socks5_proxy() as proxy:
                original = asyncio.StreamWriter.write_eof

                def write_eof(writer: asyncio.StreamWriter) -> None:
                    if writer in proxy._writers:
                        raise OSError(errno.ENOTCONN, "synthetic disconnected socket")
                    original(writer)

                async with wire(proxy) as (reader, writer):
                    await greeting(reader, writer)
                    target = SocksConnect("127.0.0.1", server.sockets[0].getsockname()[1], 1)
                    self.assertEqual((await request(reader, writer, target))[1], 0)
                    with patch.object(asyncio.StreamWriter, "write_eof", write_eof):
                        writer.write_eof()
                        self.assertEqual(await reader.read(), b"")
            self.assertGreater(proxy.io_failures, 0)
            self.assertTrue(proxy.closed)

    async def test_drains_protocol_when_teardown_cancels_pending_wait_closed(self) -> None:
        """Given a pending protocol close; When exiting the fixture; Then its waiter survives."""
        ready: asyncio.Future[SocksProxy] = asyncio.get_running_loop().create_future()
        exit_body = asyncio.Event()

        async def owner() -> None:
            async with socks5_proxy(reject=True) as proxy:
                ready.set_result(proxy)
                await exit_body.wait()

        before = asyncio.all_tasks()
        pending = asyncio.create_task(owner())
        proxy: SocksProxy = await ready
        try:
            with held_close(proxy) as gate:
                async with wire(proxy) as (reader, writer):
                    await greeting(reader, writer)
                    await request(reader, writer, SocksConnect("127.0.0.1", 1, 1))
                    await gate.entered.wait()
                    exit_body.set()
                    await turn()
                    waiting = not pending.done() and not proxy.closed and bool(proxy._writers)
                    gate.release()
                    await pending
                    self.assertTrue(waiting, "fixture must retain ownership until protocol close")
            self.assertEqual(
                (proxy.closed, proxy.active_connections, proxy._writers), (True, 0, set()),
            )
        finally:
            exit_body.set()
            await asyncio.gather(pending, return_exceptions=True)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_cancellation_when_owned_close_is_repeatedly_cancelled(self) -> None:
        """Given a held close; When cancellation repeats; Then drain before raising the first."""
        ready: asyncio.Future[SocksProxy] = asyncio.get_running_loop().create_future()
        cancellations: list[asyncio.CancelledError] = []

        async def owner() -> None:
            async with socks5_proxy(reject=True) as proxy:
                ready.set_result(proxy)
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError as error:
                    cancellations.append(error)
                    raise

        before = asyncio.all_tasks()
        pending = asyncio.create_task(owner())
        proxy = await ready
        try:
            with held_close(proxy) as gate:
                async with wire(proxy) as (reader, writer):
                    await greeting(reader, writer)
                    await request(reader, writer, SocksConnect("127.0.0.1", 1, 1))
                    await gate.entered.wait()
                    connection = next(iter(proxy._tasks))
                    pending.cancel("first")
                    await turn()
                    for _ in range(2):
                        connection.cancel("connection drain")
                        pending.cancel("owner drain")
                        await turn()
                    waiting = not pending.done() and not proxy.closed and bool(proxy._writers)
                    gate.release()
                    with self.assertRaises(asyncio.CancelledError) as raised:
                        await pending
                    self.assertTrue(waiting, "cancellation must not bypass protocol close")
                    self.assertIs(raised.exception, cancellations[0])
            self.assertEqual((proxy.closed, proxy.active_connections), (True, 0))
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_body_error_when_owner_is_cancelled_during_close(self) -> None:
        """Given a caller failure; When drain is cancelled; Then raise that failure after close."""
        failure = LookupError("synthetic caller failure")
        ready: asyncio.Future[SocksProxy] = asyncio.get_running_loop().create_future()
        exit_body = asyncio.Event()

        async def owner() -> None:
            async with socks5_proxy(reject=True) as proxy:
                ready.set_result(proxy)
                await exit_body.wait()
                raise failure

        pending = asyncio.create_task(owner())
        proxy = await ready
        try:
            with held_close(proxy) as gate:
                async with wire(proxy) as (reader, writer):
                    await greeting(reader, writer)
                    await request(reader, writer, SocksConnect("127.0.0.1", 1, 1))
                    await gate.entered.wait()
                    exit_body.set()
                    await turn()
                    pending.cancel("during failure drain")
                    await turn()
                    gate.release()
                    with self.assertRaises(LookupError) as raised:
                        await pending
                    self.assertIs(raised.exception, failure)
            self.assertTrue(proxy.closed)
        finally:
            exit_body.set()
            await asyncio.gather(pending, return_exceptions=True)

    async def test_propagates_defect_when_half_close_raises_programming_error(self) -> None:
        """Given EOF; When write_eof has a programming defect; Then preserve the exact error."""
        failure = RuntimeError("synthetic half-close defect")
        reader = asyncio.StreamReader()
        reader.feed_eof()
        async with socks5_proxy() as proxy, wire(proxy) as (_, writer):
            with patch.object(writer, "write_eof", side_effect=failure), self.assertRaises(
                RuntimeError,
            ) as raised:
                await proxy._pump(reader, writer)
            self.assertIs(raised.exception, failure)
            self.assertEqual(proxy.io_failures, 0)
