# Phase 1 Configuration Trust Boundary

## Status

Accepted for Phase 1.

## Decision

`relayctl config check` uses a private PyYAML `SafeLoader` that rejects duplicate
keys, non-string keys, and unsafe YAML tags. Pydantic models reject unknown
fields and validate source, processor, client, route, and reference schemas.
The loader checks collection depth and Unicode scalar validity before recursive
construction, and checks alias-graph depth before merge expansion. Scalar depth
64 is accepted; deeper documents and cyclic aliases are rejected with safe
configuration errors. Valid Unicode and shallow shared aliases are retained.

Plugin options retain the schema-validated values and defaults. Lease checks,
capability checks, and routing snapshots consume those normalized options, not
the original YAML scalars. JSON-field operands preserve omission versus explicit
`null` through serialization so routing snapshots can be validated again.

Source HTTP and WebSocket headers use a positive literal policy. Only `Accept`,
`Accept-Encoding`, `Accept-Language`, `Cache-Control`, `Content-Type`, and `User-Agent`
accept public literal strings (case-insensitive header names). All other names,
including unknown vendor headers and `X-API-Token`, are treated as potentially
authentication-bearing and require an exact `${ENV:NAME}` reference. A prefix
such as `Bearer ${ENV:NAME}`, a suffix, or interpolation in a public header is
rejected. Source references are acquisition-only and are not routing replay data.
Destination `url_env` fields store environment variable names. Validation checks
that referenced names are present using membership only, without retrieving
environment values, including for required source credentials.

HTTP query parameters do not support interpolation in names or values. The
central policy in `infrastructure/source_credentials.py` case-folds query names,
removes hyphens and underscores, and checks credential aliases with an optional
leading `x`. Credential aliases are `accesskey`, `accesstoken`, `apikey`, `apitoken`,
`auth`, `authorization`, `authtoken`, `bearer`, `clientsecret`, `credential`,
`credentials`, `idtoken`, `key`, `password`, `passwd`, `pwd`, `refreshtoken`,
`secret`, `secretkey`, `sessionid`, `sessiontoken`, `sig`, `signature`, and `token`.
For example, `api_key`, `API-KEY`, and `X_API_TOKEN` are rejected with literal
values. Public parameters such as `category`, `page`, and `locale` retain their
original names and values. Invalid parameters cause validation failure; the
validator does not silently delete them or convert them into headers.

These rules guarantee rejection of non-public header literals and recognized
credential query names. They do not automatically detect arbitrary secrets in
administrator-supplied strings. Administrators must keep public header/query
values, URL paths, subscription payloads, routing conditions, processor options,
and other public configuration free of secrets. An upstream requiring credentials
in a query string or subscription body is not supported by the built-in secret
injection policy; do not disguise credentials under a public parameter name.

Plugin Entry Points are trusted local Python code, not a sandbox. Discovery calls
`EntryPoint.load()` to inspect and validate plugin factory metadata and options
schemas. It never calls `create()`, resolves credential values, performs network
I/O, or writes a database. A plugin module can execute arbitrary code at import
time, so operators must install only trusted plugin distributions.

Built-in plugins register schema-only descriptors in this phase. Their factories
are not available and configuration validation does not imply that acquisition,
processing, or delivery behavior is implemented.

## Consequences

Configuration errors expose a field path and a generic reason without echoing
input values. The durable routing boundary is defined by the typed
`routing_snapshot_payload(config: RelayConfig) -> RoutingSnapshotPayload` projection
in `infrastructure/routing_snapshot.py`. `_snapshot` serializes this projection,
not the complete acquisition configuration. It retains source `id`, client `id`
and `plugin`, complete target identity and destination `url_env` names, and
ordered routes with their conditions, enabled state, source/target references,
ordered processor plugins and all processor options. Source plugin options,
URLs, headers (including ENV references), raw query parameters, subscription
payloads, polling/connect settings, dedup settings, and client transport options
are excluded: an already-acquired event does not need them for pure routing.
Runtime acquisition/delivery configuration remains available separately.

Canonical snapshots use SHA-256 over stable JSON serialization of that routing
projection. Changing actual environment values or acquisition-only settings must
not change the routing hash. Changing processor options or route/processor order
must change it. Only destination ENV names, never their actual values, enter
the routing payload. Routing literals are still trusted administrator data, not
automatically secret-scanned strings. Phase 1 snapshot drafts are unreleased and
have never been persisted; no legacy-format compatibility shim is needed.
Python 3.14/Linux is the only locally verified environment; the package
declaration remains Python >=3.12.

Pydantic `frozen=True` prevents model field reassignment but does not recursively
freeze JSON lists and mappings. Domain models deep-copy accepted JSON values at
construction so inputs do not share mutable storage with a constructed model;
callers must still treat a model's nested JSON containers as read-only.
Delivery lease validation requires a configured delivery lease to exceed the
largest client transport timeout by five seconds; source polling/connect timeouts
do not affect delivery lease sizing.
