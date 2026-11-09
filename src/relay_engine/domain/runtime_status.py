from dataclasses import dataclass
from re import fullmatch
from typing import Annotated, ClassVar, Literal, assert_never

from pydantic import BeforeValidator, ConfigDict

from relay_engine.domain.delivery_errors import DeliveryErrorCode
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.routing_errors import RoutingErrorCode

type RuntimePhase = Literal["starting", "running", "stopping", "failed", "stopped"]
type RepositoryOperation = Literal[
    "commit_batch", "complete_routing", "fail_routing", "finish_success", "finish_failure",
    "reject_delivery", "release_unstarted", "recover_expired_claims",
]


def _nonnegative(*values: int) -> None:
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueConstraintError("runtime measurements must be nonnegative integers")


def _identifier(value: str) -> None:
    if fullmatch(r"[A-Za-z0-9_-]+", value) is None:
        raise ValueConstraintError("runtime identities must be safe nonempty identifiers")


def _version(value: int) -> Literal[1]:
    if type(value) is not int or value != 1:
        raise ValueConstraintError("runtime snapshot version must be integer 1")
    return 1


@dataclass(frozen=True, slots=True)
class FileIdentity:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    device: int
    inode: int

    def __post_init__(self) -> None:
        _nonnegative(self.device, self.inode)


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    boot_id: str
    pid: int
    start_ticks: int
    pid_namespace: FileIdentity
    time_namespace: FileIdentity

    def __post_init__(self) -> None:
        _identifier(self.boot_id)
        _nonnegative(self.pid, self.start_ticks)
        if self.pid == 0:
            raise ValueConstraintError("runtime process identity requires a positive PID")


@dataclass(frozen=True, slots=True)
class SessionObservation:
    """Process-local lifecycle state retaining the original, potentially falsy exception."""

    phase: RuntimePhase
    error: BaseException | None
    drained: bool


@dataclass(frozen=True, slots=True)
class RepositoryOutcome:
    """One acknowledged call; affected is operation-specific, not remote success or all-time totals.

    For commit_batch, affected means inserted events and offered supplies the input size.
    Correlation IDs are log fields, never metric labels; omitted metadata remains unknown.
    """

    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    operation: RepositoryOperation
    affected: int
    event_id: str | None = None
    source_id: str | None = None
    route_id: str | None = None
    target_id: str | None = None
    delivery_id: str | None = None
    attempt_no: int | None = None
    offered: int | None = None
    error_code: DeliveryErrorCode | RoutingErrorCode | None = None

    def __post_init__(self) -> None:
        _nonnegative(self.affected)
        for identity in (self.event_id, self.source_id, self.route_id,
                         self.target_id, self.delivery_id):
            if identity is not None:
                _identifier(identity)
        if self.attempt_no is not None:
            _nonnegative(self.attempt_no)
            if self.attempt_no == 0:
                raise ValueConstraintError("repository attempt ordinal must be positive")
        match self.operation:
            case "commit_batch":
                if self.offered is not None:
                    _nonnegative(self.offered)
                    if self.offered < self.affected:
                        raise ValueConstraintError("inserted events must not exceed offered events")
            case ("complete_routing" | "fail_routing" | "finish_success" | "finish_failure"
                  | "reject_delivery" | "release_unstarted" | "recover_expired_claims"):
                if self.offered is not None:
                    raise ValueConstraintError("only batch commits have an offered event count")
            case unreachable:
                assert_never(unreachable)

    @property
    def duplicates(self) -> int | None:
        return None if self.offered is None else self.offered - self.affected


@dataclass(frozen=True, slots=True)
class OperationCount:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    operation: RepositoryOperation
    calls: int
    affected: int

    def __post_init__(self) -> None:
        _nonnegative(self.calls, self.affected)


@dataclass(frozen=True, slots=True)
class SourceStatus:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    source_id: str
    last_success_at_ms: int | None

    def __post_init__(self) -> None:
        _identifier(self.source_id)
        if self.last_success_at_ms is not None:
            _nonnegative(self.last_success_at_ms)


@dataclass(frozen=True, slots=True)
class TelemetrySample:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    as_of_ms: int
    operations: tuple[OperationCount, ...]
    sources: tuple[SourceStatus, ...]

    def __post_init__(self) -> None:
        _nonnegative(self.as_of_ms)
        if type(self.operations) is not tuple or type(self.sources) is not tuple:
            raise ValueConstraintError("runtime telemetry collections must be immutable tuples")
        if len({item.operation for item in self.operations}) != len(self.operations):
            raise ValueConstraintError("runtime operation counts must be unique")
        if len({item.source_id for item in self.sources}) != len(self.sources):
            raise ValueConstraintError("runtime source inventory must be unique")


@dataclass(frozen=True, slots=True)
class RuntimeSnapshot:
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(extra="forbid", strict=True)
    version: Annotated[Literal[1], BeforeValidator(_version)]
    run_id: str
    identity: ProcessIdentity
    database: FileIdentity
    config_hash: str
    phase: RuntimePhase
    sampled_at_ms: int
    sampled_boottime_ns: int
    telemetry: TelemetrySample

    def __post_init__(self) -> None:
        _version(self.version)
        _identifier(self.run_id)
        _nonnegative(self.sampled_at_ms, self.sampled_boottime_ns)
        if fullmatch(r"[0-9a-f]{64}", self.config_hash) is None:
            raise ValueConstraintError("runtime config_hash must be a lowercase SHA-256 hex digest")


@dataclass(slots=True)
class RuntimeStateError(Exception):
    """Mutable so contextlib can restore traceback while preserving exception identity."""

    category: Literal["ownership", "identity", "snapshot", "publication"]

    def __str__(self) -> str:
        match self.category:
            case "ownership":
                return "runtime state operation failed: ownership"
            case "identity":
                return "runtime state operation failed: identity"
            case "snapshot":
                return "runtime state operation failed: snapshot"
            case "publication":
                return "runtime state operation failed: publication"
            case unreachable:
                assert_never(unreachable)
