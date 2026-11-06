# relay-engine

Python >=3.12 的消息转发引擎，架构基线为单进程 `asyncio` + SQLite。
当前完成至 Phase 2：工程骨架、公共契约、插件 Schema/发现、配置检查，以及 SQLite Durable Inbox。
已支持事务入站、去重、checkpoint、到期事件扫描、路由快照持久化和在线备份；尚无实际采集、路由或发送。
实施依据为 `python_message_relay_engine_design.md`，不以占位行为冒充已实现能力。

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
factories, read secret values into snapshots, perform network I/O or write a
database. Missing required arguments and unknown commands exit with status 2.
The example requires the four environment variable names listed in `.env.example`
to exist; their contents are never included in the snapshot or command output.
`run` starts an empty `asyncio` runtime and immediately exits with status 0;
it still doesn't consume configuration or open SQLite in Phase 2. Storage is
available through the Python API, not through a running relay or database CLI.

After the project has been installed in the verified development environment,
the console script exposes the same entrypoint:

```bash
relayctl --help
relayctl config check -c configs/relay.example.yaml
relayctl run
```

## Durable Inbox API

Phase 2 的持久化能力通过显式 API 提供，尚未接入 Runtime，也未建立生产数据库。
完整可运行示例见 [Phase 2 存储决策](docs/decisions/phase-2-durable-inbox.md#public-api-example)，
使用临时数据库验证重复提交、重开恢复和备份恢复，不访问网络或读取密钥。

Use `async with open_inbox(SqliteSettings(Path(...))) as repo`, persist
`parsed.snapshot`, then pass a `BatchCommit[DedupPolicy]` with `ExternalIdDedup()`
to `commit_batch`. The additive `DurableInboxRepository` port also exposes
`get_checkpoint`, `list_due_events(now_ms, limit)` with `1 <= limit <= 1000`,
`load_snapshot`, and `backup(destination: Path)`. No SQLite connection crosses
the public port. The original `InboxRepository` retains future Phase 3 routing
ports; this adapter doesn't implement them.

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

内置 Source/Processor/Client 仍是 Schema-only 描述。初始 migration 包含后续阶段所需
表结构，不代表已有 router、fan-out、delivery、DLQ CLI、polling、scheduler 或 retention。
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
which is recorded in the current lockfile.
Tool and build-backend requirements remain unconstrained in the manifest; resolved
versions are recorded in `pylock.toml`. `argparse` replaces the optional Typer
dependency. Add `httpx`, `websockets`, `APScheduler>=3.11,<4`,
and Apprise with their owning implementation phases after compatibility
verification and a corresponding lock refresh.

The lock step resolved the current requirements and their transitive
dependencies without installing them. The project and development tools were
already manually provisioned for local checks. Phase 2 verification is limited
to the current Python 3.14/Linux environment; see the attributed verification
record in the Phase 2 decision. Python 3.12 has not been run, and passing local
checks doesn't approve future phases or a production rollout.
