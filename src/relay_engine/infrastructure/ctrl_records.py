import json
import os
from collections.abc import Callable, Mapping
from typing import Final, assert_never
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.ctrl_state import (
    ControllerRecord,
    CtrlChild,
    CtrlIntent,
    CtrlRecord,
    CtrlSettings,
    CtrlState,
    CtrlStopRequest,
)
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.ctrl_security import private_descriptor
from relay_engine.infrastructure.runtime_files import FILE_FLAGS

MAX_RECORD_BYTES: Final = 65_536
RECORD_NAMES: Final[Mapping[type[CtrlRecord], str]] = {
    CtrlSettings: 'settings.json', CtrlState: 'state.json', CtrlIntent: 'intent.json',
    CtrlChild: 'child.json', CtrlStopRequest: 'stop-request.json',
}


def _unique(pairs: list[tuple[str, JsonValue]]) -> JsonValue:
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise CtrlError('record')
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise CtrlError('record')


def _depth(value: JsonValue, level: int = 0) -> None:
    if level > 16:
        raise CtrlError('record')
    match value:
        case dict():
            for child in value.values():
                _depth(child, level + 1)
        case list():
            for child in value:
                _depth(child, level + 1)
        case str() | int() | float() | bool() | None:
            return
        case unreachable:
            assert_never(unreachable)


def decode_record[T: ControllerRecord](raw: bytes, model: type[T]) -> T:
    if len(raw) > MAX_RECORD_BYTES:
        raise CtrlError('record')
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique, parse_constant=_constant)
        _depth(parsed)
        return TypeAdapter(model).validate_json(raw, strict=True)
    except (ValueError, ValidationError, RecursionError):
        raise CtrlError('record') from None


def read_record[T: ControllerRecord](directory: int, model: type[T]) -> T | None:
    try:
        with private_descriptor(directory, RECORD_NAMES[model]) as descriptor:
            before = os.fstat(descriptor)
            if before.st_size > MAX_RECORD_BYTES:
                raise CtrlError('record')
            raw = bytearray()
            while len(raw) <= MAX_RECORD_BYTES:
                chunk = os.read(descriptor, MAX_RECORD_BYTES + 1 - len(raw))
                if not chunk:
                    break
                raw.extend(chunk)
            after = os.fstat(descriptor)
            if (len(raw) != before.st_size or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns):
                raise CtrlError('record')
            return decode_record(bytes(raw), model)
    except FileNotFoundError:
        return None
    except OSError:
        raise CtrlError('record') from None


def publish_record(directory: int, record: ControllerRecord, check: Callable[[], None]) -> None:
    raw = TypeAdapter(type(record)).dump_json(record, warnings='error')
    decode_record(raw, type(record))
    name = f'.record-{uuid4().hex}'
    pending = True
    try:
        descriptor = os.open(name, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600, dir_fd=directory)
        try:
            with private_descriptor(directory, name):
                view = memoryview(raw)
            while view:
                written = os.write(descriptor, view)
                if written == 0:
                    raise CtrlError('publication')
                view = view[written:]
            os.fsync(descriptor)
            check()
            os.replace(name, RECORD_NAMES[type(record)],
                       src_dir_fd=directory, dst_dir_fd=directory)
            pending = False
            os.fsync(directory)
        finally:
            os.close(descriptor)
            if pending:
                os.unlink(name, dir_fd=directory)
    except OSError:
        raise CtrlError('publication') from None
