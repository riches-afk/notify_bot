import os

from relay_engine.contracts.matrix_session import MatrixSession
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_trust import RequiredMatrixRoom
from relay_engine.domain.network import Socks5Proxy


def create_matrix_session(
    options: MatrixOptions, connection: MatrixConnection, *, proxy: Socks5Proxy | None = None,
    required_matrix_room: RequiredMatrixRoom | None = None,
) -> MatrixSession:
    from relay_engine.infrastructure.matrix_session import NioMatrixSession

    if (required_matrix_room is not None and connection == required_matrix_room.connection
            and os.path.abspath(options.crypto_store_path)
            == required_matrix_room.crypto_store_path):
        if proxy is None:
            return NioMatrixSession(options, connection, required_room=required_matrix_room.room_id)
        return NioMatrixSession(options, connection, proxy=proxy,
                                required_room=required_matrix_room.room_id)
    if proxy is None:
        return NioMatrixSession(options, connection)
    return NioMatrixSession(options, connection, proxy=proxy)
