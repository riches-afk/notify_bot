from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic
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
    return {
        'code': diagnostic.code, 'summary': diagnostic_summary(diagnostic.code),
        **diagnostic.model_dump(mode='json', exclude_none=True),
    }
