# Configuration Choices And Validation

Defaults and examples aren't allowed-value rules. A default fills an omitted field;
an example chooses one working shape. Separate schema, capability, execution and safety
checks still decide whether a configuration is valid and supported.

## Three Relaxed Restrictions

| Setting | Supported choice | Unchanged default or example |
| --- | --- | --- |
| `polymarket_top10.interval_seconds` | A positive integer, not a mandatory hourly interval | The example explicitly uses `3600`; omitted `SourceConfig.interval_seconds` remains `60` |
| `polymarket_top10.dedup` | `external_id`, or explicit `content_window` with a positive integer `window_seconds` | `external_id` remains the default and recommendation |
| `ws_json.options.reconnect_max_seconds` | A positive integer with no artificial 60-second ceiling | Default `60`; the user's cap always bounds the final jittered delay |

These choices don't change numeric examples, stored formats or historical snapshots.
They don't promise a notification every interval or compliance with upstream rate limits.
Polling intervals must also fit the scheduler's time representation; extremely large
integers can still fail during scheduler setup rather than configuration checking.

## Polymarket Observation And Dedup

Each startup waits one full configured interval before its first poll. There's no immediate
fetch/test-send or history backfill; existing pending deliveries may still run immediately.
The Source compares only ordered parent event IDs. An unchanged list or metadata-only
change emits nothing, regardless of interval or dedup mode. A membership/order change
produces one complete digest and a new checkpoint revision.

The recommended `external_id` mode keeps distinct A-B-A occurrences through their revision
IDs. Opt-in `content_window` instead hashes content in fixed receipt-time buckets, ignoring
the external ID. If both A digests are identical and received in the same bucket, the second
A may be suppressed even though its checkpoint still advances atomically. Cross-bucket
repetition isn't reliably deduplicated. Switching policies affects later intake only; it
doesn't rekey existing stored rows, rewrite checkpoints or force an unchanged list to emit.

The fixed Gamma query, empty `options: {}`, TLS checks, page validation and event limits
remain. See the [Source contract](decisions/polymarket-matrix-e2ee.md#source-contract).

## WebSocket Controls

The reconnect algorithm is unchanged: a one-second base doubles with saturation, and
`delay = min(configured_cap, base * jitter())`, with default jitter in `[0.8, 1.2]`.
Every successful durable commit, including empty/duplicate progress, resets the base.
Larger caps don't add replay or recovery guarantees.

For generic `ws_json`, Source-level `interval_seconds` and `timeout_seconds` aren't streaming
controls. Use `options.connect_timeout_seconds` for each establishment and subscription
deadline, `options.heartbeat_seconds` for Ping/Pong, and `options.reconnect_max_seconds` for
backoff. None is a stream-lifetime deadline. See the [WebSocket contract](decisions/phase-6-websocket.md).

## Retained Checks

| Category | Still required |
| --- | --- |
| Valid values and structure | Positive integer intervals, timeouts, counts and windows where required; finite positive rate limits; known enums, plugins and schema versions; no unknown fields; unique IDs and valid references |
| Dedup and mapping | `content_window` requires a positive `window_seconds`; `external_id` rejects that window and requires an ID mapping for generic HTTP/WS Sources |
| Cross-field validity | `delivery_lease_seconds > timeout_seconds + 5` for configured delivery transports; retry max delay at least base delay; backlog hard limit at least soft limit; paired cursor fields and proxy authentication references |
| Scheduling and concurrency | UTC-only engine scheduling; one Router via `workers.routing_concurrency: 1`; serial Matrix sending via `max_concurrency: 1` |
| Implemented adapter behavior | GET-only HTTP polling; generic WS `resume_supported: false` with no replay/checkpoint; `json_to_text.missing_field: reject`; empty Polymarket options; Apprise `internal_retries: 0` and SDK retries disabled |
| Execution and data bounds | Domain limits of `262144` serialized bytes per event and `100` events per batch; caller/engine settings may lower, not raise, those bounds; HTTP decoded-body, WS message and JSON depth/finite-number checks remain |
| Transport and trust | Verified HTTPS/WSS; existing redirect/credential scopes; Matrix encrypted-only delivery, exact identity, device pins and any required frozen TOFU room baseline; no plaintext or unauthorized key sharing |
| Secrets and proxy | Secret references rather than YAML credentials; no secret-bearing URLs, query parameters or subscription interpolation; private state/locks; opt-in SOCKS5 with remote target DNS and no direct fallback; enabled proxy rejects Apprise, unsupported bindings and bypassing runtime injections |
| Durable storage | Versioned schemas, canonical immutable snapshots, atomic intake/checkpoint commits, historical routing and stable ownership through physical drain; no data reset or implicit migration of history |

Non-UTC scheduling, parallel routing/Matrix sending, other HTTP methods, generic WS resume
and other missing behaviors can't be truthfully enabled merely by deleting validation.
This configuration-choice change doesn't implement those capabilities. Security and data
bounds aren't preference locks to remove.

## Short Audit Checklist

1. Trace a field from its schema/default through normalization, factories, runtime policy
   and domain/storage checks. A parser accepting a value doesn't prove execution supports it.
2. Classify each rejection as a user-choice restriction, validity rule, missing capability,
   data bound or security guard. Relax only choices supported by the existing execution path;
   preserve defaults and persisted compatibility unless a separate change is approved.
3. Check accepted alternatives and retained rejection cases through the matching surface.
   Record only commands and results actually observed for the selected source/artifact.

`config check -c PATH` checks schemas, references and required environment names without
resolving secret values, calling factories, writing SQLite or accessing providers. Trusted
Entry Points may import. Success doesn't prove runtime capability, authentication, delivery
or rate compliance. This guide records contracts, not a new QA result.

For operational checks, see the [runbook](operating-runbook.md), [Matrix guide](matrix-e2ee-runbook.md)
and [proxy guards](network-proxy.md). Keep original design input and historical change records intact.
