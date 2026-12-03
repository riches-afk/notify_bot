from typing import assert_never

from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import (
    CtrlDiagnostic,
    FilesystemDetail,
    ObservationDetail,
    ProcessDetail,
    RecordDetail,
)
from relay_engine.domain.ctrl_diagnostics_codes import diagnostic_summary
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.models import JsonValue


def enrich_error[Error: CtrlError | ProcessError](
    error: Error, diagnostic: CtrlDiagnostic,
) -> Error:
    """Attach missing context in place, preserving the exception and its first diagnosis."""
    if error.diagnostic is None:
        error.diagnostic = diagnostic
    return error


def diagnostic_report(diagnostic: CtrlDiagnostic) -> dict[str, JsonValue]:
    summary = diagnostic_summary(diagnostic.code)
    match diagnostic.detail:
        case FilesystemDetail(code='path_mode_mismatch',
                              expected_mode=expected_mode, actual_mode=actual_mode):
            expected = 'unknown' if expected_mode is None else f'{expected_mode:04o}'
            observed = 'unknown' if actual_mode is None else f'{actual_mode:04o}'
            summary += f'; expected {expected}; observed {observed}'
        case FilesystemDetail(code='path_owner_mismatch',
                              expected_uid=expected_uid, actual_uid=actual_uid):
            expected = 'unknown' if expected_uid is None else str(expected_uid)
            observed = 'unknown' if actual_uid is None else str(actual_uid)
            summary += f'; expected UID {expected}; observed UID {observed}'
        case FilesystemDetail() | RecordDetail() | ProcessDetail() | ObservationDetail():
            pass
        case unreachable:
            assert_never(unreachable)
    return {
        'code': diagnostic.code, 'summary': summary,
        **diagnostic.model_dump(mode='json', exclude_none=True),
    }
