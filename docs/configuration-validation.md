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
With `options.debug: false` (the default), the Source compares only ordered parent event IDs.
An unchanged list emits nothing even when metadata, exclusion policy or rendered text changes,
regardless of interval or dedup mode. A valid membership/order change produces one complete
digest and a new checkpoint revision.

The recommended `external_id` mode keeps distinct A-B-A occurrences through their revision
IDs. In normal mode, opt-in `content_window` instead hashes content in fixed receipt-time buckets, ignoring
the external ID. If both A digests are identical and received in the same bucket, the second
A may be suppressed even though its checkpoint still advances atomically. Cross-bucket
repetition isn't reliably deduplicated. Switching policies affects later intake only; it
doesn't rekey existing stored rows, rewrite checkpoints or force an unchanged list to emit in normal mode.

Set `options.debug: true` to emit one complete digest on every successful valid poll, including
an unchanged list or a valid empty list. Each emission increments the durable checkpoint
`revision` and supplies a fresh external ID; summary rendering is unchanged, with no debug marker.
Default polling/streaming composition uses `external_id` dedup for this Source even when
`content_window` is configured, keeping identical same-window digests distinct. Other Sources'
policies and delivery retry idempotency are unchanged. Acquisition failures emit no digest and
don't advance the checkpoint. Debug keeps the ordinary cadence and full initial interval, with
no immediate fetch/send; E2EE, backpressure and limits still apply. Emission doesn't guarantee
remote delivery.

Polymarket options support strict boolean `debug`, default `false`, and `exclude_tag_ids`,
default `[]`; unknown fields are rejected. The fixed Gamma base query, TLS checks, page
validation and event limits remain, with configured server tag exclusions described below.
See the [Source contract](decisions/polymarket-matrix-e2ee.md#source-contract).

## Polymarket Server Tag Exclusions

`polymarket_top10.options.exclude_tag_ids` defaults to `[]`. With `debug: false`, omitting
the field, omitting `options`, using `options: {}` or setting `exclude_tag_ids: []` preserves the exact legacy
query, parsing, text, signatures and checkpoint behavior. The
[tracked profile](../configs/polymarket-matrix.example.yaml) enables this example on `top10`:

```yaml
options: &polymarket_options
  exclude_tag_ids: ['1', '21', '100639']
  debug: false
```

Use `options: *polymarket_options` on another existing `polymarket_top10` source entry in
the same YAML document to reuse these options. No extra production source or top-level
defaults key is needed; each source's options are validated and normalized independently.

The field must be a list of **strings** matching `^[1-9][0-9]*$`, strict ASCII positive
decimal IDs. Numeric YAML such as `[1, 21, 100639]` is invalid and isn't stringified.
Booleans, nulls, floats, nested values, zero, leading zeros, signs, whitespace and non-ASCII
digits are invalid. Validate every item before deduplicating, then sort unique strings by
`(len(value), value)`, without integer conversion or an artificial integer-size limit.
Only tag IDs participate in OR membership: any configured ID matches; labels and slugs
don't. These example IDs aren't hardcoded category rules.

Each tick makes one TLS-verified Gamma request with the unchanged base query plus repeated
singular keys `exclude_tag_id=1&exclude_tag_id=21&exclude_tag_id=100639`. The result is the
server-filtered eligible Top 10: retain all zero through ten returned parent events in
their original order. Ten is a maximum. There's no local removal, refill, pagination,
retry within the acquisition operation or unfiltered fallback.

Validate the full original core page first, including the ten-item maximum, unique IDs
and ID/title rules, then the raw records and, when enabled, every complete tag collection.
Only after tag validation succeeds for the whole page may a matched ID reject the entire
observation with `SourceError("mapping")`. An early match mustn't hide malformed later tags:
malformed tags raise a genuine Pydantic `ValidationError`, mapped to safe `mapping` at the
Source boundary. No rejected page yields a partial batch/checkpoint or optional-fallback
callback/log. Missing, null or `[]` tags retain the event; this isn't proof of complete
classification. With exclusions disabled, tags aren't validated.

Next, parse/classify optional metadata with the existing per-parent title-only fallback
and original ordinals, finish HTTP cleanup, invoke fallback callbacks/logs, then compare
the ordered-ID signature. Callback defects still propagate. Exact rendering is:

| Policy | Header | Empty-page line |
| --- | --- | --- |
| Enabled | `Polymarket Top 10 by 24h volume (excluding configured tags)` | `No matching active events available.` |
| Omitted or `[]` | `Polymarket Top 10 by 24h volume` | `No active events available.` |

The longer enabled header counts toward both the existing `6000` UTF-8 byte plaintext
budget and the caller/engine serialized-event budget; no parents or text are truncated.
Checkpoint v1, revision increments, ordered-ID-only compact JSON/UTF-8 SHA-256 signatures and
the `polymarket-top10:v1:{revision}:{signature}` ID format stay unchanged in either mode.
Enabling, changing, reordering or clearing exclusions doesn't reset the baseline; in normal
mode, it doesn't force a header-refresh notification. Repeated empty pages remain suppressed
across restart in normal mode; failures don't
advance durable state or consume revisions. Retries against the same unadvanced baseline
retain their identity. In normal mode, configured inbox dedup still applies.

Source options aren't stored in routing snapshots. With unchanged routing and source
identities, exclusion policies leave `snapshot.rules_json` and `snapshot.config_hash`
identical. Already persisted pending content and historical bindings aren't rewritten.

On the new binary, roll back the policy with `exclude_tag_ids: []` or omit the field.
Before returning to an older binary that rejects this option, remove the field and any
unsupported `debug` option, then run that binary's read-only config check. Preserve the database, source IDs, v1 checkpoints,
snapshots and current Matrix crypto state; don't restore an old database or reset baselines.

The [Source contract and prior upstream evidence](decisions/polymarket-matrix-e2ee.md#prior-gamma-evidence-2026-11-26)
record documentation references and limited 2026-11-26 samples, not calls made for this
documentation update or permanent upstream OR/filter-before-limit guarantees. They aren't
live acceptance evidence.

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
| Implemented adapter behavior | GET-only HTTP polling; generic WS `resume_supported: false` with no replay/checkpoint; `json_to_text.missing_field: reject`; strict Polymarket boolean `debug` (default `false`) and `exclude_tag_ids` options with no unknown fields; Apprise `internal_retries: 0` and SDK retries disabled |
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
