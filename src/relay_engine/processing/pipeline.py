from relay_engine.contracts.processing import Processor
from relay_engine.domain.models import Content, InboundMessage


async def run_pipeline(
    message: InboundMessage, processors: tuple[Processor, ...]
) -> Content | None:
    pristine = message.model_copy(deep=True)
    current = pristine.content
    for processor in processors:
        view = InboundMessage(
            schema_version=pristine.schema_version,
            id=pristine.id,
            source_id=pristine.source_id,
            dedup_key=pristine.dedup_key,
            occurred_at=pristine.occurred_at,
            received_at=pristine.received_at,
            content=current.model_copy(deep=True),
            attributes=pristine.attributes,
            route_config_hash=pristine.route_config_hash,
        )
        processed = await processor.process(view)
        if processed is None:
            return None
        current = processed.model_copy(deep=True)
    return current
