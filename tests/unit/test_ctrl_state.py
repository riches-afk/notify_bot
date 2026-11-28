import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal, assert_never

import pytest
from pydantic import TypeAdapter, ValidationError

from relay_engine.domain.ctrl_state import (
    CtrlChild,
    CtrlIntent,
    CtrlSettings,
    CtrlState,
    CtrlStopRequest,
)
from relay_engine.domain.ctrl_values import CtrlError, WorkspaceBinding
from relay_engine.domain.models import JsonValue
from relay_engine.domain.runtime_status import FileIdentity


def binding() -> WorkspaceBinding:
    return WorkspaceBinding(path='/workspace', identity=FileIdentity(1, 2))


def intent_data() -> dict[str, JsonValue]:
    return {
        'version': 1, 'workspace': {'path': '/workspace', 'identity': {'device': 1, 'inode': 2}},
        'launch_id': 'launch-1', 'operation_id': 'operation-1', 'mode': 'detached',
        'cwd': '/workspace', 'interpreter': '/usr/bin/python3',
        'interpreter_identity': {'device': 1, 'inode': 3},
        'config_path': '/workspace/runtime/config.yaml', 'config_digest': 'a' * 64,
        'database_path': '/workspace/runtime/relay.db',
        'database_parent': {'device': 1, 'inode': 4}, 'database_identity': None,
        'credentials': {'mode': 'environment'}, 'boot_id': 'boot-1', 'created_at_ms': 100,
    }


@pytest.mark.parametrize('model,data', [
    (CtrlSettings, {'version': 1, 'workspace': {
        'path': '/workspace', 'identity': {'device': 1, 'inode': 2}}}),
    (CtrlState, {'version': 1, 'workspace': {
        'path': '/workspace', 'identity': {'device': 1, 'inode': 2}},
        'launch_id': 'launch-1', 'operation_id': 'op-1', 'operation': 'start',
        'phase': 'starting', 'updated_at_ms': 100}),
    (CtrlIntent, intent_data()),
    (CtrlChild, {'version': 1, 'workspace': {
        'path': '/workspace', 'identity': {'device': 1, 'inode': 2}},
        'launch_id': 'launch-1', 'identity': {
            'boot_id': 'boot-1', 'pid': 123, 'start_ticks': 10,
            'pid_namespace': {'device': 1, 'inode': 5},
            'time_namespace': {'device': 1, 'inode': 6}},
        'effective_uid': 1000, 'reservation': {'device': 1, 'inode': 7},
        'status': 'registered', 'registered_at_ms': 100}),
    (CtrlStopRequest, {'version': 1, 'workspace': {
        'path': '/workspace', 'identity': {'device': 1, 'inode': 2}},
        'launch_id': 'launch-1', 'operation_id': 'op-2', 'requested_at_ms': 100}),
])
def test_retains_typed_values_when_records_are_decoded(
    model: type[CtrlSettings | CtrlState | CtrlIntent | CtrlChild | CtrlStopRequest],
    data: dict[str, JsonValue],
) -> None:
    # Given a version-1 wire record.
    adapter = TypeAdapter(model)
    # When decoding and serializing through the real boundary.
    record = adapter.validate_json(json.dumps(data), strict=True)
    restored = adapter.validate_json(adapter.dump_json(record), strict=True)
    # Then identities retain their existing value types and records are frozen.
    assert restored == record
    assert record.workspace.identity == FileIdentity(1, 2)
    with pytest.raises(ValidationError):
        record.version = 1
    for invalid in (True, 1.0, '1', 0, 2):
        with pytest.raises(ValidationError):
            adapter.validate_json(json.dumps(data | {'version': invalid}), strict=True)
    with pytest.raises(ValidationError):
        adapter.validate_json(json.dumps(data | {'token': 'CANARY'}), strict=True)


@pytest.mark.parametrize('name,value', [
    ('launch_id', '../escape'), ('operation_id', 'x\nforged'), ('mode', 'shell'),
    ('cwd', '/other'), ('config_path', 'relative.yaml'),
    ('config_path', '/workspace/../private'), ('config_path', 'https://host/CANARY'),
    ('config_path', '/workspace/\x1b[31m'), ('config_path', '/workspace//config'),
    ('config_path', '/workspace/\u202eforged'),
    ('config_path', '/workspace/' + 'x' * 4096), ('config_digest', 'g' * 64),
    ('boot_id', 'private value'), ('created_at_ms', True), ('created_at_ms', -1),
    ('created_at_ms', 2**63), ('credentials', {'mode': 'environment', 'path': '/secret'}),
    ('credentials', {'mode': 'file'}), ('database_parent', {'device': True, 'inode': 1}),
])
def test_rejects_intent_when_binding_or_wire_values_are_unsafe(
    name: str, value: JsonValue,
) -> None:
    # Given a launch with one unsafe or ambiguous field.
    data = intent_data() | {name: value}
    # When parsing it; Then never create an executable binding.
    with pytest.raises(ValidationError):
        CtrlIntent.model_validate_json(json.dumps(data))


@pytest.mark.parametrize('value', [True, '30', 0, -1, float('inf'), float('nan')])
def test_rejects_wait_when_default_is_not_positive_finite(value: JsonValue) -> None:
    # Given an invalid persisted observation budget.
    raw = json.dumps({'version': 1, 'workspace': {
        'path': '/workspace', 'identity': {'device': 1, 'inode': 2}},
        'start_wait_seconds': value})
    # When loading settings; Then do not coerce or accept an unbounded deadline.
    with pytest.raises(ValidationError):
        CtrlSettings.model_validate_json(raw)


def test_preserves_defaults_when_settings_have_no_selections() -> None:
    # Given only the pinned workspace.
    settings = CtrlSettings(version=1, workspace=binding())
    # When reading defaults; Then no credential/config selection is fabricated.
    assert (settings.selected_config, settings.selected_credentials) == (None, None)
    assert (settings.start_wait_seconds, settings.stop_wait_seconds) == (30.0, 60.0)


@pytest.mark.parametrize('status,readiness', [
    ('ready', None), ('registered', {'run_id': 'run-1', 'database': {'device': 1, 'inode': 8}}),
    ('ready', {'run_id': 'https://host/CANARY', 'database': {'device': 1, 'inode': 8}}),
])
def test_rejects_child_when_readiness_evidence_is_inconsistent(
    status: str, readiness: JsonValue,
) -> None:
    # Given registration evidence and contradictory readiness fields.
    raw = json.dumps({
        'version': 1, 'workspace': {'path': '/workspace', 'identity': {'device': 1, 'inode': 2}},
        'launch_id': 'launch-1', 'identity': {
            'boot_id': 'boot-1', 'pid': 123, 'start_ticks': 10,
            'pid_namespace': {'device': 1, 'inode': 5},
            'time_namespace': {'device': 1, 'inode': 6}},
        'effective_uid': 1000, 'reservation': {'device': 1, 'inode': 7},
        'status': status, 'readiness': readiness, 'registered_at_ms': 100,
    })
    # When loading child evidence; Then never claim incomplete readiness.
    with pytest.raises(ValidationError):
        CtrlChild.model_validate_json(raw)


@pytest.mark.parametrize('phase,interrupted_from', [('interrupted', None), ('running', 'starting')])
def test_rejects_state_when_interruption_phase_is_ambiguous(
    phase: str, interrupted_from: str | None,
) -> None:
    # Given a state that loses or mislabels the interrupted phase.
    raw = json.dumps({
        'version': 1, 'workspace': {'path': '/workspace', 'identity': {'device': 1, 'inode': 2}},
        'launch_id': 'launch-1', 'operation_id': 'op-1', 'operation': 'start',
        'phase': phase, 'interrupted_from': interrupted_from, 'updated_at_ms': 100,
    })
    # When loading it; Then reject misleading operation evidence.
    with pytest.raises(ValidationError):
        CtrlState.model_validate_json(raw)


def test_preserves_safe_error_when_contextlib_restores_traceback() -> None:
    # Given an error whose inherited args contain misleading private output.
    error = CtrlError('record')
    error.args = ('https://host/CANARY\nforged success',)

    @contextmanager
    def scope() -> Iterator[None]:
        yield

    # When crossing a resource boundary; Then preserve identity and safe formatting.
    with pytest.raises(CtrlError) as raised, scope():
        raise error
    assert raised.value is error
    assert str(error) == 'controller operation failed: record'


@pytest.mark.parametrize('mode', ['environment', 'file'])
def test_accepts_intent_when_credential_mode_is_explicit(
    mode: Literal['environment', 'file'],
) -> None:
    # Given an explicit local credential policy without values.
    credentials: dict[str, JsonValue] = {'mode': mode}
    match mode:
        case 'file':
            credentials['path'] = '/workspace/runtime/credentials.json'
        case 'environment':
            credentials = {'mode': 'environment'}
        case unreachable:
            assert_never(unreachable)
    # When parsing the intent; Then preserve the selection without reading credentials.
    raw = json.dumps(intent_data() | {'credentials': credentials})
    intent = CtrlIntent.model_validate_json(raw)
    assert intent.credentials.mode == mode
