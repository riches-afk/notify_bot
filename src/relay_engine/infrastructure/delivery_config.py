from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config_schema import RelayConfig


def validate_delivery_limits(config: RelayConfig) -> None:
    client_ids = {client.id for client in config.clients}
    target_ids = {target.id for target in config.targets}
    for client_id in config.workers.delivery_client_rate_limits:
        if client_id not in client_ids:
            raise ConfigurationError(
                f"workers.delivery_client_rate_limits.{client_id}", "unknown client id"
            )
    for target_id in config.workers.delivery_target_limits:
        if target_id not in target_ids:
            raise ConfigurationError(
                f"workers.delivery_target_limits.{target_id}", "unknown target id"
            )
