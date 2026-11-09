import os
import subprocess
import sys
from pathlib import Path
from unittest import TestCase

from relay_engine.domain.runtime_status import FileIdentity, RuntimeStateError
from relay_engine.infrastructure.runtime_identity import process_identity, start_ticks


class RuntimeIdentityTests(TestCase):
    def test_identifies_process_when_linux_public_provenance_is_available(self) -> None:
        """Given this live process; When probing; Then match public Linux identities."""
        pid = os.getpid()

        identity = process_identity(pid)

        self.assertEqual(identity.pid, pid)
        self.assertEqual(identity.boot_id,
                         Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        self.assertGreater(identity.start_ticks, 0)
        for name, actual in (('pid', identity.pid_namespace), ('time', identity.time_namespace)):
            stat = Path(f'/proc/{pid}/ns/{name}').stat()
            self.assertEqual(actual, FileIdentity(stat.st_dev, stat.st_ino))

    def test_parses_last_parenthesis_when_comm_contains_spaces_and_parentheses(self) -> None:
        """Given an ambiguous comm field; When parsing; Then use the real stat suffix."""
        raw = b'17 (odd ) (name)) S ' + b'0 ' * 18 + b'12345 0\n'

        actual = start_ticks(raw, 17)

        self.assertEqual(actual, 12345)

    def test_rejects_stat_when_pid_state_or_starttime_is_invalid(self) -> None:
        """Given malformed/dead process data; When parsing; Then expose only safe errors."""
        valid = b'17 (name) S ' + b'0 ' * 18 + b'12345 0'
        cases = (b'', b'17 name S 0', valid.replace(b'17 ', b'18 ', 1),
                 valid.replace(b') S ', b') Z '), valid.replace(b') S ', b') X '),
                 valid.replace(b'12345', b'-1'), valid.replace(b'12345', b'abc'),
                 b'17 (name) S 1', valid.replace(b') S ', b') SS '),
                 valid.replace(b') S 0 ', b') S junk '))

        for raw in cases:
            with self.subTest(raw=raw), self.assertRaises(RuntimeStateError) as raised:
                start_ticks(raw, 17)
            self.assertEqual(raised.exception.category, 'identity')

    def test_rejects_process_when_child_is_a_real_zombie(self) -> None:
        """Given an exited unreaped child; When probing; Then never report it alive."""
        child = subprocess.Popen([sys.executable, '-c', 'pass'])
        try:
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)

            with self.assertRaises(RuntimeStateError) as raised:
                process_identity(child.pid)

            self.assertEqual(raised.exception.category, 'identity')
        finally:
            child.wait(timeout=5)

    def test_rejects_process_when_pid_has_exited_and_been_reaped(self) -> None:
        """Given a reaped child; When probing; Then normalize proc disappearance."""
        child = subprocess.Popen([sys.executable, '-c', 'pass'])
        child.wait(timeout=5)

        with self.assertRaises(RuntimeStateError) as raised:
            process_identity(child.pid)

        self.assertEqual(str(raised.exception), 'runtime state operation failed: identity')

    def test_identifies_child_when_real_proc_comm_contains_closing_parentheses(self) -> None:
        """Given a Linux child with ambiguous comm; When probing; Then retain actual start ticks."""
        script = ('from pathlib import Path; import sys; '
                  'Path("/proc/self/comm").write_text("odd ) name)"); '
                  'print("ready", flush=True); sys.stdin.read(1)')
        with subprocess.Popen([sys.executable, '-c', script],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            assert child.stdout is not None and child.stdin is not None
            self.assertEqual(child.stdout.readline(), b'ready\n')
            raw = Path(f'/proc/{child.pid}/stat').read_bytes()

            identity = process_identity(child.pid)

            self.assertIn(b'(odd ) name))', raw)
            self.assertEqual(identity.start_ticks, start_ticks(raw, child.pid))
            child.stdin.write(b'x')
            child.stdin.flush()
            child.wait(timeout=5)
