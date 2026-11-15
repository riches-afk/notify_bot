import asyncio
from dataclasses import replace

from relay_engine.domain.polling import SourceError, SourceErrorCode
from relay_engine.domain.streaming import StreamPolicy
from tests.application.ws_supervisor_fixture import (
    StreamIterator,
    StreamSource,
    WsSupervisorFixture,
    batch,
)


class WsSupervisorReconnectTests(WsSupervisorFixture):
    async def test_reconnects_forever_when_empty_attempts_keep_ending(self) -> None:
        """Given empty EOFs; When twelve attempts finish; Then retry beyond a finite budget."""
        self.source = StreamSource(*(StreamIterator(StopAsyncIteration()) for _ in range(12)))
        binding = replace(self.binding, policy=StreamPolicy(reconnect_max_seconds=17))
        supervisor = self.supervisor(binding=binding, jitter=lambda: 1.2)

        def advance() -> bool:
            if len(self.wait.delays) == 12:
                supervisor.stop()
            return True

        self.wait.on_wait = advance

        await asyncio.wait_for(supervisor.run(), 5)

        self.assertEqual(len(self.source.opened), 12)
        self.assertEqual(self.wait.delays[:5], [1.2, 2.4, 4.8, 9.6, 17])
        self.assertEqual(self.wait.delays[5:], [17] * 7)
        self.assertTrue(all(iterator.close_calls == 1 for iterator in self.source.opened))
        self.assertEqual(sum(report.code == "stream_ended" for report in self.reports.items), 12)
        self.assertEqual(sum(report.reason == "disconnect" for report in self.reports.items), 12)

    async def test_caps_final_delay_when_jitter_would_exceed_sixty_seconds(self) -> None:
        """Given positive jitter; When failures accumulate; Then cap the final delay."""
        self.source = StreamSource(*(StreamIterator(StopAsyncIteration()) for _ in range(10)))
        supervisor = self.supervisor(jitter=lambda: 1.2)

        def advance() -> bool:
            if len(self.wait.delays) == 10:
                supervisor.stop()
            return True

        self.wait.on_wait = advance

        await asyncio.wait_for(supervisor.run(), 5)

        self.assertEqual(self.wait.delays[-4:], [60] * 4)
        self.assertLessEqual(max(self.wait.delays), 60)

    async def test_honors_selected_cap_when_reconnect_delay_exceeds_sixty_seconds(self) -> None:
        """Given a 180-second cap and positive jitter; When retrying; Then use the selected cap."""
        self.source = StreamSource(*(StreamIterator(StopAsyncIteration()) for _ in range(12)))
        binding = replace(self.binding, policy=StreamPolicy(reconnect_max_seconds=180))
        supervisor = self.supervisor(binding=binding, jitter=lambda: 1.2)

        def advance() -> bool:
            if len(self.wait.delays) == 12:
                supervisor.stop()
            return True

        self.wait.on_wait = advance

        await asyncio.wait_for(supervisor.run(), 5)

        expected = [1.2, 2.4, 4.8, 9.6, 19.2, 38.4, 76.8, 153.6] + [180] * 4
        self.assertEqual(self.wait.delays, expected)
        self.assertEqual([report.delay_seconds for report in self.reports.items
                          if report.code == "reconnect_scheduled"], expected)

    async def test_resets_backoff_when_duplicate_batch_commits_successfully(self) -> None:
        """Given failures and a duplicate; When ingestion succeeds; Then reset delay."""
        await self.inbox.commit_batch(self.commit(batch()))
        self.source = StreamSource(
            StreamIterator(StopAsyncIteration()), StreamIterator(StopAsyncIteration()),
            StreamIterator(batch(), StopAsyncIteration()),
        )
        supervisor = self.supervisor()

        def advance() -> bool:
            if len(self.wait.delays) == 3:
                supervisor.stop()
            return True

        self.wait.on_wait = advance

        await asyncio.wait_for(supervisor.run(), 5)

        self.assertEqual(self.wait.delays, [1, 2, 1])
        self.assertEqual(self.notifications, ["committed"])
        self.assertEqual(len(await self.inbox.list_due_events(self.now, 10)), 1)

    async def test_reports_fixed_reasons_when_each_expected_source_failure_occurs(self) -> None:
        """Given all six expected errors; When advancing attempts; Then safely report and retry."""
        codes: tuple[SourceErrorCode, ...] = (
            "request", "response", "decode", "mapping", "checkpoint", "limit",
        )
        self.source = StreamSource(*(StreamIterator(SourceError(code)) for code in codes))
        supervisor = self.supervisor()

        def advance() -> bool:
            if len(self.wait.delays) == len(codes):
                supervisor.stop()
            return True

        self.wait.on_wait = advance

        await asyncio.wait_for(supervisor.run(), 5)

        self.assertEqual([report.reason for report in self.reports.items
                          if report.code == "stream_failed"], list(codes))
        self.assertEqual(self.source.checkpoints, [None] * len(codes))

    async def test_keeps_other_source_running_when_one_source_reconnects(self) -> None:
        """Given a failing Source; When its sibling streams; Then ingestion is independent."""
        failed = StreamSource(StreamIterator(SourceError("request")))
        failing = self.supervisor(failed)
        first = self.start(failing)
        await asyncio.wait_for(self.wait.entered.wait(), 5)
        healthy = self.supervisor(binding=replace(self.binding, source_id="other"))

        second = self.start(healthy)
        await asyncio.wait_for(self.iterator.idle.wait(), 5)
        healthy.stop()
        failing.stop()
        await asyncio.wait_for(asyncio.gather(first, second), 5)

        events = await self.inbox.list_due_events(self.now, 10)
        self.assertEqual([event.source_id for event in events], ["other"])
        self.assertTrue(failed.opened[0].closed)
