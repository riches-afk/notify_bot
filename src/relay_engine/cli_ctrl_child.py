import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from relay_engine.application.cli_diagnostics import cli_error_text
from relay_engine.application.ctrl_child import prepare_child
from relay_engine.bootstrap import run
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.domain.inbox import StorageError
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.polling import SchedulerError, SourceError
from relay_engine.domain.routing_errors import RoutingError
from relay_engine.domain.runtime_status import RuntimeStateError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--launch-id', required=True)
    parser.add_argument('--reservation-fd', type=int, required=True)
    args = parser.parse_args(argv)
    try:
        child = prepare_child(args.workspace, args.launch_id, args.reservation_fd)
        run(Path(child.intent.config_path), managed=child.hooks)
    except (CtrlError, ConfigurationError, ValueConstraintError, StorageError, RuntimeStateError,
            MatrixStorageError, SendError, SourceError, SchedulerError, RoutingError) as error:
        print(cli_error_text(error, 'managed runtime failed'), file=sys.stderr, end='')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
