# Phase 3 Pure Routing And Durable Fan-out

## Status

Status: **implemented; parent manual QA and wheel verification passed; final gate APPROVE**.

Phase 3 代码、手工 API QA、构建与最终 gate review 已完成，不表示后续阶段或生产部署批准。
依据为 `python_message_relay_engine_design.md` 的 Sections 1, 2.3, 4.4, 4.6,
4.7, 5, 7, 8.3, 10 及 Phase 3，并延续
[Phase 2 存储契约](phase-2-durable-inbox.md)。下列自动检查、示例、手工 API QA
和构建均由主执行者独立执行；文档编写子任务不冒领这些验证结果。

## Ownership And Public APIs

为保持解耦，由 `application` 编译历史快照并编排，`processing` 只计算意图，
Repository 独占事务与持久化职责。不以当前配置替换旧事件绑定的规则。

| Owner | Implemented Contract |
| --- | --- |
| `contracts.routing` | Owns `CompiledRoutingConfig` and `CompiledRoute`; import from their defining module, not a package initializer. |
| `application.routing` | `open_routing(settings, *, retry_policy=..., registry=None, clock=..., jitter=...)` yields `RoutingSession(repository, worker)` from an async context manager. |
| `application` | `RoutingCompiler.compile(snapshot) -> CompiledRoutingConfig` validates and compiles the immutable historical snapshot, resolving trusted Processor factories through injected ports. |
| `application` | `RoutingWorker.run_once(limit=50) -> int` scans due events, compiles each bound snapshot, calls the router, then records completion or a typed routing failure. It counts visited events, not successes or deliveries. |
| `processing` | `PureRouter.route(message, routing_config)` returns `tuple[DeliveryIntent, ...]`; async Processor methods return only `Content` or `None`. |
| `infrastructure.sqlite_routing` | Additive `open_routing_inbox(settings, *, retry_policy, clock=..., jitter=...)` is an async context manager yielding `InboxRepository[DedupPolicy]`. |
| `contracts.repository.InboxRepository` | Retains `complete_routing(event_id, intents)` and refines the previously unimplemented failure port to `fail_routing(event_id, failure: RoutingFailure)`, not `SendErrorCategory`. Adds `read_snapshot_for_routing(config_hash)`. |

`open_routing` starts no tasks. The caller explicitly awaits `worker.run_once()`
or owns the task running `worker.run(wait=...)`. Scans and retries share the
injected clock; retry defaults come from `RoutingRetryPolicy()`, not CLI wiring.
Routing concurrency remains one, with repository scan limits of `1..1000`.
`run` scans every second by default; `notify()` accelerates the next scan.
An injected `wait(wake: asyncio.Event)` callback must return when stop sets `wake`.
`stop()` finishes the current event without starting another. Context exit stops
and drains active routing before closing SQLite.

The default registry is `application.processor_registry.processor_registry()`:
it supplies six executable Processor factories and discovers trusted local Entry
Points. A caller may inject a registry, including `processor_registry(discover=False)`
for built-ins only. The schema-only registry isn't an executable Processor registry.

`processing` may depend only on its own layer, `domain`, `contracts`, and pure
computation. It must not import sources, clients, application, infrastructure,
network, database, scheduling, or Apprise APIs. It must not perform indirect I/O
through plugins, service locators, global Runtime access, or SQLite paths.
Source and Client factories are not needed for routing.

## Snapshot And Schema Compatibility

历史快照仍是事件规则的依据，新增宽松读取端口仅用于区分路由数据错误与真实存储故障，
不能削弱 Phase 2 的严格读取或不可变约束。

- Preserve `open_inbox` and `DurableInboxRepository` behavior. Strict
  `load_snapshot(config_hash)` still validates the stored payload and canonical
  hash; invalid stored snapshots still raise `StorageError("corrupt")`.
- `read_snapshot_for_routing` returns a raw `RoutingSnapshot` envelope, or `None`
  when absent, without pre-validating its rules JSON. The worker classifies a
  missing snapshot as `RoutingError("snapshot_missing")`. The compiler validates
  stored JSON, canonical hash, schema, and references before cache lookup;
  recognized failures become `RoutingError("snapshot_incompatible")`.
  Missing or incompatible plugins also produce typed routing failures; never
  substitute current rules, including when the hash already has a cached result.
- Carry each target's current accepted content kinds in the internal compiled
  value. After its pipeline, compare the actual output kind with every target
  before creating intents. A mismatch raises `RoutingError("plugin_incompatible")`,
  including unrestricted routes without Processors; all intents for that event
  are discarded. This adds no field to the historical snapshot wire format.
- Real SQLite corruption, busy, and I/O failures propagate as `StorageError`.
  Do not translate storage failures into routing failures or consume a routing
  failure allowance for them. Persisted event decoding keeps its storage error
  boundary; the new snapshot reader is not a general corruption fallback.
  Cancellation and unexpected plugin bugs also propagate without charging an
  attempt; the worker catches only `RoutingError` for routing failure accounting.
- Only the six Processor option models moved to `domain.processor_options`:
  `KeywordOptions`, `JsonFieldOptions`, `ReplaceOptions`, `JsonToTextOptions`,
  `PrefixOptions`, and `CompactOptions`. `infrastructure.plugin_schemas` retains
  explicit same-name aliases. Existing configuration and snapshot wire models
  remain defined in `infrastructure.config_schema` and
  `infrastructure.routing_snapshot`; they weren't moved or replaced with aliases.
  Predicates, routing errors, and retry policy belong to `domain`; the executable
  compiled configuration belongs to `contracts`. No package initializer re-exports.
- Keep `case_sensitive=True`, `exclude=False`, and `missing_field="reject"`.
  Omit an unset `value`, preserve an explicitly supplied `value: null`, and omit
  `values` when it is `None`; do not change historical snapshot serialization.
- Snapshots remain secret-free and canonical-hash-validated, with immutable
  storage protected by the existing trigger. Destinations retain indirect
  references such as `url_env`, never resolved credential values.

Wire defaults, field presence, serialization, and canonical hashes are unchanged.
`tests/unit/phase2_snapshot_fixture.py` retains bytes captured before executable
routing, with hash `f012c703cb89d0dd89d9d20c8d1ee6578accbf265d6771bfb502ed9e43fc5bcf`.

现有历史快照未记录插件发行包版本，因此重放依赖兼容且可信的本地插件实现，
不能声称快照固定了插件二进制或隔离了插件副作用。静态 import 检查之外仍需代码审查。
管理员仍须避免在路由字面量中放入密钥。

## Pure Routing Semantics

以下语义已确认，不能把关键词匹配改为 ALL，或把缺字段降级为普通过滤。
模型的 `frozen` 只是浅冻结，隔离必须覆盖嵌套容器。

- Evaluate routes independently in configured order:
  `source match -> when -> route processors -> one intent per target`.
  Repeated targets in different routes remain separate intents; do not merge
  across routes. A Processor returning `None` filters that route only.
- Give each route and each Processor an owned temporary message, including
  independent nested JSON and attributes. Only Processor-returned content flows
  to the next stage. Never change persisted content or message identity, and
  never let in-place container mutation leak to another Processor or route.
- `keyword_filter` uses ANY substring matching over configured keywords.
  Respect `case_sensitive`; `exclude=True` inverts the combined match result.
- JSON field paths traverse object keys using the existing dotted-key grammar,
  not expressions or array indices. `exists` is true for a present JSON `null`
  and false for a missing key. `equals` and `in` use structural JSON equality:
  booleans are distinct from numbers, including inside nested arrays or objects.
- `json_to_text` accepts only simple top-level `{field}` placeholders. Insert
  string values verbatim; serialize every other JSON value canonically with
  `sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=False`, and
  `allow_nan=False`. With `missing_field="reject"`, a missing field raises
  `RoutingError`, not `None`. No expressions, attribute access, indexing,
  format specifications, or conversions are allowed.
- The remaining built-ins are `json_field_filter`, `text_replace`, `text_prefix`,
  and `json_compact`. Transformations remain deterministic and pure; compact
  JSON uses the same canonical serialization. No current time, randomness, or
  external state may affect intent computation.

## Whole-event Commit And Routing Failure

一个事件的全部路由结果是一项原子决定。不能先保存成功 route，再为失败 route 重试；
退避策略与发送错误分类分离，持久化时间由 Repository 决定。

- Compute the complete intent tuple before `complete_routing`. In one serialized
  `BEGIN IMMEDIATE` transaction, verify that the event is still `pending`, insert
  its whole fan-out, and mark it `routed`. Any write failure rolls back both.
  Zero intents, whether unmatched or filtered, still mark the event `routed`.
- Enforce `UNIQUE(event_id, route_id, target_id)`. Completion of an already
  `routed` or `dead` event must not add or overwrite any delivery, even if the
  supplied intent tuple differs. Check terminal state before inserting.
- A `RoutingError` from a Processor or compilation creates no partial deliveries. The worker
  passes a typed `RoutingFailure` to `fail_routing`; persist only a safe fixed
  failure code and summary, never raw exception text, payloads, SQL, paths, or
  secrets. Cancellation is not a routing failure.
- The seven persisted codes are `processor_input_kind`, `template_missing_field`,
  `processor_failed`, `plugin_missing`, `plugin_incompatible`, `snapshot_missing`,
  and `snapshot_incompatible`; summaries come from fixed safe text.
- Immutable `RoutingRetryPolicy` owns the failure limit and delay bounds.
  Defaults are three failures, base 2 seconds, cap 3600 seconds, with jitter in
  `[0.8, 1.2]`. `route_attempts` counts failures, not scans or claims.
- For failure number `n >= 1`, use
  `delay_ms = floor(1000 * min(cap, base * 2**(n - 1)) * jitter)`.
  The cap applies before jitter, not after it.
  The repository selects the schedule using injected `clock` and `jitter`, then
  atomically persists the failure count, safe error fields, and next-attempt
  Unix milliseconds. On the third failure by default, atomically mark the event
  `dead` and create its open routing DLQ record instead of scheduling a retry.
- Preserve Phase 2 same-connection serialization, PRAGMAs, migration history,
  and cancellation cleanup. Cancellation after queued `COMMIT` may mean success;
  recovery reads persisted state rather than assuming rollback.

## Scope And Dependencies

Phase 3 仅覆盖纯路由、转换、持久化 fan-out、路由重试及路由死信记录。
`pending` deliveries 是待后续阶段发送的记录，不是实际发送能力。尚无 Source/Client 执行、
delivery leases 或发送尝试、DLQ CLI、人工 requeue、HTTP polling、WebSocket、
scheduler、retention 或生产 Runtime/CLI 接线，也不宣称端到端 exactly-once。
`run` 继续为空 Runtime，不读取配置或打开数据库；`config check` 继续只读，
不调用工厂、不解析密钥值、不写 SQLite、不访问网络。

本阶段不新增第三方依赖，不改 manifest 或 lockfile。后续依赖仍由用户从 `extra/`
下的本地仓库提供并手动安装。Phase 4 的 Apprise adapter 与依赖尚不存在，须待用户提供
后再核验 API 与兼容性；Phase 5 使用 HTTPX 与 `APScheduler>=3.11,<4`，
Phase 6 使用 websockets。仍按 Phase 0-8 顺序实施，不得提前引入或声称已核验。

## Public API Example

示例使用临时 SQLite 和合成事件，不依赖测试 fixture，也不运行 Source/Client。
配置中的 `market_notices` 匹配 `type: alert`，经 `json_to_text` 后为两个 target
原子保存 `pending` deliveries。占位环境映射只满足名称校验，不解析真实凭证或访问网络。

Run from the repository root with the declared dependencies already provisioned.
The temporary directory must support local SQLite WAL locking. A fixed clock
makes due scans reproducible; the directory and database are deleted on exit.

```bash
PYTHONPATH=src python3 - <<'PY'
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from relay_engine.application.processor_registry import processor_registry
from relay_engine.application.routing import open_routing
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonContent, SourceBatch, SourceEvent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.sqlite_connection import SqliteSettings


async def main() -> None:
    registry = processor_registry(discover=False)
    environment = dict.fromkeys((
        "MARKET_API_AUTH", "STREAM_AUTH",
        "TELEGRAM_APPRISE_URL", "FEISHU_APPRISE_URL",
    ), "placeholder")
    parsed = parse_configuration(
        Path("configs/relay.example.yaml").read_text(encoding="utf-8"),
        registry, environment,
    )
    event = SourceEvent(
        external_id="demo-market-1",
        content=JsonContent(value={
            "type": "alert", "title": "AAPL price 280",
            "symbol": "AAPL", "price": 280,
        }),
    )
    commit: BatchCommit[DedupPolicy] = BatchCommit(
        source_id="market_http", batch=SourceBatch(events=(event,)),
        config_hash=parsed.snapshot.config_hash, dedup_policy=ExternalIdDedup(),
    )
    now_ms = 1_800_000_000_123
    with TemporaryDirectory() as directory:
        async with open_routing(
            SqliteSettings(Path(directory) / "inbox.db"),
            registry=registry, clock=lambda: now_ms,
        ) as session:
            repo = session.repository
            await repo.persist_snapshot(parsed.snapshot)
            inserted = await repo.commit_batch(commit)
            visited = await session.worker.run_once()
            due = len(await repo.list_due_events(now_ms, limit=50))
            replayed = await repo.commit_batch(commit)
            revisited = await session.worker.run_once()
            assert (inserted, visited, due, replayed, revisited) == (1, 1, 0, 0, 0)
    print(f"inserted={inserted}; visited={visited}; due={due}; "
          f"replayed={replayed}; revisited={revisited}")


asyncio.run(main())
PY
```

Expected output: `inserted=1; visited=1; due=0; replayed=0; revisited=0`.
Only counts are printed. `visited` isn't a delivery count. The assertions check
insertion, removal from the due scan, and replay suppression, not delivery-row
counts; the public repository has no delivery-list port. The parent independently
verified persisted two-target fan-out through a separate temporary-database driver.
The parent executed this example and observed the exact expected output above.

## Evidence

以下结果由主执行者独立执行并核验，针对当前 Phase 3 代码，环境为 Python 3.14.7/Linux。
未安装、解析或克隆任何依赖；未访问生产数据库或调用真实通知服务。

| Parent-executed Check | Result |
| --- | --- |
| `pytest -q` | 303 passed, 525 subtests passed, 22.64 s |
| `unittest` full discovery | 303 tests, OK, approximately 22 s |
| `pytest tests/architecture` | 18 passed, 178 subtests passed |
| `ruff check .` | Clean |
| `mypy` | 116 files checked, no errors |
| Changed Python source/test LSP diagnostics | Clean; Markdown has no configured LSP |
| Public API example above | Exact expected counts observed, exit 0 |
| Public API manual driver, source tree | Historic replay, atomic rollback, periodic recovery, retry/DLQ, reopen and online backup passed |
| Wheel build and direct wheel API execution | Passed; migration resource and routing modules work from the wheel |
| Client capability RED/GREEN and real API QA | Unsupported and mixed-target JSON now yield zero deliveries and one routing failure; supported JSON/text pass |
| CLI in a real PTY | help/run/config check exit 0; missing `-c` exits 2; example hash unchanged |

Reproduce automated checks from the repository root without installing anything:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
pytest -q
pytest tests/architecture
ruff check .
mypy
```

Additional parent-run commands and local artifacts:

```bash
PYTHONPATH=src:. python3 /tmp/opencode/phase3_manual_qa.py
PYTHONPATH=src python3 /tmp/opencode/phase3_b1_manual_qa.py
python3 -c 'from setuptools.build_meta import build_wheel; print(build_wheel("/tmp/opencode/relay-phase3-final-build-20261107"))'
```

The manual driver verified seven events, eight `pending` deliveries, one open
routing DLQ, unchanged checkpoint data, no duplicate fan-out, and no actual sending.
It injected a real second-target SQLite abort and observed no partial deliveries
or charged routing failure, then safely replayed. A real one-second timeout, with
no notification, recovered newly persisted work. Both the live inbox and its
Online Backup recovered a pending event after reopening.

Both drivers passed with `relay_engine` imported directly from
`/tmp/opencode/relay-phase3-final-build-20261107/relay_engine-0.1.0-py3-none-any.whl`.
The existing setuptools backend was invoked without dependency resolution or
installation. Local QA script and command observations are recorded in
`/tmp/opencode/relay_phase3_gate_qa_20261107.md`; these executor artifacts aren't
part of the distribution. The portable public example remains above.

首次门禁发现 B1：无条件、无 Processor 的 passthrough 未检查实际输出与当前 Client
能力，错误生成投递。新增 Worker 测试在修复前为 2 failed / 2 passed；不兼容单目标、
混合目标分别错误保存 1、2 条记录。最小类型与纯路由修复后，4 项 Worker 回归通过，
额外 2 项纯 Router 测试验证比较的是 pipeline 输出而非输入。主执行者的源码和新
wheel API 实测均确认拒绝场景为 `pending`, attempts `1`, zero deliveries,
`plugin_incompatible`，支持的 JSON/text 仍正常完成。

**Final gate:** the fresh reviewer returned `APPROVE` with HIGH confidence after
independently rerunning 303 tests / 525 subtests, full unittest discovery,
architecture checks, uncached Ruff/Mypy, both source drivers, and both final
wheel drivers. No blocking issues remain. Review session:
`ses_e4b91efedffeb8BEuFjIl1sv9B`. The first B1 rejection and failing-before-fix
observations remain above rather than being replaced by a success-only history.

实现状态与使用者验收状态分开记录。本次通过的是 Phase 3 的本地验证与技术 gate；
验证不覆盖 Python 3.12 或其他平台，也不构成后续阶段 gate 或生产部署批准。
