"""Test-only child. Run only through ctrl_process_fixture; no provider or Runtime work."""

import argparse
import json
import os
import signal
import socket
from pathlib import Path
from types import FrameType

import relay_engine
from relay_engine.domain.ctrl_state import CtrlChild
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_spawn import inherited_reservation
from relay_engine.infrastructure.runtime_identity import process_identity


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--launch-id', required=True)
    parser.add_argument('--reservation-fd', type=int, required=True)
    args = parser.parse_args()
    with socket.socket(socket.AF_UNIX) as channel, open_ctrl_files(args.workspace) as files:
        channel.settimeout(15)
        with files._directory(args.launch_id) as descriptor:
            channel.connect(f'/proc/self/fd/{descriptor}/fixture.sock')

        def stopped(signum: int, frame: FrameType | None) -> None:
            channel.sendall(b'T')

        signal.signal(signal.SIGTERM, stopped)
        reservation = inherited_reservation(files, args.launch_id, args.reservation_fd)
        files.write(CtrlChild(
            version=1, workspace=files.workspace, launch_id=args.launch_id,
            identity=process_identity(os.getpid()), effective_uid=os.geteuid(),
            reservation=reservation.identity, status='registered', registered_at_ms=1,
        ), reservation)
        descriptors = []
        for entry in Path('/proc/self/fd').iterdir():
            try:
                descriptors.append(os.readlink(entry))
            except FileNotFoundError:
                continue
        assert relay_engine.__file__ is not None
        receipt = {
            'cwd': os.getcwd(), 'sid': os.getsid(0), 'pid': os.getpid(),
            'stdin_eof': os.read(0, 1) == b'', 'descriptors': descriptors,
            'import_root': str(Path(relay_engine.__file__).parent.parent),
            'reservation_inheritable': os.get_inheritable(reservation.descriptor),
        }
        print('running stopped exit_code=0', flush=True)
        channel.sendall(json.dumps(receipt).encode() + b'\n')
        assert channel.recv(1) == b'X'
        # Deliberately keep the reservation open through interpreter exit.
        return 23


if __name__ == '__main__':
    raise SystemExit(main())
