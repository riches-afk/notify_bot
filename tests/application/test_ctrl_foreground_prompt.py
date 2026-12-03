import signal
import termios
from pathlib import Path

from tests.application.ctrl_console_fixture import ConsoleLaunch
from tests.application.ctrl_console_fixture import established_console_process as console_process


def test_restores_console_without_password_leak_when_foreground_prompt_is_cancelled(
    tmp_path: Path,
) -> None:
    # Given the real console and a hidden foreground prompt at the subprocess boundary.
    harness = Path(__file__).with_name('ctrl_prompt_harness.py')
    with console_process(ConsoleLaunch(tmp_path, ('-c', 'relay.yaml'),
                                       entry=(str(harness),))) as child:
        child.prompt()
        child.send(b'config check\r')
        child.until(b'Password: ')
        attributes = termios.tcgetattr(child.master)
        assert attributes[3] & termios.ICANON
        assert not attributes[3] & termios.ECHO
        # When Ctrl-C cancels hidden input before physical child exit.
        child.send(b'CTRL_PASSWORD_CANARY')
        child.process.send_signal(signal.SIGINT)
        child.prompt()
        child.command('help logs', b'notify_bot_ctrl logs')
        # Then terminal rendering resumes and hidden bytes never reach output or history.
        assert b'CTRL_PASSWORD_CANARY' not in child.raw
        history = tmp_path / 'runtime/notify_bot_ctrl/history.jsonl'
        assert b'CTRL_PASSWORD_CANARY' not in history.read_bytes()
        assert child.finish() == 0
