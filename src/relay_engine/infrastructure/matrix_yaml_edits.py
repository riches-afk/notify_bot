import json
from collections import Counter
from dataclasses import dataclass
from typing import Literal, assert_never

import yaml
from pydantic import JsonValue, ValidationError
from yaml.error import Mark
from yaml.events import CollectionEndEvent, CollectionStartEvent
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from yaml.tokens import (
    AliasToken,
    BlockEntryToken,
    FlowEntryToken,
    FlowMappingEndToken,
    FlowSequenceEndToken,
    ScalarToken,
)

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.yaml_loader import UniqueSafeLoader, load_yaml

type SourceNode = ScalarNode | SequenceNode | MappingNode
type EditErrorCode = Literal[
    'document', 'registration', 'binding', 'unsafe_yaml', 'conflict', 'filesystem', 'publication',
]


@dataclass(slots=True)
class MatrixYamlError(Exception):
    """Safe boundary failure; published means replacement happened but durability is uncertain."""

    code: EditErrorCode
    published: bool = False

    def __str__(self) -> str:
        return f'managed Matrix YAML operation failed ({self.code})'


def parse_config(text: str) -> RelayConfig:
    try:
        return RelayConfig.model_validate(load_yaml(text))
    except (yaml.YAMLError, ConfigurationError, ValidationError, UnicodeError):
        raise MatrixYamlError('document') from None


def _node(node: Node | None) -> SourceNode:
    if not isinstance(node, (ScalarNode, SequenceNode, MappingNode)):
        raise MatrixYamlError('document')
    return node


def _mark(value: object) -> Mark:
    if not isinstance(value, Mark):
        raise MatrixYamlError('document')
    return value


def _children(node: SourceNode) -> tuple[SourceNode, ...]:
    match node:
        case ScalarNode():
            return ()
        case SequenceNode():
            return tuple(_node(child) for child in node.value)
        case MappingNode():
            return tuple(_node(child) for pair in node.value for child in pair)
        case unreachable:
            assert_never(unreachable)


class SourceEdits:
    """Accumulate nonoverlapping edits against original source marks, never emitted YAML."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.root = _node(yaml.compose(text, Loader=UniqueSafeLoader))
        self.tokens = tuple(yaml.scan(text, Loader=UniqueSafeLoader))
        self.events = tuple(yaml.parse(text, Loader=UniqueSafeLoader))
        self.references: Counter[SourceNode] = Counter()
        self.changes: list[tuple[int, int, str]] = []
        self.newline = '\r\n' if '\r\n' in text else '\n'
        pending = [self.root]
        while pending:
            node = pending.pop()
            self.references[node] += 1
            if self.references[node] == 1:
                pending.extend(_children(node))

    def safe(self, node: SourceNode, *, deep: bool = False) -> None:
        merged = isinstance(node, MappingNode) and any(
            key.tag == 'tag:yaml.org,2002:merge' for key, _ in node.value
        )
        if self.references[node] > 1 or merged:
            raise MatrixYamlError('unsafe_yaml')
        if deep:
            for child in _children(node):
                self.safe(child, deep=True)

    def field(self, parent: SourceNode, name: str) -> SourceNode | None:
        self.safe(parent)
        if not isinstance(parent, MappingNode):
            raise MatrixYamlError('unsafe_yaml')
        return next((_node(value) for key, value in parent.value if key.value == name), None)

    def items(self, name: str) -> tuple[SourceNode, ...]:
        node = self.field(self.root, name)
        if node is None:
            return ()
        self.safe(node)
        if not isinstance(node, SequenceNode):
            raise MatrixYamlError('unsafe_yaml')
        return _children(node)

    def content_end(self, node: SourceNode) -> int:
        return max(_mark(token.end_mark).index for token in self.tokens if isinstance(
            token, (ScalarToken, AliasToken, FlowMappingEndToken, FlowSequenceEndToken),
        ) and _mark(node.start_mark).index <= _mark(token.start_mark).index
                   and _mark(token.end_mark).index <= _mark(node.end_mark).index)

    def line_end(self, position: int) -> int:
        if position and self.text[position - 1] == '\n':
            return position
        newline = self.text.find('\n', position)
        return len(self.text) if newline < 0 else newline + 1

    def indentation(self, node: MappingNode | SequenceNode) -> int:
        match node:
            case MappingNode():
                return _mark(node.value[0][0].start_mark).column
            case SequenceNode():
                return next(_mark(token.start_mark).column for token in self.tokens
                            if isinstance(token, BlockEntryToken)
                            and _mark(node.start_mark).index <= _mark(token.start_mark).index
                            <= self.entry_spans(node)[0][0])
            case unreachable:
                assert_never(unreachable)

    def entry_spans(self, node: MappingNode | SequenceNode) -> tuple[tuple[int, int], ...]:
        index = next(i for i, event in enumerate(self.events)
                     if isinstance(event, CollectionStartEvent)
                     and _mark(event.start_mark).index == _mark(node.start_mark).index)
        depth, opening = 0, 0
        spans: list[tuple[int, int]] = []
        for event in self.events[index + 1:]:
            if depth == 0:
                if isinstance(event, CollectionEndEvent):
                    break
                opening = _mark(event.start_mark).index
            depth += int(isinstance(event, CollectionStartEvent))
            depth -= int(isinstance(event, CollectionEndEvent))
            if depth == 0:
                spans.append((opening, _mark(event.end_mark).index))
        if isinstance(node, MappingNode):
            return tuple((spans[i][0], spans[i + 1][1]) for i in range(0, len(spans), 2))
        return tuple(spans)

    def append(self, node: SourceNode, fragment: str) -> None:
        self.safe(node)
        if not isinstance(node, (MappingNode, SequenceNode)):
            raise MatrixYamlError('unsafe_yaml')
        if node.flow_style:
            end = _mark(node.end_mark).index - 1
            previous = next(token for token in reversed(self.tokens)
                            if _mark(token.start_mark).index < end)
            trailing = isinstance(previous, FlowEntryToken)
            prefix = ', ' if node.value and not trailing else ''
            self.changes.append((end, end, prefix + fragment))
        else:
            end = self.line_end(self.content_end(node))
            prefix = '' if end and self.text[end - 1] == '\n' else self.newline
            self.changes.append((end, end, prefix + ' ' * self.indentation(node)
                                 + fragment + self.newline))

    def append_root(self, name: str, value: JsonValue) -> None:
        node = self.field(self.root, name)
        encoded = json.dumps(value, ensure_ascii=True, allow_nan=False)
        if node is None:
            self.append(self.root, f'{name}: [{encoded}]')
        else:
            if not isinstance(node, SequenceNode):
                raise MatrixYamlError('unsafe_yaml')
            self.append(node, encoded if node.flow_style else '- ' + encoded)

    def remove(self, node: SourceNode, indices: set[int]) -> None:
        if not indices:
            return
        self.safe(node)
        if not isinstance(node, (MappingNode, SequenceNode)):
            raise MatrixYamlError('unsafe_yaml')
        entries = (tuple((_node(key), _node(value)) for key, value in node.value)
                   if isinstance(node, MappingNode)
                   else tuple((_node(child), _node(child)) for child in node.value))
        spans = self.entry_spans(node)
        for index in sorted(indices):
            first, last = entries[index]
            self.safe(first, deep=True)
            self.safe(last, deep=True)
            start, end = spans[index]
            replacement = ''
            if not node.flow_style:
                start = self.text.rfind('\n', 0, start) + 1
                end = self.line_end(self.content_end(last))
                if len(indices) == len(entries) and index == 0:
                    empty = '{}' if isinstance(node, MappingNode) else '[]'
                    replacement = ' ' * self.indentation(node) + empty + self.newline
            self.changes.append((start, end, replacement))
        if node.flow_style:
            kept = [i for i in range(len(entries)) if i not in indices]
            for i, (_, end) in enumerate(spans):
                right = (spans[i + 1][0] if i + 1 < len(entries)
                          else _mark(node.end_mark).index - 1)
                keep_comma = bool(kept) and (
                    (i + 1 in kept and kept[0] <= i) or i + 1 == len(entries)
                )
                for token in self.tokens:
                    if (isinstance(token, FlowEntryToken)
                            and end <= _mark(token.start_mark).index < right and not keep_comma):
                        self.changes.append((_mark(token.start_mark).index,
                                             _mark(token.end_mark).index, ''))

    def remove_root(self, name: str, indices: set[int]) -> None:
        if indices:
            node = self.field(self.root, name)
            if node is None:
                raise MatrixYamlError('unsafe_yaml')
            self.remove(node, indices)

    def remove_mapping_keys(self, node: SourceNode, keys: set[str]) -> None:
        if not isinstance(node, MappingNode):
            raise MatrixYamlError('unsafe_yaml')
        self.remove(node, {i for i, (key, _) in enumerate(node.value) if key.value in keys})

    def render(self) -> str:
        result = self.text
        boundary = len(result)
        ordered = sorted(reversed(self.changes), key=lambda change: change[0], reverse=True)
        for start, end, replacement in ordered:
            if end > boundary:
                raise MatrixYamlError('unsafe_yaml')
            result = result[:start] + replacement + result[end:]
            boundary = start
        parse_config(result)
        return result
