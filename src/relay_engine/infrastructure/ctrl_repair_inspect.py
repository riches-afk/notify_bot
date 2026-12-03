from pathlib import PurePosixPath
from typing import Final

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.ctrl_repair import (
    PathObservation,
    RepairAction,
    RepairPreview,
    RepairRequest,
)
from relay_engine.domain.ctrl_values import Identifier
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.runtime_status import FileIdentity
from relay_engine.infrastructure.ctrl_repair_pins import ROOT, Pin, Pins, refusal
from relay_engine.infrastructure.matrix_storage import ROOT_LOCK_NAME

_ROOT_FILES: Final = ('controller.lock', 'history.lock', 'foreground.lock',
                      'settings.json', 'state.json', 'history.jsonl')
_LAUNCH_FILES: Final = ('intent.json', 'child.json', 'stop-request.json', 'output.log')


class Inspection:
    def __init__(self, pins: Pins, request: RepairRequest) -> None:
        self.pins = pins
        self.request = request
        self.actions: dict[str, RepairAction] = {}
        self.observations: dict[str, PathObservation] = {}
        self.first_use = False
        self.history_known = False

    def mode(self, pin: Pin, mode: int) -> None:
        self.observations[pin.path] = PathObservation(path=pin.path, evidence=pin.observed)
        if pin.observed.mode != mode:
            self.actions[pin.path] = RepairAction(
                operation='chmod', path=pin.path, before=pin.observed, mode=mode)

    def directory(self, path: str, *, create: bool = True) -> Pin | None:
        if path == '.':
            raise refusal(path, 'path_type_mismatch')
        for component in reversed(PurePosixPath(path).parents):
            if str(component) != '.' and str(component) not in self.observations:
                self.directory(str(component), create=create)
        if path in self.observations:
            pin = self.pins.nodes.get(path)
            if pin is None and not create:
                raise refusal(path, 'path_missing')
            return pin
        pin = self.pins.capture(path)
        self.observations[path] = PathObservation(
            path=path, evidence=None if pin is None else pin.observed)
        if pin is None:
            if not create:
                raise refusal(path, 'path_missing')
            self.actions[path] = RepairAction(operation='mkdir', path=path, before=None, mode=0o700)
        else:
            self.mode(pin, 0o700)
        return pin

    def file(self, path: str, *, required: bool = False) -> Pin | None:
        pin = self.pins.capture(path, directory=False)
        self.observations[path] = PathObservation(
            path=path, evidence=None if pin is None else pin.observed)
        if pin is None:
            if required:
                raise refusal(path, 'path_missing')
            return None
        self.mode(pin, 0o600)
        if path.endswith('.lock'):
            self.pins.lock(pin)
        return pin

    def controller(self) -> None:
        root = self.directory(ROOT)
        names = () if root is None else self.pins.listing(ROOT)
        self.first_use = not names
        if self.first_use:
            if self.request.launch_ids:
                raise refusal(f'{ROOT}/launches', 'path_missing')
            for name in ('controller.lock', 'history.lock'):
                path = f'{ROOT}/{name}'
                self.observations[path] = PathObservation(path=path, evidence=None)
                self.actions[path] = RepairAction(
                    operation='create_lock', path=path, before=None, mode=0o600)
            self.directory(f'{ROOT}/launches')
            return
        for name in _ROOT_FILES:
            self.file(f'{ROOT}/{name}', required=name in ('controller.lock', 'history.lock'))
        self.history_known = 'state.json' in names or 'history.jsonl' in names
        launches = self.directory(f'{ROOT}/launches', create=set(names) <= {
            'controller.lock', 'history.lock', 'foreground.lock'})
        if launches is not None:
            launch_names = self.pins.listing(launches.path)
            self.history_known = self.history_known or bool(launch_names)
            for name in launch_names:
                try:
                    TypeAdapter(Identifier).validate_python(name, strict=True)
                except (ValueConstraintError, ValidationError):
                    raise refusal(launches.path, 'path_type_mismatch') from None
                self.launch(name)
        if any(f'{ROOT}/launches/{name}' not in self.pins.nodes
               for name in self.request.launch_ids):
            raise refusal(f'{ROOT}/launches', 'path_missing')

    def launch(self, name: str) -> None:
        path = f'{ROOT}/launches/{name}'
        selected = name in self.request.launch_ids
        pin = self.pins.capture(path)
        if pin is None:
            raise refusal(path, 'path_changed')
        self.observations[path] = PathObservation(path=path, evidence=pin.observed)
        if selected:
            self.mode(pin, 0o700)
        elif pin.observed.mode != 0o700:
            raise refusal(path, 'path_mode_mismatch', pin.observed)
        self.pins.listing(path)
        reservation = self.file(f'{path}/reservation.lock', required=True)
        if not selected and reservation is not None and reservation.observed.mode != 0o600:
            raise refusal(reservation.path, 'path_mode_mismatch', reservation.observed)
        if selected:
            for filename in _LAUNCH_FILES:
                self.file(f'{path}/{filename}')

    def configured(self) -> None:
        database, matrix = self.request.database, self.request.matrix
        for target in (database, matrix):
            if target is not None and (target.path == 'runtime' or target.path == '.'
                    or PurePosixPath(target.path).is_relative_to(ROOT)
                    or PurePosixPath(ROOT).is_relative_to(target.path)):
                raise refusal(target.path, 'path_type_mismatch')
        if (database is not None and matrix is not None
                and (PurePosixPath(database.path).is_relative_to(matrix.path)
                     or PurePosixPath(matrix.path).is_relative_to(database.path))):
            raise refusal(database.path, 'path_type_mismatch')
        if database is not None:
            if (PurePosixPath(database.path).is_relative_to('runtime/matrix')
                    or any(part in ('crypto', 'credential')
                           for part in PurePosixPath(database.path).parts)):
                raise refusal(database.path, 'path_type_mismatch')
            create = not (database.history_known or self.history_known
                          or database.bound_identity is not None)
            pin = self.directory(database.path, create=create)
            if pin is not None:
                self.binding(pin, database.bound_identity)
                self.database_locks(pin)
        if matrix is not None:
            if any(part in ('crypto', 'credential') for part in PurePosixPath(matrix.path).parts):
                raise refusal(matrix.path, 'path_type_mismatch')
            pin = self.directory(matrix.path, create=(matrix.bound_identity is None
                and matrix.first_use_authorized and matrix.registered_clients == ()))
            if pin is not None:
                self.binding(pin, matrix.bound_identity)
                names = self.pins.listing(pin.path)
                if names or matrix.registered_clients:
                    gate = self.pins.capture(f'{pin.path}/{ROOT_LOCK_NAME}', directory=False)
                    if gate is None:
                        raise refusal(pin.path, 'path_missing')
                    if gate.observed.mode != 0o600:
                        raise refusal(gate.path, 'path_mode_mismatch', gate.observed)
                    self.pins.lock(gate)

    def database_locks(self, pin: Pin) -> None:
        for name in self.pins.listing(pin.path):
            if name.startswith('.') and name.endswith('.runtime'):
                path = f'{pin.path}/{name}'
                directory = self.pins.capture(path)
                if directory is None:
                    raise refusal(path, 'path_changed')
                lock = self.pins.capture(f'{path}/owner.lock', directory=False)
                if lock is None:
                    raise refusal(f'{path}/owner.lock', 'path_missing')
                if directory.observed.mode != 0o700 or lock.observed.mode != 0o600:
                    raise refusal(path, 'path_mode_mismatch')
                self.pins.lock(lock)

    @staticmethod
    def binding(pin: Pin, expected: FileIdentity | None) -> None:
        if expected is not None and pin.observed.identity != expected:
            raise refusal(pin.path, 'path_changed', pin.observed)

    def preview(self) -> RepairPreview:
        self.controller()
        self.configured()
        for binding in self.request.bindings:
            if binding.path == '.':
                self.binding(self.pins.nodes['.'], binding.identity)
                continue
            for component in (*reversed(PurePosixPath(binding.path).parents),
                              PurePosixPath(binding.path)):
                path = str(component)
                if path not in self.pins.nodes and self.pins.capture(path) is None:
                    raise refusal(path, 'path_missing')
            self.binding(self.pins.nodes[binding.path], binding.identity)
        self.pins.check()
        observations = dict(self.observations)
        for path, pin in self.pins.nodes.items():
            observations[path] = PathObservation(path=path, evidence=pin.observed)
        return RepairPreview(actions=tuple(self.actions.values()),
                             observations=tuple(observations.values()),
                             first_use_initialization=self.first_use)
