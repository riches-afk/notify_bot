# relay-engine

Python >=3.12 的消息转发引擎，架构基线为单进程 `asyncio` + SQLite。
当前代码已实现至 Phase 4：在持久化入站与纯路由之上，增加按目标独立发送、租约、
尝试历史、重试恢复、Apprise adapter，以及 `routing` / `delivery` 两类 DLQ 查看与重投。
发送通过显式 Python API 使用，CLI `run` 仍为空，尚无实际采集或生产 Runtime 接线。
**状态：Phase 4 已实现，主执行者最终本地验证为 PASS；最终独立 gate 为 APPROVE，confidence HIGH，无 blockers。**
本地检查、真实 SDK loopback API/CLI、完整 wheel、真实 PTY 与原样 ADR 示例的结果
统一记录在 [Phase 4 决策](docs/decisions/phase-4-delivery.md#verification-status)。
阶段实现不代表后续阶段或生产批准；证据的执行者归属与限制也在该记录中单独说明。
实施依据为 `python_message_relay_engine_design.md`，按 Phase 0-8 顺序推进，不以占位行为冒充已实现能力。

## Current Commands

With the declared dependencies already provisioned, run from the repository root
without installing or resolving anything:

```bash
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine config check --help
PYTHONPATH=src python3 -m relay_engine dlq --help
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
PYTHONPATH=src python3 -m relay_engine run
```

`config check -c PATH` / `config check --config PATH` securely loads YAML,
rejects duplicate keys and unknown fields, validates built-in plugin schemas,
references, secret environment names and routing snapshots. It may import
trusted local plugin Entry Points to inspect schema metadata; it does not call
factories, resolve secret values, perform network I/O or write a
database. Missing required arguments and unknown commands exit with status 2.
The example requires the four environment variable names listed in `.env.example`
to exist; their contents are never included in the snapshot or command output.
`run` starts an empty `asyncio` runtime and immediately exits silently with status 0;
it doesn't consume configuration or open SQLite. Storage, routing and dispatch
remain explicit Python APIs, not a daemon started by this command.

After the project has been installed in the verified development environment,
the console script exposes the same entrypoint:

```bash
relayctl --help
relayctl config check -c configs/relay.example.yaml
relayctl run
```

For an existing database, use a configuration whose `storage.sqlite_path` points
to that file. Paths below are operator-supplied, not files created by `run`:

```text
relayctl dlq list -c PATH --limit 50
relayctl dlq show -c PATH DEAD_LETTER_ID
relayctl dlq requeue -c PATH DEAD_LETTER_ID
```

`list` / `show` open the existing database read-only, see committed live-WAL data,
and don't create or migrate it, import plugins, or require secret availability or
the SDK. Output is safe JSON metadata only; `show` includes the latest 100 attempts
with total/omitted counts and a truncation flag, not content, destination, URLs,
tokens, remote IDs or raw error text. `--limit` defaults to 50 and accepts `1..1000`.
`requeue` validates historical bindings and relevant current credentials without
sending. It changes durable state only; callers must run the workers afterward.
Exit codes: 0 for successful reads, `requeued` or `already_requeued`; 1 for
not-found, conflict or known operation errors; 2 for usage errors, including
missing `-c` or an invalid limit.

## Durable Inbox API

Phase 2 的持久化 API 保持原有行为，尚未接入生产 Runtime，也未建立生产数据库。
完整可运行示例见 [Phase 2 存储决策](docs/decisions/phase-2-durable-inbox.md#public-api-example)，
使用临时数据库验证重复提交、重开恢复和备份恢复，不访问网络或读取密钥。

Use `async with open_inbox(SqliteSettings(Path(...))) as repo`, persist
`parsed.snapshot`, then pass a `BatchCommit[DedupPolicy]` with `ExternalIdDedup()`
to `commit_batch`. The additive `DurableInboxRepository` port also exposes
`get_checkpoint`, `list_due_events(now_ms, limit)` with `1 <= limit <= 1000`,
`load_snapshot`, and `backup(destination: Path)`. No SQLite connection crosses
the public port. `open_inbox` still exposes only this storage port; Phase 3 adds
a separate routing composition and adapter rather than changing its behavior.

`ExternalIdDedup` uses NFC normalization and whitespace trimming, preserves case,
and scopes uniqueness by `source_id`. `ContentWindowDedup` instead hashes only
canonical content into fixed receipt-time buckets. 它是弱去重：同桶内真实相同事件会
合并，跨桶重传会重复，不能承诺强幂等。取消已排队的 `COMMIT` 也可能已经提交，恢复时
须读取持久化 checkpoint 并按去重契约安全重放，不能把取消等同于回滚。

SQLite uses serialized same-connection reads/writes, `BEGIN IMMEDIATE`,
`foreign_keys=ON`, `busy_timeout` (default 5000 ms), and `WAL + FULL`.
Migration `0001` is versioned and never resets existing data. Use a reliable
local persistent volume with supported WAL locking. Call `backup(Path(...))`
for SQLite Online Backup; never copy a live `.db` file on its own.

## Routing API

Phase 3 的 [公共 API 示例与决策](docs/decisions/phase-3-routing.md#public-api-example)
使用临时 SQLite、合成 JSON 事件和占位环境映射，不采集、不发送，也不读取真实密钥。
该示例仅演示路由，不执行发送。Phase 4 的发送装配是独立入口，不改变原路由 API。

Use `application.routing.open_routing(settings, *, retry_policy=..., registry=None,
clock=..., jitter=...)` as an async context manager. It yields a `RoutingSession`
with `repository` and `worker`, but starts no tasks. Persist `parsed.snapshot`
before `commit_batch`, then explicitly await `worker.run_once(limit=50)` or own
the task running `worker.run(wait=...)`. `run_once` returns events visited, not
deliveries created or successful routes; repository scan limits remain `1..1000`.
The run loop scans every second by default; `notify()` accelerates a scan.
`stop()` finishes the current event without starting another, and context exit
stops and drains active routing before closing SQLite.

The six pure processors are `keyword_filter`, `json_field_filter`, `text_replace`,
`json_to_text`, `text_prefix`, and `json_compact`. Routing compiles each event's
historical snapshot, validates its bytes before cache lookup, and isolates nested
message data per route and Processor. A whole event's fan-out and `routed` state
commit atomically; unmatched or fully filtered events also become `routed`.
Terminal events can't add or overwrite deliveries. Typed routing failures retry
with bounded exponential backoff and jitter; the third failure by default
atomically marks the event `dead` and creates an open routing DLQ record.

## Delivery API

[Phase 4 决策与 loopback 示例](docs/decisions/phase-4-delivery.md#public-api-example)
给出临时 SQLite、合成事件和仅绑定 `127.0.0.1` 的完整装配流程。主执行者已运行该示例，
观察到 `inserted=1 routed=1 claimed=2 http_requests=2`；不读取真实凭证、不采集、不向真实平台发送。

Use `application.delivery.open_delivery(settings, *, config, secrets,
retry_policy=None, dispatch_settings=None, registry=None, clock=..., monotonic=...,
jitter=...)`. It yields `DeliverySession(repository, dispatcher)` and starts no
tasks. Defaults derive from `config.retry`, `config.workers` and `config.engine`.
Enabled Clients validate their current targets without network I/O before SQLite
is opened or created; Source credentials aren't required by this composition.
The generic Client policy requires `lease_seconds > timeout_seconds + 5`.

Explicitly await `dispatcher.run_once(limit=50)` or own its `run(wait=...)` task.
`run_once` returns claims obtained, not successes; it examines at most `limit`
candidates (`1..1000`) and drains its jobs. The run loop keeps periodic scans while
sends are active. `notify()` only accelerates scans; overlapping invocations raise
`ValueConstraintError`. Default admission is global 4, per Client 2 and per target 1,
with a 120-second lease, one-second scans and 30-second shutdown grace. Optional
burst-one rates are debited at `Client.send` entry, not on failed claims.

Each Apprise attempt calls one notifier's public synchronous `NotifyBase.notify`
in an application-owned bounded pool. Text is unchanged at the SDK boundary;
JSON becomes canonical UTF-8 plain text. SDK trimming, splitting and provider
limits still apply. An exactly empty rendered body is rejected permanently
without HTTP; other SDK `False` results are `unknown`. SDK retry is forced to 0
and socket timeouts override URL values; no remote message ID is invented.

The default six-attempt budget includes the first send. Each target retries
independently; a successful sibling isn't resent. Token CAS rejects stale results.
Timeout and lease recovery retain an `unknown` attempt even when the delivery
becomes `dead`. Manual requeue retains delivery ID and lifetime history, resets
only the cycle budget, and leaves an old requeued DLQ ID a permanent no-op.
Historical rules never fall back to current rules. Keep stable Client/target/plugin
bindings and destination references compatible; drain or migrate before changing
their meaning.

Context exit stops and drains dispatch before closing SQLite, Clients, runner and
SDK logging protection. Logical timeout records `unknown` / `send_timeout` only
after physical drain. Shutdown/external cancellation instead leaves `sending`
for lease recovery. Grace can trigger cancellation but can't kill a thread, so
physical drain may take longer. Delivery is at-least-once attempts, not exactly-once;
uncertain sends may duplicate. No hard-stop or strict-order guarantee is made.

## Tests And Checks

The tests use standard-library `unittest` classes and are also collected by Pytest.
Run the complete suite locally without installing tools:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
```

Once the declared development dependencies are available:

```bash
pytest
pytest tests/architecture
ruff check .
mypy
```

`pyproject.toml` configures Pytest's `src` import path, Ruff's Python 3.12 target,
and strict Mypy checks for both source and tests. CLI tests execute fresh Python
processes; architecture tests cover absolute and relative imports, aliases,
`from relay_engine import clients`, nested imports and type-only imports.

## Architecture

为防止各阶段实现互相耦合，业务层只通过 `domain` 与 `contracts` 交互；
`application` 负责唯一的运行时编排，`bootstrap.py` 与 `cli.py` 只负责装配和启动。

| Path | Responsibility / Allowed Project Dependencies |
| --- | --- |
| `src/relay_engine/domain/` | Pure values; own layer, stdlib, Pydantic; no I/O |
| `src/relay_engine/contracts/` | Public ports; own layer, domain, stdlib |
| `src/relay_engine/sources/` | Acquisition; own layer, domain, contracts, upstream SDKs |
| `src/relay_engine/processing/` | Pure computation; own layer, domain, contracts |
| `src/relay_engine/clients/` | Delivery adapters; own layer, domain, contracts, destination SDKs |
| `src/relay_engine/infrastructure/` | External drivers; own layer, domain, contracts |
| `src/relay_engine/application/` | Orchestration and dependency injection |
| `src/relay_engine/bootstrap.py` | Start the runtime on `asyncio` |
| `src/relay_engine/cli.py` | Parse CLI arguments and dispatch entrypoints |
| `tests/architecture/` | AST import policy and tests of the policy itself |

`sources`, `processing`, and `clients` cannot import each other or orchestration,
storage, or infrastructure implementations. `domain` and `contracts` cannot import
implementations. Processing cannot import network, DB, scheduling, or Apprise APIs.
The AST guard reports the importing module, line, and forbidden dependency.
Dynamic imports, service locators, and indirect I/O require code review; the guard
is not a sandbox. Empty package initializers must not re-export implementations.

SQLite 已作为 Durable Inbox 的持久化事实来源；内存信号不得替代持久化任务。
`RoutingSnapshot` 定义在 `domain/inbox.py`，配置解析与 Repository 共用该值对象。
快照按去敏路由投影生成 canonical SHA-256，持久化时验证内容与哈希，数据库 trigger
禁止 `UPDATE`。实际凭证值不进入快照；管理员仍须保证路由字面量不含密钥。

内置 Source 仍是 Schema-only 描述；路由与发送装配分别使用真实 Processor/Client 工厂，
`config check` 仍只检查 Schema。`CompiledRoutingConfig` 属于 `contracts`，
谓词、路由错误与重试策略属于 `domain`；既有配置与快照 wire models 仍属于 `infrastructure`。
`open_routing_inbox` 增加路由端口和 raw snapshot envelope 读取；原 `load_snapshot` 仍严格校验。
独立的 `open_delivery_inbox` 暴露 `DeliveryRepository`，不扩大旧端口或泄露 SQLite 连接。
Phase 4 无需迁移，既有 migration `0001` 不变。尚无 HTTP polling、WebSocket、scheduler、
retention、完整 Runtime、`status` / `db` / `queue` 命令、部署或 metrics server。
密钥、完整 webhook URL 和消息 payload 不得进入日志。SDK 日志防护覆盖已审计的实际
Apprise/transport emitters 与物理收尾，但不是任意插件的安全沙箱；仅安装可信代码。

## Dependency Resolution

All third-party repositories belong under `extra/`: the user clones them
from GitHub and manually installs dependencies from those local clones.
Agents must not clone repositories or install libraries, including via `pip install`.
`extra/` holds local upstream checkouts and is excluded from phase commits.
Report newly required phase dependencies; verify availability, versions, APIs
and compatibility after the user provisions them.

`pylock.toml` records the dependency resolution performed with `pip 26.2.2`
on Python 3.14/Linux. It is intentionally scoped to that interpreter and
platform; Python 3.12 and other platforms have not been verified.

Exact manifest requirements for the lock step:

```toml
[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
requires-python = ">=3.12"
dependencies = ["pydantic>=2,<3", "PyYAML>=6,<7", "aiosqlite>=0.22.1,<0.23", "apprise>=2.1.0,<2.1.1"]

[dependency-groups]
dev = ["pytest", "ruff", "mypy", "types-PyYAML"]
```

Phase 1 adds PyYAML for safe configuration loading and types-PyYAML for checks.
Phase 2 adds `aiosqlite>=0.22.1,<0.23`; the user has already provisioned 0.22.1,
which is recorded in the current lockfile. Phase 3 adds no dependencies and
doesn't change the manifest or lockfile.
Phase 4 adds only `apprise>=2.1.0,<2.1.1` to direct requirements. The user provided
`extra/apprise` and manually installed Apprise 2.1.0; source/tag and published wheel
hash metadata were verified, not installed-source/wheel byte parity.
The sole PEP 751 lock was refreshed by metadata resolution without installation:
the parent verified all 20 original package records, including hashes, unchanged,
10 new SDK-related records matching installed versions, and only root `.` editable.
Pre-existing lock/runtime differences for packaging and Pygments remain unchanged.
Tool and build-backend requirements remain unconstrained in the manifest; resolved
versions are recorded in `pylock.toml`. `argparse` replaces optional Typer.
Phase 5 owns HTTPX and `APScheduler>=3.11,<4`; Phase 6 owns websockets.
Add those dependencies only in their implementation phases after verification,
with a corresponding lock refresh.

Phase 3 的最终 gate 已批准，该结果不批准 Phase 4。主执行者亲自完成的 Phase 4 最终
根目录检查、源码与完整 wheel loopback QA、真实 PTY 和原样 ADR 示例均已通过，归属见
[验证记录](docs/decisions/phase-4-delivery.md#verification-status)。Phase 4 自身的最终独立
gate 已返回 APPROVE / HIGH，无 blockers，绑定 116-path frozen review tree
`e472c0308fb201e55c3d7c5c5f69f45e7df1e81a`。首次结果无法恢复，仅为历史 INCONCLUSIVE；
一次串行重试取得实际结论，不是 panel。39-prefix CP + Focus 已全部通过并由主执行者审计。
三份 verdict 文档每次交付均须在 commit 前刷新并通过 C37-C39 CP + Focus，
并重建、验证包含最终 README 的 wheel 及其 metadata；实际结果须在外部 checkpoint ledger
中绑定对应 tree/artifact，不得从旧 QA 或 APPROVE 推定新字节已 PASS。
验证仅限 Python 3.14.7/Linux；Python 3.12、其他平台及真实 Telegram/Feishu providers
均未验证。本地 QA 与独立 gate 不等于使用者验收、后续阶段或生产批准。
