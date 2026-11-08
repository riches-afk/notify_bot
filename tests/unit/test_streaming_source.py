from collections.abc import AsyncIterator
from inspect import iscoroutinefunction
from typing import get_type_hints
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.contracts.source import Source, StreamingSource
from relay_engine.domain.models import JsonValue, SourceBatch


class CheckpointStream:
    async def stream(self, checkpoint: JsonValue) -> AsyncIterator[SourceBatch]:
        yield SourceBatch(events=(), has_checkpoint=True, checkpoint=checkpoint)

    async def aclose(self) -> None:
        return None


class StreamingSourceTests(TestCase):
    def test_accepts_source_when_stream_and_cleanup_are_structurally_available(self) -> None:
        """Given a structural streaming source; When narrowing; Then accept without inheritance."""
        source: StreamingSource = CheckpointStream()

        accepted = isinstance(source, StreamingSource)

        self.assertTrue(accepted)

    def test_rejects_source_when_cleanup_is_missing(self) -> None:
        """Given an object without source cleanup; When narrowing; Then reject its shape."""
        accepted = isinstance(SourceBatch(events=()), StreamingSource)

        self.assertFalse(accepted)

    def test_preserves_signatures_when_streaming_protocol_becomes_runtime_checkable(self) -> None:
        """Given historical ports; When inspecting; Then retain sync stream and async close."""
        annotations = get_type_hints(StreamingSource.stream)

        self.assertEqual(annotations,
                         {"checkpoint": JsonValue, "return": AsyncIterator[SourceBatch]})
        self.assertFalse(iscoroutinefunction(StreamingSource.stream))
        self.assertTrue(iscoroutinefunction(Source.aclose))


class StreamingSourceUsageTests(IsolatedAsyncioTestCase):
    async def test_yields_checkpoint_when_structural_stream_is_consumed(self) -> None:
        """Given a typed structural source; When consuming; Then preserve the checkpoint batch."""
        source: StreamingSource = CheckpointStream()

        batches = [batch async for batch in source.stream({"cursor": 7})]

        self.assertEqual(batches, [SourceBatch(events=(), has_checkpoint=True,
                                             checkpoint={"cursor": 7})])
        await source.aclose()
