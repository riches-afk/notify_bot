from pydantic import BaseModel

from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.polymarket import validate_polymarket_policy
from relay_engine.infrastructure.config_schema import RelayConfig, SourceConfig
from relay_engine.infrastructure.plugin_schemas import (
    HttpOptions,
    PolymarketTop10Options,
    WebSocketOptions,
)
from relay_engine.infrastructure.polymarket_llm_config import validate_polymarket_llm_node


def validate_source_options(config: RelayConfig, options: BaseModel, index: int) -> None:
    source = config.sources[index]
    _validate_source_options(source, options, index)
    match options:
        case PolymarketTop10Options(llm_summary=summary) if source.enabled and summary.enabled:
            validate_polymarket_llm_node(config, summary, index)


def _validate_source_options(source: SourceConfig, options: BaseModel, index: int) -> None:
    if source.plugin == "polymarket_top10":
        validate_polymarket_policy(source.interval_seconds)
    match options:
        case HttpOptions(external_id_path=external_id_path):
            _require_external_id(source, external_id_path, index)
        case WebSocketOptions(external_id_path=external_id_path):
            _require_external_id(source, external_id_path, index)
        case _:
            return


def _require_external_id(source: SourceConfig, path: str | None, index: int) -> None:
    if source.dedup.mode == "external_id" and path is None:
        raise ConfigurationError(
            f"sources.{index}.options.external_id_path", "required by external_id dedup"
        )
