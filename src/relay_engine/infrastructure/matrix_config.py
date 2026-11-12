from typing import assert_never

from pydantic import BaseModel

from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.secrets import SecretReference, SecretResolver


def require_matrix_secret_references(
    options: BaseModel, resolver: SecretResolver, index: int,
) -> None:
    match options:
        case MatrixOptions():
            references = (
                ("homeserver_env", options.homeserver_env),
                ("user_id_env", options.user_id_env),
                ("device_id_env", options.device_id_env),
                ("access_token_env", options.access_token_env),
                ("pickle_key_env", options.pickle_key_env),
            )
            for field, name in references:
                resolver.require(SecretReference(name), f"clients.{index}.options.{field}")
        case BaseModel():
            return
        case unreachable:
            assert_never(unreachable)
