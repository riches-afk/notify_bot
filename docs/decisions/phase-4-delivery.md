# Phase 4 Independent Delivery, Apprise And DLQ

## Status And Basis

Decision: **ACCEPTED**. Status: **IMPLEMENTED; FINAL LOCAL QA PASS;
FINAL PHASE 4 GATE APPROVE; CONFIDENCE HIGH; NO BLOCKERS**.

用户已批准完整 Phase 4 实现，并接受 SDK 的尾部空白规范化与尽力取消、等待物理线程收尾，
不要求 hard kill。代码与公共装配 API 已实现；主执行者已在最后的 cleanup 与 traceback
修复后，亲自完成最终根目录检查、加强后的源码与完整 wheel 手工 QA、真实 PTY 和原样
公共 API 示例，结果均通过。本次 closure pass 未改生产模块，文档同步也不改测试代码。
最终独立 Phase 4 gate review 已返回 **APPROVE / HIGH，无 blockers**，绑定下述 frozen
review tree。本次仅更新 verdict 与证据归属；commit 前仍须完成针对新文案的继续交付检查。

依据为 `python_message_relay_engine_design.md` 的 Phase 4 与 Sections 2.4,
4.5, 4.6, 4.7, 5.2, 5.3, 5.4, 6.5, 6.6, 7.3, 8.4，并延续
[Phase 3 决策](phase-3-routing.md)。Phase 3 基线 `e491830` 的 303 tests 与最终
gate `APPROVE` 仅属于前阶段，不是 Phase 4 QA、构建或审查结果。

## Scope And Ownership

本阶段覆盖独立目标发送、租约与尝试历史、重试与恢复、Apprise adapter，以及两类 DLQ
的显式 CLI 操作。仍采用单进程 `asyncio`、SQLite 持久化事实来源与既有分层约束。

- `application` owns dispatcher orchestration, admission, deadlines, executor
  lifetime and dependency injection. Clients perform one target attempt only;
  they never own repositories, retry scheduling or DLQ transitions.
- `Client` exposes `ClientExecutionPolicy` through `execution_policy` and a
  no-network `validate_destination`. Inject `SecretProvider` and `BlockingSendRunner`;
  don't expose SDK objects, SQLite connections or claim tokens in business requests.
- `AppriseOptions` lives in `domain/client_options.py`, with an explicit same-name
  alias in `infrastructure.plugin_schemas`. Fields, defaults, serialization,
  field presence and historical snapshot hashes stay unchanged. Worker fields
  `delivery_client_rate_limits` and `delivery_target_limits` are operational,
  outside the historical routing snapshot wire format.
- `open_delivery_inbox` yields only `DeliveryRepository`. Phase 2's `open_inbox`
  and Phase 3's `open_routing_inbox` retain their ports and behavior; no SQLite
  connection crosses a public repository port. Existing backup semantics remain.
- Keep `run` a stub. `config check` remains read-only, without factory calls,
  secret-value resolution, database writes or network access. No production
  Runtime, Source execution, HTTP polling, WebSocket, scheduler, retention,
  deployment, metrics server or additional `status`, `db` or `queue` CLI is included.

## Public Composition

实际入口是 `application.delivery.open_delivery`，不是设计草案中的 Runtime 或队列 API。
调用方负责驱动发送；进入 context 不会创建后台任务。

Signature notation, not an executable call:

```text
open_delivery(
    settings: SqliteSettings, *, config: RelayConfig, secrets: SecretProvider,
    retry_policy: DeliveryRetryPolicy | None = None,
    dispatch_settings: DispatchSettings | None = None,
    registry: Registry | None = None,
    clock=..., monotonic=..., jitter=...,
) -> async context manager yielding DeliverySession(repository, dispatcher)
```

- Without overrides, retry values derive from `config.retry`; dispatch capacity,
  lease, scan interval, rates and target limits derive from `config.workers`;
  grace derives from `config.engine.shutdown_grace_seconds`.
- Compose enabled Clients and validate their current targets without network I/O
  before opening or creating SQLite. This path doesn't require Source credentials.
  Check every actual Client's generic policy, not just Apprise options:
  `lease_seconds > timeout_seconds + 5`.
- `dispatcher.run_once(limit=50) -> int` returns claims obtained, not successful
  sends. It examines at most `limit` candidates, accepts `1..1000`, and drains
  its jobs before returning. Permanent candidate preflight rejection creates no
  send attempt and doesn't add to the returned claim count.
- The caller owns the `dispatcher.run(wait=...)` task. Recovery and scans remain
  periodic while sends are active. `notify()` only accelerates scans. An injected
  wait must wake on its supplied event, including stop. Overlapping `run` /
  `run_once` invocations raise `ValueConstraintError`.
- `stop()` prevents fresh claims; `aclose()` allows grace, requests cancellation,
  then drains. Context exit drains dispatcher before SQLite closes, then closes
  Clients in reverse order, the runner and SDK logging guard. Physical drain can
  exceed grace; these are owned resources, not detached workers.

## SDK Provenance And Dependency Boundary

以下环境与来源核验由主执行者提供，本次文档编写未重新执行核验，也未安装或克隆依赖。

| Item | Reported Baseline |
| --- | --- |
| Interpreter | `../venv3.14/bin/python3`, Python 3.14.7 on Linux; path relative to the repository root. |
| SDK | Apprise 2.1.0, user-provided local source at `extra/apprise`; dependencies manually provisioned by the user. |
| Source identity | Tag `v2.1.0`, commit `736fcf36c5acabe153e5b0b0b444caea8dc4c235`; tag matches HEAD and checkout was verified clean. |
| Published artifact metadata | PyPI wheel SHA-256 `f743f4bc81dc5a68bddab53d420071b45541630dfea8c907a5e8b2b38555c681`. |
| Parity limit | Installed/local source versus published wheel byte parity has not been inspected; the metadata hash doesn't prove parity. |

当前 manifest 已增加 `apprise>=2.1.0,<2.1.1`，这是 Phase 4 唯一新增直接依赖。
唯一锁文件仍为 PEP 751 `pylock.toml`，已通过 metadata resolution 刷新，不安装依赖。
执行者使用 public PyPI、`--no-build-isolation` 和临时 constraints；主执行者比较确认
20 个原 package records 连同 artifact URLs/hashes 均结构相同，不声称 TOML 字节不变。
新增 10 项均匹配已安装版本：`apprise=2.1.0`, `certifi=2026.2.25`,
`charset-normalizer=3.4.7`, `click=8.5.1`, `idna=3.11`, `markdown=3.11.3`,
`oauthlib=4.0.1`, `requests=2.33.1`, `requests-oauthlib=2.0.0`, `urllib3=2.6.3`。
只有根目录 `.` 为 editable。既有 lock/runtime 差异保持不变：packaging 为
26.3 locked / 26.0 installed，Pygments 为 2.21.0 locked / 2.20.0 installed。
第三方源码仍由用户放在 `extra/` 并手工安装；执行者不得 clone 或 install。
`extra/` 保持忽略，不纳入阶段提交。
保留 `requires-python = ">=3.12"` 与 distribution name `relay-engine`；当前环境不能证明
Python 3.12 或跨平台兼容性。Phase 5 owns HTTPX and `APScheduler>=3.11,<4`;
Phase 6 owns websockets. Provision and verify them only when their phases need them.

## One-target SDK Execution

为使物理执行可追踪，每次发送只构造一个目标的 notifier。以下机制取代旧的 SDK 顶层
`notify` 或 SDK 异步执行方案，不允许把 SDK 返回误当作底层线程已结束。

- Resolve only the request's `destination.url_env` through `SecretProvider`,
  freshly for every attempt. Snapshots and requests retain references only;
  never build a shared all-target URL collection or persist resolved credentials.
- Inside the blocking client closure, use public
  `Apprise.instantiate(suppress_exceptions=False)` and a fresh manager containing
  exactly one notifier. Set notifier `retry=0`; force `cto` and `rto` to the
  positive configured timeout, overriding URL-supplied values. SDK assets use
  memory-only storage, synchronous mode and disabled memory/disk result logs.
- Call that notifier's public `NotifyBase.notify` exactly once, with `body=text`,
  `title=""`, and TEXT `body_format`. Boolean `True` maps to `SendResult` with
  `remote_message_id=None`; Boolean `False` maps to `SendError` category `unknown`.
  An exactly empty rendered body is instead a known permanent `send_permanent`
  rejection before notify, with no HTTP. Don't strip nonempty whitespace or
  reinterpret other `False` results. Don't invent remote IDs, HTTP status or
  Retry-After details.
- Never call top-level `Apprise.notify` or its asynchronous execution path, whose
  `AppriseResult` may return while worker threads remain active. Don't inspect SDK
  private futures or run synchronous network work on the event loop.
- Pass `TextContent.text` unchanged at the adapter-to-SDK boundary. Serialize JSON
  deterministically as UTF-8 JSON text. Apprise may apply `rstrip`, split messages
  and enforce provider limits: one notifier call isn't a promise of one HTTP
  request or byte-identical text at the remote endpoint.
- `clients/apprise_api.py` and its `.pyi` expose the audited public SDK subset.
  This typed bridge fixes editable-SDK static resolution; it isn't an alternate
  runtime implementation or a version fallback. No `Any`, `cast` or
  `type: ignore` escape is used to hide the boundary.

用户接受上述 SDK 尾部空白处理；这不等于接受 adapter 自行改写文本，也不表示已验证
Telegram/飞书的长度、分片、限流或实际投递表现。

## Admission, Deadlines And Shutdown

应用层持有有界 `ThreadPoolExecutor`，默认全局物理容量为 4。逻辑超时不能释放尚在
运行的物理容量，也不能绕过持久化收尾。以下为当前实现的默认值与行为，最终验证状态另列。

| Setting | Implemented Default |
| --- | --- |
| Global admission / executor workers | 4 |
| Per-client concurrency | 2 |
| Per-target concurrency | 1 |
| Delivery lease | 120 seconds; must exceed each actual Client timeout by more than 5 seconds |
| Durable scan interval | 1 second; notifications only accelerate scans |
| Shutdown grace | 30 seconds, not a hard termination deadline |
| Optional rate limits | Client/target knobs, burst 1 |

- Reserve global, client and target concurrency/rate admission before candidate
  preflight and claim. Burst-one rate budgets debit only at `Client.send` entry,
  never on a failed claim.
  Apply eligibility filters before candidate `LIMIT`, so busy target A can't
  hide eligible target B. Claim the exact admitted candidate; don't hold leases
  while waiting on semaphores or rate admission.
- `BlockingSendRunner.run(Callable[[], SendResult]) -> SendResult` owns no
  deadline. It drains the physical future through repeated cancellation.
  Only the dispatcher applies the logical deadline from `ClientExecutionPolicy`.
  Non-raising completion collectors retrieve late errors without abandoned
  shielded-future diagnostics.
- Retain the physical permit and active-delivery guard until both the SDK future
  and durable handling settle. Recovery must not reclaim an in-process active
  delivery merely because its lease clock elapsed.
- After a logical send timeout, drain physical work before recording
  `unknown` / `send_timeout`; a later physical success doesn't undo the timeout's
  uncertainty. Retry may duplicate a notification.
- Shutdown or external cancellation is different: after physical drain,
  re-raise cancellation and leave the claim `sending` for lease recovery.
  Don't use ordinary `finish_failure` or commit `send_cancelled`. This follows
  the design's cancellation/lease boundary, not the superseded proposal to
  account shutdown cancellation as a normal failed send.
- If stop is known to precede sending, release the claim and refund its cycle
  attempt once, retaining an `unknown` history row marked `send_not_started`.
  The coordinator also handles task cancellation before coroutine entry; coroutine
  cleanup alone can't cover that case. Don't refund an uncertain remote attempt.
- Stop admission, wait for the grace interval, then request cancellation and
  drain active work before closing clients, executor, SDK log guard or SQLite.
  Keep the guard installed for the entire physical SDK tail.

线程不能被安全强杀。Transport timeout 不等于整个 SDK 调用的硬墙钟上限，分片与底层
传输也可能延长收尾。30 秒 grace 不保证 30 秒退出；不承诺 hard stop、远端绝无重叠、
严格目标顺序或端到端 exactly-once。进程崩溃后仍可能出现远端已成功而本地未知的重复。

## Durable Attempts And Recovery

租约、状态与历史由 Repository 统一负责，不能在应用层拼接多个调用冒充原子操作。
既有 schema 已能表达这些语义，无需新增迁移；migration `0001` 保持不变。

- Serialize same-connection reads/writes; use short `BEGIN IMMEDIATE`
  transactions with existing foreign-key, busy-timeout and `WAL + FULL` rules.
  No SDK calls or network awaits belong inside SQL transactions.
- Atomically claim eligible `pending`/`retry` work: set `sending`, issue a fresh
  token, increment the current-cycle count, and insert a `started` history row.
  Assign lifetime `attempt_no = MAX(previous attempt_no) + 1`.
- Finish with `status='sending' AND claim_token=?` compare-and-set. A stale
  result returns `False` without overwriting newer state. Lease expiry alone
  isn't an additional finish rejection condition; recovery must change ownership
  before a formerly current token becomes stale.
- Recover expired claims by marking the old unfinished attempt `unknown`, then
  scheduling retry or marking `dead`. Default `max_attempts=6` includes the first
  attempt: recovery at six atomically creates an open delivery DLQ with `dead`,
  never a seventh automatic send. Run recovery periodically as well as on entry.
- Permanent failures may go directly to `dead`; retryable categories include
  `unknown`. Use independent per-delivery exponential backoff: base 2 seconds,
  cap 3600 seconds before jitter in `[0.8, 1.2]`, floored to milliseconds.
  A trustworthy rate-limit `Retry-After` is capped at the policy maximum
  (3600 seconds by default), without jitter. Don't infer it from an SDK Boolean.
  An `unknown` attempt stays `unknown` even when its delivery becomes `dead`.
- `StorageError` and unexpected bugs propagate without ordinary send-failure
  accounting. Don't turn them into a fabricated transport failure or silently
  start another request after an uncertain persistence result.
- Keep `SendError` and `ConfigurationError` mutable so context-manager traceback
  assignment preserves the original error rather than masking it. Persist only
  controlled reason codes and fixed safe summaries, never third-party exception
  text, credentials, complete URLs, request payloads or SQL.
- SQLite cleanup owns an `aiosqlite.Connection` subclass that retains the first
  public `stop()` acknowledgement across idempotent calls. Failed entry and whole
  close await that acknowledgement; no driver-private thread join or queue is
  accessed. The shared SQLite drain uses a non-raising collector to retrieve late
  errors through repeated cancellation. This changes no public API or schema.

## SDK Logging Boundary

SDK 解析 URL 时就可能输出敏感信息，因此防护必须早于首次 URL 解析，覆盖实际发出日志
的 logger，且不能通过关闭全部日志掩盖应用行为。该防护不等于任意 SDK/plugin 的日志沙箱。

- Composition suppresses the actual shared Apprise logger while it owns the guard.
  Runner `ContextVar` scope filters audited requests, urllib3 and OAuth emitting
  loggers, not just their parents. SDK-context transport records, including
  exception data, are rejected without capturing or forwarding them.
- Don't retain SDK log/result dumps. Don't change the root logger, replace user
  handlers or disable unrelated observability. Preserve outside-context HTTP
  logs and application marker records.
- Install guards before any SDK URL parse, remove them only after physical
  drain, and reject overlapping guard-owning compositions. Don't assume parent
  logger filters intercept descendant records.

只覆盖已审计的实际 emitters；可信插件仍能执行任意 Python，不宣称隔离不可信代码。

## DLQ CLI And Requeue

显式 `dlq list`、`dlq show`、`dlq requeue` 同时覆盖 `routing` 与 `delivery`。
CLI 参数与当前实现一致。Use an operator-supplied `PATH` whose
`storage.sqlite_path` names an existing local database; it isn't created by `run`.

```text
relayctl dlq list -c PATH --limit 50
relayctl dlq show -c PATH DEAD_LETTER_ID
relayctl dlq requeue -c PATH DEAD_LETTER_ID
```

Before installation, use `PYTHONPATH=src python3 -m relay_engine` in place of
`relayctl`. `--config` is an alias for `-c`; list defaults to 50 and accepts
`1..1000`. Exit 0 means successful reads, `requeued` or `already_requeued`;
exit 1 means not-found, conflict or known operation errors; exit 2 means usage
errors, including missing `-c` or invalid limit.

- `list` and `show` use SQLite `mode=ro` and `query_only`. They must not create a
  missing database, run migrations, import plugins or require secret variables.
  No SDK import is needed. Reads include committed live-WAL data. `list` includes
  both origins and audit states. JSON output is whitelisted metadata and fixed
  summaries computed from controlled codes, never raw persisted summaries.
  `show` includes the latest 100 attempts, `total_attempts`, `latest_attempt_count`,
  `omitted_attempts` and `attempts_truncated`. No payload, destination, URL, token
  or remote ID reaches output.
- Requeue first reads state cold. An already requeued ID returns
  `already_requeued` forever, before SDK/plugin/credential requirements. Close all
  inspection sessions before selected-Client preflight; close that runtime before
  the atomic existing-database mutation. Requeue performs no send.
- Validate the historical raw snapshot hash and graph for both origins. A finalized
  delivery needs its selected Client, not old Processors. Routing requeue compiles
  historical Processors without executing event data. Validate stable Client,
  target, plugin and destination-reference binding plus only relevant current
  secrets; unrelated Source/target credentials aren't required. Destination
  validation performs no network I/O. Never fall back to current routing rules.
- Atomically compare-and-set both the dead origin and its open DLQ record.
  Delivery requeue retains `Delivery.id`, clears the lease, returns it to
  `pending` and resets only its cycle count to zero. Retain all history: lifetime
  attempts `1..6` are followed by `7+`, not reused numbers.
- A requeued DLQ ID stays idempotent forever, including after a later death;
  later death creates a new DLQ record. Replaying the old ID can't revive or
  reset the origin again. Routing requeue uses its separate event routing state
  and accounting; neither path alters successful sibling deliveries.

每次解析凭证引用不等于支持热更新。遵循 Section 7.3：配置变更需重启，历史规则不被
替换。未完成任务存在时，`client_id`、`target_id`、插件与引用目的地必须保持兼容；
更换实际目的地前须排空积压或显式迁移，不能静默改发。
实现会拒绝可见的身份或引用变化，但不会持久化已解析 URL 来检测同一环境变量值被改指向；
实际目的地含义的稳定性仍由操作者负责。

## Public API Example

此示例按当前公共 API 编写，**主执行者已原样执行并通过**，结果见最终验证记录。它只向自己创建的
`127.0.0.1` HTTP server 发送两次请求，不从真实环境解析凭证，也不读取 SDK 的 `.env`。
两个名称沿用示例配置，
但 Telegram/飞书目标均映射为本地 `json://` URL，不是真实服务。Source 只有 schema，
事件手工构造，不调用采集接口。临时数据库不会使用配置中的 `data/relay.db`。

With the declared dependencies already provisioned, run this block from the
repository root. It prints counts only and removes its temporary database after
owned contexts close. Parent-observed output from the exact block below:
`inserted=1 routed=1 claimed=2 http_requests=2`.

```bash
PYTHONPATH=src python3 - <<'PY'
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread

from relay_engine.application.delivery import open_delivery
from relay_engine.application.routing import open_routing
from relay_engine.domain.inbox import DedupPolicy, ExternalIdDedup
from relay_engine.domain.models import JsonContent, SourceBatch, SourceEvent
from relay_engine.domain.repository import BatchCommit
from relay_engine.infrastructure.config import parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.secrets import SecretResolver
from relay_engine.infrastructure.sqlite_connection import SqliteSettings

request_count = 0
counter_lock = Lock()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        global request_count
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        with counter_lock:
            request_count += 1
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
thread = Thread(target=server.serve_forever, name="loopback-http", daemon=True)
thread.start()


async def main() -> None:
    local_url = f"json://127.0.0.1:{server.server_port}/test"
    environment = {
        "MARKET_API_AUTH": "placeholder",
        "STREAM_AUTH": "placeholder",
        "TELEGRAM_APPRISE_URL": local_url,
        "FEISHU_APPRISE_URL": local_url,
    }
    parsed = parse_configuration(
        Path("configs/relay.example.yaml").read_text(encoding="utf-8"),
        builtin_registry(), environment,
    )
    event = SourceEvent(
        external_id="loopback-1",
        content=JsonContent(value={
            "type": "alert", "title": "AAPL price 280", "symbol": "AAPL", "price": 280,
        }),
    )
    with TemporaryDirectory() as directory:
        settings = SqliteSettings(Path(directory) / "relay.db")
        async with open_routing(settings) as routing:
            await routing.repository.persist_snapshot(parsed.snapshot)
            inserted = await routing.repository.commit_batch(BatchCommit[DedupPolicy](
                source_id="market_http", batch=SourceBatch(events=(event,)),
                config_hash=parsed.snapshot.config_hash, dedup_policy=ExternalIdDedup(),
            ))
            routed = await routing.worker.run_once(limit=1)
        async with open_delivery(
            settings, config=parsed.config, secrets=SecretResolver(environment),
        ) as delivery:
            claimed = await delivery.dispatcher.run_once(limit=2)
        with counter_lock:
            observed = request_count
        assert (inserted, routed, claimed, observed) == (1, 1, 2, 2)
        print(f"inserted={inserted} routed={routed} claimed={claimed} http_requests={observed}")


try:
    asyncio.run(main())
finally:
    server.shutdown()
    server.server_close()
    thread.join()
PY
```

## Verification Status

截至 2026-11-07，**最终本地 QA 为 PASS，最终独立 Phase 4 gate 为 APPROVE / HIGH，无 blockers**。
主执行者证据来自 `relay_phase4_gate_qa_20261107.md` 的
`Final Parent Closure Record, 2026-11-07` 及后续 frozen-snapshot/checkpoint 记录；独立结论
来自实际返回的 `bg_510c1f8d` / `ses_e4a1ca453ffeyw7YS770WD9WT0`。外部 ledger/report
中的旧 PENDING 与首次 INCONCLUSIVE 仅属历史状态，不作为批准证据，也不改写原执行者归属。
本次文档同步仅阅读文档与该记录，未重新执行脚本、SDK、测试、构建或网络请求。

下文所有外部工件均以 repository root 为基准，目录为 `../../tmp/opencode/`，表中仅列
basename。它们是主执行者拥有的临时证据，可能被清理，不属于仓库交付测试。

### Historical Component And Actor Evidence

以下保留原执行者归属，不能将 component、装配中间态或执行者报告拼成最终重跑。

| Evidence | Attribution And Observed / Reported Result | Limit |
| --- | --- | --- |
| Component baseline before application assembly | Parent executed: 535 tests / 751 subtests; Ruff passed; Mypy clean on 184 files | Interim component tree, not final assembly |
| Real SQLite delivery/DLQ/binding regression | Parent executed: 117 tests / 62 subtests passed | Claims, stale CAS, sixth recovery, atomic failures/cancellation, live-WAL reads, both-origin requeue |
| SDK/runner/registry regression including empty-body fix | Parent executed: 44 tests / 25 subtests passed; focused Ruff/Mypy and diagnostics clean | Real SDK loopback only; SDK-only wheel evidence predates later changes |
| Assembled root checks before the last 10 cleanup regressions | Parent executed: 644 tests / 788 subtests; Ruff passed; Mypy clean on 212 files | Predates the last SQLite cleanup fix, not final-tree evidence |
| Runtime cancellation plus late-close failure | Parent reproduced RED with one shielded-future diagnostic; runtime owner reported three GREEN regressions; parent subsequently ran 38 focused tests successfully | Combined cleanup evidence, not the final full gate |
| Last SQLite cleanup fix | Cleanup actor reported 654 root tests passed; initial RED reported seven failures/two passes, then the final set of 10 cleanup regressions was GREEN; 15 fresh-process missing-DB probes completed safely | 历史执行者报告；不替代下列主执行者 656-test 最终重跑 |
| Dependency provenance and lock refresh | Parent verified source/tag and wheel hash metadata, 20 preserved records, 10 added installed-version records, root-only editable, and `pip check` | No byte-parity proof; lock scoped to Python 3.14/Linux |
| Historical snapshot compatibility | Parent retained captured hash `f012c703cb89d0dd89d9d20c8d1ee6578accbf265d6771bfb502ed9e43fc5bcf` and example hash `bb3be19a881f7f5429db952981c2297efac7e47ba50a81fa655d4aa2a562ba94` | Compatibility evidence, not later-phase approval |

### Final Parent Local QA

主执行者在 SQLite first-stop acknowledgement、ClientRuntime/SQLite non-raising cleanup
collectors 和 mutable `ConfigurationError` 修复后，亲自重跑完整检查。`SendError` 的早期
traceback 回归曾由执行者复现 `FrozenInstanceError` 并修复；最新 `ConfigurationError`
回归验证 startup/body contexts 保留原异常 identity、failed destination preflight 不创建
SQLite 文件，以及 reverse resource cleanup。两类异常均保留可变性以允许 `__traceback__`
赋值。ClientRuntime 的 repeated cancellation + late close error 与 SQLite 的 first-stop
acknowledgement/late-error collector 修复均纳入本次最终检查，不再是待解决 blocker。

主执行者此前已检查全部变更 Python/stub 的 diagnostics；本次 closure 又阅读两处最新
`ConfigurationError` 变更并取得 clean diagnostics。Markdown 未配置 language server，
仅人工复读，不声称 diagnostics 通过。下表均为主执行者亲自运行的结果，不是执行者代报。

| Check / Surface | Parent-observed Result | Artifact Basename |
| --- | --- | --- |
| `python3 -m pytest -q` | PASS: 656 passed, 788 subtests passed in 104.59s | `phase4-closure-pytest.log` |
| `PYTHONPATH=src python3 -m unittest discover -s tests -t . -q` | PASS: 656 tests, OK in 100.239s；仅两条 asyncio slow-task debug notices，无失败 | `phase4-closure-unittest.log` |
| `python3 -m pytest tests/architecture -q` | PASS: 18 passed, 178 subtests passed | `phase4-closure-architecture.log` |
| `python3 -m ruff check .` | PASS: All checks passed | `phase4-closure-ruff.log` |
| `python3 -m mypy` | PASS: 214 source files, no issues | `phase4-closure-mypy.log` |
| `python3 -m pip check` | PASS: No broken requirements | `phase4-closure-dependencies.log` |
| Frozen review-tree Pytest rerun | PASS: 656 passed, 788 subtests passed in 109.87s；绑定下述 frozen review tree，不替代早期 104.59s 记录 | `phase4-closure-frozen-snapshot-pytest.log` |
| Frozen review-tree unittest rerun | PASS: 656 tests, OK in 110.881s；两条 asyncio slow-task debug notices，无失败，不替代早期 100.239s 记录 | `phase4-closure-frozen-snapshot-unittest.log` |
| 39-prefix CP + Focus rehearsal and parent audit | PASS：39 个 prefixes 的 CP + Focus 全通过；主执行者审计全部 39 exported trees、492 command results、logs、hashes 与最终 frozen tree | `phase4-parent-checkpoint-audit.log`; original artifacts under `phase4-checkpoints/` |
| Source + complete wheel API/CLI/loopback, `phase4_manual_qa.py` | PASS：独立目标、六次耗尽、两类 DLQ、cold list/show、幂等 requeue、SQL finish rollback、lease recovery、checkpoint/snapshot/backup 均通过 | `phase4-closure-manual-source.log`, `phase4-closure-manual-wheel-retry.log` |
| Source + wheel physical-tail/fairness, `phase4_physical_api_qa.py` | PASS：健康 B 越过饱和 A 完成 60 items；物理尾部保留容量，late true 仍为 unknown；重复取消先 drain 再进行一次 lease recovery | `phase4-closure-physical-source.log`, `phase4-closure-physical-wheel.log` |
| Source + wheel SDK/privacy, `relay_phase4_sdk_qa.py` | PASS：no-network preflight、Unicode/canonical JSON、URL retry=5 仍只一次失败 HTTP、timeout 物理 drain；应用日志保留且无 SDK secret/payload markers | `phase4-closure-sdk-source.log`, `phase4-closure-sdk-wheel.log` |
| Source + wheel real tmux PTY CLI, `phase4_cli_pty_qa.py` | PASS：list/show、两类 requeue 与 old-ID no-op exit 0；invalid limit/missing config exit 2；empty run exit 0；历史 hash 不变，HTTP_POSTS=0，COMMAND_EXIT_CODE=0 | `phase4-closure-pty-source.log`, `phase4-closure-pty-wheel-retry.log` |
| Exact fenced Bash block under `Public API Example` | PASS: `inserted=1 routed=1 claimed=2 http_requests=2` | `phase4-closure-adr-example.log` |

上述早期本地 QA 验证的完整 wheel 为
`../../tmp/opencode/relay-phase4-final-build-20261107/relay_engine-0.1.0-py3-none-any.whl`，
路径同样相对 repository root。API wrappers 断言 `relay_engine.__file__` 包含
`.whl/relay_engine/`，CLI child processes 保持 wheel-first `PYTHONPATH`；仓库 tests/fixtures
仅作为 harness 输入，不替代 wheel 生产包。

主执行者随后从 116-path frozen review tree `e472c0308fb201e55c3d7c5c5f69f45e7df1e81a`
构建并验证了含当时 README 的完整 wheel：
`../../tmp/opencode/relay-phase4-closure-wheel-20261107/relay_engine-0.1.0-py3-none-any.whl`，
SHA-256 `7db971ba6b043addce98ccfee34b50b1c63554a2a8130bccc57ec070bdf9cee1`。
96 个 package files 字节一致、101 个 archive entries 与 raw UTF-8 README/METADATA parity
均通过，记录为 `phase4-closure-final-wheel-parity-retry.log`；完整 manual、physical、SDK、
真实 PTY 重跑分别通过，记录为 `phase4-closure-final-manual-wheel.log`、
`phase4-closure-final-physical-wheel.log`、`phase4-closure-final-sdk-wheel.log`、
`phase4-closure-final-pty-wheel.log`。这补齐了已审查快照中历史 PENDING-gate README 的
metadata 证据缺口，不包含本次 verdict prose；最终 README 变更后仍须重建并验证 wheel。

首次 wheel manual wrapper 缺 support-module path，首次 nested PTY wrapper 丢失 shell
quoting；仅修正 harness invocation 后重跑通过，未改产品代码。失败工件
`phase4-closure-manual-wheel.log` 与 `phase4-closure-pty-wheel.log` 仍保留，不计作 PASS。

### Parent Source-tree And Wheel Manual Observations

最终加强重跑使用真实 Router、Apprise SDK、SQLite 与主执行者拥有的 loopback HTTP
server，源码与完整 wheel 均观察到以下流程。全部发送仅到 `127.0.0.1`，不是 provider 联调。

- A received one request and succeeded; B received six failed attempts and became
  `dead`, without resending A. Both routing and delivery DLQ origins were present.
- Cold CLI list/show produced safe read-only output. Delivery requeue preserved
  history and ID: lifetime attempt 7 used cycle 1, then a new death created a new
  DLQ audit ID. Replaying the old DLQ ID was a no-op. Requeueing the new ID allowed
  lifetime attempt 8 to succeed; A remained unchanged.
- An injected real SQL finish fault left the claim `sending`; lease recovery
  recorded an `unknown` attempt before replay. Historical routing CLI requeue
  updated state without sending. Checkpoint, snapshot and backup behavior were
  also exercised.

上述结果已纳入最后修复后的加强重跑。手工 driver 与 SDK QA driver 为主执行者拥有的
外部临时工件，本文不复制、修改或把它们当作仓库内交付文件。

| Review Status / Continuing Delivery Checks / Unverified Scope | Status |
| --- | --- |
| Historical first gate result | INCONCLUSIVE：结果无法恢复，不是批准证据；下述一次串行重试取得实际结论，不是 panel 或并行审查 |
| Final independent Phase 4 gate review | APPROVE / HIGH，无 blockers；`bg_510c1f8d` / `ses_e4a1ca453ffeyw7YS770WD9WT0` 审查上述 frozen 116-path tree，读完全部 49 个 production/stub changes 及 tests/callers/design/evidence；独立运行 Pytest 656 tests / 788 subtests in 109.04s、architecture 18 / 178、Ruff clean、Mypy 214 files、`pip check` clean、CLI help/empty run 及完整 wheel manual/physical/SDK QA，均通过 |
| Continuing delivery checks for current verdict prose | REQUIRED BEFORE COMMIT：三份 verdict 文档每次交付均须刷新并通过 C37-C39 CP + Focus，重建并验证包含最终 README 的 wheel 及其 metadata；实际结果须在外部 checkpoint ledger 中绑定对应 tree/artifact，不得从旧 QA 或 APPROVE 推定新字节已 PASS |
| Live Telegram/Feishu provider integration | NOT EXECUTED; conditional future work requiring explicit authorization and operator-provided test credentials |

当前只允许 FakeClient 与本地 loopback 测试；未获授权向真实 Telegram/飞书发送。
CI 不访问真实通知服务。将来的真实联调结果必须单独记录，不能由本地模拟推定。
Python 3.12、其他平台、生产部署与使用者验收仍未验证或批准。
Phase 5-8 未实现或批准。本阶段状态为：**已实现，最终本地 QA PASS，最终独立 gate APPROVE / HIGH，无 blockers**；
本次 verdict prose 的继续交付检查仍须在 commit 前完成，不扩展阶段或环境批准范围。
