from relay_engine.infrastructure.registry import Registry, builtin_registry


def source_registry(*, discover: bool = True) -> Registry:
    registry = builtin_registry()
    if discover:
        registry.discover()
    return registry
