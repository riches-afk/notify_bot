# Current Documentation And Core Guarantees

`relay-engine` acquires events, applies configured routing and transformations,
and delivers notifications to individual targets. Start with the relevant guide:

- [Configuration and validation](configuration-validation.md): supported choices,
  defaults, credential references and validation boundaries.
- [Operating runbook](operating-runbook.md): startup, inspection, backlog, DLQ,
  retention, shutdown, backup and restore.
- [Controller guide](notify-bot-ctrl.md): interactive and one-shot operation in a fixed
  workspace, managed lifecycle, configuration selection and recovery.
- [Matrix E2EE runbook](matrix-e2ee-runbook.md): managed identities, device trust, login/resume,
  encrypted delivery and crypto-state recovery boundaries.
- [Network proxy](network-proxy.md): explicit SOCKS5 configuration, supported
  transports, remote DNS and rejection of unsupported bindings.
- [Independent LLM service](operating-runbook.md#独立-llm-服务): single-turn API,
  reply semantics and caller-owned call lifetimes.
- [Logging](logging.md): output configuration, diagnostic fields, privacy and
  interpretation limits.

## Current Architecture

```text
Source -> durable intake -> routing -> per-target delivery
```

The current runtime uses one process, `asyncio` orchestration and a SQLite durable
inbox. Sources acquire events; intake stores admitted batches and checkpoints;
pure routing and Processors produce delivery intents; Clients perform target I/O.
The application layer owns composition, scheduling and resource lifetimes.

An independent async LLM service reads optional `llm` settings from the same relay
file. Callers can use `application.llm.open_llm` directly. Native Polymarket
composition can also shorten parent titles and all selected market labels
(up to three per parent) before digest budget allocation and durable intake when
explicitly enabled; this defaults to off and adds no global LLM Processor.
Both uses make direct HTTPS calls outside `network.proxy`. The service has no
SQLite state; the selected digest text enters the existing durable flow without
changing historical routing snapshots. Successes or per-parent original-text
fallbacks resolve before allocation; cached replacements are re-budgeted against
the current observation. The provider receives selected labels even when their
detail blocks are later omitted. Configuration and fallback semantics are in
[Polymarket title shortening](configuration-validation.md#polymarket-llm-title-shortening).

Polymarket `options.event_budget_bytes` is a strict positive integer, default `500`.
At startup, the shared plaintext budget is this value times configured `top_n`,
regardless of response count. Parents share this space while preserving all title
slots, and the engine's serialized-event cap remains independent. See
[observation and dedup](configuration-validation.md#polymarket-observation-and-dedup)
for allocation, configuration compatibility and unchanged-ID semantics.

SQLite is the source of truth for accepted work, routing state, deliveries and
attempt history. In-memory notifications accelerate durable scans. Logs, runtime
observations and process counters don't replace that state or prove remote receipt.

Single-process execution, SQLite, SDK choices, defaults, concurrency limits and
adapter method restrictions describe current mechanisms. They can change through
deliberate redesign. The guarantees and operator obligations below remain explicit
compatibility and safety concerns; incompatible changes need migration rather than
silent reinterpretation of existing data.

## Data And Delivery Guarantees

- **Atomic intake:** persist the routing snapshot before accepting its events.
  Event inserts and any checkpoint update commit together, including checkpoint
  progress from valid empty or duplicate-only batches. Cancellation after a queued
  commit may mean success; recovery reads durable state instead of assuming rollback.
- **Historical routing:** each event retains its validated, canonical-hash-checked,
  immutable, secret-free routing snapshot. Routing never substitutes current rules
  for missing or incompatible historical rules. Route data stays isolated, and the
  complete fan-out and routing state commit atomically without partial deliveries.
- **Compatibility:** persisted schemas, wire defaults, field presence, serialization
  and hashes are contracts. Unknown or incompatible formats fail safely; upgrades
  must not reset data or rewrite historical snapshots to fit new rules. Pending
  work depends on compatible Source, Client, target and plugin bindings and stable
  destination-reference meaning. Snapshots don't pin plugin binaries or secret values.
  New binaries read old text-only records, but older strict binaries can't consume
  newly persisted presentation. Before rollback, drain pending work carrying
  presentation or retain the new binary; don't strip presentation or rewrite stored rows.
- **Durable presentation:** `TextContent` optionally carries version-1
  `TextPresentation` spans alongside its plain `text` fallback. Both persist together
  in existing SQLite JSON and are reused on retry and restart. Without presentation,
  serialization retains exactly the original `kind`/`text` shape; old pending records
  remain text-only. No SQL migration is needed; routing snapshots, checkpoints and
  hash algorithms are unchanged. Filters and no-op transformations retain presentation;
  prefix/replace transformations that change text deliberately drop it.
- **Independent targets:** deliveries have separate durable attempts and bounded
  retry cycles. A failed target doesn't resend successful siblings. Retry exhaustion
  and DLQ transitions are atomic. Requeue validates historical bindings and relevant
  current secrets, retains IDs and history, and doesn't itself send a notification.
- **At-least-once delivery:** an uncertain send remains `unknown`; the destination
  may already have accepted it, so retry or lease recovery can duplicate it. Neither
  exactly-once delivery nor strict delivery ordering is guaranteed. Routing failures
  and send failures have separate accounting; storage faults and unexpected plugin
  faults aren't disguised as ordinary retryable adapter failures.
- **Honest acquisition limits:** stable upstream IDs support Source-scoped dedup;
  content-window dedup is weaker and can merge distinct events or admit repeats.
  Retention ends deleted IDs' dedup protection. Generic `ws_json` has no replay or
  checkpoint protocol, so reconnecting doesn't recover gaps. Backpressure pauses
  acquisition while workers drain; thresholds aren't capacity reservations or a
  guarantee that the upstream retains missed events.

## Safe Operation And Recovery

Stop new admission before teardown. A shutdown grace period requests cancellation
when it expires; it isn't a hard termination deadline. Physically drain SDK,
database and logging work through repeated cancellation before closing resources
or releasing ownership. A logical timeout doesn't prove physical work has stopped
or that a remote send failed.

Use reliable local storage with working SQLite WAL locks and private database and
crypto directories owned by the effective runtime user. Current Linux ownership
coordinates cooperating runtime and migration processes, not arbitrary writers.
Reject unsafe symlink or hardlink aliases, retain stable ownership locks through
physical drain, and don't replace live database paths or lock files.
Terminal `matrix deleteid` is the narrow exception for a retired ID's files and
locks: prove the entire instance has stopped, acquire the shared root gate
exclusively, preview exact changes and confirm with lowercase `y`. Keep the root
gate, retired-ID metadata, controller locks and inbox ownership lock stable.
Deletion doesn't remove or reroute historical inbox work.

Cold inspection opens existing state read-only. It doesn't create or migrate a
database, create runtime sidecars, resolve secrets or discover plugins/SDKs.
Missing or invalid runtime observations must not hide database gauges; a fresh
heartbeat isn't proof of instantaneous liveness or provider health.

Use SQLite Online Backup, including committed WAL data, to a new destination in
an existing parent. Copying a live `.db` alone isn't a backup, and a failed backup
artifact isn't valid. Stop and drain every writer before a restore switch; preserve
historical bindings and verify that the original pending work actually resumes.
An inbox backup excludes Matrix crypto state. Preserve current crypto state when
restoring the inbox; never resume the same device from an old crypto-state backup.

## Credentials, Privacy And Trust

Supply credentials through each plugin's supported secret references. Matrix reads
its own managed `matrix.base_path/credential/<id>.json` files and derives the crypto
path as `crypto/<id>/`; it doesn't merge credentials into a global environment or
fall back to Matrix environment variables. The base path defaults to `runtime/matrix`
and must preexist. Login registers a generated client and minimal target in the
selected YAML only after Ready, without adding routes or starting/reloading Runtime.
IDs are quoted uint64 decimal strings, remain stable and are never reused after retirement.
Former Matrix configs and controller version-1 records are rejected, without a
compatibility reader or migration tool. Credential schemas 1 (SAS) and 2 (TOFU)
remain current trust modes. Read-only `config check` validates local Ready files
and binder metadata without SDK, network, database opens or directory creation;
cold status/queue/DLQ and structural `matrix lsid` don't read credentials.
Keep secrets out of public configuration literals and historical snapshots;
validation and hashing aren't arbitrary-secret scanners. Normal engine logs and
inspection output exclude credentials, authorization values, complete URLs, payloads
and raw expected SDK errors. Explicit `llm.debug: true` permits full LLM call
diagnostics with credential redaction; see [logging](logging.md#llm-完整调用诊断).
Databases, backups and enabled full-call diagnostics contain message content and
need access controls; Matrix E2EE doesn't encrypt the local inbox as a whole.

Keep TLS verification and credential-origin boundaries intact. Don't forward
credentials across an untrusted origin or TLS downgrade. When explicitly enabled,
the supported pipeline proxy policy uses remote target DNS, rejects unsupported bindings
and never falls back to direct access. It doesn't sandbox arbitrary plugin traffic.

Matrix delivery requires E2EE and authorized recipient devices, with no silent
plaintext or Apprise fallback. SAS, explicit TOFU and manual fingerprint trust have
different evidence and recovery boundaries, detailed in the Matrix runbook. Other
notification clients don't gain E2EE from the presence of a Matrix client.

Plugins and Entry Points are trusted code, not a sandbox. Discovery can execute
import-time code, and historical replay depends on compatible trusted plugins.
Scoped SDK log protection doesn't guarantee that arbitrary plugin logs or
unexpected tracebacks are secret-free.
