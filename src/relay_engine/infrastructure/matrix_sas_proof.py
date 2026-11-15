from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal, assert_never

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_device_models import VerifiedMatrixDevice
from relay_engine.infrastructure.matrix_sas_api import Sas, SasClient
from relay_engine.infrastructure.matrix_store import GuardedMatrixStore
from relay_engine.infrastructure.matrix_store_api import OlmDevice


def _peer(device: OlmDevice) -> VerifiedMatrixDevice:
    if device.deleted or not device.ed25519 or not device.curve25519:
        raise MatrixSessionError("permanent")
    return VerifiedMatrixDevice(device.user_id, device.id, device.ed25519, device.curve25519)


@dataclass(frozen=True, slots=True, repr=False)
class SasPrompt:
    transaction_id: str
    generation: int
    peer: VerifiedMatrixDevice
    emoji: tuple[tuple[str, str], ...]


@dataclass(slots=True, repr=False)
class _Transaction:
    """Mutable, one-shot authorization lifecycle for one captured native SAS object."""

    sas: Sas
    peer: VerifiedMatrixDevice
    prompt: SasPrompt | None = None
    affirmative: bool = False
    consumed: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class _Scope:
    transaction: _Transaction
    fresh: VerifiedMatrixDevice


class SasProofIssuer:
    """Authorize only synchronous SDK trust callbacks, never an async callback's aftermath."""

    def __init__(self, client: SasClient) -> None:
        store = client.store
        if not isinstance(store, GuardedMatrixStore) or store._sas_issuer is not None:
            raise MatrixSessionError("permanent")
        self.client = client
        self.store = store
        self.binding = store.binding
        self.identity = self.binding.identity
        self.olm = client.olm
        self._transactions: dict[str, _Transaction] = {}
        self._scope: _Scope | None = None
        self.check_binding()
        store._sas_issuer = self

    @property
    def active(self) -> bool:
        return self._scope is not None

    def check_binding(self) -> None:
        identity, client, olm = self.identity, self.client, self.olm
        if (
            client.store is not self.store or client.olm is not olm or olm is None
            or olm.store is not self.store or self.store.binding is not self.binding
            or (client.homeserver, client.user_id, client.device_id) != (
                identity.homeserver, identity.user_id, identity.device_id,
            )
            or (olm.user_id, olm.device_id) != (identity.user_id, identity.device_id)
            or olm.account.identity_keys != {
                "ed25519": identity.ed25519, "curve25519": identity.curve25519,
            }
        ):
            raise MatrixSessionError("permanent")

    def _validate(self, transaction: _Transaction) -> None:
        self.check_binding()
        sas, peer = transaction.sas, transaction.peer
        cached = self.client.device_store[peer.user_id].get(peer.device_id)
        if (
            self.store._sas_issuer is not self
            or self.client.key_verifications.get(sas.transaction_id) is not sas
            or self._transactions.get(sas.transaction_id) is not transaction
            or (sas.own_user, sas.own_device, sas.own_fp_key) != (
                self.identity.user_id, self.identity.device_id, self.identity.ed25519,
            )
            or sas.timed_out or sas.canceled or _peer(sas.other_olm_device) != peer
            or cached is not sas.other_olm_device
        ):
            raise MatrixSessionError("permanent")

    def _transaction(self, transaction_id: str) -> _Transaction:
        transaction = self._transactions.get(transaction_id)
        if transaction is None or transaction.consumed:
            raise MatrixSessionError("permanent")
        self._validate(transaction)
        return transaction

    def capture(self, transaction_id: str, fresh: tuple[VerifiedMatrixDevice, ...]) -> None:
        if transaction_id in self._transactions:
            raise MatrixSessionError("permanent")
        sas = self.client.key_verifications.get(transaction_id)
        if sas is None:
            raise MatrixSessionError("permanent")
        peer = _peer(sas.other_olm_device)
        if peer not in fresh:
            raise MatrixSessionError("permanent")
        transaction = _Transaction(sas, peer)
        self._transactions[transaction_id] = transaction
        self._validate(transaction)

    def prompt(self, transaction_id: str, fresh: tuple[VerifiedMatrixDevice, ...]) -> SasPrompt:
        transaction = self._transaction(transaction_id)
        if (transaction.peer not in fresh or transaction.affirmative
            or transaction.sas.established_sas is None
            or "emoji" not in transaction.sas.short_auth_string):
            raise MatrixSessionError("permanent")
        generation = 1 if transaction.prompt is None else transaction.prompt.generation + 1
        prompt = SasPrompt(transaction_id, generation, transaction.peer,
                           tuple(transaction.sas.get_emoji()))
        transaction.prompt = prompt
        return prompt

    def affirm(self, prompt: SasPrompt, fresh: tuple[VerifiedMatrixDevice, ...]) -> None:
        transaction = self._transaction(prompt.transaction_id)
        if (transaction.prompt is not prompt or transaction.affirmative
            or transaction.peer not in fresh or transaction.sas.sas_accepted):
            raise MatrixSessionError("permanent")
        transaction.affirmative = True

    @contextmanager
    def scope(
        self, transaction_id: str, fresh: tuple[VerifiedMatrixDevice, ...],
        *, operation: Literal["mac", "confirm"],
    ) -> Iterator[None]:
        if self.active:
            raise MatrixSessionError("permanent")
        transaction = self._transaction(transaction_id)
        observed = next((peer for peer in fresh if peer == transaction.peer), None)
        if observed is None:
            raise MatrixSessionError("permanent")
        match operation:
            case "confirm":
                if not transaction.affirmative or transaction.sas.sas_accepted:
                    raise MatrixSessionError("permanent")
            case "mac":
                if transaction.sas.verified:
                    raise MatrixSessionError("permanent")
            case unreachable:
                assert_never(unreachable)
        self._scope = _Scope(transaction, observed)
        try:
            yield
        finally:
            self._scope = None

    def consume(self, store: GuardedMatrixStore, device: OlmDevice) -> None:
        scope = self._scope
        if scope is None or scope.transaction.consumed:
            raise MatrixSessionError("permanent")
        transaction = scope.transaction
        transaction.consumed = True
        self._validate(transaction)
        sas = transaction.sas
        if (
            store is not self.store or not transaction.affirmative
            or transaction.prompt is None or not sas.verified or not sas.sas_accepted
            or sas.canceled or transaction.peer.device_id not in sas.verified_devices
            or _peer(device) != transaction.peer or scope.fresh != transaction.peer
        ):
            raise MatrixSessionError("permanent")
