import asyncio
from dataclasses import replace

from relay_engine.domain.dlq import RequeueRequest
from relay_engine.infrastructure.dlq_config import dlq_storage_settings, read_dlq_configuration
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin, open_dlq_reader
from tests.infrastructure.dlq_fixture import DlqFixture


class DlqPublicApiTests(DlqFixture):
    async def test_inspects_and_requeues_when_composed_with_base_configuration(self) -> None:
        """Given real stored deaths; When using config/public ports; Then inspect and requeue."""
        path = self.path.parent / "inspection.yaml"
        await asyncio.to_thread(
            path.write_text,
            f"schema_version: 1\nstorage: {{sqlite_path: '{self.path.as_posix()}'}}\n"
            "clients: [{id: unavailable, plugin: not-installed}]\n",
            encoding="utf-8",
        )
        config = await asyncio.to_thread(read_dlq_configuration, path)
        settings = dlq_storage_settings(config)

        async with open_dlq_reader(settings) as reader:
            letters = await reader.list_dead_letters(limit=50)
            for letter in letters:
                detail = await reader.show_dead_letter(letter.id)
                assert detail is not None
                self.assertEqual(detail.origin_status, "dead")
        async with open_dlq_admin(settings, clock=lambda: self.now) as admin:
            for letter in letters:
                context = await admin.read_requeue_context(letter.id)
                assert context is not None
                request = RequeueRequest(letter.id, context.kind, context.origin_id,
                                         context.config_hash)
                self.assertEqual(await admin.requeue(replace(request, config_hash="f" * 64)),
                                 "conflict")
                self.assertEqual(await admin.requeue(request), "requeued")
                self.assertEqual(await admin.requeue(request), "already_requeued")
        async with open_dlq_reader(settings) as reopened:
            for letter in await reopened.list_dead_letters(limit=50):
                detail = await reopened.show_dead_letter(letter.id)
                assert detail is not None
                self.assertEqual((detail.origin_status, letter.state, letter.requeue_count),
                                 ("pending", "requeued", 1))
