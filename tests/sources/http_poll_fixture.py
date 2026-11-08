from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace

import httpx

from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from tests.sources.http_fixture import HttpsServer


@asynccontextmanager
async def poll_source(
    server: HttpsServer, settings: HttpExecutionSettings | None = None,
) -> AsyncIterator[HttpJsonPollSource]:
    configured = settings or HttpExecutionSettings(server.url, "payload", "json")
    source = HttpJsonPollSource(
        replace(configured, url=server.url + "/private-path"), SecretResolver({}),
        client_factory=lambda: httpx.AsyncClient(
            verify=server.ssl_context, trust_env=False, follow_redirects=True,
        ),
    )
    try:
        yield source
    finally:
        await source.aclose()
