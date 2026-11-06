# Project Guidance

## Scope

本项目遵循 `python_message_relay_engine_design.md`，并按其 Phase 0-8 顺序实施。
当前完成至 Phase 2：SQLite Durable Inbox 已实现；不要把空命令、schema-only 插件或
后续阶段的表结构当作采集、路由或发送能力，也不要提前增加后续阶段功能。
Keep `requires-python = ">=3.12"` and the distribution name `relay-engine`.
Use a `src/relay_engine` layout, single-process `asyncio`, and SQLite as the durable
inbox source of truth. Follow the design over generic stack defaults.

## Architecture

解耦约束优先于实现便利；`domain` 与 `contracts` 不得反向依赖实现。
`application` 是唯一的运行时编排与依赖注入层。

- `domain`: own layer, standard library, Pydantic; no implementation or I/O imports.
- `contracts`: own layer, domain, standard library; no implementation imports.
- `sources`: own layer, domain, contracts, upstream SDKs; no processing/client,
  application/infrastructure, DB, or scheduling imports.
- `processing`: own layer, domain, contracts, pure computation; no source/client,
  application/infrastructure, network, DB, scheduling, or Apprise imports.
- `clients`: own layer, domain, contracts, destination SDKs; no source/processing,
  application/infrastructure, DB, or scheduling imports.
- `infrastructure`: own layer, domain, contracts, external drivers; expose no SQLite
  connection through public repository APIs.
- `bootstrap.py` and `cli.py`: composition/startup only, never business algorithms.

Keep package initializers free of implementation re-exports. Do not bypass the
rules with dynamic imports, global Runtime access, service locators, or direct
SQLite paths. AST checks cannot prove the absence of indirect I/O; review it.

## Phase 2 Storage Boundary

为避免把存储能力误当作完整引擎，保持 `run` 为空、`config check` 只读；尚无实际
polling、router、fan-out、delivery、DLQ CLI、retention、scheduler 或生产数据库接入。
See `docs/decisions/phase-2-durable-inbox.md` for semantics and a public API example.

- Compose storage with `async with open_inbox(SqliteSettings(Path(...))) as repo`.
  Persist `parsed.snapshot` before event ingestion; pass `BatchCommit[DedupPolicy]`
  with an explicit `ExternalIdDedup()` or `ContentWindowDedup(window_seconds=...)`.
- `DurableInboxRepository` is additive. `InboxRepository` retains the future Phase 3
  `complete_routing` / `fail_routing` ports, without adapter implementations.
  `RoutingSnapshot` belongs to `domain/inbox.py`, not the configuration layer.
- Keep all same-connection reads and writes serialized. Use `BEGIN IMMEDIATE`,
  `foreign_keys=ON`, `busy_timeout` (default 5000 ms), and `WAL + FULL`.
  Migration `0001` is versioned; never reset data or silently accept unknown versions.
- Keep event inserts and checkpoint updates in one transaction. Normalize external
  IDs with NFC and trim whitespace, preserving case and `source_id` namespaces.
  Content-only SHA-256 receipt-time buckets provide weak dedup, not strong idempotency.
  `has_checkpoint=False` leaves state unchanged; `True` with `None` stores JSON null.
- Drain rollback through repeated cancellation before unlocking. Cancellation after
  queued `COMMIT` may mean success; recover from persisted checkpoint and replay
  idempotently. Don't claim cross-bucket content-window replay is idempotent.
- Keep snapshots secret-free, canonical-hash-validated and protected by the immutable
  `UPDATE` trigger. Expose only safe `StorageError.category` values, not SQL or paths.
  `ValueConstraintError` intentionally isn't frozen: `contextlib` assigns `__traceback__`.
- Use a reliable local persistent volume supporting WAL locks and the Online Backup
  API via `backup(destination: Path)`. Never copy a live `.db` alone. Bound due scans
  to `1 <= limit <= 1000`; scanning doesn't claim or complete routing work.

## Commands

Run from the repository root without resolving or installing anything:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine run
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

`run` exits successfully without work. `config check` validates YAML, schemas,
references and required environment variable names. It may import trusted local
plugin Entry Points to inspect schemas, but never calls factories, reads secret
values into snapshots, writes SQLite, or accesses the network. Missing `-c`
exits 2. Entry Point imports are trusted code, not a sandbox; see
`docs/decisions/phase-1-configuration.md`.
The console script after installation is `relayctl`, targeting `relay_engine.cli:main`.

After verified dependency installation, run the configured gates:

```bash
pytest
pytest tests/architecture
ruff check .
mypy
```

Write a failing behavior test first. Use normal `test_*_when_*` names and explicit
Given/When/Then structure. Cover the real command surface as well as pure helpers.
Architecture changes must test both `import` and `from ... import ...`, including
relative/root-package forms. Deliberately injecting a forbidden source-to-client
import must fail the repository-wide architecture test.

## Dependencies And Safety

All third-party repositories belong under `extra/`: the user clones them
from GitHub and manually installs dependencies from those local clones.
Agents must not clone repositories or install libraries, including via `pip install`.
`extra/` holds local upstream checkouts and is excluded from phase commits.
Report newly required phase dependencies; verify availability, versions, APIs
and compatibility after the user provisions them.

`pylock.toml` is resolved for the current Python 3.14/Linux environment only.
Do not treat it as proof of Python 3.12 or cross-platform compatibility, and do
not introduce competing lockfiles. Refresh it when phase-owned dependencies are
added, after verifying their versions and APIs.
The exact requirements are in `pyproject.toml`: Python >=3.12,
`pydantic>=2,<3`, `PyYAML>=6,<7`, `aiosqlite>=0.22.1,<0.23`, build backend `setuptools`, dev group
`pytest`, `ruff`, `mypy`, `types-PyYAML`. Add adapter
dependencies only with the phase that uses them; Typer is optional and unused.
Phase 2's aiosqlite 0.22.1 is already user-provisioned and recorded in the lockfile.

Keep modules under 250 nonblank, non-comment lines. Do not use `Any`, `cast`,
`type: ignore`, broad catches, or empty catches. Never log credentials, complete
webhook URLs, authorization values, or message payloads. Preserve the design input
and `docs/commit_msg.md`; stage or commit only when explicitly authorized.
Report commands actually run and missing tools honestly. Phase 2 verification is
limited to current Python 3.14/Linux; no Python 3.12 compatibility run has been
performed. Local checks don't constitute future gate or production approval.

后续实现须保留已确认约束：WebSocket supervisor 无限重连、每次连接有超时、
backoff cap 为 60s；保留期清理排除 open DLQ origins；Apprise 尽力取消受 transport
timeout 与 lease 限制，不确定发送记录为 unknown / possibly duplicate。
