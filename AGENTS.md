# Project Guidance

## Project And References

`relay-engine` requires Python `>=3.12` and uses the `src/relay_engine` layout.
Keep the single-process `asyncio` architecture and SQLite durable inbox as the
source of truth; in-memory notifications accelerate work, never replace it.

- `python_message_relay_engine_design.md`: design input; preserve it unless explicitly asked.
- `README.md`, `configs/relay.example.yaml`, `.env.example`: overview and configuration examples.
- `CHANGELOG.md`: dated forward change tracking and preserved historical baseline.
- `docs/decisions/`: detailed subsystem contracts, compatibility decisions and API examples.
- `docs/operating-runbook.md`: startup, monitoring, DLQ, backup, restore and shutdown procedures.
- `docs/notify-bot-ctrl.md`: controller entrypoints, selections, managed lifecycle and recovery.
- `docs/architecture-review.md`: architectural review matrix and contract qualifications.
- `tests/`: layer-specific coverage; `tests/architecture/`: import policy and policy tests.
- `tests/manual/README.md`: test-only loopback fixtures and control runners.
- `docs/commit_msg.md`: commit message guidance; `extra/`: user-provisioned upstream checkouts.

## Architecture And File Responsibilities

Package paths below are relative to `src/relay_engine/`.

| Path | Responsibility And Allowed Dependencies |
| --- | --- |
| `domain/` | Values and policies; own layer, standard library, Pydantic; no I/O. |
| `contracts/` | Public ports/protocols; own layer, domain, standard library; no implementations. |
| `sources/` | Acquisition adapters; own layer, domain, contracts, upstream SDKs. |
| `processing/` | Pure routing/transformation; own layer, domain, contracts; no I/O. |
| `clients/` | Destination adapters; own layer, domain, contracts, destination SDKs. |
| `infrastructure/` | Configuration, registry, SQLite and external drivers; own layer, domain, contracts. |
| `application/` | Sole runtime orchestration/DI layer; workers, Runtime and operations; all project layers, standard library; no I/O-driver imports. |
| `bootstrap.py` | Foreground startup/signals; application and standard library; no business algorithms. |
| `cli.py`, `cli_arguments.py`, `cli_operations.py` | Parsing/dispatch; CLI siblings, application, bootstrap, domain, standard library. |
| `cli_ctrl.py`, `cli_ctrl_child.py` | Exact controller composition/closed-child entrypoints; preserve CLI layer rules and keep orchestration in application. |

`sources`, `processing` and `clients` must not import one another or
`application`/`infrastructure`. Sources and Clients must not import DB/scheduling APIs.
Processing must not import network, DB, scheduling or Apprise APIs.
Keep package initializers free of implementation re-exports. Don't bypass boundaries
with dynamic imports, service locators, global Runtime access or direct SQLite access.
AST checks aren't proof that indirect I/O is absent; review actual execution paths.
Controller catalog, lexing, history admission and records belong in domain; sequencing,
preflight and lifecycle orchestration belong in application. Terminal toolkit, files,
processes, completion, history and log adapters belong in infrastructure. Keep public
`prompt_toolkit` imports lazy and restricted to infrastructure. Do not grant `cli_*`
wildcard exemptions or import root CLI modules from application.

- `domain/inbox.py`: `RoutingSnapshot`, dedup policies and storage errors.
- `contracts/routing.py`: `CompiledRoutingConfig`; `contracts/repository.py`: repository ports.
- `infrastructure/`: `config.py`, `config_schema.py`, `routing_snapshot.py` own configuration/wire models.
- `infrastructure/sqlite_*.py`, `infrastructure/migrations/0001_initial.sql`: storage implementations/schema.

## Extension And Composition Entrypoints

Implement adapters against `contracts/source.py`, `contracts/processing.py` or
`contracts/client.py`; factories implement `PluginFactory` from `contracts/plugins.py`.
Supply typed `options_schema`, `api_version`, `distribution_version`, `capabilities`
and `create`. Put adapter behavior in its layer, not CLI/bootstrap or composition code.
Register factories with `Registry.register()` in `infrastructure/registry.py`, or use
`Registry.discover()` with entrypoint groups `relay_engine.sources`,
`relay_engine.processors` and `relay_engine.clients`.

All `builtin_registry()` entries are schema-only, not executable adapters.
Discovery starts in `application/source_registry.py`. Default runtime bindings are in
`application/source_runtime.py` (HTTP) and `application/streaming_source_runtime.py` (HTTP/WS).
Executable Processor/Client registries are `application/processor_registry.py` and
`application/client_registry.py`. Supplied registries must provide every required executable factory.

Module names below are relative to `relay_engine`. Storage settings use
`infrastructure.sqlite_connection.SqliteSettings` with the intended database `Path`.

| Public Surface | Result Or Ownership |
| --- | --- |
| `infrastructure.sqlite_inbox.open_inbox` | Async context manager yielding `DurableInboxRepository`; storage only. |
| `infrastructure.sqlite_routing.open_routing_inbox` | Yields `InboxRepository` with routing ports. |
| `infrastructure.sqlite_delivery.open_delivery_inbox` | Yields `DeliveryRepository`. |
| `application.routing.open_routing` | Yields `RoutingSession(repository, worker)`; routing only. |
| `application.delivery.open_delivery` | Yields `DeliverySession(repository, dispatcher)`; sending only. |
| `application.polling.open_polling` | Yields `PollingSession`; HTTP-only, rejects enabled `ws_json`. |
| `application.streaming.open_streaming` | Yields `PollingSession`; HTTP/WS with one storage set, Router and Dispatcher. |
| `application.runtime.Runtime` | Construct with configuration `Path`; optional `session_factory` injection. |
| `bootstrap.run` | Synchronous foreground entrypoint owning `SIGINT`/`SIGTERM`. |

Context entry starts no acquisition, routing or delivery tasks. Explicit callers own
their tasks/signals and await worker/dispatcher `run_once()` or `run()`.
Routing `run_once()` counts visited events; delivery `run_once()` counts claims, not successes.
`PollingSession` exposes `repository`, `deliveries`, `run()`, `stop()` and `aclose()`.
Acquisition sessions and Runtime reject overlapping/repeated runs and restart.
For Runtime, await `run()`, request `stop()`, and await `aclose()` to drain.
Delivery/acquisition preflight precedes SQLite. Acquisition entry persists the original
`parsed.snapshot`; never slice configuration or replace that snapshot. Exit drains before close.

## Essential Persistent And Runtime Contracts

- Serialize same-connection reads/writes. Keep `BEGIN IMMEDIATE`, `foreign_keys=ON`,
  `busy_timeout` and `WAL + FULL`. Respect versioned migrations; never reset existing data
  or silently accept unknown schemas. Public repository ports expose no SQLite connection.
- Persist snapshots before ingestion; event inserts and checkpoint changes commit atomically.
  `has_checkpoint=False` leaves state unchanged; `True` with `None` stores JSON null.
  Cancellation after queued `COMMIT` may mean success; recover from durable state/checkpoints.
- `ExternalIdDedup` uses NFC/trimmed IDs, preserving case and Source namespaces.
  `ContentWindowDedup` is weak receipt-time-bucket dedup, not cross-bucket idempotency.
- Snapshots are secret-free, canonical-hash-validated and immutable under the UPDATE trigger.
  Treat public ports, wire defaults, serialization and stored formats as compatibility contracts;
  incompatible changes need explicit migration, not rewritten historical snapshots.
- Route against each event's validated historical snapshot, never current-rule fallback.
  Isolate per-route data; commit fan-out/state and retry-exhaustion/DLQ transitions atomically.
  Keep routing/send failures distinct; storage, cancellation and unexpected plugin faults propagate.
- Stop admission before teardown and share the first grace budget, default 30 seconds.
  Grace requests cancellation, not hard termination. Physically drain SDK/DB/log work through
  repeated cancellation before closing resources; preserve first owned fatal identity, even if falsy.
- Reserve global/client/target admission before claim and debit rate budgets at send entry.
  Keep permits through settlement/drain; token CAS rejects stale results. Default lease is
  120 seconds; require `lease_seconds > timeout_seconds + 5`, without recovering active local claims.
- Targets attempt independently with durable history and bounded retry cycles; succeeded siblings
  aren't resent. Delivery is at-least-once: uncertain sends remain `unknown` and may duplicate.
  Timeout settles after physical drain; shutdown cancellation leaves started sends for lease recovery.
- Apprise uses one public synchronous `NotifyBase.notify` per attempt in the bounded executor,
  SDK retries disabled. Boolean failure doesn't reveal HTTP status, Retry-After or remote IDs.
- Requeue validates historical bindings and relevant current secrets, retains IDs/history,
  and resets only the retry cycle. Old requeued DLQ IDs remain no-ops. Requeue itself sends
  nothing, but running workers may pick it up immediately; incompatible bindings require drain/migration.
- HTTP polling uses one verified HTTPS GET page per tick, redirects off, no hidden retry/pagination.
  Enforce the smaller caller/engine event/batch caps for all Sources, including custom adapters;
  commit each admitted streaming batch before advancing the iterator. Limits aren't process-memory bounds.
- WSS keeps TLS verification, Ping/Pong and bounded subscription/close. Allow only bounded
  same-origin redirects; reject cross-origin/downgrade handoff before forwarding credentials.
- Only `WebSocketSupervisor` reconnects indefinitely. Use per-establishment timeout, not a
  stream-lifetime deadline; final jittered backoff is bounded by the configured cap (default 60 seconds), reset by durable progress.
- Generic `ws_json` has no replay/checkpoint. Custom replay needs an explicit typed policy
  and real upstream protocol; never fabricate IDs/cursors. `gap_risk` means possible loss, not recovery.
- Backlog includes pending events and pending/retry/sending deliveries, including future retries.
  At/above soft, pause acquisition or close/drain streams; report hard pressure; resume below soft
  while workers drain. Thresholds aren't capacity reservations.
- Retention prunes eligible parent families atomically, protecting open family DLQ, active children,
  recent/missing completion times and unfinished histories. Keep all DLQ markers, snapshots and
  checkpoints; pruning ends deleted IDs' dedup protection. No manual retention or automatic `VACUUM`.
- Linux cooperative ownership covers Runtime/`db migrate`, not explicit openers or arbitrary writers.
  Require a private effective-UID-owned DB parent; reject symlink paths/hardlinked DBs. Never
  unlink/replace `owner.lock`; keep its stable inode through physical drain. No live path swaps/forks.
- Cold status/queue/DLQ reads use existing-only `mode=ro` / `query_only`, without secrets,
  plugin/SDK discovery, create/migrate or sidecar creation. Verify sidecar provenance/freshness;
  invalid observations must not hide SQL gauges. Freshness isn't instant liveness/provider health.
- Use SQLite Online Backup on reliable local WAL storage; never copy a live `.db` alone.
  CLI backup needs a new destination in an existing parent; failed artifacts aren't valid backups.
  Stop/drain every writer before restore switching and verify original pending work actually resumes.
- Controller management uses recorded workspace/config/credential/DB bindings and verified Linux
  pidfds, never numeric signaling or automatic external adoption. Readiness binds exact child,
  process, run_id and DB plus fresh cold status. Stop requires physical exit and launch reservation
  release; retain graceful handlers and stable locks through interpreter finalization. Observation
  deadlines remain pending, without force kill or reset of engine grace. Reload preflights and
  rechecks the full-file digest, fully stops old, then starts fresh on the same DB with one budget;
  defaults come from the active launch. Recover only reconciles and never signals/starts/replays.
- Keep credentials, authorization values, complete URLs, payloads and raw expected SDK errors
  out of logs/inspection output. Use safe typed reports; process counters aren't durable totals.
  Plugins/Entry Points are trusted code, not sandboxed. Preserve SDK logger scopes and the
  documented global shared-`aiosqlite` suppression while owned storage is active.

## Usage

Run from the repository root with user-provisioned dependencies. Installed `relayctl`
exposes the same entrypoint, `relay_engine.cli:main`.

```bash
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine run --help
PYTHONPATH=src python3 -m relay_engine dlq --help
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

Placeholders are for read-only `config check` only, never provider `run`.
Checking validates YAML/schemas/references and required environment names without resolving
secret values, calling factories, SQLite writes or network I/O; trusted Entry Points may import.

Use an authorized operator configuration for operation. `PATH`, `DEST`, `DEAD_LETTER_ID`
are substitution tokens, not prepared files or shell variable assignments. Quote substituted
filenames as needed. Relative storage paths use the working directory, not the YAML directory.

```bash
PYTHONPATH=src python3 -m relay_engine run -c PATH
PYTHONPATH=src python3 -m relay_engine status -c PATH
PYTHONPATH=src python3 -m relay_engine health -c PATH
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50 --status retry
PYTHONPATH=src python3 -m relay_engine db migrate -c PATH
PYTHONPATH=src python3 -m relay_engine db backup -c PATH --output DEST
PYTHONPATH=src python3 -m relay_engine dlq list -c PATH --limit 50
PYTHONPATH=src python3 -m relay_engine dlq show -c PATH DEAD_LETTER_ID
PYTHONPATH=src python3 -m relay_engine dlq requeue -c PATH DEAD_LETTER_ID
```

- `run` requires `-c PATH`, may create/migrate SQLite and starts the foreground pipeline.
  Clean stop/drain exits 0; fatal failure exits 1.
- `status` exits 0 for a valid DB read. `health` exits 0 only for verified `running`,
  inclusive `0..15s` `CLOCK_BOOTTIME` heartbeat age and a successful read-only DB probe; otherwise 1.
- `config check`, queue/DLQ reads and DB operations exit 0 on success, 1 for known failures;
  DLQ show not-found exits 1. `db migrate` explicitly writes; backup never creates/migrates its source.
- DLQ requeue exits 0 for `requeued`/`already_requeued`, 1 for not-found/conflict/known errors.
- Usage errors exit 2, including missing `-c` or invalid limits. Queue/DLQ limits default
  to 50, range `1..1000`; queue status filters are `pending`, `sending`, `retry`.

### Controller Entrypoint

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl --help
PYTHONPATH=src python3 -m relay_engine.cli_ctrl
PYTHONPATH=src python3 -m relay_engine.cli_ctrl help reload
```

Bare entry requires a usable TTY; a command executes once. Installed `notify_bot_ctrl`
maps to `relay_engine.cli_ctrl:main` only after user installation. Pin invocation cwd or
explicit `--workspace`; all child cwd and relative operational paths use that workspace.
Outer `-c`/`--matrix-credentials` are session overrides; explicit `config use` and
`credentials use/clear` persist references only under private `runtime/notify_bot_ctrl/`.
Ordinary config check and cold inspections don't consume selected run credentials;
credential-aware local preflight doesn't establish provider reachability. Explicit
`--environment-only` skips selected credentials without changing global environment.

`run` remains attached and drains before the next prompt. `start` detaches with private
output, DEVNULL stdin and an independent session. Normal quit/EOF leaves it running;
`exit --stop` waits for physical exit and remains at the prompt while pending. Launch-pinned
logs follow is foreground; Ctrl-C leaves the engine untouched. History admits at most 200
safe executable whole lines, no paths/IDs/free text; clear removes memory and disk history.
Matrix login/resume require explicit `--credentials`/`--matrix-credentials` output, never
an onboarding `--client-id`; preserve existing hidden terminal input and SAS/TOFU contracts.
Mutating identity operations and migration require safely idle foreground reservations.
See the controller guide for full syntax, private state layout and interrupted operations.

## Development And Verification

- Develop in the current checkout by default; do not use Git worktrees unless the user
  explicitly requests them. When requested, create worktrees under `.worktree/` at the repository root.
- Keep all runtime files and state under `runtime/` at the repository root, including
  databases and their sidecars, operational configuration, logs, lock files and backups.
  Tracked configuration examples remain in `configs/`; actual runtime configuration belongs in `runtime/`.
- Read existing code and applicable guidance before changing it; verify APIs and affected callers.
  Keep edits scoped/minimal and update callers/tests/docs together. Preserve unrelated work.
- Update `CHANGELOG.md` in the same change for substantial tasks: new features,
  behavior/compatibility changes, nontrivial fixes/refactors or test coverage changes,
  architecture/configuration/CLI/dependency/support/security changes, and major
  documentation/workflow changes. Only typo/format-only or similarly trivial edits
  are exempt; substantial test-only work still requires an entry. Use dated `YYYY-MM-DD`
  headings under `Unreleased`, newest first, with relevant `Added`/`Changed`/`Fixed`/
  `Removed`/`Security` categories. Record meaningful completed changes and relevant
  compatibility/migration implications. Preserve existing records; don't record plans,
  unverified results, secrets or transient execution logs.
- Approved implementation plans authorize their covered changes and scoped local staging/commits.
  Stage/commit only when authorized; authorization isn't evidence that a commit was executed.
- For behavior changes, write and run a failing behavior test first. Then implement, review
  the diff, run focused tests/diagnostics/checks, and immediately commit the verified behavior
  with its direct tests when authorized, before starting the next slice.
- Use dependency-ordered behavior slices; each commit depends only on already committed work.
  Don't defer all commits to final QA. Report blocked checks/commits instead of accumulating work.
- With parallel workers, the coordinator alone owns Git. No push or history rewriting.
  Follow `docs/commit_msg.md`; report actual commit identities and verification when commits occur.
- Use English code/comments. Keep modules under 250 nonblank, non-comment lines.
  Don't use `Any`, `cast`, `type: ignore`, broad catches or empty catches.
- Use `test_*_when_*` names and explicit Given/When/Then structure; cover real command surfaces.
  Keep traceback-bearing `ValueConstraintError` and `ConfigurationError` mutable.
- Import-boundary tests cover `import` and `from ... import ...`, including relative/root forms.
  An injected forbidden source-to-client import must fail the repository-wide architecture check.
- Agents must not install libraries/tools or clone repositories. The user provisions dependencies
  and upstream checkouts under `extra/`; exclude those checkouts from task commits.
- `pyproject.toml` is authoritative. Report new dependencies and verify availability, versions,
  public APIs and compatibility after user provisioning; don't add speculative requirements.
- `pylock.toml` is scoped to Python 3.14/Linux, not proof of Python 3.12/cross-platform support.
  Refresh for approved dependency changes after verification; don't add competing lockfiles.
- Controller dependencies `prompt_toolkit==3.0.52` and `wcwidth==0.8.1` are user-provisioned;
  its pip lock update retains the 64 pre-existing package/artifact records. Local session/PTY
  evidence doesn't prove SSH/logind/cgroup logout survival on the intended host. Keep that
  acceptance unverified without an authorized target-host test. Raw PTY records aren't pixel
  verification; missing `puppeteer-core`/browser prevents screenshots. Report final integrated
  gates and review separately from historical results; do not prefill passing counts.

With dependencies already available, run relevant focused checks and repository gates:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
python3 -m pytest
# Optional parallel alternative; requires user-provisioned pytest-xdist.
python3 -m pytest -n 2 --dist=loadfile
python3 -m pytest tests/architecture
python3 -m ruff check .
python3 -m mypy
python3 -m pip check
```

Pytest stays serial by default. The opt-in parallel command needs user-provisioned development
dependencies, including `pytest-xdist`. It uses two separate worker processes and groups each
test file on one worker; it doesn't guarantee cross-file order or global resource exclusivity.
Don't start with `-n auto`: nested CLI processes and loopback services add CPU, memory and
process load. Measure runtime before claiming a speedup.

Run only one pytest invocation at a time; xdist workers inside it are intentional.
Use unique per-run `runtime/` paths for runtime state, evidence and explicitly selected
temporary/cache directories, with per-worker isolation for independent writers;
don't share fixed artifact filenames.

Use temporary SQLite, loopback TLS and fake Clients; see `tests/manual/README.md`. Verify the actual surface.
Report actual commands/results and missing tools; don't claim unrun QA or untested interpreter/platform/provider support.
If Markdown LSP isn't configured, inspect Markdown manually without installing a server.
