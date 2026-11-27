import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Final, Never

from pydantic import JsonValue

from tests.unit.config_fixture import MINIMAL

KEY_NAME: Final = "T1_LLM_API_KEY"
NODE: Final[dict[str, JsonValue]] = {
    "base_url": "https://llm.example.org/prefix/v1",
    "api_key_env": KEY_NAME,
    "model": "  configured-model\u00e9  ",
}
MIXED_ROOT: Final = MINIMAL.replace("http_json_poll", "uninstalled-source").replace(
    "plugin: apprise", "plugin: uninstalled-client",
).replace("plugin: json_to_text", "plugin: uninstalled-processor").replace(
    "client_id: notices", "client_id: missing-client",
).replace("source_ids: [feed]", "source_ids: [missing-source]").replace(
    "target_ids: [alerts]", "target_ids: [missing-target]",
).replace("workers: {}", "workers: {delivery_lease_seconds: 1}").replace(
    "      external_id_path: id",
    "      headers: {Authorization: '${ENV:MISSING_PIPELINE_AUTH}'}\n"
    "      external_id_path: id",
) + """
network:
  proxy:
    enabled: true
    url: socks5://proxy.example.org:1080
    username_env: MISSING_PROXY_USER
    password_env: MISSING_PROXY_PASSWORD
"""


def llm_text(node: Mapping[str, JsonValue] | None = None) -> str:
    values = NODE if node is None else node
    return "\nllm: " + json.dumps({"default_node": "primary", "nodes": {"primary": values}})


@dataclass(frozen=True, slots=True)
class MembershipEnvironment(Mapping[str, str]):
    names: frozenset[str]
    observed: set[bool] = field(default_factory=set)

    def __contains__[KeyT](self, key: KeyT) -> bool:
        present = key in self.names
        self.observed.add(present)
        return present

    def __getitem__(self, key: str) -> Never:
        raise AssertionError("names-only checking read an environment value")

    def get[DefaultT](self, key: str, default: DefaultT | None = None) -> Never:
        raise AssertionError("names-only checking called environment.get")

    def __iter__(self) -> Iterator[str]:
        raise AssertionError("configuration iterated unrelated environment names")

    def __len__(self) -> int:
        raise AssertionError("configuration inspected environment length or truthiness")
