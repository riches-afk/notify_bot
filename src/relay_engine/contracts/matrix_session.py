from typing import Protocol

from relay_engine.domain.matrix import MatrixConnection, MatrixMessage, MatrixReceipt
from relay_engine.domain.matrix_options import MatrixOptions


class MatrixSession(Protocol):
    """Own one immutable connection and its existing crypto store for encrypted-only sends.

    send_encrypted must fail closed unless room encryption and stored device trust
    are verified. Trust comes from explicit manual dual-fingerprint verification or
    initialization-only room TOFU. Existing TOFU rosters and device keys must match;
    a required baseline must exist. Runtime must never initialize or expand trust.
    No plaintext fallback, auto-trust, store creation or internal retries. SAS is
    not required. Expected SDK failures
    become domain.matrix_errors.MatrixSessionError; bugs and cancellation propagate.
    Each await must physically drain owned SDK work before returning or raising.
    aclose must drain and release all session resources, including after failed sends.
    """

    async def send_encrypted(self, message: MatrixMessage) -> MatrixReceipt: ...

    async def aclose(self) -> None: ...


class MatrixSessionFactory(Protocol):
    """Construct a handle synchronously; defer SDK I/O to send_encrypted/aclose."""

    def __call__(self, options: MatrixOptions, connection: MatrixConnection) -> MatrixSession: ...
