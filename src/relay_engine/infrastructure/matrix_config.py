from typing import assert_never

from pydantic import BaseModel, JsonValue

from relay_engine.domain.matrix_options import MatrixOptions


def normalized_plugin_options(options: BaseModel) -> dict[str, JsonValue]:
    match options:
        case MatrixOptions():
            normalized: dict[str, JsonValue] = options.model_dump(
                mode="json", exclude={"crypto_store_path"},
            )
        case BaseModel():
            normalized = options.model_dump(mode="json")
        case unreachable:
            assert_never(unreachable)
    return normalized
