from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.processing.factories import (
    JSON_COMPACT_FACTORY,
    JSON_FIELD_FILTER_FACTORY,
    JSON_TO_TEXT_FACTORY,
    KEYWORD_FILTER_FACTORY,
    TEXT_PREFIX_FACTORY,
    TEXT_REPLACE_FACTORY,
)


def processor_registry(*, discover: bool = True, include_client_schemas: bool = True) -> Registry:
    registry = builtin_registry(
        include_processor_schemas=False, include_client_schemas=include_client_schemas,
    )
    registry.register("processors", "keyword_filter", KEYWORD_FILTER_FACTORY)
    registry.register("processors", "json_field_filter", JSON_FIELD_FILTER_FACTORY)
    registry.register("processors", "text_replace", TEXT_REPLACE_FACTORY)
    registry.register("processors", "json_to_text", JSON_TO_TEXT_FACTORY)
    registry.register("processors", "text_prefix", TEXT_PREFIX_FACTORY)
    registry.register("processors", "json_compact", JSON_COMPACT_FACTORY)
    if discover:
        registry.discover()
    return registry
