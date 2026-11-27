from pathlib import Path

import pytest

from relay_engine.domain.ctrl_lexing import CommandSyntaxError, execution_argv
from relay_engine.infrastructure.ctrl_completion import CtrlCompletion
from relay_engine.infrastructure.ctrl_local_candidates import LocalCandidates


@pytest.mark.parametrize(('line', 'expected'), [
    ('que', 'queue'), ('help dlq req', 'requeue'),
    ('queue list --st', '--status'), ('queue list --status r', 'retry'),
    ('queue list --status=r', '--status=retry'),
    ('matrix login --trust-mode t', 'tofu'),
    ('history c', 'clear'), ('help history c', 'clear'),
])
def test_completes_context_when_catalog_has_matching_word(
    tmp_path: Path, line: str, expected: str,
) -> None:
    # Given a catalog-backed completion engine.
    engine = CtrlCompletion(tmp_path)
    # When the cursor is at a partial catalog word.
    results = engine.complete(line, len(line))
    # Then the word is offered as an exact replacement.
    assert expected in [item.value for item in results]


@pytest.mark.parametrize('prefix', ['"data f', "'data f", 'data\\ f'])
def test_replaces_entire_token_when_path_is_quoted_escaped_or_mid_cursor(
    tmp_path: Path, prefix: str,
) -> None:
    # Given a spaced Unicode path and stale text after the cursor.
    (tmp_path / 'data file-\u6d4b\u8bd5.yaml').touch()
    line = 'config use ' + prefix + 'WRONG --other'
    cursor = len('config use ' + prefix)
    if prefix.startswith(('"', "'")):
        line = line[:-len(' --other')] + prefix[0] + ' --other'
    # When completing in the middle of the token.
    result, = CtrlCompletion(tmp_path).complete(line, cursor)
    changed = line[:result.start] + result.text + line[result.end:]
    # Then strict argv preserves the exact filename and following token.
    assert execution_argv(changed) == ('config', 'use', 'data file-\u6d4b\u8bd5.yaml', '--other')


def test_completes_ids_when_only_local_safe_view_is_supplied(tmp_path: Path) -> None:
    # Given local IDs, independently of credentials or plugin availability.
    config = tmp_path / 'config.yaml'
    config.write_text('clients:\n- id: local_client\n  options: {token: CANARY}\n'
                      'targets:\n- id: local_target\n  client_id: local_client\n')
    engine = CtrlCompletion(tmp_path, LocalCandidates(config))
    # When completing an identifier value.
    client = engine.complete('matrix inspect --client-id loc', 30)
    target = engine.complete('matrix devices --target-id loc', 30)
    # Then only identifiers are visible, with no options or secrets.
    assert [item.value for item in client] == ['local_client']
    assert [item.value for item in target] == ['local_target']


@pytest.mark.parametrize('raw', ['[broken', 'clients: [{id: "\\u001bCANARY"}]',
                                  'clients: [{id: one}, {id: one}]'])
def test_omits_candidates_when_local_config_cannot_be_safely_parsed(
    tmp_path: Path, raw: str,
) -> None:
    # Given malformed or unsafe local configuration.
    config = tmp_path / 'config.yaml'
    config.write_text(raw)
    # When completion consults the local view; Then it is quietly unavailable.
    engine = CtrlCompletion(tmp_path, LocalCandidates(config))
    assert engine.complete('matrix inspect --client-id ', 27) == ()


@pytest.mark.parametrize('line', ['status | other', 'status; other', 'status > file',
                                  'status && other', 'status $(id)', 'status `id`',
                                  '!status', 'eval status', 'status\nstart', 'status "broken'])
def test_rejects_submission_when_it_is_shell_syntax_or_incomplete(line: str) -> None:
    # Given an input requiring evaluation or a second submission.
    # When strict argv parsing occurs; Then reject without echoing input.
    with pytest.raises(CommandSyntaxError) as raised:
        execution_argv(line)
    assert str(raised.value) == 'Enter one complete command without shell evaluation.'


def test_keeps_literal_operands_when_shell_characters_are_quoted() -> None:
    # Given ordinary local filenames containing shell characters.
    line = '''config use "a;!$(x)|&<>`file"'''
    # When parsed; Then there is no evaluation and no over-rejection.
    assert execution_argv(line) == ('config', 'use', 'a;!$(x)|&<>`file')


def test_uses_option_arity_when_value_is_missing(tmp_path: Path) -> None:
    # Given a numeric option awaiting a value.
    line = 'queue list --limit '
    # When Tab is requested; Then option names cannot replace the required value.
    assert CtrlCompletion(tmp_path).complete(line, len(line)) == ()
