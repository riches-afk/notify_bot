from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, assert_never

from relay_engine.domain.dlq import (
    DeadLetterDetail,
    DeadLetterSummary,
    RequeueRequest,
    RequeueResult,
)
from relay_engine.infrastructure.dlq_config import dlq_storage_settings, read_dlq_configuration
from relay_engine.infrastructure.sqlite_dlq import open_dlq_admin, open_dlq_reader

if TYPE_CHECKING:
    from relay_engine.contracts.secrets import SecretProvider
    from relay_engine.infrastructure.registry import Registry


async def list_dead_letters(
    config_path: Path, *, limit: int = 50,
) -> tuple[DeadLetterSummary, ...]:
    config = read_dlq_configuration(config_path)
    async with open_dlq_reader(dlq_storage_settings(config)) as reader:
        return await reader.list_dead_letters(limit=limit)


async def show_dead_letter(config_path: Path, dead_letter_id: str) -> DeadLetterDetail | None:
    config = read_dlq_configuration(config_path)
    async with open_dlq_reader(dlq_storage_settings(config)) as reader:
        return await reader.show_dead_letter(dead_letter_id)


async def requeue_dead_letter(
    config_path: Path, dead_letter_id: str, *, secrets: SecretProvider | None = None,
    registry: Registry | None = None,
) -> RequeueResult:
    config = read_dlq_configuration(config_path)
    settings = dlq_storage_settings(config)
    async with open_dlq_reader(settings) as reader:
        detail = await reader.show_dead_letter(dead_letter_id)
    if detail is None:
        return "not_found"
    match detail.summary.state:
        case "requeued":
            return "already_requeued"
        case "open":
            async with open_dlq_admin(settings) as admin:
                context = await admin.read_requeue_context(dead_letter_id)
        case unreachable:
            assert_never(unreachable)
    if context is None:
        return "conflict"
    match context.dead_letter_state:
        case "requeued":
            return "already_requeued"
        case "open":
            match context.origin_status:
                case "dead":
                    from relay_engine.application.dlq_preflight import validate_requeue

                    await validate_requeue(config, context, secrets=secrets, registry=registry)
                case "pending" | "routed" | "sending" | "retry" | "succeeded":
                    return "conflict"
                case unreachable_status:
                    assert_never(unreachable_status)
        case unreachable_state:
            assert_never(unreachable_state)
    request = RequeueRequest(
        context.dead_letter_id, context.kind, context.origin_id, context.config_hash,
    )
    async with open_dlq_admin(settings) as admin:
        return await admin.requeue(request)
