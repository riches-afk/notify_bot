import os
from pathlib import Path

import pytest

from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.infrastructure.ctrl_files import open_ctrl_files
from relay_engine.infrastructure.ctrl_logs import MAX_LOG_WINDOW, open_current_log
from tests.application.ctrl_start_fixture import prepared_launch


def test_tails_requested_lines_when_current_launch_has_output(tmp_path: Path) -> None:
    # Given output belonging to a recorded launch.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        path.write_bytes(b''.join(f'line {i}\n'.encode() for i in range(150)))
        path.chmod(0o600)
        # When opening current output; Then the default is exactly the last 100 lines.
        with open_current_log(files) as log:
            assert log is not None
            assert log.tail() == ''.join(f'line {i}\n' for i in range(50, 150))


@pytest.mark.parametrize('lines', [0, 1001, -1])
def test_rejects_limit_when_outside_operator_bounds(tmp_path: Path, lines: int) -> None:
    # Given a recorded launch with empty output.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        path.touch(mode=0o600)
        # When requesting an invalid bound; Then no unrestricted read is possible.
        with open_current_log(files) as log, pytest.raises(CtrlError):
            assert log is not None
            log.tail(lines)


def test_escapes_controls_when_output_contains_ansi_osc_cr_bidi_and_invalid_utf8(
    tmp_path: Path,
) -> None:
    # Given hostile terminal bytes in the owned launch log.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        path.write_bytes(b'\x1b[31mred\x1b]52;c;COPY\x07\r\t\x9b' + '\u202e'.encode() + b'\xff\n')
        path.chmod(0o600)
        # When rendering; Then terminal-affecting characters are visible literal escapes.
        with open_current_log(files) as log:
            assert log is not None
            assert log.tail() == '\\x1b[31mred\\x1b]52;c;COPY\\x07\\x0d\\x09\ufffd\\u202e\ufffd\n'


def test_bounds_read_when_sparse_log_has_a_huge_unterminated_line(tmp_path: Path) -> None:
    # Given a sparse multi-gigabyte log ending in a malformed huge line.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        with path.open('wb') as stream:
            stream.seek(2**32)
            stream.write(b'X' * (MAX_LOG_WINDOW + 1) + b'\nlast\n')
        path.chmod(0o600)
        # When tailing; Then work/output stays bounded while the final complete line survives.
        with open_current_log(files) as log:
            assert log is not None
            rendered = log.tail(2)
            assert rendered.endswith('\nlast\n')
            assert len(rendered) < 5000
            assert '[line truncated]' in rendered


def test_pins_launch_and_decoder_when_reload_and_fragmented_appends_occur(tmp_path: Path) -> None:
    # Given follow has pinned an old launch, even though state later selects another.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        path.write_bytes(b'old\n')
        path.chmod(0o600)
        with open_current_log(files) as log:
            assert log is not None
            log.tail()
            replacement = prepared_launch(files)
            new_path = path.parent.parent / replacement.launch_id / 'output.log'
            new_path.write_bytes(b'NEW LAUNCH\n')
            new_path.chmod(0o600)
            # When UTF-8 and control sequences arrive in fragments at the pinned file.
            with path.open('ab') as stream:
                stream.write(b'\xe6\xb5')
            first = log.read_new()
            with path.open('ab') as stream:
                stream.write(b'\x8b\x1b]52;')
            second = log.read_new()
            with path.open('ab') as stream:
                stream.write(b'BAD\x07\n')
            third = log.read_new()
            # Then decode stays intact and follow never switches to the new launch.
            assert first + second + third == '\u6d4b\\x1b]52;BAD\\x07\n'
            assert log.launch_id == intent.launch_id


@pytest.mark.parametrize('attack', ['symlink', 'hardlink', 'fifo', 'mode', 'metadata'])
def test_rejects_log_when_provenance_or_record_is_unsafe(tmp_path: Path, attack: str) -> None:
    # Given unsafe log provenance or corrupted current metadata.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        target = tmp_path / 'unrelated'
        target.write_text('PRIVATE CANARY')
        target.chmod(0o600)
        if attack == 'symlink':
            path.symlink_to(target)
        elif attack == 'hardlink':
            os.link(target, path)
        elif attack == 'fifo':
            os.mkfifo(path, 0o600)
        else:
            path.touch(mode=0o600)
            if attack == 'mode':
                path.chmod(0o644)
            else:
                (path.parent / 'intent.json').write_bytes(b'{CANARY')
        # When opening; Then fail without displaying unrelated contents or raw metadata.
        with pytest.raises(CtrlError) as raised, open_current_log(files):
            pytest.fail('unsafe log accepted')
        assert 'CANARY' not in str(raised.value)


def test_returns_to_caller_when_foreground_follow_is_interrupted(tmp_path: Path) -> None:
    # Given a foreground viewer and a writer that raises the terminal interrupt.
    with open_ctrl_files(tmp_path, create=True) as files:
        intent = prepared_launch(files)
        path = tmp_path / 'runtime/notify_bot_ctrl/launches' / intent.launch_id / 'output.log'
        path.write_bytes(b'owned\n')
        path.chmod(0o600)
        seen: list[str] = []

        def interrupted(text: str) -> None:
            seen.append(text)
            raise KeyboardInterrupt

        # When follow is interrupted; Then it returns normally with the current output only.
        with open_current_log(files) as log:
            assert log is not None
            log.follow(interrupted)
        assert seen == ['owned\n']


def test_returns_absent_when_no_launch_has_been_recorded(tmp_path: Path) -> None:
    # Given controller storage without a launch.
    # When logs are requested; Then there is no arbitrary path fallback.
    with open_ctrl_files(tmp_path, create=True) as files, open_current_log(files) as log:
        assert log is None
