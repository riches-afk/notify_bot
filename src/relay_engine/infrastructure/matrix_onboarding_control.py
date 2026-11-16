from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class MatrixVerificationContent(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    transaction_id: str = Field(min_length=1, repr=False)


class MatrixVerificationReady(MatrixVerificationContent):
    from_device: str = Field(min_length=1, repr=False)
    methods: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1, repr=False)


class MatrixVerificationRequest(MatrixVerificationReady):
    timestamp: int = Field(repr=False)


class MatrixVerificationDone(MatrixVerificationContent):
    pass
