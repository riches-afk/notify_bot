from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.domain.matrix import MatrixConnection, require_room_id
from relay_engine.domain.matrix_options import ENV_NAME, MatrixOptions
from relay_engine.domain.models import JsonValue


def resolve_secret(secrets: SecretProvider, name: str) -> str:
    try:
        return secrets.get(name)
    except ConfigurationError:
        raise SendError("permanent", code="secret_missing") from None


def prepare_connection(options: MatrixOptions, secrets: SecretProvider) -> MatrixConnection:
    try:
        return MatrixConnection(
            homeserver=resolve_secret(secrets, options.homeserver_env),
            user_id=resolve_secret(secrets, options.user_id_env),
            device_id=resolve_secret(secrets, options.device_id_env),
            access_token=resolve_secret(secrets, options.access_token_env),
            pickle_key=resolve_secret(secrets, options.pickle_key_env),
        )
    except ValueConstraintError:
        raise SendError("permanent", code="client_incompatible") from None


def prepare_room(destination: dict[str, JsonValue], secrets: SecretProvider) -> str:
    name = destination.get("url_env")
    if (
        set(destination) != {"url_env"} or not isinstance(name, str)
        or ENV_NAME.fullmatch(name) is None
    ):
        raise SendError("permanent", code="destination_invalid")
    try:
        return require_room_id(resolve_secret(secrets, name))
    except ValueConstraintError:
        raise SendError("permanent", code="destination_invalid") from None
