import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from stat import S_ISDIR
from typing import assert_never

from pydantic import ValidationError

from relay_engine.domain.ctrl_diagnostics import CtrlDiagnostic
from relay_engine.domain.ctrl_repair import (
    DirectoryBinding,
    RepairAction,
    RepairPreview,
    RepairRequest,
    RepairResult,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.ctrl_repair_inspect import Inspection
from relay_engine.infrastructure.ctrl_repair_pins import (
    ROOT,
    Pin,
    Pins,
    evidence,
    os_failure,
    refusal,
)
from relay_engine.infrastructure.runtime_files import FILE_FLAGS, file_identity


class RepairPlan:
    """Single-attempt capability, valid only inside inspect_repair's descriptor-owning context."""

    def __init__(self, pins: Pins, preview: RepairPreview) -> None:
        self._pins = pins
        self._preview = preview
        self._active = True
        self._attempted = False
        self.result: RepairResult | None = None
        self.cleanup_diagnostic: CtrlDiagnostic | None = None

    @property
    def preview(self) -> RepairPreview:
        return self._preview

    def _absences(self, completed: list[RepairAction]) -> None:
        finished = {action.path for action in completed}
        for item in self.preview.observations:
            if item.evidence is None and item.path not in finished:
                parent_path, _, name = item.path.rpartition('/')
                parent = self._pins.nodes.get(parent_path or '.')
                if parent is not None:
                    self._pins.path, self._pins.operation = item.path, 'lstat'
                    try:
                        os.stat(name, dir_fd=parent.descriptor, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    raise refusal(item.path, 'path_changed')

    def _execute(self, action: RepairAction, completed: list[RepairAction]) -> None:
        pins = self._pins
        pins.path = action.path
        parent_path, _, name = action.path.rpartition('/')
        parent = pins.nodes[parent_path or '.']
        match action.operation:
            case 'chmod':
                target = pins.nodes[action.path]
                pins.operation = 'chmod'
                os.fchmod(target.descriptor, action.mode)
                completed.append(action)
                pins.changed_mode(target, action.mode)
            case 'mkdir':
                pins.operation = 'mkdir'
                os.mkdir(name, action.mode, dir_fd=parent.descriptor)
                completed.append(action)
                created = pins.capture(action.path)
                if created is None:
                    raise refusal(action.path, 'path_changed')
                target = created
                pins.changed_directory(parent)
            case 'create_lock':
                if action.path == f'{ROOT}/controller.lock':
                    pins.operation = 'read'
                    if os.listdir(parent.descriptor):
                        raise refusal(parent.path, 'path_changed')
                pins.operation = 'open'
                descriptor = os.open(name, FILE_FLAGS | os.O_RDWR | os.O_CREAT | os.O_EXCL,
                                     action.mode, dir_fd=parent.descriptor)
                pins.descriptors.append((action.path, descriptor))
                completed.append(action)
                target = Pin(action.path, descriptor, parent.descriptor, name,
                             evidence(os.fstat(descriptor)))
                pins.held.append(target)
                pins.nodes[action.path] = target
                pins.lock(target)
                pins.changed_directory(parent)
            case unreachable:
                assert_never(unreachable)
        if target.observed.mode != action.mode:
            pins.operation = 'chmod'
            os.fchmod(target.descriptor, action.mode)
            pins.changed_mode(target, action.mode)
        if action.before is None and parent.path in pins.listings:
            pins.listings[parent.path] = tuple(sorted((*pins.listings[parent.path], name)))
        pins.path, pins.operation = action.path, 'fsync'
        os.fsync(target.descriptor)
        os.fsync(parent.descriptor)

    def apply(self) -> RepairResult:
        """Attempt exactly the preview; preserve completed changes and stop on the first failure."""
        if not self._active or self._attempted:
            return RepairResult(completed=(), diagnostic=refusal('.', 'path_changed').diagnostic)
        self._attempted = True
        completed: list[RepairAction] = []
        bindings: list[DirectoryBinding] = []
        try:
            self._pins.check()
            self._absences(completed)
            for action in self.preview.actions:
                self._pins.check()
                self._absences(completed)
                self._execute(action, completed)
            self._pins.check()
            for path, pin in self._pins.nodes.items():
                self._pins.path, self._pins.operation = path, 'stat'
                info = os.fstat(pin.descriptor)
                if S_ISDIR(info.st_mode):
                    bindings.append(DirectoryBinding(path=path, identity=file_identity(info)))
        except OSError as error:
            failure = os_failure(self._pins.path, self._pins.operation, error)
            self.result = RepairResult(completed=tuple(completed), diagnostic=failure.diagnostic)
        except CtrlError as error:
            self.result = RepairResult(completed=tuple(completed), diagnostic=error.diagnostic)
        else:
            self.result = RepairResult(completed=tuple(completed), bindings=tuple(bindings))
        return self.result


@contextmanager
def inspect_repair(
    workspace: Path, request: RepairRequest | None = None,
) -> Iterator[RepairPlan]:
    """Inspect without mutation; retain pins and nonblocking admission until context exit."""
    pins = Pins()
    plan = None
    completed = False
    try:
        try:
            pins.workspace(workspace)
            plan = RepairPlan(pins, Inspection(pins, request or RepairRequest()).preview())
        except OSError as error:
            raise os_failure(pins.path, pins.operation, error) from None
        except (ValueConstraintError, ValidationError):
            raise refusal('.', 'path_type_mismatch') from None
        yield plan
        completed = True
    finally:
        if plan is not None:
            plan._active = False
        failure = pins.close()
        if failure is not None:
            if plan is not None:
                plan.cleanup_diagnostic = failure.diagnostic
            if (completed and (plan is None or plan.result is None
                               or plan.result.diagnostic is None)):
                raise failure
