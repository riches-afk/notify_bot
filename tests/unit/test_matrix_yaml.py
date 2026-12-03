from typing import Final

import pytest

from relay_engine.domain.matrix_errors import MatrixYamlError
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.matrix_yaml import (
    MatrixRegistration,
    MatrixYamlDocument,
    RouteTargetChange,
)
from relay_engine.infrastructure.yaml_loader import load_yaml

SOURCE: Final = '''# keep this header
schema_version: 1
matrix: {} # keep matrix root
sources:
  - {id: a, plugin: custom, options: &shared {nested: [one, two]}} # keep anchor
  - {id: b, plugin: custom, options: *shared} # keep alias
clients:
  - {id: '7', plugin: matrix_e2ee, options: {}}
  - {id: other, plugin: custom, options: {}}
targets:
  - {id: room, client_id: '7', destination: {url_env: ROOM}}
  - {id: second, client_id: '7', destination: {url_env: ROOM_2}}
  - {id: keep, client_id: other, destination: {url_env: KEEP}}
routes:
  - id: mixed
    source_ids: [a]
    target_ids: [room, keep, second] # keep route comment
  # keep standalone comment
  - {id: empty, source_ids: [a], target_ids: [room]}
  - {id: untouched, source_ids: [b], target_ids: [keep]}
workers:
  delivery_client_rate_limits: {'7': 2, other: 3}
  delivery_target_limits:
    room: {max_concurrency: 2}
    second: {rate_per_second: 1}
    keep: {max_concurrency: 4} # keep limit
# keep footer
'''


def test_registration_preserves_source_when_unrelated_aliases_exist() -> None:
    # Given a document with unrelated anchors, an existing root and no credential environment.
    document = MatrixYamlDocument.parse(SOURCE)
    registration = MatrixRegistration(
        '8', 'MATRIX_8_ROOM', options=MatrixOptions(timeout_seconds=45),
    )
    # When preparing registration without reading or writing a file.
    edit = document.prepare_registration(registration)
    # Then every original line remains exact and no route changes are proposed.
    assert all(line in edit.text for line in SOURCE.splitlines(keepends=True))
    value = RelayConfig.model_validate(load_yaml(edit.text))
    assert value.clients[-1].model_dump(exclude_unset=True) == {
        'id': '8', 'plugin': 'matrix_e2ee', 'options': {'timeout_seconds': 45},
    }
    assert value.targets[-1].model_dump(exclude_unset=True) == {
        'id': 'matrix_8_room', 'client_id': '8', 'destination': {'url_env': 'MATRIX_8_ROOM'},
    }
    assert value.matrix is not None
    assert edit.preview.registration == registration
    assert edit.preview.routes == ()
    assert not edit.preview.matrix_inserted
    assert document.text == SOURCE


def test_deletion_cleans_references_when_routes_have_siblings() -> None:
    # Given two targets sharing the selected Matrix client.
    document = MatrixYamlDocument.parse(SOURCE)
    # When preparing deletion.
    edit = document.prepare_deletion('7')
    # Then only selected objects/references/limits disappear, with an exact safe preview.
    value = RelayConfig.model_validate(load_yaml(edit.text))
    assert [client.id for client in value.clients] == ['other']
    assert [target.id for target in value.targets] == ['keep']
    assert [(route.id, route.target_ids) for route in value.routes] == [
        ('mixed', ('keep',)), ('untouched', ('keep',)),
    ]
    assert value.workers.model_dump(exclude_unset=True) == {
        'delivery_client_rate_limits': {'other': 3},
        'delivery_target_limits': {'keep': {'max_concurrency': 4}},
    }
    assert edit.preview.client_id == '7'
    assert edit.preview.target_ids == ('room', 'second')
    assert edit.preview.routes == (
        RouteTargetChange('mixed', ('room', 'keep', 'second'), ('keep',)),
        RouteTargetChange('empty', ('room',), ()),
    )
    assert edit.preview.client_rate_limit_removed
    assert edit.preview.target_limits_removed == ('room', 'second')
    assert SOURCE[:SOURCE.index('clients:')] == edit.text[:edit.text.index('clients:')]
    for line in ('  # keep standalone comment\n', '    keep: {max_concurrency: 4} # keep limit\n',
                 '  - {id: untouched, source_ids: [b], target_ids: [keep]}\n', '# keep footer\n'):
        assert line in edit.text


@pytest.mark.parametrize('flow', [True, False])
def test_deletion_keeps_empty_collections_when_last_entries_are_removed(flow: bool) -> None:
    # Given either flow or block collections with exactly one managed identity.
    text = ("schema_version: 1\nmatrix: {}\nclients: [{id: '7', plugin: matrix_e2ee}]\n"
            "targets: [{id: room, client_id: '7', destination: {url_env: ROOM}}]\n"
            'routes: [{id: only, source_ids: [a], target_ids: [room]}]\n'
            "workers: {delivery_client_rate_limits: {'7': 2}, "
            'delivery_target_limits: {room: {}}}\n') if flow else SOURCE.replace(
                '  - {id: other, plugin: custom, options: {}}\n', '',
            ).replace('  - {id: keep, client_id: other, destination: {url_env: KEEP}}\n', '')
    # When preparing deletion.
    edit = MatrixYamlDocument.parse(text).prepare_deletion('7')
    # Then empty collections remain collections rather than YAML null.
    value = RelayConfig.model_validate(load_yaml(edit.text))
    assert value.clients == ()
    assert value.targets == ()
    assert [route.model_dump(mode='json', exclude_unset=True) for route in value.routes] == (
        [] if flow else [
        {'id': 'mixed', 'source_ids': ['a'], 'target_ids': ['keep']},
        {'id': 'untouched', 'source_ids': ['b'], 'target_ids': ['keep']},
    ])


@pytest.mark.parametrize('text', [
    "schema_version: 1\nclients: &c [{id: other, plugin: custom}]\nsources: *c\n",
    "schema_version: 1\nmatrix: {}\nclients: [{id: '7', plugin: matrix_e2ee}]\n"
    "targets: [{id: room, client_id: '7', destination: {url_env: ROOM}}]\n"
    'routes: [{id: route, source_ids: &refs [room], target_ids: *refs}]\n',
    "schema_version: 1\nmatrix: {}\nclients: [{id: '7', plugin: matrix_e2ee}]\n"
    'routes: [{<<: {id: route, source_ids: [a], target_ids: [room]}}]\n'
    "targets: [{id: room, client_id: '7', destination: {url_env: ROOM}}]\n",
    'schema_version: 1\n<<: {clients: []}\n',
])
def test_prepare_rejects_unsafe_graphs_when_affected_nodes_are_shared_or_merged(text: str) -> None:
    # Given source graphs whose mutation would change another alias or merged context.
    document = MatrixYamlDocument.parse(text)
    # When staging before any onboarding/network side effect.
    with pytest.raises(MatrixYamlError) as raised:
        if "id: '7'" in text:
            document.prepare_deletion('7')
        else:
            document.prepare_registration(MatrixRegistration('8', 'ROOM_8'))
    # Then the caller receives a stable safe reason.
    assert raised.value.code == 'unsafe_yaml'


@pytest.mark.parametrize('client_id,room_env', [
    ('07', 'ROOM'), ('-1', 'ROOM'), ('8', '!secret'), ('18446744073709551616', 'ROOM'),
])
def test_registration_rejects_invalid_spec_when_identifiers_are_not_canonical(
    client_id: str, room_env: str,
) -> None:
    # Given invalid public identifiers, including a private-looking value.
    # When constructing the registration boundary value.
    with pytest.raises(MatrixYamlError) as raised:
        MatrixRegistration(client_id, room_env)
    # Then no supplied value is reflected in the error.
    assert raised.value.code == 'registration'
    assert '!secret' not in str(raised.value)


@pytest.mark.parametrize('operation', [
    'duplicate_client', 'duplicate_target', 'missing', 'nonmatrix',
])
def test_prepare_rejects_identity_conflicts_when_binding_is_not_unique(operation: str) -> None:
    # Given an otherwise editable configuration.
    document = MatrixYamlDocument.parse(SOURCE)
    # When requesting an incompatible identity edit.
    with pytest.raises(MatrixYamlError) as raised:
        if operation == 'duplicate_client':
            document.prepare_registration(MatrixRegistration('7', 'ROOM'))
        elif operation == 'duplicate_target':
            document.prepare_registration(MatrixRegistration('8', 'ROOM', target_id='room'))
        else:
            document.prepare_deletion('9' if operation == 'missing' else 'other')
    # Then no existing binding is silently replaced.
    assert raised.value.code == 'binding'


@pytest.mark.parametrize('text', ['schema_version: 1\nschema_version: 1\n',
                                'schema_version: [private-secret\n', '&cycle [*cycle]'])
def test_parse_reports_safe_error_when_yaml_is_invalid(text: str) -> None:
    # Given invalid or recursive YAML containing sensitive text.
    # When capturing its semantic/source representation.
    with pytest.raises(MatrixYamlError) as raised:
        MatrixYamlDocument.parse(text)
    # Then raw parser excerpts never reach the public error.
    assert raised.value.code == 'document'
    assert 'private-secret' not in str(raised.value)


@pytest.mark.parametrize('client_id', ['0', '8', '18446744073709551615'])
def test_registration_inserts_inside_document_when_flow_root_or_end_marker_is_used(
    client_id: str,
) -> None:
    # Given supported documents with missing/defaulted collections.
    for text in ('{schema_version: 1}\n', '---\nschema_version: 1\n...\n# footer\n'):
        # When preparing registration.
        edit = MatrixYamlDocument.parse(text).prepare_registration(
            MatrixRegistration(client_id, 'ROOM'),
        )
        # Then the original document remains a single mapping with both additions.
        value = RelayConfig.model_validate(load_yaml(edit.text))
        assert value.clients[0].id == client_id
        assert value.targets[0].id == f'matrix_{client_id}_room'
        assert value.matrix is not None
        assert edit.preview.matrix_inserted


def test_registration_preserves_anchors_when_modified_collection_has_unused_anchor() -> None:
    # Given an unshared collection anchor whose mark is on the parent key line.
    text = 'schema_version: 1\nclients: &clients\n  - {id: other, plugin: custom}\n# footer\n'
    # When appending a client.
    edit = MatrixYamlDocument.parse(text).prepare_registration(MatrixRegistration('8', 'ROOM'))
    # Then the anchor and original indentation survive in valid YAML.
    value = RelayConfig.model_validate(load_yaml(edit.text))
    assert [client.id for client in value.clients] == ['other', '8']
    assert 'clients: &clients\n  - {id: other, plugin: custom}\n' in edit.text


def test_deletion_preserves_unrelated_alias_when_shared_routes_are_unchanged() -> None:
    # Given shared routes with no references to the client being deleted.
    text = ("schema_version: 1\nmatrix: {}\nclients: [{id: '7', plugin: matrix_e2ee}]\n"
            'routes: &routes [{id: keep, source_ids: [a], target_ids: [keep]}]\n'
            'sources: [{id: a, plugin: custom, options: {routes: *routes}}]\n')
    # When deleting the client with no targets.
    edit = MatrixYamlDocument.parse(text).prepare_deletion('7')
    # Then the unrelated graph is byte-for-byte untouched.
    assert text[text.index('routes:'):] == edit.text[edit.text.index('routes:'):]


def test_registration_preserves_trailing_comma_when_flow_collection_has_a_comment() -> None:
    # Given a commented trailing comma in a flow sequence.
    text = ('schema_version: 1\nclients: [{id: other, plugin: custom}, # keep comma\n]\n')
    # When appending a client before the closing delimiter.
    edit = MatrixYamlDocument.parse(text).prepare_registration(MatrixRegistration('8', 'ROOM'))
    # Then the original punctuation/comment stays valid and all clients remain.
    value = RelayConfig.model_validate(load_yaml(edit.text))
    assert [client.id for client in value.clients] == ['other', '8']
    assert 'clients: [{id: other, plugin: custom}, # keep comma\n' in edit.text


def test_deletion_preserves_kept_alias_when_flow_entries_refer_to_earlier_nodes() -> None:
    # Given an unrelated client alias whose composed source marks point before the collection.
    prefix = ('schema_version: 1\nmatrix: {}\nsources: [{id: a, plugin: custom, options: '
              '{client: &kept {id: other, plugin: custom, options: {}}}}]\n')
    text = prefix + "clients: [{id: '7', plugin: matrix_e2ee}, *kept, # keep trailing comma\n]\n"
    # When deleting the explicit managed client rather than the aliased sibling.
    edit = MatrixYamlDocument.parse(text).prepare_deletion('7')
    # Then the anchor definition, alias spelling, and trailing comma remain exact.
    assert edit.text.startswith(prefix)
    assert '*kept, # keep trailing comma\n' in edit.text
    value = RelayConfig.model_validate(load_yaml(edit.text))
    assert [client.id for client in value.clients] == ['other']


def test_registration_preserves_anchors_when_first_block_entry_is_an_alias() -> None:
    # Given an alias whose node mark precedes the edited block sequence.
    text = ('schema_version: 1\nsources: [{id: a, plugin: custom, options: '
            '{client: &kept {id: other, plugin: custom}}}]\nclients:\n  - *kept # keep alias\n')
    # When appending a client at the actual sequence indentation.
    edit = MatrixYamlDocument.parse(text).prepare_registration(MatrixRegistration('8', 'ROOM'))
    # Then the sibling alias retains its spelling and the appended item is a sibling.
    value = RelayConfig.model_validate(load_yaml(edit.text))
    assert [client.id for client in value.clients] == ['other', '8']
    assert text in edit.text


def test_deletion_cleans_dangling_bindings_when_ledger_authorizes_missing_client() -> None:
    # Given a crash-retry document with the client removed but its direct references remaining.
    text = SOURCE.replace("  - {id: '7', plugin: matrix_e2ee, options: {}}\n", '')
    document = MatrixYamlDocument.parse(text)
    # When the lifecycle-aware caller explicitly permits missing-client cleanup.
    edit = document.prepare_deletion('7', allow_missing=True)
    # Then remaining references disappear and unrelated bindings survive.
    value = MatrixYamlDocument.parse(edit.text).config
    assert [target.id for target in value.targets] == ['keep']
    assert [(route.id, route.target_ids) for route in value.routes] == [
        ('mixed', ('keep',)), ('untouched', ('keep',)),
    ]
    assert value.workers.delivery_client_rate_limits == {'other': 3}
    assert set(value.workers.delivery_target_limits) == {'keep'}
    repeated = MatrixYamlDocument.parse(edit.text).prepare_deletion('7', allow_missing=True)
    assert repeated.text == edit.text
    conflicting = MatrixYamlDocument.parse(text.replace('id: other', "id: '7'"))
    with pytest.raises(MatrixYamlError, match='binding'):
        conflicting.prepare_deletion('7', allow_missing=True)
