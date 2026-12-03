import asyncio
from pathlib import Path
from typing import assert_never
from unittest.mock import patch

from relay_engine.application.ctrl_readiness import StartReadiness, observe_start_readiness
from relay_engine.application.ctrl_reload import ManagedReload, ReloadRequest
from relay_engine.contracts.ctrl_process import ProcessController
from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic
from relay_engine.domain.ctrl_state import CtrlChild
from relay_engine.infrastructure.ctrl_files import CtrlFiles, open_ctrl_files
from tests.application.ctrl_reload_fixture import running


def test_reports_pending_when_replacement_readiness_finishes_after_whole_deadline(
    tmp_path: Path,
) -> None:
    # Given real replacement readiness and a clock advanced to the whole-operation boundary.
    with open_ctrl_files(tmp_path, create=True) as files, running(files) as (processes, old):
        async def scenario() -> None:
            loop = asyncio.get_running_loop()
            clock = loop.time
            expired_at = clock() + 61
            late = False

            def now() -> float:
                return expired_at if late else clock()

            async def readiness(
                store: CtrlFiles, controller: ProcessController, launch_id: str,
            ) -> StartReadiness:
                nonlocal late
                observed = await observe_start_readiness(store, controller, launch_id)
                match observed:
                    case CtrlChild():
                        if launch_id != old.state.launch_id:
                            late = True
                    case CtrlDiagnostic():
                        pass
                    case unreachable:
                        assert_never(unreachable)
                return observed

            # When a real readiness sample completes only after the original reload budget.
            with (patch.object(loop, 'time', now),
                  patch('relay_engine.application.ctrl_start.observe_start_readiness', readiness)):
                result = await ManagedReload(files, processes).reload(ReloadRequest())
            # Then that command times out pending, even though a later wait may observe readiness.
            assert late and not result.ready and result.action == 'wait'
            assert result.replacement is not None and result.replacement.exit is None
            assert result.replacement.child is not None
            assert result.replacement.child.readiness is not None
            diagnostic = result.replacement.diagnostic
            assert diagnostic is not None and diagnostic.code == 'observation_deadline'
            assert diagnostic.stage == 'reload_replacement'
            assert diagnostic.effects.previous_stopped is True
            assert diagnostic.effects.replacement_started is True
            assert diagnostic.effects.stop_request_written is True
        asyncio.run(scenario())
