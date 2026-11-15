from dataclasses import dataclass, field

from relay_engine.domain.matrix import MatrixConnection


@dataclass(frozen=True, slots=True)
class RequiredMatrixRoom:
    connection: MatrixConnection = field(repr=False)
    crypto_store_path: str = field(repr=False)
    room_id: str = field(repr=False)
