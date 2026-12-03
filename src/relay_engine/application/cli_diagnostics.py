import json
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, assert_never

from relay_engine.application.ctrl_diagnostics import diagnostic_report
from relay_engine.domain.cli_diagnostics import (
    CliDetail,
    CliDiagnostic,
    ConfigurationDetail,
    ConfigurationReason,
    ControllerDetail,
    DeliveryDetail,
    MatrixSessionDetail,
    MatrixStorageDetail,
    MatrixVerificationDetail,
    RoutingDetail,
    RuntimeStateDetail,
    SchedulerDetail,
    SettingsDetail,
    SourceDetail,
    StorageDetail,
    UnavailableConfigurationDetail,
    cli_diagnostic_summary,
)
from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic, DiagnosticResource
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.domain.models import JsonValue
from relay_engine.domain.polling import SchedulerError, SourceError
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.domain.runtime_status import RuntimeStateError

type CliError = (
    ConfigurationError | ValueConstraintError | SendError | StorageError | RuntimeStateError
    | MatrixStorageError | MatrixSessionError | MatrixVerificationError | CtrlError
    | SourceError | SchedulerError | RoutingError
)

_CONFIGURATION_REASONS: Final[Mapping[str, frozenset[ConfigurationReason]]] = MappingProxyType({
    'config': frozenset({ConfigurationReason.FILE_MISSING, ConfigurationReason.FILE_UNREADABLE,
                         ConfigurationReason.BASE_INVALID}),
    'yaml': frozenset({ConfigurationReason.YAML_INVALID, ConfigurationReason.YAML_DEPTH,
                       ConfigurationReason.YAML_VALUES, ConfigurationReason.YAML_UNICODE,
                       ConfigurationReason.YAML_NUMBERS}),
    'storage.sqlite_path': frozenset({ConfigurationReason.DATABASE_PATH}),
    'engine.log_file': frozenset({ConfigurationReason.LOG_OPEN}),
    'config.engine.log_file': frozenset({ConfigurationReason.VALUE_INVALID}),
    'matrix.base_path': frozenset({ConfigurationReason.ROOT_REQUIRED}),
    'matrix_credentials': frozenset({
        ConfigurationReason.CLIENT_UNKNOWN, ConfigurationReason.LIFECYCLE_UNAVAILABLE,
        ConfigurationReason.CREDENTIALS_UNREADABLE, ConfigurationReason.CREDENTIALS_BINDING,
        ConfigurationReason.CRYPTO_INVALID, ConfigurationReason.REFERENCES_CONFLICT,
    }),
    'client_id': frozenset({ConfigurationReason.CLIENT_ID, ConfigurationReason.CLIENT_REQUIRED}),
    'target_id': frozenset({ConfigurationReason.TARGET_BINDING, ConfigurationReason.TARGET_ENABLED,
                           ConfigurationReason.TARGET_REQUIRED, ConfigurationReason.TARGET_ONE}),
    'matrix': frozenset({ConfigurationReason.MATRIX_REQUIRED, ConfigurationReason.MATRIX_OPTIONS,
                        ConfigurationReason.IDENTITIES_UNREADABLE,
                        ConfigurationReason.CRYPTO_OPTION}),
})
_TAG_FIELD: Final = re.compile(r'sources\.[0-9]+\.options\.exclude_tag_ids(?:\.[0-9]+)?')
_SECRET_FIELD: Final = re.compile(
    r'(?:targets\.[0-9]+\.destination\.url_env|network\.proxy\.(?:username_env|password_env))',
)
_MISSING_SECRET: Final = re.compile(r'environment variable [A-Za-z_][A-Za-z0-9_]* is unset')


def _configuration_detail(
    error: ConfigurationError,
) -> ConfigurationDetail | UnavailableConfigurationDetail:
    for reason in _CONFIGURATION_REASONS.get(error.path, frozenset()):
        if error.reason == reason:
            return ConfigurationDetail(
                field=error.path,
                reason=(ConfigurationReason.LOG_PATH
                        if error.path == 'config.engine.log_file' else reason),
            )
    if (len(error.path) <= 160 and _TAG_FIELD.fullmatch(error.path)
            and error.reason == ConfigurationReason.VALUE_INVALID):
        return ConfigurationDetail(field=error.path, reason=ConfigurationReason.VALUE_INVALID)
    if len(error.path) <= 160 and _SECRET_FIELD.fullmatch(error.path):
        if _MISSING_SECRET.fullmatch(error.reason):
            return ConfigurationDetail(field=error.path, reason=ConfigurationReason.SECRET_MISSING)
        reasons = ((ConfigurationReason.SECRET_REFERENCE, ConfigurationReason.ROOM_REFERENCE)
                   if error.path.startswith('targets.') else
                   (ConfigurationReason.SECRET_REFERENCE, ConfigurationReason.PROXY_CREDENTIAL,
                    ConfigurationReason.PROXY_ASCII))
        for reason in reasons:
            if error.reason == reason:
                return ConfigurationDetail(field=error.path, reason=reason)
    return UnavailableConfigurationDetail()


def configuration_message(error: ConfigurationError) -> str:
    return cli_diagnostic_summary(_configuration_detail(error))


def _detail(error: CliError) -> CliDetail | CtrlDiagnostic:
    match error:
        case ConfigurationError():
            return _configuration_detail(error)
        case ValueConstraintError():
            return SettingsDetail()
        case SendError():
            return DeliveryDetail(error_code=error.code, category=error.category,
                                  retry_after_seconds=error.retry_after_seconds)
        case StorageError():
            return StorageDetail(category=error.category)
        case RuntimeStateError():
            return RuntimeStateDetail(category=error.category)
        case MatrixStorageError():
            return MatrixStorageDetail(reason=error.reason)
        case MatrixSessionError():
            return MatrixSessionDetail(category=error.category,
                                       retry_after_seconds=error.retry_after_seconds)
        case MatrixVerificationError():
            return MatrixVerificationDetail(reason=error.reason, phase=error.phase,
                                            origin=error.origin, cancel_code=error.cancel_code)
        case CtrlError():
            return (ControllerDetail(category=error.category) if error.diagnostic is None
                    else error.diagnostic)
        case SourceError():
            return SourceDetail(error_code=error.code)
        case SchedulerError():
            return SchedulerDetail(error_code=error.code)
        case RoutingError():
            return RoutingDetail(error_code=error.code)
        case unreachable:
            assert_never(unreachable)


def cli_error_report(error: CliError) -> dict[str, JsonValue]:
    detail = _detail(error)
    match detail:
        case CtrlDiagnostic():
            return diagnostic_report(detail)
        case ConfigurationDetail(field=field):
            resource = DiagnosticResource(kind='log_file' if field == 'engine.log_file'
                                          else 'config_file')
        case UnavailableConfigurationDetail() | SettingsDetail():
            resource = DiagnosticResource(kind='config_file')
        case StorageDetail() | RuntimeStateDetail():
            resource = DiagnosticResource(kind='database')
        case (MatrixStorageDetail() | MatrixSessionDetail() | MatrixVerificationDetail()
              | DeliveryDetail() | SourceDetail() | ControllerDetail() | SchedulerDetail()
              | RoutingDetail()):
            resource = DiagnosticResource(kind='observation')
        case unreachable:
            assert_never(unreachable)
    value = CliDiagnostic(stage='foreground', operation='observe', resource=resource, detail=detail)
    report = {'code': detail.code, 'summary': cli_diagnostic_summary(detail),
              **value.model_dump(mode='json', exclude_none=True)}
    match error:
        case ConfigurationError(diagnostic=metadata) | ValueConstraintError(diagnostic=metadata):
            if metadata is not None:
                report.update(metadata.model_dump(
                    mode='json', exclude_none=True, exclude={'detail'},
                ))
        case (SendError() | StorageError() | RuntimeStateError() | MatrixStorageError()
              | MatrixSessionError() | MatrixVerificationError() | CtrlError() | SourceError()
              | SchedulerError() | RoutingError()):
            pass
        case unreachable_error:
            assert_never(unreachable_error)
    return report


def cli_error_text(error: CliError, leading: str) -> str:
    return leading + '\n' + json.dumps(cli_error_report(error), ensure_ascii=True) + '\n'
