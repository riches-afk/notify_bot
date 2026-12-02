from pydantic import Field, model_validator

from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.infrastructure.config_schema import RelayConfig, StrictModel


class PolymarketLlmSummaryOptions(StrictModel):
    enabled: bool = Field(default=False, strict=True)
    node: str | None = Field(default=None, strict=True, min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    timeout_seconds: float = Field(default=8, strict=True, gt=0, allow_inf_nan=False)
    max_concurrency: int = Field(default=1, strict=True, gt=0)

    @model_validator(mode="after")
    def require_explicit_node(self) -> "PolymarketLlmSummaryOptions":
        if self.enabled and self.node is None:
            raise ValueConstraintError("enabled summary requires an explicit LLM node")
        return self


def validate_polymarket_llm_node(
    config: RelayConfig, summary: PolymarketLlmSummaryOptions, index: int,
) -> None:
    llm = config.llm
    if llm is None or summary.node not in llm.nodes:
        raise ConfigurationError(
            f"sources.{index}.options.llm_summary.node", "must reference a configured LLM node",
        )
