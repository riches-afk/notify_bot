import re
from typing import Final

from relay_engine.clients.apprise_api import (
    Apprise,
    AppriseAsset,
    AppriseImproperlyConfigured,
    NotifyBase,
    PersistentStoreMode,
)
from relay_engine.domain.client_options import AppriseOptions
from relay_engine.domain.errors import SendError
from relay_engine.domain.models import JsonValue

_ENV_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_URL_START: Final = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_URL_LIST: Final = re.compile(r"[,;][A-Za-z][A-Za-z0-9+.-]*://")


def destination_reference(destination: dict[str, JsonValue]) -> str:
    name = destination.get("url_env")
    if (
        set(destination) != {"url_env"} or not isinstance(name, str)
        or _ENV_NAME.fullmatch(name) is None
    ):
        raise SendError("permanent", code="destination_invalid")
    return name


def prepare_notifier(url: str, options: AppriseOptions) -> NotifyBase:
    if (
        _URL_START.match(url) is None or any(character.isspace() for character in url)
        or _URL_LIST.search(url) is not None
    ):
        raise SendError("permanent", code="destination_invalid")
    asset = AppriseAsset(
        storage_mode=PersistentStoreMode.MEMORY, async_mode=False,
        default_service_retry=0, service_timeout=0,
        result_log_memory_size=0, result_log_disk_size=0,
    )
    try:
        notifier = Apprise.instantiate(url, asset=asset, suppress_exceptions=False)
    except AppriseImproperlyConfigured:
        raise SendError("permanent", code="destination_invalid") from None
    if notifier is None:
        raise SendError("permanent", code="destination_invalid")
    notifier.retry = 0
    notifier.socket_connect_timeout = float(options.timeout_seconds)
    notifier.socket_read_timeout = float(options.timeout_seconds)
    manager = Apprise(asset=asset)
    if not manager.add(notifier) or len(manager) != 1:
        raise SendError("permanent", code="destination_invalid")
    selected: NotifyBase = manager[0]
    if not selected.enabled or len(selected) != 1:
        raise SendError("permanent", code="destination_invalid")
    return selected
