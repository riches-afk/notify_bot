# Configuration Choices And Validation

Defaults fill omitted fields; examples show selected values. Supported choices also
depend on implemented capabilities and runtime safety checks. Start from the
[general example](../configs/relay.example.yaml) or
[Polymarket to Matrix profile](../configs/polymarket-matrix.example.yaml).
See the [documentation index](README.md) for core guarantees.

## Defaults And Supported Choices

- Polling `interval_seconds` accepts positive integers. The Polymarket example uses
  `3600` seconds; omitting the field uses the common Source default of `60`.
- Dedup defaults to `external_id`. You can choose `content_window` with a positive
  integer `window_seconds`; that field isn't accepted with `external_id`.
- `ws_json.options.reconnect_max_seconds` accepts positive integers and defaults
  to `60`. You may select a larger cap; the final jittered delay respects it.

Very large intervals can exceed the scheduler's time representation after config
checking. An accepted interval doesn't promise notifications or upstream rate compliance.

## Offline Configuration Check

With the example's required environment names set, run from the repository root:

```bash
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

The check validates YAML, schemas, plugin metadata, references, route capabilities
and required environment names. It doesn't resolve secret values, call adapter
factories, open SQLite or make network requests. Trusted Entry Points may execute
import-time code; plugins aren't sandboxed. Success doesn't prove executable runtime
bindings, valid credentials, provider health or delivery. `.env` isn't loaded
automatically. The check doesn't read `run --matrix-credentials` files; it still
checks environment names. Credential preparation is in the [Matrix runbook](matrix-e2ee-runbook.md).

## Validity And Safety Relationships

- Use known schemas, plugins and option fields, unique IDs, valid references and
  compatible route content types. Required pipeline intervals, timeouts, counts and windows
  are positive integers; configured rates are finite and positive.
- Retry `max_delay_seconds >= base_delay_seconds`; backlog hard limits must be at
  least soft limits. `workers.delivery_lease_seconds` defaults to `120` and must be
  `> timeout_seconds + 5` for each configured delivery client, using its client timeout.
- Generic HTTP/WS `external_id` dedup needs `options.external_id_path`. HTTP
  `cursor_query_param`/`next_checkpoint_path` and proxy `username_env`/`password_env`
  must each be paired.

Current capabilities require UTC scheduling, one Router (`routing_concurrency: 1`),
serial Matrix sending (`max_concurrency: 1`), GET-only HTTPS polling,
`json_to_text.missing_field: reject` and Apprise `internal_retries: 0`.
Unsupported capabilities may be deliberately implemented later; deleting validation
alone doesn't implement them.

Runtime still enforces event/batch, HTTP body and WS message limits, JSON validity,
TLS verification and redirect/credential-origin checks. Caller/engine settings may
lower the current ceilings of `262144` serialized bytes per event and `100` events
per batch; these aren't process-memory bounds.

Use secret references rather than YAML credentials; keep secrets out of source
URLs, query parameters and subscriptions. Matrix requires E2EE, exact identity,
authorized devices and any required frozen TOFU room baseline; see the
[Matrix runbook](matrix-e2ee-runbook.md). Opt-in SOCKS5 uses remote target DNS,
has no direct fallback and rejects Apprise/unsupported bindings; see the [proxy guide](network-proxy.md).

## Independent LLM Nodes

The same `RelayConfig` with `schema_version: 1` accepts optional top-level `llm`.
Absent or null means no LLM configuration or key requirements; `open_llm()` requires
a non-null section. Pipeline `run` checks configured key names but doesn't invoke
the service. The [general example](../configs/relay.example.yaml) has a fully
commented two-node block; use actual endpoints/models in your `runtime/` relay file.

The first two fields below belong to `llm`; the rest belong to each `llm.nodes` entry.

| Field | Required/default | Meaning |
| --- | --- | --- |
| `nodes` | Required, nonempty mapping | ASCII names matching `^[A-Za-z0-9_-]+$`. |
| `default_node` | Required | Exact configured node name; no first-entry fallback. |
| `base_url` | Required | HTTPS API root with host and valid port; no embedded credentials, query, fragment, whitespace or control characters. Preserve the path prefix; the SDK appends the operation path. |
| `api_key_env` | Required | Bare environment name matching `^[A-Za-z_][A-Za-z0-9_]*$`; no literal key or interpolation. |
| `model` | Required | Nonblank valid Unicode, preserved exactly. Neither model nor base URL may contain `${`. |
| `timeout_seconds` | `60` | Finite positive number; outer logical timeout including queueing. |
| `request_timeout_seconds` | `20` | Finite positive number; native SDK network-phase timeout. |
| `max_concurrency` | `4` | Strict positive integer; independent permits per node. |
| `max_retries` | `2` | Strict nonnegative integer; SDK retries after the initial request. `0` disables retries. |
| `max_output_tokens` | Unset | Optional strict positive integer. |
| `token_limit_parameter` | `max_completion_tokens` | Choose `max_completion_tokens` or `max_tokens`; send only the selected name when `max_output_tokens` is set. |
| `temperature` | Unset | Optional finite number, with no local model-specific range; explicit zero is preserved. |

LLM numeric fields reject booleans and numeric strings; integer fields don't coerce
floats. Unknown fields are rejected. Absent/null `max_output_tokens` and `temperature`
are omitted from the SDK request rather than sent as null or invented defaults.
LLM retries are independent of the top-level pipeline `retry` settings.

`config check` checks membership of each configured LLM key name without reading
its value or constructing an SDK client. A present empty or otherwise unusable
value passes this names-only stage. The check doesn't inspect `OPENAI_CUSTOM_HEADERS`.
Cold status/health/queue/DLQ reads validate the shared schema without LLM keys or SDK
imports; malformed LLM structure can still fail root validation.

`open_llm(config_path, *, environment=None)` validates the entire root document,
then resolves only LLM keys. It skips unrelated plugin discovery, operational and
route-reference checks, pipeline secrets and proxy compatibility checks; no pipeline
or SQLite resources are opened. It reads each distinct configured key value once
before constructing any client. Keys must be nonblank header-safe ASCII (characters
`0x20..0x7E`); accepted values are preserved without trimming. `environment=None`
uses the process environment; an explicit `{}` stays empty. No `.env` is auto-loaded;
key rotation requires closing and reopening the service.

A nonempty **process** `OPENAI_CUSTOM_HEADERS` is rejected before native construction,
even with an explicit environment mapping, because the SDK can independently merge
it into headers. Missing or empty is allowed; the opener never modifies process
headers or environment. Other optional SDK account settings retain native behavior.
Read the [LLM decision and API](decisions/llm-openai-compatible.md) for direct-only
transport, retry/timeout limits, partial replies and caller drain responsibility.

## Polymarket Observation And Dedup

`polymarket_top10` observes active parent events ordered by `volume24hr`, using one
verified HTTPS GET per poll with redirects disabled. Each startup waits one full
configured interval before its first poll. There's no immediate fetch/test-send
or history backfill; existing pending deliveries may run immediately.

With strict boolean `options.debug: false` (the default), the Source compares only
ordered parent event IDs. The first valid observation and later membership/order
changes emit a complete digest and advance the checkpoint revision. Metadata,
prices, child details, exclusion policy or text changes alone don't emit or advance
the baseline. Repeated empty lists remain suppressed across restart. Optional
market details may fall back to rank/title; every parent stays in the digest.
See [logging](logging.md) for optional-detail diagnostics.

The recommended `external_id` policy distinguishes A-B-A occurrences through their
revision IDs. In normal mode, `content_window` instead deduplicates content within
fixed receipt-time buckets, ignoring external IDs. If both A digests are identical
and received in the same bucket, the second may be suppressed while its checkpoint
still advances atomically. Repetition across buckets isn't reliably deduplicated.

With `options.debug: true`, every successful valid poll emits a complete digest,
including unchanged and valid empty lists. Each emission advances the durable
revision and has a distinct external ID. Default polling/streaming composition
uses `external_id` for this Source even when `content_window` is configured.
Rendering adds no debug marker. Cadence, the full initial wait, E2EE, backpressure,
size limits and delivery retry idempotency still apply.

Failed acquisition emits no digest and doesn't advance the checkpoint or consume
a revision in either mode. Intake commits admitted events and checkpoint progress
atomically, without waiting for remote receipt. Emission doesn't guarantee delivery;
send failures follow the usual retry/DLQ path.

## Polymarket Server Tag Exclusions

`options.exclude_tag_ids` defaults to `[]`, which disables exclusions; omission
does the same. The shipped profile uses `exclude_tag_ids: ['1', '21', '100639']`.
IDs must be strings matching `^[1-9][0-9]*$`, using ASCII positive decimal digits;
numeric YAML isn't converted to strings. Any configured ID matches for exclusion
(OR); labels and slugs don't participate, and example IDs aren't fixed category rules.

Selection happens on the server: retain all zero through ten returned parents in
their original order. There's no local removal, refill, pagination, hidden retry
or unfiltered fallback. Invalid core pages are rejected. With exclusions enabled,
malformed tags or a returned excluded ID reject the whole observation, never a
partial digest/checkpoint. Missing, null or empty tags retain the parent without
proving complete classification. Disabled exclusions don't validate tags.
Optional-detail fallback doesn't turn rejected observations into successful results.

## WebSocket Controls

Generic `ws_json` uses verified WSS. Source-level `interval_seconds` and
`timeout_seconds` don't control streaming. Its options are:

- `connect_timeout_seconds` (default `10`): bounds each connection establishment
  and the subscription send separately, not the lifetime of a healthy stream.
- `heartbeat_seconds` (default `25`): sets the Ping interval and Pong timeout.
- `reconnect_max_seconds` (default `60`): caps exponential backoff after jitter.
  Durable progress, including empty or duplicate-only commits, resets backoff.

Reconnects continue until stopped. Generic `resume_supported` must be `false`:
there's no replay/checkpoint protocol, so disconnects, backpressure and shutdown
can lose messages. `gap_risk` reports possible loss, not recovered history.
WSS allows bounded same-origin redirects, rejecting cross-origin/downgrade handoffs
before forwarding credentials; HTTP polling doesn't follow redirects.

## Persisted Configuration And State

Dedup and Source-option changes affect later intake only: no rekeying stored rows,
resetting version-1 checkpoints, forcing unchanged IDs to emit in normal mode or
rewriting pending content/historical bindings. Source options aren't in routing
snapshots. Preserve source IDs, checkpoints and immutable historical snapshots;
incompatible persisted formats need explicit migration. Check older binaries with
their supported fields before use.

Keep operational configuration/state under `runtime/`. Relative SQLite and Matrix
crypto paths use the working directory, not the YAML directory. Follow the
[operating runbook](operating-runbook.md) for private storage, ownership, drain and
recovery; preserve current Matrix crypto state when restoring the inbox.
