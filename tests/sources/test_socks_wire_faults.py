import asyncio
import errno

import pytest

from tests.sources.http_proxy_test_support import checkpoint
from tests.sources.socks_wire_faults import SocksWireFaults, WireCase


def test_marks_closure_when_reader_receives_fin() -> None:
    async def scenario() -> None:
        # Given a real reader whose peer has delivered terminal EOF.
        reader = asyncio.StreamReader()
        reader.feed_eof()
        controls = SocksWireFaults(WireCase())
        # When observing the reader boundary.
        await controls._observe_closed(reader)
        # Then FIN is evidence of physical peer closure.
        assert controls.peer_closed.is_set()

    asyncio.run(scenario(), debug=True)


def test_marks_closure_when_reader_reports_connection_reset() -> None:
    async def scenario() -> None:
        # Given the exact terminal error delivered by Linux after a peer reset.
        reader = asyncio.StreamReader()
        reader.set_exception(ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"))
        controls = SocksWireFaults(WireCase())
        # When observing the same public reader boundary as negotiation failures.
        await controls._observe_closed(reader)
        # Then RST proves physical closure just as FIN does.
        assert controls.peer_closed.is_set()

    asyncio.run(scenario(), debug=True)


def test_keeps_closure_unset_when_reader_remains_alive() -> None:
    async def scenario() -> None:
        # Given an open reader with neither data nor a terminal indication.
        reader = asyncio.StreamReader()
        controls = SocksWireFaults(WireCase())
        pending = asyncio.create_task(controls._observe_closed(reader))
        try:
            # When the observer reaches its pending read.
            await checkpoint()
            # Then pending work is not evidence of physical closure.
            assert not pending.done()
            assert not controls.peer_closed.is_set()
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("eof", (False, True), ids=("alive", "followed-by-fin"))
def test_rejects_closure_when_reader_returns_payload(eof: bool) -> None:
    async def scenario() -> None:
        # Given unread negotiation data, even if a FIN follows it.
        reader = asyncio.StreamReader()
        reader.feed_data(b"unexpected negotiation data")
        if eof:
            reader.feed_eof()
        controls = SocksWireFaults(WireCase())
        # When observing payload instead of terminal closure.
        with pytest.raises(AssertionError):
            await controls._observe_closed(reader)
        # Then unexpected traffic fails the contract without claiming closure.
        assert not controls.peer_closed.is_set()

    asyncio.run(scenario(), debug=True)


def test_preserves_cancellation_when_pending_observer_is_cancelled() -> None:
    async def scenario() -> None:
        # Given a live peer and an observer blocked in a real reader.
        reader = asyncio.StreamReader()
        controls = SocksWireFaults(WireCase())
        pending = asyncio.create_task(controls._observe_closed(reader))
        try:
            await checkpoint()
            # When only the observing task is cancelled.
            pending.cancel("observer-only")
            with pytest.raises(asyncio.CancelledError) as raised:
                await pending
            # Then cancellation propagates and says nothing about peer closure.
            assert raised.value.args == ("observer-only",)
            assert not controls.peer_closed.is_set()
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("failure", (
    OSError(errno.EIO, "read failed"),
    ConnectionError("connection failure"),
    BrokenPipeError("broken pipe"),
    ConnectionAbortedError("aborted read"),
    RuntimeError("reader defect"),
    AssertionError("reader invariant"),
))
def test_preserves_error_when_reader_raises_something_other_than_reset(failure: Exception) -> None:
    async def scenario() -> None:
        # Given an unexpected I/O error or programming defect at the reader boundary.
        reader = asyncio.StreamReader()
        reader.set_exception(failure)
        controls = SocksWireFaults(WireCase())
        # When observing that error rather than FIN or connection reset.
        with pytest.raises(type(failure)) as raised:
            await controls._observe_closed(reader)
        # Then the exact error survives and cannot masquerade as closure.
        assert raised.value is failure
        assert not controls.peer_closed.is_set()

    asyncio.run(scenario(), debug=True)
