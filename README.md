# relay-engine

Python >=3.12 的消息转发引擎，架构基线为单进程 `asyncio` + SQLite。
当前仅实现 Phase 0 工程骨架，不提供采集、路由、发送或持久化业务。
实施依据为 `python_message_relay_engine_design.md`，不以占位行为冒充已实现能力。

## Current Commands

No installation is needed to exercise the scaffold from the repository root:

```bash
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine config check --help
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.yaml
PYTHONPATH=src python3 -m relay_engine run
```

`config check -c PATH` / `config check --config PATH` exits with status 1 and
an explicit not-implemented error. It does not open the file, validate YAML,
resolve secrets, discover plugins, perform network I/O, or write a database.
The example path is only a CLI argument; no example config exists yet.
Missing required arguments and unknown commands exit with status 2.
`run` starts an empty `asyncio` runtime and immediately exits with status 0;
it does not accept or consume configuration in Phase 0.

After the project has been installed in the verified development environment,
the console script exposes the same entrypoint:

```bash
relayctl --help
relayctl config check -c configs/relay.yaml
relayctl run
```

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

SQLite 将在后续阶段成为持久化事实来源；内存信号不得替代持久化任务。
配置、公共模型、插件发现、Repository、路由器、Sources、Clients、数据库迁移与
部署文件均不属于当前实现。密钥、完整 webhook URL 和消息 payload 不得进入日志。

## Dependency Resolution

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
dependencies = ["pydantic>=2,<3"]

[dependency-groups]
dev = ["pytest", "ruff", "mypy"]
```

Only the design's bounded core dependency is declared in Phase 0. Tool and
build-backend requirements remain unconstrained in the manifest; resolved
versions are recorded in `pylock.toml`. `argparse` replaces the optional Typer
dependency. Add PyYAML, httpx, websockets, aiosqlite, `APScheduler>=3.11,<4`,
and Apprise with their owning implementation phases after compatibility
verification and a corresponding lock refresh.

The lock step resolved the current requirements and their transitive
dependencies without installing them. The project and development tools were
already manually provisioned for local checks. Local scaffold checks were run
on Python 3.14.7; Python 3.12 has not been run.
