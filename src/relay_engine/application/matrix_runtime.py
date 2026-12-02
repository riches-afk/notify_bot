from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from relay_engine.contracts.matrix_session import MatrixSession
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.matrix_storage import (
    MatrixClientId,
    MatrixStorageLayout,
    parse_matrix_client_id,
)
from relay_engine.domain.matrix_trust import RequiredMatrixRoom
from relay_engine.domain.network import Socks5Proxy

if TYPE_CHECKING:
    from relay_engine.infrastructure.config_schema import RelayConfig
    from relay_engine.infrastructure.matrix_storage import MatrixRootLease


@contextmanager
def open_matrix_runtime_root(
    config: RelayConfig, *, client_ids: frozenset[MatrixClientId] | None = None,
) -> Iterator[MatrixRootLease | None]:
    """Retain the shared root gate through caller-owned SDK and database drain."""
    if config.matrix is None:
        yield None
        return
    from relay_engine.infrastructure.matrix_storage import open_matrix_root

    with open_matrix_root(MatrixStorageLayout(Path(config.matrix.base_path))) as root:
        selected = (frozenset(parse_matrix_client_id(client.id) for client in config.clients
                              if client.enabled and client.plugin == "matrix_e2ee")
                    if client_ids is None else client_ids)
        for client_id in selected:
            root.require_active(client_id)
        yield root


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
