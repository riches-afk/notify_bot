# Phase 7 Loopback Fixtures And CLI Acceptance

These are trusted TEST-ONLY fixtures and a staged acceptance driver of the real
CLI daemon, not an installed plugin distribution or production TLS configuration. They use the
existing asyncio/unittest stack, HTTPX 0.28.1, websockets 17.4 and Apprise 2.1.0.
Only loopback listeners, ephemeral ports and owned temporary directories are used.
No dependencies are installed, resolved or cloned by these fixtures.

## Producers

- `tests.manual.loopback_payloads.EventPlan(total=5000, padding_bytes=0)` stores
  only two integers. `total` accepts `0..5000`; ASCII padding accepts `0..768`.
  `record("http", index)` and `frame(index)` generate one item on demand. IDs are
  `http-00000..http-04999` and `ws-00000..ws-04999`. Wire items and serialized
  `SourceEvent` inputs fit within 1024 bytes at maximum padding.
- `tests.manual.loopback_http.https_feed(plan, page_size=100, record_limit=16, stage_gate=None)`
  is a synchronous context manager. It reuses `tests.sources.tls_fixture.tls_certificate`.
  The yielded `HttpsFeed` exposes `url`, `certificate_path`, `options() -> HttpOptions`,
  `request_count`, `generated_events`, bounded `records: tuple[CursorRequest, ...]`,
  `errors`, `error_count`, `disconnects`, `thread` and `gate`.
  A cursor is a decimal next index. Each request creates at most `page_size` items,
  never more than 100. Replaying a cursor reproduces the same IDs. Exhausted pages
  are empty and retain the cursor. Request records contain only the cursor, not
  headers, URLs or bodies. `record_limit` accepts `1..100`.
- `tests.manual.loopback_ws.websocket_feed(plan, stage_gate=None)` is an async context manager
  reusing `tests.sources.ws_fixture.wss_server`, including its public SDK 17.4
  server and TLS setup. It yields `WssFeed(server, producer)` with `options() ->
  WebSocketOptions`. Each connection generates the sequence one frame at a time,
  yields to the loop between sends and waits after the final frame. No frame queue
  or prebuilt workload is retained. `producer` exposes `sent`, `connections`,
  `disconnects`, and asyncio events `completed`, `release`, `finished`.
  `release.set()` releases the final hold; a closed peer also drains that handler.
  Context exit releases the hold and closes/drains the existing WSS server.
  Reconnection replays the sequence from index zero with the same IDs. This is a
  synthetic fixture behavior, not a resume protocol or a new `ws_json` guarantee.
  `sent` counts wire sends across connections, not unique engine ingestion.

Both feeds map `id` to external ID and `body` to JSON content. Bodies contain
`{"receipt":"http-00000"}` or `{"receipt":"ws-00000"}`, plus optional padding.
A route using `json_to_text` with `template: '{receipt}'` renders the exact receipt
ID for the Apprise JSON plugin's `message` field.

## Trusted Source Entry Point

`tests.manual.entry_point_fixture.source_entry_point()` is a synchronous context
manager yielding `SourceEntryPoint(path)`. It creates only temporary discovery metadata:

```text
relay_phase7_loopback_fixture-0.0.0.dist-info/METADATA
relay_phase7_loopback_fixture-0.0.0.dist-info/entry_points.txt

[relay_engine.sources]
loopback_http = tests.manual.source_plugin:factory
```

`METADATA` identifies `relay-phase7-loopback-fixture`, version `0.0.0`. The exported
object implements the actual `PluginFactory` contract and uses the distinct
`loopback_http` name. Source provenance is this checkout's
`tests/manual/source_plugin.py`; metadata is not package installation, provisioning,
or an installed-wheel byte-parity claim. Fresh children discover it through the
unmodified registry and `importlib.metadata`. Exit removes the metadata directory.

`entry.environment(RELAY_PATH, https_ca=..., wss_ca=...) -> dict[str, str]` returns
a child environment without mutating the parent. `RELAY_PATH` must be a `Path`
containing `relay_engine`, either checkout `src` or an extracted wheel directory.
Its `PYTHONPATH` is exactly temporary metadata root + checkout root (for `tests`)
+ `RELAY_PATH`, without appending an inherited source path. Keep the contexts alive
until children have exited. Launch children outside `src`; do not install this plugin.

- `https_ca` sets child-only `LOOPBACK_HTTP_CA`. Import/discovery/schema checking
  never read the CA or create a network client. `LoopbackHttpFactory.create()`
  reads the explicit CA using `ssl.create_default_context(cafile=...)`, reuses
  `HttpJsonPollFactory.execution_settings` and `SecretResolver`, and constructs an
  actual `HttpJsonPollSource` through its public `client_factory` seam. The HTTPX
  client is created only on fetch, verifies certificates/hostnames, disables
  environment trust and redirects, uses one connection, and retains HTTPX's
  zero-transport-retry default. Only `127.0.0.1` and `localhost` URLs are accepted.
- `wss_ca` sets child-only `SSL_CERT_FILE`, honored by the default built-in WSS
  SSL context. No WebSocket SDK patch or application SSL option is required.
- Omitting either CA clears that corresponding inherited variable in the returned
  environment. The built-in HTTP Source remains `verify=True, trust_env=False`:
  it does not gain `SSL_CERT_FILE` support from this test-only factory.

## Disk-Backed Receipts

`tests.manual.receipt_ledger.receipt_ledger()` yields an owned `ReceiptLedger` in
a temporary directory. SQLite contains only `(receipt, target, attempts)` keyed
by `(receipt, target)`, never payloads. Writes and queries serialize across listener
threads. Its page cache is configured to 512 KiB; that is not a process RSS bound.

- `counts(target=None) -> ReceiptCounts(attempts, deliveries, receipts)` returns
  total wire attempts, distinct receipt-target pairs and distinct receipt IDs.
  An optional target is `"first"` or `"second"`.
- `attempts(receipt, target) -> int` looks up one pair, returning zero if absent.
- `rows(limit=100) -> tuple[ReceiptRow, ...]` returns bounded sorted rows;
  `limit` accepts `1..1000`.
- `wait_for_attempts(minimum, timeout_seconds=5) -> bool` uses a condition, not
  polling. Async callers should use `await asyncio.to_thread(...)`. Attempt counts
  include duplicates and failed responses; they are not unique-completion gates.
- `path` allows independent SQLite inspection while the context is alive.
  Exit closes the connection and removes the owned directory.

`tests.manual.receipt_sink.receipt_sink(ledger, "first", error_limit=16)` yields
one `ReceiptSink`. Open another for `"second"`; attribution comes from independent
listeners, not an invented SDK payload field. `url` is the real Apprise
`json://127.0.0.1:<ephemeral>/synthetic-token` protocol. `http_url` is only for direct
fixture tests. SDK JSON must contain an exact receipt ID in `message`; other
fields are discarded. Bodies are bounded to 4096 bytes and error codes to
`error_limit` (`1..100`), with a separate cumulative `error_count`.

The HTTPS feed and each sink use one non-daemon serving thread, one active handler,
an accept backlog of four, five-second socket I/O timeouts, and no payload queue.
`request_count`, `errors`, `error_count`, `disconnects`, and `thread` are observable.
`sink.status` controls the response, e.g. `500`; Apprise False remains engine
`unknown/send_unknown`, with no invented HTTP status or Retry-After.

`server.gate` is the existing thread-based `ResponseGate`: clear `entered` and
`finished`, then clear `release` before starting the request. `entered` signals
response admission; sinks have already committed the receipt at that point.
Set `release` to finish; `finished` signals response completion. Gate wait is
bounded to ten seconds. Context exit opens it before draining/joining the thread.
These are failure/shutdown response gates, not long-running producer-stage gates.

## Producer Staging

`tests.manual.workload_stages.StageGate(available=1000)` is implemented and shared
by both feeds through `stage_gate=gate`. `publish_through(index)` advances a
monotonic high-watermark in `0..5000`; decreasing it or publishing after `close()`
is rejected. HTTP caps each generated page at the current available index and
returns empty pages retaining the cursor while capped. WSS awaits
`wait_before(index)` before generating each frame. This retains only integers and
waiter signals, not a queue of frames. `blocked` and `waiter_count` expose waiting;
`close()` wakes waiters, and WSS teardown closes the shared gate.

The thread-based response gate remains a different failure/shutdown tool. It is
not used to pause a stage across a potentially long engine drain.

## Staged Real-CLI Acceptance Runner

`tests.manual.phase7_acceptance` launches the actual
`python3 -m relay_engine run -c PATH` through `python_child(relay_command(...))`.
It uses `loopback_configuration`: Source IDs `feed` / `stream`, the trusted
`loopback_http` HTTPS factory / built-in `ws_json`, and real Apprise JSON sends
to independent `first` / `second` loopback sinks. The `json_to_text` route renders
`{receipt}`. No fake Session, Client or production SDK patch is substituted.
HTTPS uses the trusted test-only CA factory above; the default HTTP Source still
has `trust_env=False`, and no production CA setting is added.

The declared default is 5000 events per Source, initially publishing 1000 each:
2000 events / 4000 successful deliveries at first drain, then 10000 / 20000 at
final drain. All inputs have 768 bytes of ASCII padding; serialized Source inputs
fit within the helper's fixed 1024-byte engine cap. Pressure thresholds remain
50000 / 60000, not reduced for a small run. This is not a backpressure scenario.

Before recording either drained RSS sample, the runner polls under a monotonic
deadline while checking that the daemon is still running. Each read-only SQLite
transaction uses `mode=ro`, `query_only=ON` and committed live-WAL state. It requires
exact event counts with all routed, exact delivery counts with all succeeded,
zero backlog, settled successful attempt history, and zero DLQ rows. Independent
ledger distinct receipt-target pairs must also match; sink arrival or attempt
count alone never proves commit or completion. Sorted streamed cursors compare
actual Source/external-ID/dedup/payload receipt identities, rendered delivery
content and target IDs against the exact generated ranges. Receipt identities
are separately compared and hashed, including rejection of duplicate wire
attempts. No 5000-frame/payload collection or full child log is retained in memory.

Only then does the runner call `child.rss.record_drained('first')`, release
`gate.publish_through(events_per_source)`, and repeat for `'final'`. The bounded
JSON distinguishes unique events, successful durable deliveries, durable attempts,
distinct receipt deliveries, and SDK wire requests. It includes both drain times,
RSS, kernel VmHWM-backed peak, and final-minus-first RSS. Acceptance enforces the
daemon's 1800-second deadline, 512 MiB peak, and 32 MiB growth limits. Small flags
reduce counts/deadline, not these memory budgets; they do not prove the declared
load. These are measurements of the owned Linux daemon PID, not universal
whole-system memory bounds or SDK remote-byte guarantees.

Real `status -c PATH` subprocesses must observe a live sidecar for the same daemon
PID and successful `SourceStatus` timestamps for both Sources. The report labels
this clock `snapshot_source_clock: live_sidecar`; checkpoints do not fabricate it.
After final drain the runner sends one SIGTERM, requires exit 0 without forced
kill, deadline expiry or unexpected exit, and invokes cold `health -c PATH`,
requiring unhealthy exit 1 and no live Runtime observation after daemon exit.

`PHASE7_ORIGIN_RECEIPT` is an opt-in, test-only Source factory hook. After actual
Source creation it calls `audit_relay_origins(PHASE7_RELAY_PATH)` inside the daemon,
writes a creation receipt and registers an `atexit` audit of all then-imported
relay modules after pipeline cleanup. The runner requires explicit valid `PASS`
receipts for the owned PID, nonzero/nondecreasing module counts, relative-origin
and module-byte SHA-256 digests, and a binding to the caller-selected resolved root
(hashed, not printed as an absolute path). Missing/failed final receipts fail
acceptance even if Python exits 0: atexit exceptions cannot establish exit status.
This audits the daemon only, not separate config/status/health processes, which
do not create the Source. Normal final-wheel CLI/entrypoint QA remains separate.

The child environment is metadata + checkout tests root + selected relay root,
without inherited checkout `src` in wheel mode. Tests and this trusted Source
fixture are not in the wheel; wheel-first children import real relay modules from
the extracted wheel while importing fixtures from the checkout. No installation
is performed. Keep the selected wheel's external artifact identity bound to its
report; imported-module digests are not an installed-wheel byte-parity claim.
Child stdout/stderr spool to temporary disk through the existing helper. Failures
emit fixed codes and at most 2048 characters per redacted tail; success emits one
bounded JSON object. All temporary listeners, metadata, databases and logs are
owned and removed after use. `acceptance_evidence(options)` keeps completed
databases alive only within its context for the negative corruption regressions.

Small source command (4 unique events / 8 successful deliveries):

```bash
PYTHONPATH=src:. timeout --signal=TERM --kill-after=5s 60s python3 -m tests.manual.phase7_acceptance --relay-path src --events-per-source 2 --first-per-source 1 --deadline-seconds 30
```

Declared load command, for the parent/operator's separate run, **PENDING**:

```bash
PYTHONPATH=src:. timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path src
```

Final wheel small/full runs are **PENDING**. With an already extracted, audited
wheel at caller-selected relative `wheel-imports` (do not install it):

```bash
PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=5s 60s python3 -m tests.manual.phase7_acceptance --relay-path wheel-imports --events-per-source 2 --first-per-source 1 --deadline-seconds 30
PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path wheel-imports
```

Only the small source regression scope is locally verified here. No declared
10000-input run, final-wheel acceptance, Phase 7 overall PASS, new independent
review, 24-hour soak, cross-platform result or production acceptance is claimed.
Historical Phase 6 wheel approval does not cover these new bytes.

## Bounded Verification Commands

From the checkout root, with dependencies already available:

```bash
timeout --signal=TERM --kill-after=5s 90s python3 -m pytest -q tests/unit/test_phase7_loopback_fixture.py tests/unit/test_phase7_loopback_entry_point.py tests/unit/test_phase7_loopback_receipts.py
timeout --signal=TERM --kill-after=5s 90s python3 -m pytest -q -W error tests/application/test_phase7_cli_loopback.py tests/unit/test_phase7_workload_stages.py tests/unit/test_phase7_cli_helpers.py
timeout --signal=TERM --kill-after=5s 90s python3 -m ruff check tests/manual tests/unit/test_phase7_loopback_fixture.py tests/unit/test_phase7_loopback_entry_point.py tests/unit/test_phase7_loopback_receipts.py
timeout --signal=TERM --kill-after=5s 90s python3 -m mypy tests/manual tests/unit/test_phase7_loopback_fixture.py tests/unit/test_phase7_loopback_entry_point.py tests/unit/test_phase7_loopback_receipts.py
PYTHONPATH=src timeout --signal=TERM --kill-after=5s 90s python3 -m unittest tests.unit.test_phase7_loopback_fixture tests.unit.test_phase7_loopback_entry_point tests.unit.test_phase7_loopback_receipts -v
```

For wheel-first checks, set both `PHASE7_RELAY_PATH` and `PYTHONPATH` explicitly;
use an already extracted, audited wheel rather than installing anything. For
example, with a caller-selected relative `wheel-imports` directory:

```bash
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=5s 90s python3 -m unittest tests.unit.test_phase7_loopback_fixture tests.unit.test_phase7_loopback_entry_point tests.unit.test_phase7_loopback_receipts -v
```

These checks cover small real HTTPS/WSS fetches, strict TLS rejection, fresh
Entry Point/config-check subprocesses without CA access, real Apprise JSON sends,
duplicate counting, failure gates, reconnect cleanup and teardown. The new small
acceptance tests also drive the real CLI, reject same-count receipt corruption,
missing durable deliveries, wrong module roots and failed atexit receipts. They
do not run the final 10000-input workload. For wheel-first acceptance regressions,
avoid Pytest's source-path injection and select the wheel explicitly:

```bash
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=5s 90s python3 -m unittest tests.application.test_phase7_cli_loopback -v
```

## Polymarket To Mandatory Matrix E2EE

This separate, bounded synthetic runner uses the real CLI, the default `matrix_e2ee`
Client and Nio SDK, durable inbox/crypto stores, and an independent native receiver.
It's a legacy/manual fingerprint-trust scenario outside frozen TOFU rooms. Its explicit
trust/requeue flow doesn't authorize adding members/devices to a TOFU baseline or
retrusting changed baseline keys.
The trusted test Source entry point selects loopback Gamma and a one-second interval.
Production `polymarket_top10` also accepts a configured positive integer interval;
the example explicitly uses `3600`, while an omitted Source interval still defaults to `60`.
The first poll waits the full configured interval, without an immediate fetch/test-send
or history backfill. This runner's A-B-A assertions use the default `external_id` dedup;
they don't establish delivery of identical digests under opt-in weak `content_window` dedup.

```bash
PYTHONPATH=src:. python3 -m tests.manual.polymarket_matrix_acceptance --relay-path src --deadline-seconds 90
PYTHONPATH=.:wheel-imports python3 -m tests.manual.polymarket_matrix_acceptance --relay-path wheel-imports --deadline-seconds 90
```

`wheel-imports` is a caller-selected, already extracted and audited wheel root,
not an installation request. Both daemon Source creation and `atexit` audit every
relay module against that selected root. The fixtures do not inherit a source
`PYTHONPATH` into wheel-mode children.

The 19 checks cover ten parent events rather than nuisance child markets, title-only
recovery from malformed optional details, delayed first poll, metadata/stable-ID
suppression, a failed Source without checkpoint
advance, restart suppression, membership/order change, A-B-A revisions, accepted
but lost ACK and stable delivery transaction retry, fresh keyshare transactions,
untrusted-device DLQ, explicit CLI fingerprint trust/requeue and old-DLQ no-op.
Actual Olm sharing and independent Megolm decryption are required; receiver keys
are never injected. Read-only SQL reconciles original snapshots, IDs and attempts.

A successful small run reconciles four events/deliveries/decrypted digests, six
durable attempts, five room requests deduplicated to four room events and one
requeued DLQ record. Both daemons must exit 0 after one SIGTERM each, with no forced
kill, deadline expiry or unexpected exit. Complete child output is scanned for
credential, URL and body canaries. Success JSON contains safe counts and hashes;
failure JSON contains a fixed code, never raw credentials or payload tails.

These are loopback-small checks, not 10k Matrix load, real Gamma/homeserver/Element
interoperability, cross-platform or production acceptance. The focused tests
also reject invalid artifact roots, expired deadlines, an untrusted certificate,
an incomplete Gamma query and public-provider fixture endpoints:

```bash
python3 -m pytest -q -W error tests/unit/test_polymarket_matrix_acceptance.py tests/unit/test_polymarket_matrix_runner_fixtures.py
```

## Structured Logging Acceptance

Run from the repository root with the provisioned dependencies; all endpoints are loopback TLS:

```bash
PYTHONPATH=src:. python3 -m tests.manual.logging_acceptance --relay-path src
PYTHONPATH=src:. python3 -m tests.manual.logging_acceptance --relay-path src --output-dir logging-artifacts
```

Use a new output directory in an existing parent. The optional artifacts contain only scanned
JSONL logs and a safe summary, not fixture payloads or credentials. The runner checks DEBUG/INFO,
file-only engine JSON with empty daemon stderr, per-run append verification, permissions,
phase correlation/timings, uncertain-send ACKs, cold reads, DLQ requeue and restart against
durable state and independent receipts. Each run's newly appended JSONL segment is checked
separately, and restart must preserve the exact previous bytes. It requires normal
SIGTERM exits without forced cleanup. These small checks are not provider or load acceptance.

## Matrix Onboarding PTY Acceptance

The separate onboarding entry point drives `scripts/matrix_onboard.py` through real PTYs
against verified loopback TLS and synthetic accounts. The implemented TOFU flow retains
TLS verification, exact `whoami`, raw signed device-key validation and encrypted-room
checks. Its first complete observation trusts all current joined-member devices, including
sender-account siblings, and excludes only the exact sender `(user_id, device_id)`.
There is no SAS verification traffic, emoji comparison or peer confirmation. Onboarding
doesn't register accounts, join/create rooms, change encryption, test-send, create/open
an inbox or start Runtime.

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m tests.manual.matrix_onboard_acceptance
```

The runner checks hidden-password output, passive no-SAS onboarding and persisted baseline
coverage. It interrupts before and after baseline commit, observes `provisioning` and
`verifying` checkpoints respectively, then resumes the retained identity without another
login or replacement crypto database. Repeated ready resume preserves the baseline.
It also checks that ordinary v1 `--resume` is rejected without network or credential changes,
then converts explicitly with `--resume --migrate-tofu` and retains the original connection.

After onboarding, the runner separately consumes the ready file through the mapping-only
credentials API and real engine Client factory. Two native peers, including an own-account
sibling, decrypt its encrypted send while sender identity, credentials and crypto database
inode remain unchanged. This explicit handoff isn't an onboarding test-send. It doesn't
exercise the default Runtime required-room binding, DLQ settlement or every denial and
malformed-state case; those surfaces are separate below.

## Matrix TOFU Default Runtime Acceptance

The runtime runner launches the real default `run --matrix-credentials` CLI with v2
credentials, a trusted loopback Gamma Source and the default Matrix Client. It doesn't
inject a session factory or use the onboarding handoff's mapping-only seam.

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m tests.manual.matrix_tofu_runtime_acceptance --relay-path src
```

Its missing-baseline case uses a provisioned sender and pinned receiver but no required
room baseline. The delivery settles as `send_permanent` into an open DLQ record with zero
group-key shares and zero room writes. The valid-baseline case includes a device-less
joined member with an explicit empty device map and requires independent native decryption.
A previously pinned outsider then joins; the next delivery enters the permanent DLQ without
any additional group-key share or room write. Both daemons remain alive and continue
acquisition after the DLQ, then exit `0` after one `SIGTERM`, without forced kill.
Identity, crypto database inode, credentials, durable intake and child module origins are
also checked. The separate 18-check legacy/manual runner above doesn't use a TOFU baseline.

Both TOFU runners write safe JSON reports under `runtime/`, containing only counts,
booleans and digests. Temporary state and TLS files also stay under unique `runtime/`
roots; reports don't retain secrets or terminal recordings. These descriptions identify
implemented assertions, not a new execution result. Any acceptance claim is tied to the
actual report and selected source/artifact, not historical SAS or manual-trust results.

## Matrix TOFU Focused Tests And Limits

The focused suites cover additional contracts rather than attributing every case to one
acceptance runner:

- `tests/application/test_matrix_onboarding_tofu_resume.py` covers the commit/checkpoint
  gap and refuses baseline relearning from v2 `verifying`/`ready` when the row is missing.
- `tests/application/test_matrix_onboarding_tofu_roster.py` and
  `tests/application/test_matrix_onboarding_tofu_keys.py` cover member/device additions,
  removals, either key changing, committed resume and manual-retrust rejection.
- `tests/application/test_matrix_onboarding_tofu_conversion.py`,
  `tests/application/test_matrix_onboarding_tofu_denials.py` and
  `tests/infrastructure/test_matrix_onboarding_tofu_state.py` cover guarded v1 conversion,
  retained identity, uncertain login and existing revoked/ignored/blacklisted/deleted state.
- `tests/infrastructure/test_matrix_room_schema.py`, `test_matrix_room_tofu.py`,
  `test_matrix_room_reads.py` and `test_matrix_room_denials.py` in the same directory cover
  explicit additive migration, immutable/canonical baselines, malformed rows and atomic
  rollback of baseline, pins and SDK trust.
- `tests/application/test_matrix_tofu_runtime_binding.py` and
  `tests/application/test_matrix_tofu_runtime_roster.py` cover scoped default binding,
  unchanged injected-factory kwargs, missing/malformed required baselines, explicit empty
  device maps, partial queries, query failures, signature rejection and unchanged manual policy.
- `tests/infrastructure/test_matrix_room_sends.py` covers frozen-room send refusal after
  roster/device changes or explicit repinning of replacement keys, plus unchanged-room
  decryption and independent manual-room retrust.

Run these separately from the acceptance entry points:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest -q \
  tests/application/test_matrix_onboarding_tofu_*.py \
  tests/infrastructure/test_matrix_onboarding_tofu_state.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest -q \
  tests/infrastructure/test_matrix_room_schema.py tests/infrastructure/test_matrix_room_tofu.py \
  tests/infrastructure/test_matrix_room_reads.py tests/infrastructure/test_matrix_room_denials.py \
  tests/infrastructure/test_matrix_room_sends.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest -q \
  tests/application/test_matrix_tofu_runtime_binding.py tests/application/test_matrix_tofu_runtime_roster.py
```

New private credentials use `schema_version: 2` with the retained connection fields.
Legacy v1 ready files remain usable for manual `run`; plain v1 resume rejects implicit
conversion. Existing crypto schema v1 keeps identity version `1` and SDK schema `2`;
onboarding alone explicitly adds the exact room-baseline schema v2 under `owner.lock`.
Baseline, pins and SDK trust commit atomically while the checkpoint is `provisioning`.
`verifying` requires that committed baseline, and a second fresh exact coverage check plus
physical drain precedes `ready`. Resume, restart, manual trust/retrust and requeue never
expand or rebuild committed room trust. Cleanup preserves fatal-error priority through
physical drain rather than masking a fatal fault with cancellation or an expected error.

TOFU is local first-use trust, not SAS, cross-signing or remote mutual identity proof.
Initial misidentification or a first-observation MITM can pin the wrong keys; signed keys
don't remove that risk. Sharing/send-time observations aren't instant monitoring and don't
promise zero TOCTOU. At-least-once sends can still duplicate after uncertain outcomes.
Credentials aren't a crypto backup, and rolling back old crypto state under the same
device remains unsafe; preserve private paths, stable locks and the current crypto store.

The `matrix-nio 0.26.0` pin stays. TOFU doesn't require the SAS interoperability fixes in
`f8de51f`; retained standalone SAS tests may still require that user-supplied fixed build,
whose version number alone doesn't prove those fixes are present. Those tests aren't the
TOFU path. No live Element/account/provider, other Python-version, cross-platform or load
acceptance is claimed. The original manual fingerprint-trust runner above remains a
separate scenario and can't stand in for onboarding completion.
