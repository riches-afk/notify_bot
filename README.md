# relay-engine

Python >=3.12 的消息转发引擎，架构基线为单进程 `asyncio` + SQLite。
当前代码已实现至 Phase 3：在 SQLite Durable Inbox 上增加纯路由、六个 Processor、
历史快照编译、原子 fan-out、路由重试和路由 DLQ 记录，均通过显式 Python API 使用。
尚无实际采集或发送，CLI `run` 仍为空；手工 API QA、构建和最终 Phase 3 gate review 均通过。
实施依据为 `python_message_relay_engine_design.md`，按 Phase 0-8 顺序推进，不以占位行为冒充已实现能力。

## Current Commands

With the declared dependencies already provisioned, run from the repository root
without installing or resolving anything:

```bash
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine config check --help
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
`run` starts an empty `asyncio` runtime and immediately exits with status 0;
it still doesn't consume configuration or open SQLite in Phase 3. Storage and
routing are available through explicit Python APIs, not a production Runtime or
database CLI.

After the project has been installed in the verified development environment,
the console script exposes the same entrypoint:

```bash
relayctl --help
relayctl config check -c configs/relay.example.yaml
relayctl run
```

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
创建 `pending` deliveries 与路由 DLQ 记录不代表已具备发送、租约或 DLQ 操作命令。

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

内置 Source/Client 仍是 Schema-only 描述；路由装配使用真实 Processor 工厂，
`config check` 仍只检查 Schema。`CompiledRoutingConfig` 属于 `contracts`，
谓词、路由错误与重试策略属于 `domain`；既有配置与快照 wire models 仍属于 `infrastructure`。
`open_routing_inbox` 增加路由端口和 raw snapshot envelope 读取；原 `load_snapshot` 仍严格校验。
已实现路由与持久化 fan-out，但未实现实际发送、delivery leases、DLQ CLI、requeue、
HTTP polling、WebSocket、scheduler、retention 或生产 Runtime 接线。
密钥、完整 webhook URL 和消息 payload 不得进入日志。插件导入不是安全沙箱，必须仅安装可信代码。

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
dependencies = ["pydantic>=2,<3", "PyYAML>=6,<7", "aiosqlite>=0.22.1,<0.23"]

[dependency-groups]
dev = ["pytest", "ruff", "mypy", "types-PyYAML"]
```

Phase 1 adds PyYAML for safe configuration loading and types-PyYAML for checks.
Phase 2 adds `aiosqlite>=0.22.1,<0.23`; the user has already provisioned 0.22.1,
which is recorded in the current lockfile. Phase 3 adds no dependencies and
doesn't change the manifest or lockfile.
Tool and build-backend requirements remain unconstrained in the manifest; resolved
versions are recorded in `pylock.toml`. `argparse` replaces the optional Typer
dependency. Phase 4's Apprise adapter and dependency are absent; the user must
provide its local clone and manually install it before compatibility checks.
Phase 5 owns HTTPX and `APScheduler>=3.11,<4`; Phase 6 owns websockets.
Add those dependencies only in their implementation phases after verification,
with a corresponding lock refresh.

The lock step resolved the current requirements and their transitive
dependencies without installing them. The project and development tools were
already manually provisioned for local checks. The parent executor reports
Phase 3 automated checks passing on Python 3.14.7/Linux; see the attributed
[verification evidence](docs/decisions/phase-3-routing.md#evidence).
Parent-run manual API QA and wheel verification passed; the final Phase 3 gate
review returned `APPROVE`. Python 3.12
and other platforms haven't been run; local checks don't approve later phases
or production deployment.
