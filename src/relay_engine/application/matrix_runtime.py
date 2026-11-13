from relay_engine.contracts.matrix_session import MatrixSession
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.network import Socks5Proxy


def create_matrix_session(
    options: MatrixOptions, connection: MatrixConnection, *, proxy: Socks5Proxy | None = None,
) -> MatrixSession:
    from relay_engine.infrastructure.matrix_session import NioMatrixSession

    if proxy is None:
        return NioMatrixSession(options, connection)
    return NioMatrixSession(options, connection, proxy=proxy)
