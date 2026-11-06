# Phase 2 SQLite Durable Inbox

## Status

Phase 2 实现已完成。本记录说明实际存储契约，不代表完整消息引擎或生产部署已获验收。
设计依据为 `python_message_relay_engine_design.md` 的 Phase 2 及入站、SQLite 章节；
以下 API 以当前代码为准，不照搬设计中的接口示意。

本阶段没有实际 polling、router、fan-out、delivery、DLQ CLI、retention、scheduler
或生产数据库接入。`run` 仍启动空 Runtime 后退出，不读取配置或打开数据库。
`config check` 保持只读：验证配置、引用和所需环境变量名，不创建插件实例、不读取
密钥值、不写 SQLite、不访问网络。可信 Entry Point 导入边界见
[Phase 1 决策](phase-1-configuration.md)。

## Typed Ports And Ownership

为避免存储实现冒充后续路由能力，新增窄接口，保留原有未来端口。

- `contracts/repository.py` adds `DurableInboxRepository[DedupPolicy]` with
  `get_checkpoint(source_id)`, `commit_batch(commit)`,
  `list_due_events(now_ms, limit)`, `persist_snapshot(snapshot)`,
  `load_snapshot(config_hash)`, and `backup(destination: Path)`.
- The original `InboxRepository[DedupPolicy]` extends this port and retains
  `complete_routing(event_id, intents)` and `fail_routing(event_id, category)`.
  These future Phase 3 methods have no SQLite adapter implementation yet.
- `domain/repository.py` owns `BatchCommit[DedupPolicy]`, containing `source_id`,
  `batch: SourceBatch`, `config_hash`, and an explicit dedup policy.
  The concrete `DedupPolicy` is `ExternalIdDedup | ContentWindowDedup`, defined in
  `domain/inbox.py`; no untyped policy object or implicit fallback is used.
- `RoutingSnapshot(config_hash, rules_json)` moved to `domain/inbox.py`.
  Configuration parsing and repository contracts depend on this shared value,
  not on each other's implementation. Domain and contracts remain I/O-free.
- Compose with `async with open_inbox(SqliteSettings(Path(...))) as repo` from
  `relay_engine.infrastructure.sqlite_inbox`. It yields only
  `DurableInboxRepository[DedupPolicy]`, with no public connection or SQL API.
  Runtime composition and dependency injection remain application responsibilities.

## Connection And Transactions

单连接的异步队列不能代替事务隔离；所有同连接读写共用一把锁，避免看到半批数据或
让不同调用的事务交错。SQLite 是已提交入站数据的事实来源，不依赖内存唤醒保证存在。

- Every connection enables `foreign_keys=ON`, `busy_timeout` (default 5000 ms),
  `journal_mode=WAL`, and `synchronous=FULL`. Failure to enter WAL mode is a
  `StorageError("schema")`. `SqliteSettings` accepts positive busy timeouts and
  lower event/batch limits, bounded by 256 KiB per serialized event and 100 events.
- Migration `0001` is packaged at
  `src/relay_engine/infrastructure/migrations/0001_initial.sql` and applied in a
  `BEGIN IMMEDIATE` transaction. `schema_migrations` records version `1` and its
  original application time. Reopening version `1` preserves existing data;
  unknown version histories fail with category `schema`. No reset, `DROP/CREATE`
  repair, or silent reinterpretation of future versions occurs.
- The initial schema includes `deliveries`, `delivery_attempts`, and
  `dead_letters` for later phases. Tables alone don't implement those behaviors.
- `commit_batch` revalidates the batch, serialized sizes, source/hash shape, and
  dedup keys before `BEGIN IMMEDIATE`. All event inserts and the optional
  checkpoint upsert share one transaction. Missing referenced snapshots fail the
  foreign key check; call `persist_snapshot(parsed.snapshot)` before ingestion.
- Only `ON CONFLICT(source_id, dedup_key) DO NOTHING` suppresses duplicates.
  Other constraint failures abort the transaction. The return value is the number
  of newly inserted events, not the batch length. Duplicate-only batches can
  still advance their checkpoint; duplicates never overwrite the original event
  or bind it to a different routing snapshot.
- Transaction failure rolls back event and checkpoint writes together. Reads,
  transactions, and backup share the session lock, so repository reads wait for
  in-flight writes rather than exposing partial batches.

## Dedup And Checkpoints

稳定上游 ID 是推荐路径；内容窗口只提供有损的弱去重，不能把它称为强幂等。

`ExternalIdDedup()` computes `unicodedata.normalize("NFC", external_id).strip()`.
An absent or blank normalized ID rejects the whole batch before SQL. Case is
preserved, so `A` and `a` remain distinct. Uniqueness is
`UNIQUE(source_id, dedup_key)`: the same ID in another source is independent, and
changing `source_id` creates a new namespace. Replay suppression depends on
retaining the unique row; no retention worker or dedup tombstone store exists yet.

`ContentWindowDedup(window_seconds=N)` requires `N > 0`. It serializes only
`event.content.model_dump(mode="json")`, including the content discriminator, with
`sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=False`, and
`allow_nan=False`. SHA-256 is computed over the UTF-8 bytes. IDs, attributes, and
upstream occurrence times aren't hashed. Each batch uses its receipt-time Unix
milliseconds to form `content:{now_ms // (N * 1000)}:{digest}`. These are fixed
receipt-time buckets, not sliding windows or upstream event-time buckets.

同桶内两个真实相同事件会合并；跨桶重传会生成第二条记录。更换 metadata 也不能区分
同桶内的相同 content。跨桶重放不能承诺幂等，即使原始事件和 checkpoint 完全相同。

| `SourceBatch` Fields | Persisted Effect |
| --- | --- |
| `has_checkpoint=False`, `checkpoint=None` | Leave existing checkpoint unchanged |
| `has_checkpoint=True`, `checkpoint=None` | Upsert JSON `null`, not an absent row |
| `has_checkpoint=True`, non-null `checkpoint` | Upsert canonical JSON with the events |
| Empty `events`, `has_checkpoint=False` | Return `0` without opening a write transaction |
| Empty or duplicate-only `events`, `has_checkpoint=True` | Commit the checkpoint update |

`get_checkpoint(source_id)` returns decoded JSON. Both an absent row and a stored
JSON `null` read as Python `None`; the port doesn't expose an existence flag.
`has_checkpoint=False` with a non-null value is invalid at the model boundary.
Persisted event times use UTC Unix milliseconds; receipt time is supplied by the
inbox clock, not by the source event.

`list_due_events(now_ms, limit)` requires `1 <= limit <= 1000` and returns a tuple
of `InboundMessage`. It selects only `status='pending'` rows whose
`route_next_attempt_at_ms <= now_ms`, ordered by next-attempt time, receipt time,
and local event ID. Scanning neither claims nor completes work, increments no
attempts, and can return the same pending rows on the next scan.

## Cancellation And Safe Errors

取消意味着调用方停止等待，不一定意味着 SQLite 没有完成操作。恢复时必须以持久化
状态为准，不能把 `CancelledError` 当作“本批未提交”的证据。

- When a transaction hasn't been acknowledged as committed, cleanup queues
  rollback and drains it before releasing the session lock. Shielded cleanup
  keeps waiting through repeated task cancellation, then propagates cancellation.
  A cancelled queued `BEGIN` or insert cannot leak an unfinished transaction into
  the next repository call. Connection open/close and backup also drain queued
  operations through cancellation.
- If cancellation arrives after `COMMIT` was queued, SQLite may already have
  committed the whole batch and checkpoint. A subsequent rollback cannot undo
  that commit. Reopen if needed, read the persisted checkpoint, and replay with
  stable `source_id` and external IDs so `ExternalIdDedup()` suppresses repeats.
  This recovery argument doesn't make cross-bucket `ContentWindowDedup` replay
  idempotent.
- Operational SQLite/filesystem failures expose `StorageError.category` and a
  generic message, not SQL, database paths, credentials, or payloads. Categories
  are `busy`, `full`, `io`, `corrupt`, `integrity`, `schema`,
  `snapshot_conflict`, `closed`, and `database`. Corrupt persisted JSON is reported
  as `corrupt`; caller value validation uses `ValueConstraintError` separately.
- `ValueConstraintError` intentionally isn't frozen. Python `contextlib` assigns
  `__traceback__` when an exception crosses a generator-based context manager.
  Freezing this exception would mask the original validation error during cleanup;
  it isn't a reason to unfreeze domain value objects.

## Immutable Routing Snapshots

为避免重启或配置修改导致旧消息静默换规则，事件持有入站时的 `route_config_hash`，
历史快照必须保留。`RoutingSnapshot` 的值对象归属不等于提前实现路由器。

`persist_snapshot` validates `RoutingSnapshotPayload`, normalizes its JSON with
the same canonical serialization options listed above, and verifies the SHA-256
hash before writing. Identical persistence is idempotent and preserves creation
time. An existing hash with different stored rules raises `snapshot_conflict`,
not an overwrite. The `routing_snapshots_immutable` trigger rejects every
`UPDATE` to `routing_snapshots`.

`load_snapshot(config_hash)` returns the validated `RoutingSnapshot`, or `None`
when missing. Invalid stored payloads or hash mismatches raise `StorageError`
with category `corrupt`. Existing events retain their original hash when a new
snapshot is persisted.

快照只保存去敏路由投影：source/client 身份、target 的 `url_env` 名称及有序路由、
条件和 processor 配置。它排除采集 URL、headers、subscription、去重及传输配置，
不读取或保存环境变量的实际值。管理员仍须保证路由字面量不含密钥；Schema 校验和
canonical hash 不是任意字符串的秘密扫描器。数据库与备份包含消息内容，需限制访问权限。

## Backup And Storage Volume

持久化依赖可靠的本地持久卷及正确的 WAL 锁语义，不能把不支持这些语义的网络共享
目录当作等价存储。数据库、`-wal`、`-shm` 的生命周期应交给 SQLite 管理。

Call `await repo.backup(destination)` with a `Path`, an existing destination parent
directory, and a separate file path. It uses the SQLite Online Backup API while
holding the source session lock, so committed WAL data is included. Resolved
paths and existing same-file aliases of the live database are rejected as
destinations. Reopen the backup with `open_inbox(SqliteSettings(destination))`
to inspect recovered events, checkpoints, and snapshots.

服务运行期间只复制一个 `.db` 文件不是有效备份方式。当前没有 `db backup` CLI 或
自动生产恢复流程；下面示例只对临时文件演练，不接触生产数据库。

## Public API Example

以下示例自带最小配置和事件，不依赖测试 fixture、真实服务或环境变量。`http_json_poll`
仅用于 Schema 校验，不创建 Source、不发 HTTP 请求。临时目录退出后会删除演示数据。

Run from the repository root after the user has provisioned the declared
dependencies. The temporary directory must reside on a local filesystem that
supports WAL. A fixed inbox clock makes receipt-time assertions reproducible.

```bash
PYTHONPATH=src python3 - <<'PY'
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import SourceBatch, SourceEvent, TextContent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_inbox import SqliteSettings, open_inbox

CONFIG = """
schema_version: 1
sources:
  - id: feed
    plugin: http_json_poll
    options:
      url: https://example.invalid/events
      external_id_path: id
      content_path: payload
      content_kind: text
"""


async def main() -> None:
    parsed = parse_configuration(CONFIG, builtin_registry(), {})
    event = SourceEvent(external_id=" upstream-1 ", content=TextContent(text="hello"))
    batch = SourceBatch(events=(event, event), has_checkpoint=True, checkpoint={"page": 1})
    commit: BatchCommit[DedupPolicy] = BatchCommit(
        source_id="feed",
        batch=batch,
        config_hash=parsed.snapshot.config_hash,
        dedup_policy=ExternalIdDedup(),
    )
    now_ms = 1_800_000_000_123
    with TemporaryDirectory() as directory:
        database = Path(directory) / "inbox.db"
        destination = Path(directory) / "backup.db"
        async with open_inbox(SqliteSettings(database), clock=lambda: now_ms) as repo:
            await repo.persist_snapshot(parsed.snapshot)
            assert await repo.get_checkpoint("feed") is None
            assert await repo.commit_batch(commit) == 1
            assert await repo.commit_batch(commit) == 0
            messages = await repo.list_due_events(now_ms, limit=1000)
            assert len(messages) == 1
            assert messages[0].dedup_key == "upstream-1"
            event_id = messages[0].id
            await repo.backup(destination)

        for path in (database, destination):
            async with open_inbox(SqliteSettings(path), clock=lambda: now_ms) as repo:
                assert await repo.get_checkpoint("feed") == {"page": 1}
                messages = await repo.list_due_events(now_ms, limit=1000)
                assert len(messages) == 1 and messages[0].id == event_id
                assert await repo.load_snapshot(messages[0].route_config_hash) == parsed.snapshot
                assert await repo.commit_batch(commit) == 0
    print("inserted=1; duplicate=0; reopened=1; backup=1")


asyncio.run(main())
PY
```

Expected output: `inserted=1; duplicate=0; reopened=1; backup=1`.
Assertions check duplicate suppression within and across batches, persisted event
identity, checkpoint/snapshot recovery after close/reopen, and recovery from the
online backup. This exercises storage only, not routing or delivery.

## Verification And Limits

本轮主执行者已独立核验并报告：`pytest` 通过 148 tests 及 363 subtests，`ruff check .`
通过，`mypy` 检查 65 files 无错误，LSP 检查 `src` 39 files / `tests` 26 files 无错误。
其中 Phase 2 新增 40 个真实 SQLite 测试，涵盖原子回滚、事务交错、重复取消、已排队
提交后的重放、迁移版本、快照不可变和在线备份恢复。上面的完整 API 示例已独立运行，
输出与预期一致；公开 API 验收还验证了真实 SQL 故障下的整批回滚、NFC 去重、checkpoint
保持及在线备份恢复，源码与包含 migration 的 wheel 均通过相同验收脚本。

Reproduce the checks from the repository root without installing anything:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
pytest
pytest tests/architecture
ruff check .
mypy
```

验证范围仅为当前 Python 3.14/Linux；`requires-python = ">=3.12"` 是声明，不是
Python 3.12 兼容运行证据。`aiosqlite>=0.22.1,<0.23` 由 Phase 2 使用，用户已提供
0.22.1，当前 `pylock.toml` 已记录该版本，但锁文件仅覆盖当前解释器与平台。
第三方仓库仍由用户在 `extra/` 下克隆并手动安装，Agent 不安装或克隆依赖。
本地检查不构成后续阶段 gate、完整引擎或生产部署批准；设计输入与 `docs/commit_msg.md`
保持不变。
