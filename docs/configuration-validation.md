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

The check validates YAML, schemas, plugin and binder metadata, references, route capabilities
and required environment names for other plugins. For registered Matrix clients it
reads and validates local Ready credential files and their bindings. It doesn't
resolve other secret values, call adapter factories, load a Matrix SDK, open inbox
or crypto SQLite databases, make network requests or create directories. Trusted Entry Points may execute
import-time code; plugins aren't sandboxed. Success doesn't prove executable runtime
bindings, valid credentials, provider health or delivery. `.env` isn't loaded
automatically. Credential preparation is in the [Matrix runbook](matrix-e2ee-runbook.md).

## Managed Matrix Identities

Root `matrix.base_path` defaults to `runtime/matrix`; `matrix: {}` is valid.
Relative paths use the working directory. The root must already exist, be owned
by the effective runtime UID and be private (`0700`); a missing root is an error,
including during `config check`. Checking never creates it or its children.
`run`, controller `start`, `matrix login` and `matrix resume` create managed
credential/crypto child directories when needed, with directories `0700` and
files `0600`. Missing crypto state for an existing identity is an error, never a
request to recreate its keys.

Each Matrix client ID is an automatically generated random 8-byte uint64 rendered
as a decimal **string**, from `"0"` through `"18446744073709551615"`. Quote it in YAML
and command arguments. IDs remain stable and retired IDs are never reused. Paths
are derived from the ID under `matrix.base_path`:

- `credential/<id>.json` holds that identity's private credentials and readiness state.
- `crypto/<id>/` contains `crypto.db`, stable `owner.lock` and optional
  `crypto.db-wal` / `crypto.db-shm`.

Matrix clients don't accept `credential_file` or `options.crypto_store_path`.
Connection reference names need no corresponding environment values: homeserver, user, device,
token, pickle key and room bindings come from that client's file. There's no
five-variable Matrix requirement, global environment merge or environment fallback.
Other plugins keep their existing secret-reference and configuration semantics.
Each Ready identity binds one room. Additional targets may reuse its bound target's
`url_env` reference, but unbound room references are rejected even when an ambient
environment value names the same room. Registered crypto metadata requires both
`crypto.db` and `owner.lock`; only WAL/SHM files are optional.

Use `matrix login -c CONFIG [--trust-mode sas|tofu] [--target-id ID]` to register
a new identity interactively. After Ready it appends the client and a minimal
target to the selected YAML; it doesn't add routes or reload/start the engine.
The controller supplies its selected configuration when `-c` is omitted there.
`matrix resume --client-id ID` retains the same identity and can finish YAML
publication without another login. Credential `schema_version: 1` denotes SAS and
`schema_version: 2` denotes TOFU; both are current trust modes. Former Matrix
configuration and controller version-1 records are rejected; there's no old-record
reader or migration tool. See the [Matrix runbook](matrix-e2ee-runbook.md) for safe
bootstrap, uncertain-login restrictions and terminal ID deletion.

Cold `status`, queue and DLQ reads don't load Matrix credentials. `matrix lsid`
lists registered Matrix clients, including disabled clients, from structural YAML
only, without credentials, SDK discovery, network access or database access.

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
Absent or null means no LLM key requirements; `open_llm()` requires a non-null
section. Pipeline `run` checks configured key names and invokes the service only
for explicitly enabled native Polymarket title shortening, which defaults to off.
The [general example](../configs/relay.example.yaml) has a commented two-node block;
use actual endpoints/models in your `runtime/` relay file.

The first three fields below belong to `llm`; the rest belong to each `llm.nodes` entry.

| Field | Required/default | Meaning |
| --- | --- | --- |
| `nodes` | Required, nonempty mapping | ASCII names matching `^[A-Za-z0-9_-]+$`. |
| `default_node` | Required | Exact configured node name; no first-entry fallback. |
| `debug` | `false` | Strict boolean; explicit `true` enables full invocation diagnostics for configured nodes. Separate from Source `options.debug`. |
| `base_url` | Required | HTTPS API root with host and valid port; no embedded credentials, query, fragment, backslashes, whitespace or control characters. The SDK appends the operation path to this root. |
| `api_key_env` | Required | Bare environment name matching `^[A-Za-z_][A-Za-z0-9_]*$`; no literal key or interpolation. |
| `model` | Required | Nonblank valid Unicode, preserved exactly. Neither model nor base URL may contain `${`. |
| `timeout_seconds` | `60` | Finite positive number; outer logical timeout including queueing. |
| `request_timeout_seconds` | `20` | Finite positive number; native SDK network-phase timeout. |
| `max_concurrency` | `4` | Strict positive integer; caps actual node requests across callers sharing that service. |
| `max_retries` | `2` | Strict nonnegative integer; SDK retries after the initial request. `0` disables retries. |
| `max_output_tokens` | Unset | Optional strict positive integer. |
| `token_limit_parameter` | `max_completion_tokens` | Choose `max_completion_tokens` or `max_tokens`; send only the selected name when `max_output_tokens` is set. |
| `temperature` | Unset | Optional finite number, with no local model-specific range; explicit zero is preserved. |

LLM numeric fields reject booleans and numeric strings; integer fields don't coerce
floats. Unknown fields are rejected. Absent/null `max_output_tokens` and
`temperature` are omitted from requests. LLM retries are independent of pipeline `retry`.

`llm.debug` rejects strings, numbers and null; omission keeps it off.
`engine.log_level: DEBUG` alone never enables prompt/body logging. Explicit
`llm.debug: true` permits full prompts, request parameters and untruncated
response/error bodies, with credential/auth/cookie values redacted. Ordinary
content may contain sensitive information by design. Attempt correlation, metadata
and output destinations are described in [LLM diagnostics](logging.md#llm-完整调用诊断).

`config check` checks only that each configured LLM key name exists, without reading
values or constructing clients. Empty or unusable values pass this names-only stage;
it doesn't inspect `OPENAI_CUSTOM_HEADERS` or prove provider compatibility.

`open_llm` validates the entire root schema and resolves only LLM credentials before
constructing clients. Keys must be nonblank header-safe ASCII (`0x20..0x7E`) and
aren't trimmed. `environment=None` uses the process environment; an explicit `{}`
stays empty. `.env` isn't loaded; key rotation requires closing and reopening.

A nonempty **process** `OPENAI_CUSTOM_HEADERS` is rejected before client construction,
even with an explicit environment mapping; missing or empty is allowed. Other optional
SDK account settings retain native behavior. See [LLM usage](operating-runbook.md#独立-llm-服务)
for the public API, partial replies, timeout/retry costs and caller drain responsibility,
and the [proxy guide](network-proxy.md#当前支持范围) for the direct-only boundary.

## Polymarket Observation And Dedup

Polymarket Top N keeps the legacy plugin key `polymarket_top10` for compatibility;
keep existing Source/route IDs. It observes active parent events ordered by
`volume24hr`, using one verified HTTPS GET per poll with redirects disabled. Each
startup waits one full configured interval before its first poll. There's no immediate fetch/test-send
or history backfill; existing pending deliveries may run immediately.

`options.top_n` defaults to `10` and accepts only strict integers from `10` through
`100`, inclusive. Booleans, floats, strings and null are invalid. N controls the
parent count requested by the single `/events` request and the numeric N in the
notification heading; the default keeps the existing compact heading unchanged.
The response may contain `0..N` parents, all ranked in their returned order,
without refill or pagination. Responses containing more than N parents are rejected.

Within an `unknown` family, eligible child summaries prioritize actual Yes quote
descending only when every original child has confirmed Yes/No structure; ties use
`volume24hr` descending (missing last), then original order. At most three children
are selected, using their full questions as labels. Mixed families, or any
nonbinary or structurally unconfirmed original child, retain volume order for the
whole parent's child selection, even if the offending child is ineligible.
Existing status, complete-quote and duplicate checks still apply; inactive or
unquoted children with confirmed Yes/No structure remain ineligible without
disabling this gate. Known date, numeric and categorical policies, parent ranking
and checkpoint/unchanged-ID behavior are unchanged.

`options.event_budget_bytes` defaults to `500` and accepts only strict positive
integers; booleans, floats, strings, null, zero and negatives are invalid. At startup,
the shared digest budget is `event_budget_bytes * configured top_n`, never reduced
by a smaller response count. Default Top 10/20/100 budgets are
`5000`/`10000`/`50000` UTF-8 bytes. The nominal `500` isn't a per-parent hard cap.
Count the exact final plaintext, including heading, ranks, titles, links,
statistics, quotes and newlines. Reserve every parent's mandatory title/link slot,
then greedily admit whole detail blocks in rank order; each can borrow all remaining
shared space. LLM-off rendering uses the same allocator. The actual caller/engine
serialized-event hard cap still applies independently. If the final mandatory
title base exceeds a cap after title replacements or fallbacks resolve, the
observation fails without truncation or checkpoint advance.

With strict boolean `options.debug: false` (the default), the Source compares only
ordered parent event IDs. The first valid observation and later membership/order
changes emit a complete digest and advance the checkpoint revision. Metadata,
prices, child details, exclusion policy or text changes alone don't emit or advance
the baseline. Changing only N or the budget also stays suppressed when the returned
ordered IDs are identical. Repeated empty lists remain suppressed across restart. Optional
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

Selection happens on the server: retain all `0..N` returned parents in
their original order. There's no local removal, refill, pagination, hidden retry
or unfiltered fallback. Invalid core pages are rejected. With exclusions enabled,
malformed tags or a returned excluded ID reject the whole observation, never a
partial digest/checkpoint. Missing, null or empty tags retain the parent without
proving complete classification. Disabled exclusions don't validate tags.
Optional-detail fallback doesn't turn rejected observations into successful results.

## Polymarket LLM Title Shortening

`polymarket_top10.options.llm_summary` is optional and defaults to off. Omission or
`enabled: false` uses original titles with the same shared budget, without opening
an LLM service for this feature. The
[profile](../configs/polymarket-matrix.example.yaml) shows these defaults:

| Field | Default and meaning |
| --- | --- |
| `enabled` | Strict boolean, default `false`. |
| `node` | Default `null`; when provided, a valid node name. An enabled Source requires an explicit node in root `llm.nodes`, without fallback to `llm.default_node`. |
| `timeout_seconds` | Default `8`; finite positive number, rejecting booleans and numeric strings. Each parent's budget starts on local admission after acquisition; excludes the local pending queue, includes waiting for node allowance. |
| `max_concurrency` | Strict positive integer, default `1`; rejects booleans, floats, numeric strings and null. Bounds admitted parent calls within one Source observation. |

Unknown fields are rejected. Configure actual endpoints, models and credential
references under [Independent LLM Nodes](#independent-llm-nodes) in your operational
YAML before enabling. The profile doesn't configure a provider. `POLYMARKET_LLM_API_KEY`
is only an optional environment-name example; the node must reference it through
`api_key_env`, and `.env` isn't loaded automatically. Invalid configuration, missing
names and credential preflight failures are startup errors, not runtime fallback.
Cold inspection doesn't acquire an LLM-secret dependency.

After validation, classification and unchanged-ID suppression, each selected
parent's title and all selected market labels (up to three per parent) are prepared
before budget allocation. No detail blocks are pruned before LLM processing, and
prompt construction doesn't require an oversized `SourceEvent`. Each parent
reuses cached replacements on a hit or makes one independent logical `complete()`
call on a miss. All successful replacements and per-parent original-text fallbacks
resolve before the final shared allocation.
`sources[].options.llm_summary.max_concurrency: 1` keeps sequential processing with
separate deadlines, so call time accumulates across cache misses. Values above `1`
allow bounded concurrent parent work for that observation; results retain the
original rank order regardless of completion order. Work depends on the actual
returned parent count. Disabled, suppressed and empty observations make no calls.
The model can replace titles only: parent order/ranks, selected children, outcome
labels, quotes, counts, links, volume and presentation come from the current
observation. Allocation then reserves all parent title/link slots and considers
whole detail blocks in rank order; shorter titles can leave room for more details.
There's no global LLM Processor.

This local limit is independent of `llm.nodes.<node>.max_concurrency`, which still
caps actual node requests across all callers sharing that service. Neither limit
provides an isolated provider rate quota. Calls waiting for node allowance or
physical drain still occupy a local slot.

Each request and reply has exactly `title` and `markets`, with each market containing
an integer `id` and a `label`. IDs retain the original child ordinals within that
parent; they are request-local identifiers, not upstream market IDs. A complete
`stop` reply must contain one strict JSON result with exactly the supplied IDs,
count and order. Changed text must satisfy safety and sibling-distinction checks.
Individual titles or labels may grow only when that parent's combined title/label
code-point count and UTF-8 bytes both do not grow. This per-parent reply validation
is separate from the digest's shared space allocation. Input/reply text limits are
`32768`/`65536` UTF-8 bytes per call. An expected `LlmError`, owned timeout or invalid
result retains only that parent's original text, preserving successful siblings.
No invalid parent result is partially applied or repaired. Final checks use all
resolved replacements together, so later savings can fund an earlier title. If
the mandatory title base still exceeds a limit, a replacement that grows its
parent title's UTF-8 or JSON size falls back locally before another final check.
The resolved digest must fit both limits; an oversized final mandatory title base
is a Source failure without checkpoint advance. External cancellation and
unexpected faults propagate.

Eligible native polling and streaming composition share a service-bound, 128-entry
LRU across sources and polls within each `open_polymarket_llm()` context. Keys match
the exact `(node, system_prompt, user_prompt)` strings; the service's immutable
lifetime scopes model/provider configuration. Only successful title replacements
validated within the deadline and accepted by final allocation are cached;
omission decisions aren't cached. Failed, invalid, incomplete, timed-out,
cancelled or render-rejected attempts add no entry.
Every hit uses the current observation's ranks, quotes and details and reruns
shared allocation, so a hit doesn't preserve an earlier digest's omissions.
Concurrent cold misses aren't coalesced and
may each invoke the provider. The cache has no TTL or opt-out flag and adds no
configuration, dependencies or database format changes; no migration is required.

The system prompt is an editable UTF-8 package resource at
`src/relay_engine/infrastructure/prompts/polymarket_shortening.txt` in a source checkout.
Eligible native startup reads it once, before opening services, sources or SQLite,
and shares that text across sources and polls for the session. Missing, unreadable,
invalid UTF-8 or blank resources reject startup. Disabled native shortening and
custom-registry composition do not load it. Edits take effect on the next startup;
offline configuration checks do not load the resource. For a packaged deployment,
edit the deployed package resource rather than an unused source checkout.

The feature owns no retry loop. The selected node's native SDK `max_retries` may
produce several HTTP attempts within one logical call and the shortening budget.
Logical timeout requests cancellation; physical drain can exceed that budget and
must finish before releasing the local slot. External cancellation drains all
active calls before propagating.
Results form one durable digest with the existing atomic checkpoint commit.
Concurrency changes don't alter snapshots, checkpoints or pending messages and need
no storage migration. Before rollback to a binary without this option, remove
`llm_summary.max_concurrency` even when set to `1`, then check with that binary's schema.
Structural checks can't prove semantic fidelity: valid output can still change
negation, conditions, names, thresholds or dates. The provider receives one event's
title, all selected market labels and request-local IDs, including labels in detail
blocks later omitted by allocation; Matrix E2EE
doesn't cover that processing. See [runtime ownership and recovery](operating-runbook.md#polymarket-标题精简)
and [fallback diagnostics](logging.md#polymarket-标题精简回退).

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

Dedup and Source-option changes, including budget-only edits, affect later intake only: no rekeying stored rows,
resetting version-1 checkpoints, forcing unchanged IDs to emit in normal mode or
rewriting pending content/historical bindings. Source options aren't in routing
snapshots. Preserve Source/route IDs, checkpoints and immutable historical snapshots;
incompatible persisted formats need explicit migration. Older binaries reject
unsupported fields such as `event_budget_bytes` and `top_n`; remove them before
rollback, then run the older binary's offline `config check` against that configuration.

Keep operational configuration/state under `runtime/`. Relative SQLite and Matrix
base paths use the working directory, not the YAML directory. Follow the
[operating runbook](operating-runbook.md) for private storage, ownership, drain and
recovery; preserve current Matrix crypto state when restoring the inbox.
