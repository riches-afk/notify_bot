import asyncio
import json
import os
import sys
import termios
from pathlib import Path

from relay_engine.infrastructure.ctrl_completion import CtrlCompletion
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_terminal import CtrlTerminal


def receipt(line: str | None) -> None:
    attributes = termios.tcgetattr(sys.stdin.fileno())
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        running = False
    else:
        running = True
    print('RECEIPT ' + json.dumps({
        'line': line, 'canonical': bool(attributes[3] & termios.ICANON),
        'echo': bool(attributes[3] & termios.ECHO), 'event_loop': running,
        'columns': os.get_terminal_size().columns,
    }, ensure_ascii=True), flush=True)


def main() -> None:
    workspace = Path(sys.argv[1])
    count = int(sys.argv[2])
    with open_ctrl_files(workspace, create=True) as files:
        terminal = CtrlTerminal(files, CtrlCompletion(workspace))
        for _ in range(count):
            try:
                line = terminal.read_command()
            except EOFError:
                receipt(None)
                break
            receipt(line)
            if '--handoff' in sys.argv:
                print('HANDOFF ' + input('canonical> '), flush=True)
        print('HISTORY ' + json.dumps(terminal.history_lines()), flush=True)


if __name__ == '__main__':
    main()
