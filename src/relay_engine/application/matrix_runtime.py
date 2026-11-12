from relay_engine.contracts.matrix_session import MatrixSession
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions


def create_matrix_session(options: MatrixOptions, connection: MatrixConnection) -> MatrixSession:
    from relay_engine.infrastructure.matrix_session import NioMatrixSession

    return NioMatrixSession(options, connection)
