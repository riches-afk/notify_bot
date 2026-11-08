from relay_engine.contracts.polling import PollingReport
from tests.application.source_runner_fixture import SourceRunnerFixture


class SourceRunnerBackpressureTests(SourceRunnerFixture):
    async def test_skips_fetch_when_backlog_equals_the_soft_limit(self) -> None:
        """Given soft capacity; When a tick checks backlog; Then no cursor or fetch is read."""
        self.repository.backlog = 10

        await self.runner().run_once()

        self.assertEqual(self.repository.calls, ["backlog"])
        self.assertEqual(self.source.checkpoints, [])
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.reports.items, [PollingReport("feed", "backlog_soft", backlog=10)])

    async def test_prioritizes_hard_report_when_backlog_equals_the_hard_limit(self) -> None:
        """Given hard capacity; When a tick checks backlog; Then it skips with hard status."""
        self.repository.backlog = 20

        await self.runner().run_once()

        self.assertEqual(self.repository.calls, ["backlog"])
        self.assertEqual(self.source.checkpoints, [])
        self.assertEqual(self.reports.items, [PollingReport("feed", "backlog_hard", backlog=20)])

    async def test_keeps_checking_when_paused_until_backlog_drops_below_soft(self) -> None:
        """Given a hard pause; When ticks observe lower backlog; Then fetch resumes below soft."""
        runner = self.runner()

        for backlog in (21, 15, 10, 9, 0):
            self.repository.backlog = backlog
            await runner.run_once()

        self.assertEqual(len(self.source.checkpoints), 2)
        self.assertEqual(self.repository.calls, ["backlog"] * 3
                         + ["backlog", "checkpoint", "commit"] * 2)
        self.assertEqual(self.reports.items, [
            PollingReport("feed", "backlog_hard", backlog=21),
            PollingReport("feed", "backlog_soft", backlog=15),
            PollingReport("feed", "backlog_soft", backlog=10),
            PollingReport("feed", "backlog_resumed", backlog=9),
            PollingReport("feed", "poll_ok"), PollingReport("feed", "poll_ok"),
        ])
