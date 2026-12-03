import json
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Protocol, assert_never

from relay_engine.application.ctrl_command_reports import command_failure
from relay_engine.application.ctrl_diagnostics import diagnostic_report
from relay_engine.application.ctrl_settings import read_settings
from relay_engine.application.ctrl_syntax import LocalArguments
from relay_engine.domain.ctrl_commands import Command
from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic
from relay_engine.domain.ctrl_repair import RepairRequest, RepairResult
from relay_engine.domain.ctrl_state import CtrlState
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.ctrl_files import CtrlFiles, open_ctrl_files
from relay_engine.infrastructure.ctrl_repair import inspect_repair
from relay_engine.infrastructure.ctrl_repair_prompt import RepairConsent, confirm_repair


class RepairPreparation(Protocol):
    def verify(self) -> None: ...

    def annotate(self, diagnostic: CtrlDiagnostic) -> CtrlDiagnostic: ...


def _repair(
    workspace: Path, request: RepairRequest | None = None,
    preparation: RepairPreparation | None = None,
) -> RepairResult | None:
    plan = None
    result = RepairResult(completed=())
    consent: RepairConsent = 'unavailable'
    failed = False
    authorized = False
    try:
        with inspect_repair(workspace, request or RepairRequest()) as plan:
            consent = confirm_repair(plan.preview)
            match consent:
                case 'approved':
                    authorized = True
                    if preparation is not None:
                        preparation.verify()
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
        receipt['diagnostic'] = diagnostic_report(
            result.diagnostic if preparation is None else preparation.annotate(result.diagnostic))
    if cleanup is not None:
        receipt['cleanup_diagnostic'] = diagnostic_report(
            cleanup if preparation is None else preparation.annotate(cleanup))
    print(json.dumps(receipt), file=sys.stderr, flush=True)
    return result if success else None


def continuation_failure(error: CtrlError) -> None:
    print(json.dumps({
        'repair_continuation': 'failed', 'category': error.category,
        'diagnostic': (None if error.diagnostic is None else diagnostic_report(error.diagnostic)),
    }), file=sys.stderr, flush=True)


def probe_settings(files: CtrlFiles, command: Command | None, arguments: LocalArguments) -> None:
    if command is None:
        read_settings(files)
        return
    match command.kind:
        case 'legacy' | 'start' | 'preflight' | 'config_use' | 'settings':
            read_settings(files)
        case 'stop' | 'wait' | 'reload':
            if arguments.wait_seconds is None:
                read_settings(files)
        case 'process_status':
            if files.read(CtrlState) is None:
                read_settings(files)
        case 'exit':
            if arguments.stop and arguments.wait_seconds is None:
                read_settings(files)
        case 'help' | 'history' | 'history_clear' | 'logs' | 'recover':
            pass
        case unreachable:
            assert_never(unreachable)


@contextmanager
def open_setup_files(
    workspace: Path, probe: Callable[[CtrlFiles], None] | None = None,
) -> Iterator[CtrlFiles | None]:
    """Repair only acquisition; the caller's body is never caught or replayed."""
    with ExitStack() as stack:
        try:
            files = stack.enter_context(open_ctrl_files(workspace))
            if probe is not None:
                probe(files)
        except CtrlError as error:
            command_failure(error)
            eligible = (error.diagnostic is not None
                        and error.diagnostic.code in ('path_missing', 'path_mode_mismatch'))
            if not eligible or _repair(workspace) is None:
                files = None
            else:
                try:
                    files = stack.enter_context(open_ctrl_files(workspace))
                    if probe is not None:
                        probe(files)
                except CtrlError as retry_error:
                    continuation_failure(retry_error)
                    files = None
        yield files
