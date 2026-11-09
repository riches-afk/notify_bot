import asyncio
from dataclasses import FrozenInstanceError
from unittest.mock import patch

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import SessionObservation
from tests.application.polling_fixture import PollingFixture, turn
from tests.application.streaming_fixture import StreamingFixture


class SessionObservationTests(PollingFixture):
    async def test_returns_readonly_idle_state_when_entered_without_run(self) -> None:
        """Given an entered session; When observed; Then report starting without side effects."""
        async with self.scope() as session:
            before = asyncio.all_tasks()

            observation = session.observation

            self.assertEqual(observation, SessionObservation("starting", None, False))
            self.assertEqual(asyncio.all_tasks(), before)
            self.assertFalse(self.scheduler.started.is_set())
            self.assertEqual(self.sources.sources[0].checkpoints, [])
            with self.assertRaises(AttributeError):
                session.__setattr__("observation", observation)
            with self.assertRaises(FrozenInstanceError):
                observation.__setattr__("drained", True)

    async def test_stays_starting_when_recovery_is_not_yet_acknowledged(self) -> None:
        """Given held startup recovery; When observed; Then do not claim workers are running."""
        entered, release = asyncio.Event(), asyncio.Event()
        async with self.scope() as session:
            original = session.deliveries.recover_expired_claims

            async def recovery(
                now_ms: int, *, limit: int = 1000, excluded_delivery_ids: tuple[str, ...] = (),
            ) -> int:
                entered.set()
                await release.wait()
                return await original(now_ms, limit=limit,
                                      excluded_delivery_ids=excluded_delivery_ids)

            with patch.object(session.deliveries, "recover_expired_claims", recovery):
                running = asyncio.create_task(session.run())
                try:
                    await asyncio.wait_for(entered.wait(), 5)

                    self.assertEqual(session.observation,
                                     SessionObservation("starting", None, False))
                    self.assertFalse(self.scheduler.started.is_set())
                finally:
                    release.set()
                    session.stop()
                    await asyncio.wait_for(running, 5)
            self.assertEqual(session.observation, SessionObservation("stopped", None, True))

    async def test_becomes_running_only_when_scheduler_start_returns(self) -> None:
        """Given a startup hook; When start returns; Then change starting to running."""
        states: list[SessionObservation] = []
        async with self.scope() as session:
            original = self.scheduler.start

            def start() -> None:
                states.append(session.observation)
                original()

            with patch.object(self.scheduler, "start", start):
                running = await self.start(session)
                try:
                    self.assertEqual(states, [SessionObservation("starting", None, False)])
                    self.assertEqual(session.observation,
                                     SessionObservation("running", None, False))
                finally:
                    session.stop()
                    await asyncio.wait_for(running, 5)

    async def test_stays_stopping_when_close_is_held_and_repeatedly_cancelled(self) -> None:
        """Given held close; When stop and cancellation occur; Then drained stays false."""
        entered, release = asyncio.Event(), asyncio.Event()
        async with self.scope() as session:
            original = self.scheduler.aclose

            async def close() -> None:
                entered.set()
                await release.wait()
                await original()

            with patch.object(self.scheduler, "aclose", close):
                running = await self.start(session)
                running_state = session.observation
                session.stop()
                closing = asyncio.create_task(session.aclose())
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    for _ in range(3):
                        closing.cancel()
                        await turn()
                        self.assertEqual(session.observation,
                                         SessionObservation("stopping", None, False))
                        self.assertFalse(closing.done())
                    self.assertEqual(running_state, SessionObservation("running", None, False))
                finally:
                    release.set()
                    await asyncio.wait_for(running, 5)
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(closing, 5)

            self.assertEqual(session.observation, SessionObservation("stopped", None, True))

    async def test_reports_drained_only_after_close_when_never_invoked(self) -> None:
        """Given no run invocation; When closing; Then wait for physical close before stopped."""
        entered, release = asyncio.Event(), asyncio.Event()
        async with self.scope() as session:
            original = self.scheduler.aclose

            async def close() -> None:
                entered.set()
                await release.wait()
                await original()

            with patch.object(self.scheduler, "aclose", close):
                closing = asyncio.create_task(session.aclose())
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    self.assertEqual(session.observation,
                                     SessionObservation("stopping", None, False))
                finally:
                    release.set()
                    await asyncio.wait_for(closing, 5)

            self.assertEqual(session.observation, SessionObservation("stopped", None, True))
            with self.assertRaises(ValueConstraintError):
                await session.run()

    async def test_is_stopped_without_fatal_when_run_is_cancelled(self) -> None:
        """Given running workers; When cancelled; Then drain without inventing failure."""
        async with self.scope() as session:
            running = await self.start(session)

            running.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)

            self.assertEqual(session.observation, SessionObservation("stopped", None, True))
            with self.assertRaises(ValueConstraintError):
                await session.run()


class StreamingObservationTests(StreamingFixture):
    async def test_preserves_falsy_failure_when_startup_fails_before_physical_drain(self) -> None:
        """Given falsy failure and held close; When observed; Then preserve identity and phase."""

        class FalsyFailure(RuntimeError):
            def __bool__(self) -> bool:
                return False

        failure = FalsyFailure("private-startup-detail")
        entered, release = asyncio.Event(), asyncio.Event()
        with self.assertRaises(FalsyFailure) as raised:
            async with self.scope() as session:
                original = self.scheduler.aclose

                async def close() -> None:
                    entered.set()
                    await release.wait()
                    await original()

                with (patch.object(self.scheduler, "start", side_effect=failure),
                      patch.object(self.scheduler, "aclose", close)):
                    running = asyncio.create_task(session.run())
                    try:
                        await asyncio.wait_for(entered.wait(), 5)
                        self.assertEqual(session.observation.phase, "failed")
                        self.assertIs(session.observation.error, failure)
                        self.assertFalse(session.observation.drained)
                    finally:
                        release.set()
                        with self.assertRaises(FalsyFailure):
                            await asyncio.wait_for(running, 5)

                self.assertEqual(session.observation.phase, "failed")
                self.assertIs(session.observation.error, failure)
                self.assertTrue(session.observation.drained)

        self.assertIs(raised.exception, failure)

    async def test_is_not_drained_when_stream_iterator_has_a_physical_tail(self) -> None:
        """Given a resistant iterator; When stopping; Then retain undrained observation."""
        self.iterator.drain = True
        async with self.scope() as session:
            running = await self.start(session)
            await asyncio.wait_for(self.iterator.idle.wait(), 5)

            session.stop()
            try:
                await asyncio.wait_for(self.iterator.cancelled.wait(), 5)
                self.assertEqual(session.observation,
                                 SessionObservation("stopping", None, False))
                self.assertFalse(self.iterator.closed)
            finally:
                self.iterator.release.set()
                await asyncio.wait_for(running, 5)

            self.assertEqual(session.observation, SessionObservation("stopped", None, True))
