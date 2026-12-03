from enum import StrEnum
from typing import Annotated, Literal, assert_never

from pydantic import Field

from relay_engine.domain.ctrl_diagnostics import (
    DiagnosticResource,
    DiagnosticValue,
    ObservedEffects,
)
from relay_engine.domain.ctrl_diagnostics_codes import (
    DiagnosticOperation,
    DiagnosticStage,
    NextAction,
    OsCause,
)
from relay_engine.domain.ctrl_values import ErrorCategory
from relay_engine.domain.delivery_errors import DeliveryErrorCode, delivery_error_summary
from relay_engine.domain.errors import SendErrorCategory
from relay_engine.domain.inbox import StorageErrorCategory
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixVerificationCancelCode,
    MatrixVerificationPhase,
    MatrixVerificationReason,
)
from relay_engine.domain.polling import SchedulerErrorCode, SourceErrorCode
from relay_engine.domain.routing_errors import RoutingErrorCode


class ConfigurationReason(StrEnum):
    FILE_MISSING = 'configuration file does not exist or is not a file'
    FILE_UNREADABLE = 'configuration file could not be read'
    BASE_INVALID = 'invalid base configuration'
    YAML_INVALID = 'invalid or unsafe YAML'
    YAML_DEPTH = 'JSON nesting exceeds the maximum depth'
    YAML_VALUES = 'configuration YAML must contain JSON-compatible values'
    YAML_UNICODE = 'YAML strings must contain valid Unicode scalar values'
    YAML_NUMBERS = 'JSON numbers must be finite'
    DATABASE_PATH = 'a local database file path is required'
    LOG_OPEN = 'cannot open log file'
    LOG_PATH = 'a nonblank log file path without NUL is required'
    VALUE_INVALID = 'invalid value'
    ROOT_REQUIRED = 'existing private Matrix root is required'
    CLIENT_UNKNOWN = 'unknown managed Matrix client'
    LIFECYCLE_UNAVAILABLE = 'managed Matrix lifecycle is unavailable or retired'
    CREDENTIALS_UNREADABLE = 'ready credentials could not be read'
    CREDENTIALS_BINDING = 'credentials do not match configuration'
    CRYPTO_INVALID = 'registered crypto metadata is invalid'
    REFERENCES_CONFLICT = 'conflicting credential reference names'
    CLIENT_ID = 'a canonical Matrix client ID is required'
    CLIENT_REQUIRED = 'one configured Matrix client is required'
    MATRIX_REQUIRED = 'Matrix root configuration is required'
    MATRIX_OPTIONS = 'invalid Matrix options'
    IDENTITIES_UNREADABLE = 'registered Matrix identities could not be read'
    CRYPTO_OPTION = 'managed Matrix options forbid crypto_store_path'
    TARGET_BINDING = 'target must belong to the Matrix client'
    TARGET_ENABLED = 'target must belong to an enabled Matrix client'
    TARGET_REQUIRED = 'a configured Matrix target is required'
    TARGET_ONE = 'one configured Matrix target is required'
    SECRET_MISSING = 'required environment variable is unset'
    SECRET_REFERENCE = 'expected ${ENV:NAME} secret reference'
    ROOM_REFERENCE = 'Matrix room reference is not supplied by ready credentials'
    PROXY_CREDENTIAL = 'proxy credential is unavailable'
    PROXY_ASCII = 'proxy credential must contain 1 to 255 ASCII bytes'
    LEASE_MARGIN = 'must exceed timeout plus margin'
    UNKNOWN_CLIENT = 'unknown client id'
    UNKNOWN_TARGET = 'unknown target id'
    SOURCE_PROXY = 'source plugin does not support the configured proxy'
    CLIENT_PROXY = 'client plugin does not support the configured proxy'
    PLUGIN_UNKNOWN = 'plugin is not registered'


type ConfigurationField = Annotated[
    str, Field(min_length=1, max_length=160, pattern=r'^[A-Za-z0-9_.-]+$'),
]
type EnvironmentName = Annotated[
    str, Field(min_length=1, max_length=160, pattern=r'^[A-Za-z_][A-Za-z0-9_]*$'),
]
type RetrySeconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class ConfigurationDetail(DiagnosticValue):
    code: Literal['configuration_invalid'] = 'configuration_invalid'
    field: ConfigurationField
    reason: ConfigurationReason
    environment_name: EnvironmentName | None = None


class UnavailableConfigurationDetail(DiagnosticValue):
    code: Literal['configuration_details_unavailable'] = 'configuration_details_unavailable'


class SettingsDetail(DiagnosticValue):
    code: Literal['settings_invalid'] = 'settings_invalid'


class StorageDetail(DiagnosticValue):
    code: Literal['storage_failed'] = 'storage_failed'
    category: StorageErrorCategory


class RuntimeStateDetail(DiagnosticValue):
    code: Literal['runtime_state_failed'] = 'runtime_state_failed'
    category: Literal['ownership', 'identity', 'snapshot', 'publication']


class DeliveryDetail(DiagnosticValue):
    code: Literal['delivery_failed'] = 'delivery_failed'
    error_code: DeliveryErrorCode
    category: SendErrorCategory
    retry_after_seconds: RetrySeconds | None = None


class SourceDetail(DiagnosticValue):
    code: Literal['source_failed'] = 'source_failed'
    error_code: SourceErrorCode


class SchedulerDetail(DiagnosticValue):
    code: Literal['scheduler_failed'] = 'scheduler_failed'
    error_code: SchedulerErrorCode


class RoutingDetail(DiagnosticValue):
    code: Literal['routing_failed'] = 'routing_failed'
    error_code: RoutingErrorCode


class MatrixStorageDetail(DiagnosticValue):
    code: Literal['matrix_storage_failed'] = 'matrix_storage_failed'
    reason: Literal['filesystem', 'locked', 'exclusive', 'state', 'binding', 'retired', 'changed']


class MatrixSessionDetail(DiagnosticValue):
    code: Literal['matrix_session_failed'] = 'matrix_session_failed'
    category: SendErrorCategory
    retry_after_seconds: RetrySeconds | None = None


class MatrixVerificationDetail(DiagnosticValue):
    code: Literal['matrix_verification_failed'] = 'matrix_verification_failed'
    reason: MatrixVerificationReason
    phase: MatrixVerificationPhase | None = None
    origin: Literal['local', 'peer'] | None = None
    cancel_code: MatrixVerificationCancelCode | None = None


class ControllerDetail(DiagnosticValue):
    code: Literal['controller_failed'] = 'controller_failed'
    category: ErrorCategory


type CliDetail = Annotated[
    ConfigurationDetail | UnavailableConfigurationDetail | SettingsDetail | StorageDetail
    | RuntimeStateDetail | DeliveryDetail | SourceDetail | SchedulerDetail | RoutingDetail
    | MatrixStorageDetail | MatrixSessionDetail | MatrixVerificationDetail | ControllerDetail,
    Field(discriminator='code'),
]


class CliDiagnostic(DiagnosticValue):
    stage: DiagnosticStage
    operation: DiagnosticOperation
    resource: DiagnosticResource
    detail: CliDetail
    os_cause: OsCause | None = None
    effects: ObservedEffects = Field(default_factory=ObservedEffects)
    next_action: NextAction | None = None


def cli_diagnostic_summary(detail: CliDetail) -> str:
    match detail:
        case ConfigurationDetail(field=field, reason=ConfigurationReason.SECRET_MISSING,
                                 environment_name=str() as name):
            return f'invalid configuration at {field}: environment variable {name} is unset'
        case ConfigurationDetail(field=field, reason=reason):
            return f'invalid configuration at {field}: {reason}'
        case UnavailableConfigurationDetail():
            return 'configuration validation failed; details unavailable'
        case SettingsDetail():
            return 'operation settings are invalid; details unavailable'
        case StorageDetail(category=category):
            return f'storage operation failed: {category}'
        case RuntimeStateDetail(category=category):
            return f'runtime state operation failed: {category}'
        case DeliveryDetail(error_code=code):
            return delivery_error_summary(code)
        case SourceDetail(error_code=source_code):
            return f'source operation failed: {source_code}'
        case SchedulerDetail(error_code=scheduler_code):
            return f'scheduler operation failed: {scheduler_code}'
        case RoutingDetail(error_code=routing_code):
            return f'routing operation failed: {routing_code}'
        case MatrixStorageDetail(reason=storage_reason):
            return f'Matrix storage operation failed: {storage_reason}'
        case MatrixSessionDetail(category=session_category):
            return f'Matrix session failed: {session_category}; details unavailable'
        case MatrixVerificationDetail(reason=verification_reason):
            return f'Matrix verification failed: {verification_reason}'
        case ControllerDetail(category=controller_category):
            return f'controller operation failed: {controller_category}; details unavailable'
        case unreachable:
            assert_never(unreachable)
