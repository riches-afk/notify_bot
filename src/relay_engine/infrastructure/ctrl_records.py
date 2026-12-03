import json
import os
import sys
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Final, assert_never
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.ctrl_diagnostics import DiagnosticResource, ObservedEffects, RecordDetail
from relay_engine.domain.ctrl_diagnostics_codes import DiagnosticOperation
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
from relay_engine.infrastructure.ctrl_fs_diagnostics import (
    closing_descriptor,
    ctrl_resource,
    filesystem_error,
    parent_resource,
    record_error,
    resource_stage,
)
from relay_engine.infrastructure.ctrl_security import (
    descriptor_identity,
    descriptor_stat,
    private_descriptor,
    require_identity,
)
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


def decode_record[T: ControllerRecord](
    raw: bytes, model: type[T], resource: DiagnosticResource | None = None,
) -> T:
    selected = resource if resource is not None else ctrl_resource(RECORD_NAMES[model])
    if len(raw) > MAX_RECORD_BYTES:
        raise record_error(selected, 'read', RecordDetail(
            code='record_too_large', size_bytes=len(raw), limit_bytes=MAX_RECORD_BYTES))
    try:
        parsed: JsonValue = json.loads(raw, object_pairs_hook=_unique, parse_constant=_constant)
    except CtrlError as error:
        if error.diagnostic is None:
            error.diagnostic = record_error(selected, 'decode',
                                           RecordDetail(code='record_invalid_json')).diagnostic
        raise
    except (ValueError, RecursionError):
        raise record_error(selected, 'decode', RecordDetail(code='record_invalid_json')) from None
    try:
        _depth(parsed)
    except CtrlError as error:
        if error.diagnostic is None:
            error.diagnostic = record_error(selected, 'validate',
                                           RecordDetail(code='record_invalid_schema')).diagnostic
        raise
    if isinstance(parsed, dict):
        version = parsed.get('version')
        if type(version) is int and version != 2:
            raise record_error(selected, 'validate', RecordDetail(
                code='record_version_unsupported',
                observed_version=version if 0 <= version <= 2**31 - 1 else None))
    try:
        return TypeAdapter(model).validate_json(raw, strict=True)
    except ValidationError:
        raise record_error(selected, 'validate',
                           RecordDetail(code='record_invalid_schema')) from None


def read_record[T: ControllerRecord](
    directory: int, model: type[T], *, resource: DiagnosticResource | None = None,
) -> T | None:
    selected = resource if resource is not None else ctrl_resource(RECORD_NAMES[model])
    with ExitStack() as stack:
        try:
            descriptor = stack.enter_context(private_descriptor(
                directory, RECORD_NAMES[model], optional=True, resource=selected))
        except FileNotFoundError:
            return None
        before = descriptor_stat(descriptor, selected)
        try:
            if before.st_size > MAX_RECORD_BYTES:
                raise record_error(selected, 'read', RecordDetail(
                    code='record_too_large', size_bytes=before.st_size,
                    limit_bytes=MAX_RECORD_BYTES))
            raw = bytearray()
            while len(raw) <= MAX_RECORD_BYTES:
                chunk = os.read(descriptor, MAX_RECORD_BYTES + 1 - len(raw))
                if not chunk:
                    break
                raw.extend(chunk)
            after = descriptor_stat(descriptor, selected)
            if (len(raw) != before.st_size or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns):
                raise record_error(selected, 'read', RecordDetail(code='record_inconsistent'))
            return decode_record(bytes(raw), model, selected)
        except OSError as error:
            raise filesystem_error(selected, 'read', error=error, category='record') from None


@dataclass(frozen=True, slots=True)
class RecordPublication:
    name: str
    raw: bytes
    resource: DiagnosticResource


def publish_bytes(directory: int, record: RecordPublication, check: Callable[[], None]) -> None:
    prefix = '.history-' if record.name == 'history.jsonl' else '.record-'
    name = f'{prefix}{uuid4().hex}'
    replaced = False
    operation: DiagnosticOperation = 'open'
    resource = record.resource
    def failure(error: OSError | None = None) -> CtrlError:
        return record_error(resource, operation, RecordDetail(code='record_publication_failed'),
                            error=error, category='publication',
                            stage=resource_stage(record.resource), effects=ObservedEffects(
                                record_replaced=replaced, durability_confirmed=False))

    try:
        descriptor = os.open(name, FILE_FLAGS | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600, dir_fd=directory)
    except OSError as error:
        raise failure(error) from None
    try:
        with closing_descriptor(descriptor, record.resource):
            with private_descriptor(directory, name, resource=resource) as current:
                require_identity(current, descriptor_identity(descriptor, resource), resource)
                view = memoryview(record.raw)
            operation = 'write'
            while view:
                try:
                    written = os.write(descriptor, view)
                except OSError as error:
                    raise failure(error) from None
                if written == 0:
                    raise failure()
                view = view[written:]
            operation = 'fsync'
            try:
                os.fsync(descriptor)
            except OSError as error:
                raise failure(error) from None
            check()
            operation = 'replace'
            try:
                os.replace(name, record.name, src_dir_fd=directory, dst_dir_fd=directory)
            except OSError as error:
                raise failure(error) from None
            replaced = True
            operation = 'fsync'
            resource = parent_resource(record.resource)
            try:
                os.fsync(directory)
            except OSError as error:
                raise failure(error) from None
    finally:
        primary = sys.exception()
        if not replaced:
            try:
                os.unlink(name, dir_fd=directory)
            except OSError as error:
                if primary is None:
                    raise filesystem_error(record.resource, 'unlink', error=error,
                                           category='publication') from None


def publish_record(directory: int, record: ControllerRecord, check: Callable[[], None]) -> None:
    raw = TypeAdapter(type(record)).dump_json(record, warnings='error')
    match record:
        case CtrlSettings() | CtrlState():
            launch_id = None
        case CtrlIntent() | CtrlChild() | CtrlStopRequest():
            launch_id = record.launch_id
        case unreachable:
            assert_never(unreachable)
    resource = ctrl_resource(RECORD_NAMES[type(record)], launch_id)
    decode_record(raw, type(record), resource)
    publish_bytes(directory, RecordPublication(RECORD_NAMES[type(record)], raw, resource), check)
