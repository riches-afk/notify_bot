import math
from typing import Final, assert_never

import yaml
from pydantic import JsonValue, TypeAdapter, ValidationError
from yaml.constructor import ConstructorError
from yaml.events import CollectionEndEvent, CollectionStartEvent, ScalarEvent
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from relay_engine.domain.errors import ConfigurationError

type YamlDocument = JsonValue
JSON_DOCUMENT: Final = TypeAdapter(JsonValue)
JSON_VALUE: Final = TypeAdapter(JsonValue)
MAX_JSON_DEPTH: Final = 64


class UniqueSafeLoader(yaml.SafeLoader):
    def get_single_node(self) -> Node | None:
        root = super().get_single_node()
        pending = [(root, 0)] if root is not None else []
        deepest: dict[Node, int] = {}
        while pending:
            node, depth = pending.pop()
            if depth > MAX_JSON_DEPTH:
                raise ConfigurationError("yaml", "JSON nesting exceeds the maximum depth")
            if deepest.get(node, -1) >= depth:
                continue
            deepest[node] = depth
            match node:
                case MappingNode():
                    for key, value in node.value:
                        pending.extend(((key, depth + 1), (value, depth + 1)))
                case SequenceNode():
                    pending.extend((child, depth + 1) for child in node.value)
        return root


def _construct_mapping(
    loader: UniqueSafeLoader, node: MappingNode, deep: bool = False
) -> dict[str, JsonValue]:
    loader.flatten_mapping(node)
    mapping: dict[str, JsonValue] = {}
    keys: set[str] = set()
    for key_node, value_node in node.value:
        if not isinstance(key_node, ScalarNode) or key_node.tag != "tag:yaml.org,2002:str":
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "mapping keys must be strings",
                key_node.start_mark,
            )
        key = key_node.value
        if key in keys:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "duplicate mapping key",
                key_node.start_mark,
            )
        keys.add(key)
        value = loader.construct_object(value_node, deep=deep)
        try:
            mapping[key] = JSON_VALUE.validate_python(value, strict=True)
        except ValidationError:
            raise ConfigurationError(
                "yaml", "configuration YAML must contain JSON-compatible values"
            ) from None
    return mapping


def _construct_sequence(loader: UniqueSafeLoader, node: yaml.SequenceNode) -> list[JsonValue]:
    values: list[JsonValue] = []
    for child_node in node.value:
        value = loader.construct_object(child_node)
        try:
            values.append(JSON_VALUE.validate_python(value, strict=True))
        except ValidationError:
            raise ConfigurationError(
                "yaml", "configuration YAML must contain JSON-compatible values"
            ) from None
    return values


UniqueSafeLoader.add_constructor("tag:yaml.org,2002:map", _construct_mapping)
UniqueSafeLoader.add_constructor("tag:yaml.org,2002:seq", _construct_sequence)


def load_yaml(text: str) -> YamlDocument:
    depth = 0
    for event in yaml.parse(text, Loader=UniqueSafeLoader):
        match event:
            case CollectionStartEvent():
                if depth > MAX_JSON_DEPTH:
                    raise ConfigurationError("yaml", "JSON nesting exceeds the maximum depth")
                depth += 1
            case CollectionEndEvent():
                depth -= 1
            case ScalarEvent(value=value):
                if depth > MAX_JSON_DEPTH:
                    raise ConfigurationError("yaml", "JSON nesting exceeds the maximum depth")
                try:
                    value.encode("utf-8")
                except UnicodeEncodeError:
                    raise ConfigurationError(
                        "yaml", "YAML strings must contain valid Unicode scalar values"
                    ) from None
    loaded = yaml.load(text, Loader=UniqueSafeLoader)
    try:
        document = JSON_DOCUMENT.validate_python(loaded, strict=True)
        _validate_json(document)
        return document
    except ValidationError:
        raise ConfigurationError(
            "yaml", "configuration YAML must contain JSON-compatible values"
        ) from None


def _validate_json(value: JsonValue, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ConfigurationError("yaml", "JSON nesting exceeds the maximum depth")
    match value:
        case dict():
            for child in value.values():
                _validate_json(child, depth + 1)
        case list():
            for child in value:
                _validate_json(child, depth + 1)
        case float() if not math.isfinite(value):
            raise ConfigurationError("yaml", "JSON numbers must be finite")
        case str() | int() | float() | bool() | None:
            return
        case unreachable:
            assert_never(unreachable)
