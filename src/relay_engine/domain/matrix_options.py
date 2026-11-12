import re
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.models import JsonValue

ENV_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class MatrixOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    homeserver_env: str = "MATRIX_HOMESERVER"
    user_id_env: str = "MATRIX_USER_ID"
    device_id_env: str = "MATRIX_DEVICE_ID"
    access_token_env: str = "MATRIX_ACCESS_TOKEN"
    pickle_key_env: str = "MATRIX_PICKLE_KEY"
    crypto_store_path: str = "./data/matrix"
    timeout_seconds: int = Field(default=30, gt=0)
    max_concurrency: Literal[1] = 1

    @field_validator(
        "homeserver_env", "user_id_env", "device_id_env", "access_token_env", "pickle_key_env",
    )
    @classmethod
    def require_env_name(cls, value: str) -> str:
        if ENV_NAME.fullmatch(value) is None:
            raise ValueConstraintError("Matrix secret reference must be an environment name")
        return value

    @field_validator("crypto_store_path")
    @classmethod
    def require_local_path(cls, value: str) -> str:
        if (
            not value.strip() or "\x00" in value or "://" in value
            or value.startswith(("//", "\\\\"))
        ):
            raise ValueConstraintError("Matrix crypto store must be a nonempty local path")
        return value

    @field_validator("max_concurrency", mode="before")
    @classmethod
    def require_serial_execution(cls, value: JsonValue) -> JsonValue:
        if type(value) is not int or value != 1:
            raise ValueConstraintError("Matrix max_concurrency must be 1")
        return value
