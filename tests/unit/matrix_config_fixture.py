import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Final, Never

from pydantic import JsonValue

from tests.unit.config_fixture import MINIMAL

MATRIX_REFERENCES: Final = (
    ("homeserver_env", "MATRIX_HOMESERVER"),
    ("user_id_env", "MATRIX_USER_ID"),
    ("device_id_env", "MATRIX_DEVICE_ID"),
    ("access_token_env", "MATRIX_ACCESS_TOKEN"),
    ("pickle_key_env", "MATRIX_PICKLE_KEY"),
)
MATRIX_ENVIRONMENT: Final = {
    **{name: "matrix-config-placeholder" for _, name in MATRIX_REFERENCES},
    "MATRIX_ROOM_ID": "matrix-room-placeholder",
}
MATRIX_DEFAULTS: Final[dict[str, JsonValue]] = {
    **dict(MATRIX_REFERENCES),
    "timeout_seconds": 30,
    "max_concurrency": 1,
}
OVERRIDDEN_REFERENCES: Final = tuple(
    (field, "OVERRIDE_" + name) for field, name in MATRIX_REFERENCES
)
MATRIX_OVERRIDES: Final[dict[str, JsonValue]] = {
    **dict(OVERRIDDEN_REFERENCES),
    "timeout_seconds": 44,
    "max_concurrency": 1,
}
EXAMPLE_CONFIG_HASH: Final = "bb3be19a881f7f5429db952981c2297efac7e47ba50a81fa655d4aa2a562ba94"
EXAMPLE_RULES_JSON: Final = (
    '{"clients":[{"id":"notifications","plugin":"apprise"}],"routes":['
    '{"enabled":true,"id":"market_notices","processors":[{"options":'
    '{"missing_field":"reject","template":"\u4e8b\u4ef6: {type} | \u6807\u9898: {title}"},'
    '"plugin":"json_to_text"}],"source_ids":["market_http"],'
    '"target_ids":["telegram_alerts","feishu_alerts"],"when":{"content_kind":"json",'
    '"json_field":{"operator":"in","path":"type","values":["alert","critical"]}}},'
    '{"enabled":true,"id":"live_stream_telegram","processors":[{"options":'
    '{"missing_field":"reject","template":"\u4ea4\u6613\u4e8b\u4ef6: {symbol} | {price}"},'
    '"plugin":"json_to_text"}],"source_ids":["live_stream"],'
    '"target_ids":["telegram_alerts"],"when":{"content_kind":"json","json_field":null}}],'
    '"sources":[{"id":"market_http"},{"id":"live_stream"}],"targets":['
    '{"client_id":"notifications","destination":{"url_env":"TELEGRAM_APPRISE_URL"},'
    '"id":"telegram_alerts"},{"client_id":"notifications",'
    '"destination":{"url_env":"FEISHU_APPRISE_URL"},"id":"feishu_alerts"}]}'
)


def matrix_text(options: dict[str, JsonValue] | None = None) -> str:
    return MINIMAL.replace("schema_version: 1", "schema_version: 1\nmatrix: {}").replace(
        "notices", "'18446744073709551615'",
    ).replace("plugin: apprise", "plugin: matrix_e2ee").replace(
        "TELEGRAM_APPRISE_URL", "MATRIX_ROOM_ID",
    ).replace("options: {}", "options: " + json.dumps(options or {}))


@dataclass(frozen=True, slots=True)
class NamesOnlyEnvironment(Mapping[str, str]):
    names: frozenset[str] = frozenset(MATRIX_ENVIRONMENT)

    def __getitem__(self, key: str) -> Never:
        raise AssertionError("configuration must not read secret values")

    def __contains__[KeyT](self, key: KeyT) -> bool:
        return key in self.names

    def __iter__(self) -> Iterator[str]:
        return iter(self.names)

    def __len__(self) -> int:
        return len(self.names)
