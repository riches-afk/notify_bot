import os
import select
import signal
import subprocess
import sys
from pathlib import Path

from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from tests.application.ctrl_start_fixture import prepared_launch


def test_returns_without_signaling_child_when_real_follow_receives_ctrl_c(tmp_path: Path) -> None:
    # Given an independent detached launch output writer and a foreground log follower.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        path.touch(mode=0o600)
        environment = os.environ | {'PYTHONPATH': os.pathsep.join((str(Path('src').absolute()),
                                                                str(Path.cwd())))}
        program = 'import sys; print("OWNED_READY", flush=True); sys.stdin.readline()'
        with path.open('ab') as output, subprocess.Popen(
            [sys.executable, '-c', program], stdin=subprocess.PIPE, stdout=output,
            stderr=output, start_new_session=True,
        ) as child:
            try:
                with subprocess.Popen(
                    [sys.executable, '-m', 'tests.infrastructure.ctrl_log_follow_harness',
                     str(tmp_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env=environment, start_new_session=True,
                ) as follower:
                    assert follower.stdout is not None
                    assert select.select([follower.stdout], [], [], 10)[0]
                    assert follower.stdout.readline() == b'OWNED_READY\n'
                    # When the foreground process receives the same SIGINT as terminal Ctrl-C.
                    follower.send_signal(signal.SIGINT)
                    stdout, stderr = follower.communicate(timeout=10)
                    # Then follow returns cleanly while the detached writer remains alive.
                    assert (follower.returncode, stdout, stderr) == (0, b'FOLLOW_RETURNED\n', b'')
                    assert child.poll() is None
            finally:
                assert child.stdin is not None
                child.stdin.write(b'\n')
                child.stdin.flush()
                child.communicate(timeout=10)
