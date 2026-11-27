import atexit
import socket
import sys
from pathlib import Path

from relay_engine.cli_ctrl_child import main
from relay_engine.infrastructure.ctrl_files import open_ctrl_files


def finalized(channel: socket.socket) -> None:
    channel.sendall(b'F')
    while True:
        message = channel.recv(1)
        if message in (b'X', b''):
            return
        if message == b'Q':
            channel.sendall(b'A')


with open_ctrl_files(Path(sys.argv[2])) as files:
    channel = socket.socket(socket.AF_UNIX)
    with files._directory(sys.argv[4]) as directory:
        channel.connect(f'/proc/self/fd/{directory}/gate.sock')
    channel.settimeout(30)
    atexit.register(finalized, channel)
    if channel.recv(1) != b'R':
        raise SystemExit(1)
    raise SystemExit(main(sys.argv[1:]))
