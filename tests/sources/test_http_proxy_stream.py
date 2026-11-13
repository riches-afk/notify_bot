import asyncio
import ssl

import httpcore
import pytest

from relay_engine.sources.http_proxy_stream import AsyncioProxyStream
from tests.sources.http_proxy_test_support import ControlledWriter, FalsyFatal, checkpoint


def test_bounds_reads_and_reports_idle_data_when_prefetch_finishes() -> None:
    async def scenario() -> None:
        # Given a public reader with one bounded read owned after TLS.
        reader = asyncio.StreamReader()
        writer = ControlledWriter(reader)
        stream = AsyncioProxyStream(reader, writer, asyncio.get_running_loop().time() + 1)
        await stream.start_tls(ssl.create_default_context(), "target.invalid", 1)
        before = asyncio.all_tasks()
        try:
            assert stream.get_extra_info("is_readable") is False
            # When bytes arrive while the HTTP connection is idle.
            reader.feed_data(b"abcdef")
            await checkpoint()
            # Then readability includes owned data, without exceeding caller read bounds.
            assert stream.get_extra_info("is_readable") is True
            assert await stream.read(2, 1) == b"ab"
            assert await stream.read(3, 1) == b"cde"
            assert await stream.read(8, 1) == b"f"
            assert stream.get_extra_info("is_readable") is False
            reader.feed_eof()
            await checkpoint()
            assert stream.get_extra_info("is_readable") is True
            assert await stream.read(2, 1) == b""
            assert stream.get_extra_info("client_addr") == ("local", 1)
            assert stream.get_extra_info("server_addr") == ("proxy", 2)
            assert stream.get_extra_info("unknown") is None
        finally:
            await stream.aclose()
        assert writer.waits == 1
        assert asyncio.all_tasks() <= before

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("failure", (
    asyncio.CancelledError("first"), FalsyFatal("first"), OSError("private-tls"),
    TimeoutError("private-timeout"),
))
def test_preserves_primary_and_drains_when_tls_and_close_fail(failure: BaseException) -> None:
    async def scenario() -> None:
        # Given a failed TLS upgrade and physically blocked, failing writer cleanup.
        reader = asyncio.StreamReader()
        writer = ControlledWriter(reader)
        writer.tls_error = failure
        writer.close_error = OSError("private-close")
        writer.close_release.clear()
        stream = AsyncioProxyStream(reader, writer, asyncio.get_running_loop().time() + 1)
        pending = asyncio.create_task(stream.start_tls(ssl.create_default_context(), "target", 1))
        await writer.closed.wait()
        # When repeated cancellation interrupts cleanup after the primary already exists.
        for _ in range(3):
            pending.cancel("later")
            await checkpoint()
            assert not pending.done()
        writer.close_release.set()
        result = (await asyncio.gather(pending, return_exceptions=True))[0]
        # Then preserve identity even for a falsy fatal, or classify expected TLS failures.
        if isinstance(failure, (asyncio.CancelledError, FalsyFatal)):
            if isinstance(failure, FalsyFatal):
                assert result is failure
            else:
                with pytest.raises(asyncio.CancelledError) as cancelled:
                    pending.result()
                assert cancelled.value is failure
        else:
            assert isinstance(result, httpcore.ConnectTimeout if isinstance(
                failure, TimeoutError) else httpcore.ConnectError)
        assert writer.waits == 1
        assert writer.transport.is_closing()

    asyncio.run(scenario(), debug=True)


def test_spends_original_budget_when_tls_follows_socket_adoption() -> None:
    async def scenario() -> None:
        # Given a connect deadline with only 250 ms remaining, not a fresh second.
        reader = asyncio.StreamReader()
        writer = ControlledWriter(reader)
        stream = AsyncioProxyStream(reader, writer, asyncio.get_running_loop().time() + 0.25)
        try:
            # When HTTPcore supplies its original one-second timeout again at TLS entry.
            await stream.start_tls(ssl.create_default_context(), "target.invalid", 1)
            # Then the public TLS API receives only the shared budget remainder and real SNI.
            assert writer.handshake_timeout is not None
            assert 0 < writer.handshake_timeout <= 0.25
            assert writer.hostname == "target.invalid"
        finally:
            await stream.aclose()

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("failure", (OSError("private-read"), FalsyFatal("reader-defect")))
def test_classifies_only_network_errors_when_owned_read_fails(failure: Exception) -> None:
    async def scenario() -> None:
        # Given an owned read whose public reader reports a network error or a real defect.
        reader = asyncio.StreamReader()
        writer = ControlledWriter(reader)
        stream = AsyncioProxyStream(reader, writer, asyncio.get_running_loop().time() + 1)
        reader.set_exception(failure)
        # When reading through the network port.
        with pytest.raises(
            httpcore.ReadError if isinstance(failure, OSError) else FalsyFatal,
        ) as exc:
            await stream.read(4, 1)
        # Then network errors are safe while unexpected identities survive physical cleanup.
        if isinstance(failure, FalsyFatal):
            assert exc.value is failure
        else:
            assert "private-read" not in str(exc.value)
        assert writer.transport.is_closing()

    asyncio.run(scenario(), debug=True)


def test_drains_read_and_closes_once_when_close_is_repeatedly_cancelled() -> None:
    async def scenario() -> None:
        # Given one idle read and a writer whose physical closure is held at a barrier.
        reader = asyncio.StreamReader()
        writer = ControlledWriter(reader)
        writer.close_release.clear()
        stream = AsyncioProxyStream(reader, writer, asyncio.get_running_loop().time() + 1)
        await stream.start_tls(ssl.create_default_context(), "target", 1)
        baseline = asyncio.all_tasks()
        pending = asyncio.create_task(stream.aclose())
        await writer.closed.wait()
        # When the close caller is repeatedly cancelled before physical settlement.
        for _ in range(3):
            pending.cancel("close-cancel")
            await checkpoint()
            assert not pending.done()
        writer.close_release.set()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await stream.aclose()
        # Then the retained close task is idempotent and the idle reader is no longer live.
        assert writer.waits == 1
        assert asyncio.all_tasks() <= baseline

    asyncio.run(scenario(), debug=True)
