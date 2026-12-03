import codecs
import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from threading import Event
from typing import Final

from relay_engine.domain.ctrl_diagnostics import DiagnosticResource, RecordDetail
from relay_engine.domain.ctrl_state import CtrlChild, CtrlIntent, CtrlState
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.runtime_status import FileIdentity
from relay_engine.infrastructure.ctrl_files import CtrlFiles
from relay_engine.infrastructure.ctrl_fs_diagnostics import (
    ctrl_resource,
    filesystem_error,
    record_error,
)
from relay_engine.infrastructure.ctrl_security import (
    descriptor_identity,
    private_descriptor,
    require_identity,
)

MAX_LOG_WINDOW: Final = 262_144
MAX_LOG_LINE: Final = 4096


def escape_terminal(text: str) -> str:
    """Keep newline and printable text; render terminal controls as literal escapes."""
    return ''.join(char if char == '\n' or char.isprintable() else (
        f'\\x{ord(char):02x}' if ord(char) <= 255 else f'\\u{ord(char):04x}'
    ) for char in text)


@dataclass(frozen=True, slots=True)
class _LogBinding:
    files: CtrlFiles
    intent: CtrlIntent
    directory: FileIdentity
    output: FileIdentity


class LaunchLog:
    """A foreground reader pinned to one recorded launch and output inode until close."""

    def __init__(self, binding: _LogBinding, descriptor: int) -> None:
        self.binding = binding
        self.descriptor = descriptor
        self.position = 0
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self.line_width = 0
        self.truncated = False

    @property
    def launch_id(self) -> str:
        return self.binding.intent.launch_id

    @property
    def resource(self) -> DiagnosticResource:
        return ctrl_resource('output.log', self.launch_id)

    def _size(self) -> int:
        if self.binding.files.read(CtrlIntent, launch_id=self.launch_id) != self.binding.intent:
            raise record_error(self.resource, 'validate',
                               RecordDetail(code='record_binding_mismatch'), category='binding')
        with self.binding.files._directory(self.launch_id) as directory:
            require_identity(directory, self.binding.directory)
            with private_descriptor(directory, 'output.log', resource=self.resource) as current:
                require_identity(current, self.binding.output, self.resource)
                require_identity(self.descriptor, self.binding.output, self.resource)
                try:
                    return os.fstat(current).st_size
                except OSError as error:
                    raise filesystem_error(self.resource, 'stat', error=error,
                                           category='record') from None

    def _render(self, raw: bytes) -> str:
        output: list[str] = []
        for char in self.decoder.decode(raw):
            if char == '\n':
                output.append('\n')
                self.line_width = 0
                self.truncated = False
            elif not self.truncated:
                rendered = escape_terminal(char)
                if self.line_width + len(rendered) > MAX_LOG_LINE:
                    output.append('[line truncated]')
                    self.truncated = True
                else:
                    output.append(rendered)
                    self.line_width += len(rendered)
        return ''.join(output)

    def tail(self, lines: int = 100) -> str:
        if not 1 <= lines <= 1000:
            raise CtrlError('record')
        size = self._size()
        start = max(0, size - MAX_LOG_WINDOW)
        try:
            raw = os.pread(self.descriptor, size - start, start)
        except OSError as error:
            raise filesystem_error(self.resource, 'read', error=error, category='record') from None
        if len(raw) != size - start:
            raise record_error(self.resource, 'read', RecordDetail(code='record_inconsistent'))
        self.position = size
        self.decoder.reset()
        self.line_width = 0
        self.truncated = False
        segments = raw.split(b'\n')
        trailing = raw.endswith(b'\n')
        if trailing:
            segments.pop()
        selected = b'\n'.join(segments[-lines:]) + (b'\n' if trailing else b'')
        return self._render(selected)

    def read_new(self) -> str:
        size = self._size()
        if size < self.position:
            raise record_error(self.resource, 'read', RecordDetail(code='record_binding_mismatch'),
                               category='binding')
        omitted = size - self.position > MAX_LOG_WINDOW
        start = max(self.position, size - MAX_LOG_WINDOW)
        if omitted:
            self.decoder.reset()
            self.line_width = 0
            self.truncated = False
        try:
            raw = os.pread(self.descriptor, size - start, start)
        except OSError as error:
            raise filesystem_error(self.resource, 'read', error=error, category='record') from None
        if len(raw) != size - start:
            raise record_error(self.resource, 'read', RecordDetail(code='record_inconsistent'))
        self.position = size
        return ('\n[earlier log bytes omitted]\n' if omitted else '') + self._render(raw)

    def follow(self, write: Callable[[str], None], lines: int = 100) -> None:
        try:
            write(self.tail(lines))
            wake = Event()
            while True:
                text = self.read_new()
                if text:
                    write(text)
                wake.wait(0.1)
        except KeyboardInterrupt:
            return


@contextmanager
def open_current_log(files: CtrlFiles) -> Iterator[LaunchLog | None]:
    state = files.read(CtrlState)
    if state is None:
        yield None
        return
    intent = files.read(CtrlIntent, launch_id=state.launch_id)
    if intent is None or intent.mode != 'detached':
        raise record_error(ctrl_resource('intent.json', state.launch_id), 'validate',
                           RecordDetail(code='record_binding_mismatch'), category='binding')
    files.read(CtrlChild, launch_id=state.launch_id)
    with ExitStack() as stack:
        directory = stack.enter_context(files._directory(state.launch_id))
        stack.enter_context(private_descriptor(directory, 'reservation.lock',
                            resource=ctrl_resource('reservation.lock', state.launch_id)))
        resource = ctrl_resource('output.log', state.launch_id)
        descriptor = stack.enter_context(private_descriptor(directory, 'output.log',
                                                           resource=resource))
        binding = _LogBinding(files, intent,
                              descriptor_identity(directory, ctrl_resource('', state.launch_id)),
                              descriptor_identity(descriptor, resource))
        yield LaunchLog(binding, descriptor)
