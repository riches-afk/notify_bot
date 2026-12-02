from typing import assert_never

from relay_engine.application.client_runtime import open_client_runtime
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.dlq import DeliveryRequeueContext, RequeueContext, RoutingRequeueContext
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.repository import DeliveryCandidate
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.registry import Registry
from relay_engine.infrastructure.routing_snapshot_reader import decode_routing_snapshot
from relay_engine.infrastructure.secrets import SecretResolver


async def validate_requeue(
    config: RelayConfig, context: RequeueContext, *, secrets: SecretProvider | None = None,
    registry: Registry | None = None,
) -> None:
    if context.snapshot is None or context.snapshot.config_hash != context.config_hash:
        raise SendError("permanent", code="snapshot_incompatible") from None
    try:
        payload = decode_routing_snapshot(context.snapshot)
    except RoutingError:
        raise SendError("permanent", code="snapshot_incompatible") from None
    client_ids: tuple[str, ...]
    match context:
        case DeliveryRequeueContext():
            client_ids = (context.client_id,)
        case RoutingRequeueContext():
            selected = {
                target_id for route in payload.routes if route.enabled
                for target_id in route.target_ids
            }
            client_ids = tuple(dict.fromkeys(
                target.client_id for target in payload.targets if target.id in selected
            ))
        case unreachable:
            assert_never(unreachable)
    try:
        async with open_client_runtime(
            config, secrets=SecretResolver() if secrets is None else secrets,
            registry=registry, client_ids=client_ids,
        ) as runtime:
            match context:
                case DeliveryRequeueContext():
                    await runtime.bindings.validate_candidate(DeliveryCandidate(
                        context.request, context.client_id, context.config_hash,
                    ), context.snapshot)
                case RoutingRequeueContext():
                    await runtime.bindings.validate_routing_snapshot(context.snapshot)
                case unreachable_context:
                    assert_never(unreachable_context)
    except ConfigurationError:
        raise SendError("permanent", code="client_incompatible") from None
