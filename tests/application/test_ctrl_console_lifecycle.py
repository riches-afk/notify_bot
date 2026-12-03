import json
import signal
from pathlib import Path

import pytest

from relay_engine.application.ctrl_start import StartRequest
from relay_engine.domain.ctrl_state import CtrlChild, CtrlState
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_process import CtrlProcesses
from tests.application.ctrl_console_fixture import ConsoleLaunch, managed_workspace
from tests.application.ctrl_console_fixture import established_console_process as console_process
from tests.application.ctrl_console_watch import watch_opens
from tests.application.ctrl_gated_fixture import gated_start
from tests.application.ctrl_start_fixture import minimal_config
from tests.application.ctrl_stop_fixture import ready_gate


@pytest.mark.parametrize('exit_line', [b'quit\r', b'\x04'])
def test_leaves_managed_child_alive_when_console_exits_then_reopens(
    tmp_path: Path, exit_line: bytes,
) -> None:
    # Given an actual ready managed child started from the REPL.
    with managed_workspace(tmp_path) as config:
        with console_process(ConsoleLaunch(tmp_path, ('-c', 'runtime/config.yaml'))) as child:
            child.prompt()
            child.command('start --wait-seconds 10', b'"ready": true')
            # When leaving by quit or EOF; Then only the console process exits.
            assert child.finish(exit_line) == 0
        assert b'managed launch may still be active' in child.raw
        with open_ctrl_files(tmp_path) as files:
            state = files.read(CtrlState)
            assert state is not None
            registration = files.read(CtrlChild, launch_id=state.launch_id)
            assert registration is not None
            with CtrlProcesses(files).open(state.launch_id) as handle:
                assert handle.wait(0) is None
        config.unlink()
        # When reopening after YAML deletion; Then the recorded binding still stops physically.
        with console_process(ConsoleLaunch(tmp_path)) as reopened:
            reopened.prompt()
            reopened.command('process status', b'"process": "running"')
            reopened.command('stop --wait-seconds 10', b'"reservation_released": true')
            assert reopened.finish() == 0


def test_stays_at_prompt_when_exit_stop_waits_on_real_interpreter_finalizer(tmp_path: Path) -> None:
    # Given a real registered Runtime with a controlled interpreter finalizer.
    (tmp_path / 'runtime').mkdir(mode=0o700)
    with open_ctrl_files(tmp_path, create=True) as files, ready_gate(files) as gate, \
            console_process(ConsoleLaunch(tmp_path)) as child:
        child.prompt()
        # When exit --stop times out after Runtime drain; Then the console stays usable.
        child.send(b'exit --stop --wait-seconds 0.1\r')
        assert gate.channel.recv(1) == b'F'
        child.until(b'use wait')
        child.prompt()
        gate.channel.sendall(b'Q')
        assert gate.channel.recv(1) == b'A'
        assert gate.child.wait(0) is None
        # When physical exit is released; Then wait settles and exit --stop can leave.
        state = files.read(CtrlState)
        assert state is not None
        request = (tmp_path / 'runtime/notify_bot_ctrl/launches'
                   / state.launch_id / 'stop-request.json')
        with watch_opens(request) as observing:
            child.send(b'wait --wait-seconds 10\r')
            observing.wait(3)
            gate.channel.sendall(b'X')
        child.until(b'"physical_exit": true')
        child.prompt()
        assert gate.child.wait(15) is not None
        assert child.finish(b'exit --stop --wait-seconds 1\r') == 0


def test_cancels_only_wait_observer_when_ctrl_c_interrupts_pending_start(tmp_path: Path) -> None:
    # Given a real reserved child held before registration and an actual console.
    (tmp_path / 'runtime').mkdir(mode=0o700)
    config = minimal_config(tmp_path)
    with open_ctrl_files(tmp_path, create=True) as files, \
            gated_start(files, StartRequest(config, wait_seconds=0.01)) as gate, \
            console_process(ConsoleLaunch(tmp_path)) as child:
        child.prompt()
        # When wait has opened its durable observation and receives Ctrl-C.
        with watch_opens(tmp_path / 'runtime/notify_bot_ctrl/state.json') as observing:
            child.send(b'wait --wait-seconds 60\r')
            observing.wait(3)
            child.process.send_signal(signal.SIGINT)
        child.until(b'controller observation interrupted')
        child.prompt()
        # Then the pending child/reservation and interrupted phase survive without replay.
        state = files.read(CtrlState)
        assert state is not None and state.phase == 'interrupted'
        assert gate.child.wait(0) is None
        child.command('process status', b'"process": "unknown"')
        assert child.finish() == 0


def test_returns_from_log_follow_when_ctrl_c_leaves_recorded_child_alive(tmp_path: Path) -> None:
    # Given actual captured output for a child started by this console.
    with managed_workspace(tmp_path), console_process(
        ConsoleLaunch(tmp_path, ('-c', 'runtime/config.yaml')),
    ) as child:
        child.prompt()
        child.command('start --wait-seconds 10', b'"ready": true')
        state = json.loads((tmp_path / 'runtime/notify_bot_ctrl/state.json').read_bytes())
        output = tmp_path / 'runtime/notify_bot_ctrl/launches' / state['launch_id'] / 'output.log'
        with output.open('ab') as stream:
            stream.write(b'FOLLOW_MARKER\x1b]52;c;SAFE\x07\n')
        # When the explicit foreground viewer is interrupted at its real output.
        child.send(b'logs --follow\r')
        child.until(b'FOLLOW_MARKER\\x1b]52;c;SAFE\\x07')
        child.process.send_signal(signal.SIGINT)
        child.prompt()
        # Then the exact detached child is alive and can still be stopped explicitly.
        with (open_ctrl_files(tmp_path) as files,
              CtrlProcesses(files).open(state['launch_id']) as handle):
            assert handle.wait(0) is None
        child.command('stop --wait-seconds 10', b'"reservation_released": true')
        assert child.finish() == 0
