import json
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import assert_never

from relay_engine.application.ctrl_command_reports import command_failure
from relay_engine.application.ctrl_diagnostics import diagnostic_report
from relay_engine.domain.ctrl_repair import RepairRequest, RepairResult
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.ctrl_files import CtrlFiles, open_ctrl_files
from relay_engine.infrastructure.ctrl_repair import inspect_repair
from relay_engine.infrastructure.ctrl_repair_prompt import RepairConsent, confirm_repair


def _repair(workspace: Path) -> bool:
    plan = None
    result = RepairResult(completed=())
    consent: RepairConsent = 'unavailable'
    failed = False
    authorized = False
    try:
        with inspect_repair(workspace, RepairRequest()) as plan:
            consent = confirm_repair(plan.preview)
            match consent:
                case 'approved':
                    authorized = True
                    result = plan.apply()
                case 'declined' | 'cancelled' | 'unavailable':
                    pass
                case unreachable:
                    assert_never(unreachable)
    except CtrlError as error:
        failed = True
        result = RepairResult(completed=result.completed, diagnostic=(
            result.diagnostic if result.diagnostic is not None else error.diagnostic))
    cleanup = None if plan is None else plan.cleanup_diagnostic
    success = (authorized and not failed
               and result.diagnostic is None and cleanup is None)
    status = ('failed' if failed or result.diagnostic is not None or cleanup is not None
              else 'completed' if success else consent)
    receipt: dict[str, JsonValue] = {
        'repair': status, 'consent': consent,
        'completed': [action.model_dump(mode='json') for action in result.completed],
    }
    if result.diagnostic is not None:
        receipt['diagnostic'] = diagnostic_report(result.diagnostic)
    if cleanup is not None:
        receipt['cleanup_diagnostic'] = diagnostic_report(cleanup)
    print(json.dumps(receipt), file=sys.stderr, flush=True)
    return success


@contextmanager
def open_setup_files(workspace: Path) -> Iterator[CtrlFiles | None]:
    """Repair only acquisition; the caller's body is never caught or replayed."""
    with ExitStack() as stack:
        try:
            files = stack.enter_context(open_ctrl_files(workspace))
        except CtrlError as error:
            command_failure(error)
            eligible = (error.diagnostic is not None
                        and error.diagnostic.code in ('path_missing', 'path_mode_mismatch'))
            if not eligible or not _repair(workspace):
                files = None
            else:
                try:
                    files = stack.enter_context(open_ctrl_files(workspace))
                except CtrlError as retry_error:
                    print(json.dumps({
                        'repair_continuation': 'failed', 'category': retry_error.category,
                        'diagnostic': (None if retry_error.diagnostic is None else
                                       diagnostic_report(retry_error.diagnostic)),
                    }), file=sys.stderr, flush=True)
                    files = None
        yield files
