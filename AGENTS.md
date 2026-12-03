# Project Guidance

## Project And Navigation

`relay-engine` requires Python `>=3.12` and uses `src/relay_engine`. Its current architecture is
single-process `asyncio` with a SQLite durable inbox. Deliberate redesign may evolve it with explicit
compatibility/migration analysis; durable state remains authoritative, never replaced by in-memory notifications.

- `python_message_relay_engine_design.md`: design input; preserve unless explicitly asked to change it.
- `README.md`, `configs/relay.example.yaml`, `.env.example`: overview and configuration examples.
- `docs/README.md`: current architecture, core guarantees and topic navigation.
- `docs/configuration-validation.md`: configuration semantics, supported choices and safety checks.
- `docs/operating-runbook.md`: startup, inspection, DLQ, maintenance, shutdown, backup and recovery.
- `tests/`, `tests/architecture/`, `tests/manual/README.md`: layer coverage, import policy and loopback fixtures.
- `CHANGELOG.md`: completed changes and preserved history; `docs/commit_msg.md`: commit conventions.

## Architecture Boundaries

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

`sources`, `processing` and `clients` must not import one another or
`application`/`infrastructure`. Sources and Clients must not import DB/scheduling APIs.
Processing must not import network, DB, scheduling or Apprise APIs.
Keep package initializers free of implementation re-exports. Don't bypass boundaries
with dynamic imports, service locators, global Runtime access or direct SQLite access.
AST checks aren't proof that indirect I/O is absent; review actual execution paths.

Implement adapters against their `contracts/` ports and `PluginFactory`, supplying typed
`options_schema`, `api_version`, `distribution_version`, `capabilities` and `create`.
Keep behavior in adapter layers, not CLI/bootstrap/composition. `builtin_registry()` is schema-only;
supplied registries must provide every required executable factory.

Context entry starts no acquisition/routing/delivery tasks; callers own run tasks, signals and lifetimes.
Acquisition/delivery preflight precedes SQLite. Persist the original `parsed.snapshot`, without slicing
configuration or replacing that snapshot; drain before close.

## Core Safety And Compatibility

- Serialize same-connection reads/writes and preserve transactional durability. Persist snapshots before
  intake; commit events/checkpoints atomically, including empty/duplicate-only progress. Cancellation after
  queued `COMMIT` may mean success; recover from durable state/checkpoints. Repository ports expose no connection.
- Keep historical routing snapshots validated, canonical-hash-checked, immutable and secret-free.
  Public ports, wire defaults, field presence, serialization, hashes and stored formats are compatibility
  contracts. Reject unknown formats; incompatible changes need explicit migration, never data resets or rewritten history.
- Route using each event's historical snapshot, never current-rule fallback. Isolate route data; commit
  complete fan-out/state and retry-exhaustion/DLQ transitions atomically. Keep routing/send failures distinct;
  storage, cancellation and unexpected plugin faults propagate.
- Targets have independent durable attempts and bounded retry cycles; don't resend successful siblings.
  Delivery is at-least-once: uncertain sends remain `unknown` and may duplicate. Never invent success or
  remote receipt from logs, process counters or a logical timeout. Requeue retains IDs/history and validates bindings/secrets.
- Generic `ws_json` has no replay/checkpoint; custom replay needs an explicit typed policy and real upstream
  protocol. Never fabricate replay, IDs or cursors; `gap_risk` means possible loss. Content-window dedup is
  weaker than stable Source-scoped IDs; retention ends deleted IDs' dedup protection.
- Stop admission before teardown. Grace expiry requests cancellation, not hard termination. Physically drain
  SDK/DB/log work through repeated cancellation before closing resources or releasing stable ownership locks;
  preserve the first owned fatal error's identity, even if falsy.
- Use private effective-UID-owned DB/crypto directories on reliable local WAL storage; reject symlink/hardlink
  aliases. Cooperative ownership doesn't cover arbitrary writers. Preserve stable ownership-lock inodes;
  never swap live paths or fork ownership. The sole per-ID lock-cleanup exception is terminal Matrix
  `deleteid`, after the entire instance is proven stopped, under an exclusive root gate and fresh manual
  lowercase `y` confirmation of exact file/config changes. All same-root owners use the shared root gate.
  Keep the root gate, retired-ID metadata, controller locks and inbox `owner.lock` stable; normal runtime,
  resume and recovery never unlink/replace their locks. Interrupted deletion needs explicit retry and fresh
  confirmation; it never deletes or reroutes historical inbox work.
- Matrix uses root `matrix.base_path` (default `runtime/matrix`, with `matrix: {}` valid), which must
  preexist for direct mutating provider operations. The controller may explicitly bootstrap a needed root
  with exact lowercase `y` consent only when no Matrix clients, including disabled clients, are registered;
  this never recreates existing identity crypto or lost historical locks.
  Mutating run/start/login/resume operations create private `0700` child directories and `0600`
  files, never recreate lost crypto for an existing identity. Generated IDs are random 8-byte uint64 decimal
  strings, quoted in YAML/arguments, stable and never reused after retirement. Derive `credential/<id>.json`
  and `crypto/<id>/` paths; no client `credential_file` or `options.crypto_store_path`, global Matrix
  credential merge or environment fallback. Reject former Matrix configs and controller version-1 records
  without compatibility readers or migration tools. Credential schema 1 (SAS) and 2 (TOFU) encode current
  trust modes; preserve their protocol guarantees. Login/resume belong to the main CLI with controller
  forwarding, publish client/minimal target only after Ready and never add routes or reload/start Runtime.
- Use SQLite Online Backup to a new destination in an existing parent; a live `.db` copy alone or failed
  artifact isn't a backup. Stop/drain every writer before restore switching; verify original pending work
  resumes. Preserve current Matrix crypto state; never resume the same device from an old crypto-state backup.
- Cold inspection opens existing state read-only, without secret resolution, plugin/SDK discovery or
  DB/sidecar creation/migration. Invalid observations must not hide SQL gauges; freshness isn't provider health.
- Keep credentials out of YAML literals; exclude credentials, authorization values, complete URLs, payloads
  and raw expected SDK errors from logs/inspection. Use safe typed reports. The opt-in exception is
  explicit root `llm.debug: true` for full LLM prompt/request and response/error body diagnostics with observed
  provider metadata; credential/auth/cookie values remain redacted. Ordinary content may be sensitive by design;
  engine DEBUG alone never enables payloads. Preserve SDK logger scopes and
  global shared-`aiosqlite` suppression while owned storage is active. Plugins/Entry Points are trusted, not sandboxed.
- Keep TLS verification and credential-origin boundaries; don't forward credentials across untrusted origins
  or downgrades. Preserve required E2EE/device trust and documented proxy remote-DNS/no-direct-fallback safety.

## Development And Verification

- Develop and test on a dedicated task branch/worktree under root `.worktree/` by default,
  unless the user explicitly overrides.
  Root `runtime/` is reserved exclusively for configuration parameters and data used or produced by
  users' manual execution, including actual configuration, credentials, DBs/sidecars, logs, locks and backups.
  Agents must not use `runtime/` for development, tests, validation, QA or temporary artifacts.
  Create agent development/verification directories under `/tmp/`, with isolated task/run directories
  for configuration, state, logs, caches and evidence. Tracked examples stay in `configs/`.
- Read existing code/guidance before edits; verify APIs and affected callers. Keep changes minimal/scoped,
  preserve unrelated work, and synchronize affected callers/tests/docs.
- Use English code/comments; modules stay under 250 nonblank, non-comment lines. No `Any`, `cast`,
  `type: ignore`, broad or empty catches. Keep traceback-bearing `ValueConstraintError`/`ConfigurationError` mutable.
- Use `test_*_when_*`, explicit Given/When/Then and real command/public surfaces. Import-boundary coverage
  includes allowed/forbidden `import` and `from ... import ...`, relative/root forms; an injected forbidden
  source-to-client import must fail the repository-wide architecture check.
- Keep docs concise/current: core logic and rationale, public interfaces, configuration semantics,
  data/security/compatibility guarantees and essential operations. Prefer existing topics; new pages need
  lasting purpose, never a task/phase. Avoid duplicating code, test cases, validation inventories or implementation detail.
- No task plans, progress, review/QA reports, verification evidence, test results/counts/timings, execution
  logs, hashes or task acceptance checklists in `docs/`, including current guides, appendices and archives.
  Put agent temporary outputs/evidence in isolated `/tmp/` task/run directories; don't commit them or copy them
  into docs. Report actual checks/outcomes in the handoff.
- Describe defaults, capabilities and implementation choices as current behavior. Don't make temporary
  decisions, task commands, test time budgets or SDK mechanisms permanent restrictions. Keep reusable
  development/test procedures in `AGENTS.md` or test guides, separate from task records.
- Update `CHANGELOG.md` in the same change for every substantial task, including test-only and major
  documentation/workflow changes; only trivial edits are exempt. Use newest-first `YYYY-MM-DD` headings under
  `Unreleased` and relevant `Added`/`Changed`/`Fixed`/`Removed`/`Security` categories. Briefly record completed
  changes and compatibility/migration implications; preserve history, omit plans, unverified results, secrets,
  execution reports/logs and test-result narratives.
- Task instructions authorize scoped local staging and automatic commits of verified increments by default,
  unless explicitly overridden; approved plans authorize covered changes. Stage only task changes;
  authorization isn't proof a commit occurred.
- Commit only on the assigned task branch/worktree; never switch to or modify unrelated branches/worktrees.
  The coordinator alone owns Git with parallel workers. No history rewriting. Follow `docs/commit_msg.md`;
  report actual commit IDs and verification.
- Before delivery, use Git authenticated through `gh` to push the task branch to GitHub, then use `gh`
  to check all GitHub Actions runs and jobs for the final pushed commit. All must complete successfully;
  pending, failed, cancelled, skipped, absent or unavailable checks cannot be reported as all passed.
  Report blockers.
- For behavior changes, write and run a failing behavior test first. Implement, review the diff, run focused
  tests/diagnostics/checks, then immediately commit verified behavior with its direct tests BEFORE the next slice,
  subject to explicit user overrides. Order slices by dependencies on already committed work; NEVER defer all
  commits until task completion. Report blocked checks/commits instead of accumulating work.
- DURING development, run ONLY task-relevant focused tests; full suites are prohibited. ONLY AFTER development,
  run the full suite and overall review together in the final verification phase.
- Users provision dependencies/tools and upstream checkouts under `extra/`; agents must not install or clone.
  Exclude upstream checkouts from commits. `pyproject.toml` is authoritative: report new dependencies and verify
  provisioned availability, versions, public APIs and compatibility; no speculative requirements.
- `pylock.toml` covers Python 3.14/Linux, not verified Python 3.12/cross-platform support. Refresh only for
  approved dependency changes after verification; no competing lockfiles.

## Verification Entrypoints

Run source commands from the repository root with provisioned dependencies; relative storage/crypto paths
use the working directory, not the YAML directory. Installed `relayctl` uses `relay_engine.cli:main`.

```bash
PYTHONPATH=src python3 -m relay_engine --help
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

Placeholders are ONLY for offline `config check`, NEVER provider `run`; provider operations require authorized
operator configuration. Checking validates YAML/schemas/references/binder metadata and other plugins' required
environment names. For registered Matrix clients it reads and validates local Ready files and bindings;
it never loads the Matrix SDK, opens inbox/crypto SQLite databases, makes network requests or creates
directories. A missing Matrix root is an error, not an instruction to create it. No automatic `.env` loading,
other secret resolution or factory calls occur; trusted Entry Points may import. Cold status/queue/DLQ
and structural Matrix lsid don't read credentials.
Success doesn't prove executable bindings, credentials or provider health. Operations belong in the runbook.

Full-suite pytest is for the final phase above; Ruff/mypy also support task-scoped development checks:

```bash
python3 -m pytest
python3 -m ruff check .
python3 -m mypy
```

Pytest is serial by default. Optional `python3 -m pytest -n 2 --dist=loadfile` requires provisioned
`pytest-xdist`: two worker processes, each test file on one worker, no cross-file order/global exclusivity.
Don't start with `-n auto`; account for nested CLI/loopback resource load and measure before claiming speedups.
Run one pytest invocation at a time. Use unique per-run `/tmp/` paths for agent state/evidence and explicitly
selected temporary/cache directories, with per-worker isolation for independent writers and no fixed shared artifacts.

Use temporary SQLite, loopback TLS and fake Clients; see `tests/manual/README.md`. Exercise the actual surface;
report actual commands/results, missing tools and unrun checks without claiming untested interpreter/platform/provider
support. If Markdown LSP isn't configured, inspect manually; don't install a server.
