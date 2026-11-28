import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from unittest.mock import patch

from relay_engine.cli_ctrl import main

original = subprocess.Popen


def gated_spawn(
    args: Sequence[str], *, cwd: Path, env: Mapping[str, str], shell: bool,
    close_fds: bool, pass_fds: tuple[int, ...],
) -> subprocess.Popen[bytes]:
    script = Path(__file__).with_name('ctrl_foreground_child.py').absolute()
    return original(
        (*args[:2], str(script), *args[4:]), cwd=cwd, env=env, shell=shell,
        close_fds=close_fds, pass_fds=pass_fds,
    )


if __name__ == '__main__':
    with patch('relay_engine.infrastructure.ctrl_foreground.subprocess.Popen', gated_spawn):
        raise SystemExit(main())
