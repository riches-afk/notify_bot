import asyncio
import errno
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Literal, assert_never
from unittest.mock import patch

from relay_engine.application.ctrl_start import StartRequest
from relay_engine.application.ctrl_stop import ManagedStop
from relay_engine.contracts.ctrl_process import ProcessExit
from relay_engine.domain.ctrl_state import CtrlStopRequest
from relay_engine.domain.ctrl_values import CtrlBusy
from relay_engine.infrastructure.ctrl_files import CtrlLock, open_ctrl_files
from relay_engine.infrastructure.ctrl_pidfd import effective_uid
from relay_engine.infrastructure.ctrl_process import CtrlProcesses, VerifiedProcess
from tests.application.ctrl_command_fixture import ControllerCase
from tests.application.ctrl_gated_fixture import gated_start


class CtrlExitRaceTests(ControllerCase):
    def test_completes_stop_when_registered_child_exits_at_pidfd_validation(self) -> None:
        self._stop_at_boundary('pidfd')

    def test_completes_stop_when_reservation_releases_before_process_open(self) -> None:
        self._stop_at_boundary('registration')

    def test_retains_pending_stop_when_proven_exit_reservation_is_still_held(self) -> None:
        self._stop_at_boundary('pidfd-held')

    def test_preserves_unknown_when_released_child_exit_probe_is_denied(self) -> None:
        self._stop_at_boundary('denied')

    def _stop_at_boundary(
        self, stage: Literal['pidfd', 'pidfd-held', 'registration', 'denied'],
    ) -> None:
        # Given a real reserved launch which has not registered during the first observation.
        with (open_ctrl_files(self.workspace, create=True) as files,
              gated_start(files, StartRequest(self.config, wait_seconds=0.01)) as gate,
              ExitStack() as held):
            launch = gate.result.state.launch_id
            original_open = CtrlProcesses.open
            child_status: list[int] = []
            uid_reads = 0

            def release_child() -> None:
                self.assertIsNotNone(files.read(CtrlStopRequest, launch_id=launch))
                self.assertEqual(gate.channel.recv(1), b'F')
                gate.channel.sendall(b'X')
                status = os.waitid(os.P_PID, gate.child.pid, os.WEXITED | os.WNOWAIT)
                assert status is not None
                child_status.append(status.si_status)
                if stage == 'pidfd-held':
                    reservation = held.enter_context(files.lock('reservation', launch_id=launch))
                    self.assertIsInstance(reservation, CtrlLock)

            def uid(pid: int) -> int:
                nonlocal uid_reads
                result = effective_uid(pid)
                uid_reads += 1
                if uid_reads == 2:
                    release_child()
                return result

            @contextmanager
            def open_process(processes: CtrlProcesses, launch_id: str) -> Iterator[VerifiedProcess]:
                if stage in ('registration', 'denied'):
                    release_child()
                if stage == 'denied':
                    held.enter_context(patch(
                        'os.pidfd_open', side_effect=PermissionError(errno.EPERM, 'probe denied'),
                    ))
                with original_open(processes, launch_id) as handle:
                    yield handle

            async def stop() -> None:
                asyncio.get_running_loop().call_soon(gate.channel.sendall, b'R')
                result = await ManagedStop(files).stop(wait_seconds=15)
                # Then kernel completion and the reservation, rather than a timeout, decide stop.
                self.assertEqual(child_status, [0])
                self.assertEqual(gate.child.wait(15), ProcessExit(0))
                with files.lock('reservation', launch_id=launch) as reservation:
                    released = isinstance(reservation, CtrlLock)
                    self.assertEqual(reservation == CtrlBusy('reservation'), stage == 'pidfd-held')
                self.assertEqual(result.reservation_released, released, result)
                match stage:
                    case 'denied':
                        self.assertEqual(result.phase, 'unknown', result)
                        self.assertIsNone(result.exit, result)
                        self.assertFalse(result.stopped, result)
                    case 'pidfd-held':
                        self.assertEqual(result.phase, 'stopping', result)
                        self.assertEqual(result.exit, ProcessExit(None))
                        self.assertFalse(result.stopped or result.reservation_released, result)
                    case 'pidfd' | 'registration':
                        self.assertTrue(result.stopped, result)
                        self.assertEqual(result.exit, ProcessExit(None))
                        self.assertTrue(result.reservation_released, result)
                    case unreachable:
                        assert_never(unreachable)

            # When registration arrives inside the stop loop and real exit races handle acquisition.
            with (patch.object(CtrlProcesses, 'open', open_process),
                  patch('relay_engine.infrastructure.ctrl_process._effective_uid', uid),
                  patch('signal.pidfd_send_signal',
                        side_effect=AssertionError('unexpected signal'))):
                asyncio.run(stop())
