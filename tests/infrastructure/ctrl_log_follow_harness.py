import sys
from pathlib import Path

from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_logs import open_current_log


def write(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


if __name__ == '__main__':
    with open_ctrl_files(Path(sys.argv[1])) as files, open_current_log(files) as log:
        assert log is not None
        log.follow(write)
    print('FOLLOW_RETURNED', flush=True)
