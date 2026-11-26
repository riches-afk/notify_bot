# Polymarket Top 10 与 Mandatory Matrix E2EE

**状态：实现已接入默认 Runtime；组件自测已有合成 loopback 真实加密证据，外部验收待完成。**
onboarding 已接入新状态默认 SAS、显式选择 TOFU 的双模式入口及 store-global TOFU/SAS guard。
完整仓库 gates 与最终 review 须绑定本次源码和实际执行记录，本文不作为整体分支行为验收或外部互通批准。
本记录保留既有 Runtime 契约，不改写原始设计输入或旧阶段批准；实际 QA 由当次执行记录给出。
操作入口见 [Matrix 运行手册](../matrix-e2ee-runbook.md)，独立配置见
[polymarket-matrix.example.yaml](../../configs/polymarket-matrix.example.yaml)。

## Context And Decisions

本 profile 按配置的正整数 `interval_seconds` 检查 Polymarket 的 24 小时交易量榜单，默认在成员或排序变化时生成供 Matrix 投递的摘要，
并且只允许向本地已授权设备执行 E2EE 投递；onboarding 支持默认 SAS 与显式一次性全 room TOFU，
另保留独立人工双指纹模式。两种 onboarding 不能互作失败 fallback。它不是交易信号、净流入榜、网页 Trending
抓取器，也不是通用 Matrix 客户端。

- 来源采用固定 Gamma 基础查询，可按配置追加服务端 tag 排除；不 flatten 子 markets、不混合多个排行榜。
- 使用 durable intake checkpoint 判定变化，不等待远端发送确认；让已有 inbox、retry/DLQ
  负责发送失败，避免 provider 故障破坏采集 baseline。
- Matrix 采用独立的 `matrix_e2ee` client 与持久 crypto state，不走 Apprise，
  不在 E2EE 失败后退回明文或其他目标。旧 Telegram、飞书与 Apprise 行为保持原样。

继续使用单进程 `asyncio`、SQLite durable inbox 与 application 编排。
不修改 inbox migration、既有 `destination.url_env` wire format 或历史 routing snapshot。
独立示例不会将旧 [relay.example.yaml](../../configs/relay.example.yaml) 转为新 profile。

## Source Contract

实现入口为 [domain/polymarket.py](../../src/relay_engine/domain/polymarket.py) 与
[sources/polymarket_top10.py](../../src/relay_engine/sources/polymarket_top10.py)。

Each tick performs one TLS-verified HTTPS GET to `https://gamma-api.polymarket.com/events`:

```text
active=true
closed=false
archived=false
order=volume24hr
ascending=false
limit=10
offset=0
```

非空 `options.exclude_tag_ids` 在基础查询后追加重复的 singular keys，例如
`exclude_tag_id=1&exclude_tag_id=21&exclude_tag_id=100639`。多个 ID 按 OR 语义排除，
只匹配 tag ID，不看 label/slug，也不硬编码类别 ID。配置必须是严格匹配 `^[1-9][0-9]*$`
的 ASCII 正十进制字符串列表；不接受 numeric YAML、布尔值、null、浮点数、嵌套值、零、
前导零、符号、空白或非 ASCII 数字，不把数字转成字符串。逐项验证后去重，按
`(len(value), value)` 排序，不转整数或施加人为整数大小上限。

榜单由这一次服务端过滤响应中的至多十个 eligible **parent events** 定义，保留全部返回项及原顺序，
不在本地按 volume 重新排序。不是子 markets、网页 Trending，也不计算 net inflow。
不跟随重定向，没有本地删项、refill、分页、隐藏重试、未过滤 fallback 或历史补采；十条是上限，不是保证数量。
`polymarket_top10` 的 `interval_seconds` 可设为正整数，示例显式使用 `3600` 秒；
省略该字段时仍采用通用 `SourceConfig` 默认值 `60` 秒，`3600` 不是 schema 默认值。
`dedup.mode` 默认且推荐为 `external_id`，也可显式选择 `content_window`，但必须提供正整数
`dedup.window_seconds`。`exclude_tag_ids` 默认 `[]`；`debug: false` 时，省略该字段、`options: {}` 或省略 `options`
均保留完整 legacy 查询、解析、文本、signature 和 checkpoint 行为。默认 source timeout 仍为 `15` 秒。
`options` also supports strict boolean `debug`, default `false`, explicitly disabled in the example;
unknown fields are rejected.
每次启动后首轮调度等待完整的配置 interval，没有立即 fetch/test-send，也不追补停机期间的榜单。
轮询不保证每个 interval 都有通知，配置通过也不证明符合上游速率限制。

有效 page 是最多十条、ID 唯一的列表，零条或不足十条都有效。`id` 为非空且无空白的字符串。
Missing/null `title` renders `Event {id}`; a present blank or non-string title is invalid.
The exact header and empty-page line are:

| Policy | Header | Empty-page line |
| --- | --- | --- |
| Enabled | `Polymarket Top 10 by 24h volume (excluding configured tags)` | `No matching active events available.` |
| Omitted or `[]` | `Polymarket Top 10 by 24h volume` | `No active events available.` |

Malformed core IDs, titles, list structure, duplicate parent IDs or more than ten parents still
reject acquisition with `mapping`; invalid JSON/UTF-8 remains `decode`. Network failures aren't
converted to empty pages or partial digests. Acquisition failures emit no digest and don't advance
the baseline in either mode; an unknown checkpoint version is rejected before fetching.

Enabled exclusions require each present non-null `tags` value to be a list of objects with
canonical string IDs under the same rule as configuration. Invalid containers/entries,
missing/null IDs or noncanonical IDs are mapping failures; duplicate valid tags are harmless,
and labels/slugs are ignored. Missing, null or `[]` tags retain the event, which isn't proof
of complete classification. Disabled exclusions don't validate tags.

Validate every complete tag collection before rejecting any valid matched event, including
later tags/records after an earlier match. Malformed tags raise genuine Pydantic
`ValidationError`, mapped to safe `SourceError("mapping")` at the Source boundary; a valid
excluded return directly rejects the whole observation with `SourceError("mapping") from None`.
Neither path returns a partial batch/checkpoint or reaches optional parsing, fallback callbacks
or fallback logs. Raw values, payloads and validation diagnostics aren't exposed.

Compact selection is the default Source policy, replacing the full child-market digest without
changing the Matrix adapter. The fixed base query with configured exclusions, one verified HTTPS
request per poll and API parent order define intake; classification adds no SDK requests, retries
or pagination. Upstream evidence and its limits are [recorded below](#prior-gamma-evidence-2026-11-26).

### Generic Compact Selection

Classification uses one immutable summary with `kind`, selected markets, exact original and
eligible counts, parent volume and slug. The five kinds are `binary`, `categorical`, `date_ladder`,
`numeric_ladder` and `unknown`.
Every selected record retains its original 1-based ordinal, optional supplied ID, heading and one
actual `ProbabilityQuote`. All topics use the same structural rules; parent titles provide display
context only. `sport`, `sportsMarketType`, `electionType`, `groupItemThreshold`, `sortBy` and
`endDate` are ignored extras and cannot supply classification evidence or cause parse defects.

- Selected markets require explicit `active=true`, `closed=false`, `archived=false` and
  `acceptingOrders=true`, complete quotes and no duplicated supplied nonblank market ID.
  Explicitly inactive, closed or archived parents receive no detail block.
- An original singleton with exactly one normalized Yes and No uses its actual Yes quote.
  Prefer a nonblank group label for the heading, then its full question, then the parent title.
  Missing prices/status can leave a recognized summary display-empty.
- A categorical family requires at least two original Yes/No children, distinct nonblank option
  labels, parent and child `negRisk=true`, and the same nonblank `negRiskMarketID`. Every original
  child must retain compatible structure, including inactive and unquoted children. Replacing
  exactly one complete, word-bounded option-label span must leave the same nonempty question
  template. Child descriptions must all be absent, identical common rules, or match after replacing
  only that verified option span once. Mixed presence, unexplained differences and repeated spans
  prevent recognition; parent descriptions do not repair child evidence. Select up to three actual
  Yes quotes descending by price, with original ordinals for ties. A real named Other participates
  normally; no missing category or complement is synthesized. An original coherent group remains
  categorical even when only one option has eligible quotes.
- Unsupported or conflicting structure, including a non-Yes/No singleton, is `unknown`. Show up to
  three eligible children with full nonblank questions, descending by child `volume24hr`, then
  original ordinal. Zero volume ranks ahead of missing volume; malformed volume is reported
  and treated as missing ranking
  metadata while preserving quotes. Yes/No uses the actual Yes quote; other outcome sets use the
  highest supplied price with original outcome-index ties. No event-level probability is inferred.
  Unsupported questions use these same unknown rules, regardless of title or auxiliary ordinals.
- `outcomes` and `outcomePrices` accept direct arrays or strings encoding one array. Labels are
  actual nonblank strings with distinct NFC/trim/casefold identities; at least two are required and
  trimmed spelling is displayed. Nested encoding, objects, scalars and malformed JSON are rejected.
  Prices accept decimal strings or numbers, remain `Decimal`, and must be finite within `0..1`;
  booleans are invalid. Encoded numeric tokens retain decimal precision; already-decoded floats use
  their decimal string representation without changing the shared page decoder. Every price must
  be present and array lengths must match; no sum-to-one requirement applies. Missing/null
  arrays or individual prices are unavailable; no partial quote set is selected, normalized or
  completed by inference. Malformed values and length mismatches are parse defects; missing data
  alone is not. Display uses two-decimal market-implied percentages.

Parent `slug` and `volume24hr` remain optional; missing values omit their lines. Supplied slugs
must match `[A-Za-z0-9_-]+`; volumes must be finite and nonnegative. Invalid consumed parent
headers or a non-list markets container produce parent detail failure. Child defects recover
independently, retaining every original list slot for structure, counts and ordinal reporting.
Missing, null or empty `markets` produces an empty `unknown` summary without a parse defect.
A structurally unreadable sibling prevents multi-market recognition; a quote-only defect does not.
Filtering unusable children never promotes an original multi-market parent to `binary`.
All entries sharing a supplied duplicate ID are excluded from selection, and duplicate IDs prevent
recognized multi-market families. Missing IDs stay missing. Eligible counts precede question/display
and date-expiration filtering.
`Markets shown: selected/total` uses the exact raw list length, including malformed/inactive children,
when selected items omit originals. At most three markets contribute one quote each. Zero selected
items, parent detail failure or budget refusal leaves only rank/title without isolated metadata notes.

### Explicit Cumulative Dates

Date recognition accepts only `Will <nonempty literal subject> <verb> <by|before> <deadline>?`,
where the verb is exactly `happen`, `occur`, `start`, `begin`, `end`, `launch` or `complete`.
Grammar keywords are case-insensitive; the subject and all remaining fixed text stay literal after
NFC/whitespace normalization. Every original child must have Yes/No structure and the same subject,
verb and temporal operator, including inactive/unquoted children. A single original child retains
the ordinary binary rule. Parent titles, `endDate` and auxiliary ordinal fields cannot repair evidence.

Absolute timestamps use `YYYY-MM-DDTHH:MM[:SS[.ffffff]]Z` or explicit `+HH:MM`/`-HH:MM` offsets;
values normalize to UTC. Calendar deadlines accept `YYYY-MM-DD`, `Month D, YYYY` or `D Month YYYY`
with the twelve full English months or their three-letter abbreviations. They require trailing
` UTC` or the exact standalone sentence `All deadlines are UTC.` in the parent or common child
description. Labels cannot corroborate UTC. Any explicit non-UTC deadline timezone in another
question, description or group label vetoes the calendar interpretation, even alongside UTC
corroboration. Calendar validity is checked; naive/yearless/relative/slash dates, non-UTC
abbreviations and unconsumed text are unsupported. Mixed calendar/timestamp scales and equivalent
UTC instants cannot form distinct ladder nodes.

Child descriptions must all be absent, identical, or identical after replacing only one occurrence
of the verified deadline span. Partial presence, repeated spans or unexplained differences prevent
recognition. Date, numeric and categorical evidence are evaluated independently. Cumulative evidence
with parent or any-child `negRisk=true` is contradictory and stays unknown; categorical labels cannot
hide duplicate dates, mixed scales or unsupported cumulative deadlines.

Select up to three strictly eligible, fully quoted unexpired nodes in ascending semantic deadline
order, retaining each full question and actual Yes price. Calendar `by D` expires at the start of
`D+1` UTC; `before D` expires at the start of `D` UTC. Timestamp `by T` permits `now == T`;
`before T` requires `now < T`. Eligible counts precede expiration. With no remaining nodes,
the summary stays `date_ladder` with an empty detail block; unknown fallback never revives them.

`prepare_page(document, *, now: datetime, exclude_tag_ids: frozenset[str] = frozenset())` and
`classify_event(parent, *, now: datetime, parent_title: str)` require an aware caller time.
Naive values, including `tzinfo` with no UTC offset, raise caller `ValueConstraintError` before
provider parsing/fallback. The Source captures exactly one `datetime.now(UTC)` per decoded page
and passes it throughout pure preparation/classification. Domain code reads no clock. Direct
callers must supply their aware observation time; there is no optional-time default or second API.
With debug disabled, date-node/time-only changes retain the existing ordered-parent-ID suppression;
checkpoint v1 is unchanged in either mode.

### Explicit Numeric Thresholds

Numeric recognition full-matches exactly these question forms after NFC/whitespace normalization:

```text
Will <subject> (be|finish|close) <comparison> <quantity> (on|by) <deadline>?
Will <subject> (exceed|fall below) <quantity> (on|by) <deadline>?
Will <subject> (reach|hit) (at least|at most) <quantity> by <deadline>?
```

Comparisons are `above`, `over`, `more than`, `at least`, `below`, `under`, `less than` and
`at most`. Grammar keywords are case-insensitive, but each normalized verb, comparison and temporal
operator remains distinct in the family key. Every original child must have Yes/No structure,
one distinct question-derived threshold, the same literal subject/unit/fixed text and an equal
explicit common deadline. The shared absolute parser above compares UTC timestamp instants while
retaining calendar/timestamp scale: equivalent offset timestamps match; equal local times with
different offsets do not. Titles, ordinal thresholds and `endDate` never repair missing evidence.
Bare `reach $100,000`, missing deadlines, multiple varying quantities and mixed units/operators/windows
remain `unknown`.

Quantities use full-match signed decimal numbers, optional proper three-digit comma grouping and
optional attached `k`/`m`/`b` decimal multipliers. Arithmetic remains exact `Decimal`, including
values beyond the default decimal precision. At most one marker is allowed: a leading `$`, `€`,
`£` or `¥`, or a suffix `%`, `bps`, `basis points` or one alphabetic unit token. Only multiplier
case is normalized; unit identity/case is preserved and no currency/percent/basis-point conversion
occurs. Currency-plus-unit combinations, ranges, malformed grouping and unconsumed text are refused.

Complete reserved suffixes `%`, `bps` and `basis points` take precedence over multipliers and may
attach directly or follow whitespace. Otherwise an attached single `k`/`m`/`b` is a multiplier only
at end-of-input or before whitespace; every subsequent unit needs whitespace. Generic units need
whitespace, so separated `m` is a unit. Exact results are `100bps` -> `(100, bps)`, `100m` ->
`(100000000, no unit)`, `100 ms` -> `(100, ms)` and `100k bps` -> `(100000, bps)`.
`100ms` and `100kbps` are rejected rather than split into guessed tokens.

Child descriptions must all be absent, identical common rules, or identical after replacing exactly
one occurrence of the verified quantity span. Partial presence, repeated spans and unexplained
settlement differences prevent recognition. Numeric grammar evidence survives invalid, duplicate
or mixed nodes so that category substitution cannot hide contradictory nesting. Multiple date,
numeric or categorical interpretations, or parent/any-child `negRisk=true` with nested evidence,
produce `unknown`. Missing/false negative-risk flags alone do not prevent numeric recognition.

Select only strictly eligible, completely quoted nodes. Sort by `(threshold, original_ordinal)`;
choose the pivot by `(abs(actual_yes - Decimal("0.5")), threshold, original_ordinal)`, with enough
Decimal precision to retain the supplied quote differences. Set `width = min(3, n)` and
`start = max(0, min(pivot_index - 1, n - width))`, then take that consecutive usable window in
ascending threshold order. Missing quotes do not manufacture neighbors. Keep nonmonotonic raw
prices unchanged; no interpolation or expected value is computed. One/two remaining quotes retain
`numeric_ladder`; no usable quotes retains an empty `numeric_ladder`. Numeric windows have no extra
time-based expiration filter. Full question headings, one actual quote per market, original counts,
text budgets and normal-mode ordered-parent-ID-only emission use the existing generic rendering contract.

### Plaintext And Event Budgets

Build the header and **all ranked title bases first**. The complete plaintext digest is at most
`6000` UTF-8 bytes and must also fit the smaller caller/engine serialized `SourceEvent` limit
(default engine ceiling `262_144` bytes). Add only complete optional blocks that fit both limits;
if a block doesn't fit, that parent keeps only rank and title, without volume, link or a note.
Later healthy parents can still receive details that fit. Never byte-cut text, truncate titles,
emit partial blocks or drop parents to make room. If the title bases alone exceed either limit,
acquisition still fails with `limit`. The decoded response ceiling remains `33_554_432` bytes;
these limits aren't process-memory guarantees.
The longer enabled header participates in both existing text/event budgets without truncation.

Optional parse failures are reported at most once per affected parent per fetch, after HTTP
cleanup and before normal-mode unchanged-ID suppression. Recovered child defects still report the
original parent ordinal once; ordinary `unknown`, metadata disagreement or unavailable quotes
isn't a parse ERROR. The Source's optional `on_parse_fallback(int ordinal)` callback is bound by
the native application factory to the existing `PollingReporter`; without it, the Source uses
a fixed standard module ERROR log. The telemetry/owned-JSON path records
`code=parent_parse_fallback`, `error_code=optional_details_invalid`, configured `source_id` and
1-based `parent_ordinal`, never upstream IDs, titles, bodies, payloads, URLs or validation details.
See [logging semantics](../logging.md#polymarket-optional-detail-fallback) for ownership, filtering
and accounting. Domain classification/rendering doesn't log; `SourceBatch`, plugin SPI and
injected `SessionFactory` contracts are unchanged. Cancellation, storage failures and unexpected
faults keep their existing propagation and physical-drain contracts.

### Signature And Durable Intake

The version-1 checkpoint has exactly these modeled fields:

```text
version: 1
last_signature: SHA-256 of UTF-8 compact JSON containing the ordered parent event IDs
revision: positive integer
```

With `options.debug: false`, the transition is:

1. Validate the existing checkpoint before fetching, then validate the complete original core page, including list size, unique IDs and ID/title rules.
2. Validate the raw record page, then every enabled tag collection. Only after all tag validation succeeds may a valid excluded return reject the page.
3. Parse/classify optional details independently using original ordinals; finish HTTP cleanup before fallback callbacks/logs. Callback defects propagate.
4. Compare the ordered-ID signature with `last_signature` only after those phases.
5. If unchanged, return an empty event batch without advancing the checkpoint.
6. If changed, emit one whole text digest, increment `revision` (initially `1`), and return the new checkpoint.
7. Apply the configured inbox dedup policy and atomically commit any new event plus the checkpoint through the existing ingestion repository.

With `options.debug: true`, step 5 is skipped: every successful valid poll emits one whole digest
and increments `revision`, including an unchanged ordered-ID list or a valid empty list. Summary
rendering is unchanged; no debug marker is added. Default polling/streaming composition uses
`external_id` dedup for this Source even when `content_window` is configured, so each durable
revision supplies a fresh external ID. Other Sources retain their configured policies. Poll
cadence, the full first interval, E2EE, backpressure, limits and delivery retry idempotency remain
unchanged; debug doesn't trigger immediate fetch/send, and emission doesn't guarantee remote delivery.

`debug: false` 时，标题或 volume 等 metadata 单独变化不会产生新事件，榜单有序 IDs 不变时也不产生事件。
成员或排序变化则生成**完整榜单摘要**，
不只发送新增项。external ID 形态为 `polymarket-top10:v1:{revision}:{signature}`，
默认 `external_id` 模式下，revision 区分 A-B-A 的再次出现，不会因旧 A 的 signature 相同而吞掉新 occurrence。
正常模式显式选择 `content_window` 时，inbox 按接收时间的固定桶对摘要内容做弱去重，忽略 external ID；
若 A-B-A 的两次 A 摘要完全相同且落在同一桶，第二次 A 可被抑制，但该次 checkpoint 仍原子推进。
跨桶不保证去重。切换去重策略只影响之后的 intake，不重算或改写已有 stored rows 的 dedup keys。
成功提交后 checkpoint 即成为新 baseline，不等 Matrix receipt；正常模式重启后相同榜单被抑制，
原 pending deliveries 仍按 durable 状态续跑。失败发送沿用已有 bounded retry 与 DLQ，
不把发送成功标志写回来源 checkpoint。

With debug disabled, price-only or other child-market-only changes likewise trigger no new
delivery or checkpoint advancement when ordered parent IDs are unchanged. Checkpoint v1 and
the external-ID format above stay unchanged in either mode; existing snapshots and stored rows
aren't rewritten.
Enabling, changing, reordering or clearing exclusions preserves the baseline. With debug
disabled, policy/text-only changes with unchanged IDs don't force a header-refresh event,
and repeated empty pages remain suppressed across restart. Failures consume no revision, and retrying
against the same unadvanced baseline keeps the same external ID. Previously persisted pending
notifications retain their original content and historical bindings, including their old header.

## Configuration And Composition

新示例将 `top10` 来源经 `top10_to_matrix` 路由发送到 `matrix_room`，
client ID 为 `matrix`、plugin 为 `matrix_e2ee`。来源产出 text，路由无需 processor。
目标精确保持 `destination: {url_env: MATRIX_ROOM_ID}`；环境值是 room ID，不是 Apprise URL。
相对 `storage.sqlite_path` 与 `crypto_store_path` 均相对于工作目录，不相对于 YAML。
示例现在显式使用 `./runtime/relay.db` 与 `./runtime/matrix`；操作配置、日志、备份、锁和凭证也在 `runtime/` 下，
tracked example 留在 `configs/`。这里只改示例，不迁移既有操作配置或 persisted snapshots，
不改变 schema/defaults、历史 `crypto_store_path` 默认值或 `destination.url_env` wire format。

示例的 `top10.options: &polymarket_options` 使用 `exclude_tag_ids: ['1', '21', '100639']`，并显式设置 `debug: false`。
同一 YAML 中另一个既有 `polymarket_top10` source 可用 `options: *polymarket_options` 复用，
不为演示新增生产 source。每个 source 独立校验/规范化，factory 复制成不可变 policy set。
Source options 不进入 routing snapshot；routing 与 source identities 相同时，不同排除策略的
`snapshot.rules_json` 和 `snapshot.config_hash` 完全相同。仍在 intake 前持久化原始 snapshot。

`MatrixOptions` 默认引用 `MATRIX_HOMESERVER`、`MATRIX_USER_ID`、`MATRIX_DEVICE_ID`、
`MATRIX_ACCESS_TOKEN`、`MATRIX_PICKLE_KEY`。目标再引用 `MATRIX_ROOM_ID`。
`config check` 只检查这些环境名称存在，不读值、不创建 SDK、inbox 或 crypto store，不发网络请求。
它可能导入受信任的 Entry Points，不是插件沙箱。`.env` 不自动加载，environment-only 模式由环境或 secret manager 注入秘密；
新增凭证文件仅在显式 `run --matrix-credentials FILE` 时消费，`config check` 与 cold reads 不读取该文件。

`builtin_registry()` 仍是 schema-only。默认 polling/streaming acquisition 已绑定
`polymarket_top10`；默认 [client_registry](../../src/relay_engine/application/client_registry.py)
同时注册可执行 Apprise 与 Matrix factory。
[create_matrix_session](../../src/relay_engine/application/matrix_runtime.py) 首次 send 才导入并创建
`NioMatrixSession`。factory、destination preflight、Runtime preflight 与历史 DLQ requeue
均不打开 crypto 或网络；缺失 state 的首次发送拒绝继续，不自动 provision。
调用者若供应 registry，必须提供所需 executable factory，不隐式回退。

### Source Policy Rollback

未来另行授权上线时，按[运行手册](../operating-runbook.md)停止并 drain 后替换代码/配置、执行只读
config check；正常启动仍须对应授权。新 binary 上在 `debug: false` 时用 `exclude_tag_ids: []` 或省略该字段恢复 legacy。
若退回拒绝该 unknown option 的旧 binary，先移除 `exclude_tag_ids` 及旧版不支持的 `debug`，再执行旧版 config check。
保留同一数据库、source IDs、v1 checkpoints、snapshots 与当前 Matrix crypto state。
正常模式下，首次有效且 ordered IDs 改变的 page 才产生下一个 revision；反复 `mapping` 失败仍保留 baseline，
不能绕过校验、清状态、恢复旧数据库、重写 snapshots 或重置 baseline 来强迫发送。
回滚配置不改写已持久化 pending 内容，也不修改 Matrix crypto state。

## Encrypted-Only Delivery

当前依赖固定为 `matrix-nio[e2e]==0.26.0`、`vodozemac==0.10.0`、`peewee==3.19.0`、
`aiohttp==3.14.5`、`yarl==1.25.1`。SDK 和持久化适配在 infrastructure 内，
client 对外只暴露 text-only encrypted session 契约。
SAS onboarding 依赖使用者提供的同版本本地 fixed build，checkout commit 为
`f8de51fcc8432616d325a32e00fc0155d4d3c432`，包含已核验的 commitment/MAC 与 native emoji 修正。
版本号不足以证明实际安装含这些修正；原始未修补 `0.26.0` 未验证为等价，copied installation 也不会随 checkout 更新。
TOFU 不执行 SAS，不依赖这些 SAS 互通修正。固定依赖不变，不提供安装、clone、降级、替换或协议 workaround；
modern 控制帧使用本地 wrapper，不改该 fixed build 的 native crypto。

Each serial send attempt follows these gates:

1. Open existing-only crypto state under its stable exclusive lock; verify schema, pickle and identity. Read the room baseline and reject a missing required baseline or malformed row.
2. Require `whoami` to match the configured user/device and compare fresh remote own keys with local identity.
3. Full-sync and require `m.megolm.v1.aes-sha2`; reconcile joined members with the synced room roster.
4. Fresh-query the exact user set; authenticate complete original signed device JSON, both keys and supported algorithms.
5. Match any committed room baseline exactly against the fresh joined-user roster, recipient set and both keys. Require active matching dual pins and verified SDK trust for every recipient except the exact sender device.
6. Create a fresh outbound Megolm session; share only to the authorized recipient set through Olm.
7. Require exact acknowledged sharing coverage, then permit one encrypted room send for the expected transaction/session.
8. Physically drain HTTP, close SQL and release the lock; discard the outbound Megolm session for this attempt.

exact sender device 的 keys 自动核对，其余包括同账号其他设备都要匹配的双 key pin 与 SDK trust，
可来自合法 native SAS、已完成的首次 TOFU 原子提交或独立人工双指纹模式，但这些证据来源不能相互重解释。
unknown、新增、changed、ignored、blacklisted、deleted 或不完整证据均阻止发送。
签名有效本身只认证 candidate；TOFU 另以首次完整观察建立本地授权，manual 模式要求独立人工核对。
当前 SDK 跨用户同 device ID 字符串可能跳过 sharing，
尤其与 sender device ID 相同时；覆盖检查会 fail closed，不允许静默漏发。
安全的传统 `!opaque:server` 与 v12 `!` 加 43 位 Base64url room IDs 均受支持，
alias、URL、控制字符与路径注入被拒绝；不查询或管理 room version。

冻结的 TOFU baseline 同时绑定 joined-user roster 与精确
`(user_id, device_id, Ed25519, Curve25519)` 接收集合。成员或设备增减、任一 key 变化均被拒绝，
即使新增 joined member 的设备已经在别处 pin。现有 TOFU room 可包含无设备的 joined users，
但完整 query 必须为每个这样的 user 明确返回空 map；缺失 user、query failures 或签名错误仍拒绝。
没有 baseline 的 v1 SAS/manual room 保留原有逐设备授权与 nonempty-device-map 策略。
required baseline 缺失、格式损坏或不匹配时，不分享 group keys、不写 room，
该 delivery 以 `send_permanent` 进入 DLQ；这是该投递的永久失败，不是 Runtime 全局停止，其他工作继续。
Runtime 不自动初始化或扩大 baseline，manual trust/retrust 与 requeue 也不能放行变化后的 roster/keys。
这些是分享/发送前的观察，不是即时监控，不能消除观察与网络操作之间的 TOCTOU 窗口。

受控 transport 保持 TLS verification，关闭 redirects、隐式环境代理与 SDK/HTTP 隐藏 retry。
全局 SOCKS5 默认关闭，仅通过顶层 `network.proxy.enabled: true` 显式启用；启用后目标 DNS 统一远端解析，失败不回退直连；
配置、Apprise 限制与兼容边界见[代理指南](../network-proxy.md)。该设置不进入历史 routing snapshots 或 hash，
不改变 Matrix E2EE、设备 pins 与出口请求限制。
不允许明文 room mutation 或越权 key-sharing。device/one-time keys 在网络 upload 前持久化。
`timeout_seconds` 默认 `30`，`max_concurrency` 只能为 `1`，lease 必须严格满足
`delivery_lease_seconds > timeout_seconds + 5`，默认 lease `120`。
同步 SDK SQL 和 full-sync 处理可能超过异步 timeout，关闭必须等物理 drain；
grace 取消不是 hard kill，也不承诺硬 wall-clock 或 process-memory 上限。

身份、双指纹 pins 与 Olm state 持久保留，每次 attempt 的 Megolm session 则是新的。
transaction ID 由 durable delivery ID 稳定派生，只在同一设备、endpoint 和 server 缓存范围内减少重复。
进入 room send 后超时或断连可留下 `unknown`，远端也许已收到；仍是 at-least-once，
不是 exactly-once。不推断接收者已解密或已读。

## Onboarding And Run-Only Credentials

新增脚本面向**已有 MXID**，不注册账号：
`PYTHONPATH=src python3 scripts/matrix_onboard.py -c PATH [--credentials FILE] [--target-id ID] [--trust-mode {sas,tofu}] [--resume [--migrate-tofu]]`。
凭证默认 `runtime/matrix-onboard/credentials.json`，唯一 Matrix target 自动选择，多个时提示选择；
client 从 target 推导，没有 `--client-id`。`--help` 不读取配置、凭证或 SDK，也不访问网络。
新状态省略 `--trust-mode` 默认 SAS，显式 `tofu` 才选首次全 room TOFU。
恢复时省略参数遵循已保存版本，v1 为 SAS，v2 为 TOFU；显式模式与版本冲突在修改凭证或访问网络前拒绝。
模式选择不是转换或 native proof；SAS 失败不自动转 TOFU，不提供 TOFU 到 SAS 转换。
nio HTTPS discovery 后先展示并明确确认 origin，再隐藏输入密码；login 禁用 crypto initialization，
返回的专用 device/token 和持久高熵 pickle key 先落盘，再输入既有 room 并授权 provision 唯一 engine store。
两种模式都不发送 room data/group keys，不自动 join/create、切换加密、test-send 或启动 Runtime，也不创建/打开 inbox。

**显式 TOFU：**

首次完整观察在保留 TLS、精确 `whoami`、joined/encrypted-room 与 raw signed device-key 检查后，
自动信任 room 内全部当前 joined-member devices，包括发送者账号的 sibling devices，
只排除精确 sender `(user_id, device_id)`，不按 device ID 字符串批量排除。
不发送 Request/native SAS Start、不比对 emoji、不等待 peer confirmation，也不执行 cross-signing。
joined-user roster 包括 query 明确返回空设备 map 的成员；接收设备的双 key baseline、pins 与 SDK trust
在同一个 crypto SQLite 事务中原子提交。已有 revoked、ignored、blacklisted、deleted 或冲突 keys 不会被恢复为可信。
独立人工 `MatrixTrustProof` 语义不变，人工双指纹不是 TOFU onboarding 的 fallback 或完成替代方式。

**TOFU 是本地首次使用信任，不是远端相互身份认证。** TLS、`whoami` 与有效自签名不能证明首次观察中的
成员/设备就是预期的人；首次认错或中间人攻击可能把错误 keys 固定为可信 baseline，
本流程没有独立可信渠道比对来消除首次信任风险。

TOFU 的 baseline、pins、SDK trust 原子提交前一直保持 `provisioning`；提交后才进入 `verifying`。
第二次 fresh exact coverage 与 HTTP、SDK/SQL physical drain 完成后才发布 `ready`；
成员/设备增减或 keys 变化只会失败，不补录、不重新学习 baseline。
ready 不是登录成功、provider 健康、送达或持续 liveness 声明。

**SAS，新状态默认：**

bot 按精确 `(user_id, device_id)` 串行向各待核验设备发送带毫秒时间戳、声明 `m.sas.v1` 的 to-device Request；
同一 user/device/transaction 的 Ready 也包含 `m.sas.v1` 后才进入 native SAS。
native initiator 或 responder 两种角色都可用；同时 Start 按 `(user_id, device_id)` 字典序保留较小方的 Start，
只允许替换未确认、未冻结的 initiator candidate，不能在 Accept/Key 或人工 prompt 后替换 proof。
双方比较全部七个 emoji，一致后双方明确确认。范围覆盖 joined members 的全部
nondeleted devices，包括自己的 sibling devices，只排除精确 sender `(user_id, device_id)`；
fresh 核对仍有效的既有双 key pins 与 SDK trust 完整授权可复用，包括 legacy/no-row store 中合法的人工本地 pins；
v1 本身不证明这些 pins 来自 native SAS。pins 为 store-global，public SAS session 入口在 client authentication 前、
每次 coverage 在 peer I/O 前，均拒绝同一 store 任意 room 的已持久化 TOFU row，不只检查当前 room。
TOFU 授权不能作为 native proof，不能仅给 `sas` flag 就放行。
用户确认须与真实完成的 native commitment/MAC、精确 transaction/peer/Ed25519、fresh signed Curve25519 绑定，
再在既有 SQLite 边界原子写入双 key pin 与 SDK trust；server-signed keys 本身只是 candidates。
ordinary production trust guard 与独立人工 `MatrixTrustProof` 语义不放宽，人工双指纹不是 onboarding fallback。
两个 native confirmation orders 均由同一 proof 约束，不能把发送成功、UI 输入或注入 store 当成协议完成；
自动发起不等于自动验证或授信。

本地 [flow](../../src/relay_engine/infrastructure/matrix_onboarding_flow.py) 与
[exchange](../../src/relay_engine/infrastructure/matrix_onboarding_exchange.py) 管理 Request/Ready/Done，
native commitment/MAC 仍交给未改动的 provisioned fixed build SDK，不表示 upstream nio 原生支持 modern framework。
native trust completion 后发送 Done 并等待同一 peer/transaction 的 Done；两者是不同阶段，Done 本身不能授信。
仅 SAS 的 Ready wait 与 peer Done wait 当前各为 `30` 秒，native SAS timers 仍由 SDK 控制；
限额到期请求取消并等待 physical drain，不承诺硬 wall-clock deadline。
没有 legacy direct-start fallback、QR、in-room verification、cross-signing、key backup 或自动授信。

SAS 组件的安全诊断为 `Verification [reason] phase=... origin=... cancel_code=...`，区分阶段与 `local`/`peer`，
只显示 allowlisted cancel code 或 `none`。本地 `timeout` 不是 peer Cancel；`peer_canceled` 须实际收到绑定 flow 的 Cancel，
malformed control 导致的 `protocol_canceled` 也不表示收到 Cancel。其他 Matrix/网络失败仍可报告安全的 `Matrix [category]`。
客户端没有提示不能证明对端取消或自动协议 fallback；排错不分享 raw SDK logs、凭证、完整 URL 或 payload。
TOFU 不执行 SAS 阶段。控制台 sender/ready 文案描述 retained/selected mode 的信任与 fresh validation，
不宣称所有流程都做 SAS；`prepare_device()` 与 `compare_emoji()` 提示只用于 SAS 的待核验设备。

SAS 凭证使用 `schema_version: 1`，TOFU 使用 `schema_version: 2`，版本编码模式，不增加 schema 3 或模式字段。
两者保留 `phase`、`client_id`、`target_id`、`homeserver`、`user_id`、`device_id`、`access_token`、
`pickle_key`、`room_id`、`crypto_store_path` 字段；阶段依次为 `login_pending`、`authenticated`、`provisioning`、`verifying`、`ready`。
SAS 在 provision 后进入 `verifying`，
只有待核验的 Request/Ready/native SAS/Done flow 完成与最终 fresh signed room-device coverage 均通过，才发布 `ready`；
发布还须等待 physical drain。新增设备须补验证，changed keys 阻止完成。
两种模式的 `ready` 都不是登录成功、provider 健康、送达或持续 liveness 声明。
已有状态要求显式 `--resume`，精确字段与恢复操作见[运行手册](../matrix-e2ee-runbook.md#私有凭证与显式恢复)：

- `login_pending` 没有响应 credentials，远端 session 可能已创建；拒绝静默重登，须先由操作人员对账处理。
- `authenticated` 保留登录后可继续 room/provision；`provisioning` 只恢复完整既有 store，missing/partial/corrupt 或 wrong-key 不删除重建。
- v2 `provisioning` 可以完成尚未提交的首次 baseline；若 SQLite 已提交而 JSON 尚未推进，只严格验证原 baseline。
- v2 `verifying`/`ready` 必须已有 baseline，缺失即失败，不能重新学习；只验证原 roster、设备和双 keys。
- v1 `verifying` 复用同一身份与 fresh 核对仍有效的既有合法双 pin/SDK 授权，不额外证明其 native 来源；缺授权的 peers 使用新 nonce 的 flow，store 中任意 TOFU row 均阻止 SAS。
- 两种模式的 `ready` 重验前都先持久退回 `verifying`，重验与 physical drain 后才重新发布。
- 取消或意外错误不发布未完成的 ready，保留同一身份与进度，physical drain 后才释放文件/crypto 所有权。cleanup fatal 不被取消或预期 Matrix 错误掩盖；已有首个 fatal 保持其身份。

v1 ready 文件保留既有 SAS/manual `run` 策略；普通 v1 `--resume` 继续 SAS，不隐式转换。
显式 `--resume --migrate-tofu` 在文件锁内转换保留状态，复用同一 target/client、room、user/device、token、
pickle key、crypto store 与合法 pins，不重新登录或重生 keys；这是唯一显式 v1 到 v2 转换，
与 `--trust-mode sas` 同用或单独 `--migrate-tofu` 均为 exit `2` 的用法错误。
v1 `ready`/`verifying` 转换时回到 v2 `provisioning`，不再作为旧 ready 使用；
不确定的 `login_pending` 拒绝转换。baseline 仅允许首次初始化一次，已有 v2 baseline 必须原样验证。
已有 v2 重复给转换 flag 按普通 TOFU 恢复处理，不重新执行 v1 转换或退回 `provisioning`；
恢复、重启或重复转换都不能扩大、替换或重建已提交的 baseline。
不提供反向转换，不能只改 JSON 版本或选择 SAS 把 TOFU baseline/pins 重解释为 native SAS 证据。

SAS 不持久化或重放旧 handshake transaction IDs；仍缺授权的 peers 使用新 nonce 的 flow。
合法 native trust 后，Done 缺失、格式错误、迟到或中断不撤销已持久化 pins，但失败的本次流程不发布 `ready`。
fresh `--resume` 可复用仍有效的双 key pin/SDK trust；同一 credentials/device/pickle key/store 必须保留，changed keys 仍 fail closed。

JSON 不保存密码、私钥或 pins，不复制其他 SDK store；同一 token/device/pickle key 与唯一 crypto store 直接交给 engine。
凭证目录 `0700`、文件与锁 `0600`，校验 effective UID 并拒绝 symlinks/hardlinks。
原子替换凭证文件，稳定 sibling onboarding lock 位于 crypto 目录之外且不删除/替换；
crypto 仍只允许 `crypto.db`、`owner.lock`、WAL/SHM。JSON 与 SQLite 没有跨文件原子事务，不支持旧 crypto clone 恢复。

`run --matrix-credentials FILE` 仅接受 ready 与精确 target/client/crypto-path binding，
按既有环境引用名构造进程内 mapping，冲突 ambient values 或承载不同值的 aliases 均拒绝。
不修改 `os.environ`、YAML 或 historical snapshots；完整配置验证仍要求其他引用的环境名称和运行 secrets。
未给此 flag 时原有 environment-only 路径不变，手工 operator commands 也不消费该文件。
v2 credentials context 还返回 typed `RequiredMatrixRoom`，v1 则为 `None`。
v1 不自动增加 TOFU required-room intent，但 store 中任何已存在 baseline 仍须执行，不能用旧凭证绕过。
默认 Runtime 将这项私有 intent 绑定到默认 session factory；仅同一 connection 与规范化 crypto path 匹配时，
才向 `NioMatrixSession` 传入精确的 `required_room` 参数，并在准备发送时要求 baseline 存在。
这不增加 YAML、环境字段或 snapshot 内容，也不改变注入 `SessionFactory` 的 kwargs 契约。
原 mapping-only API 保留，但只拿 mapping 不能传递 required-room intent；默认 Runtime 使用完整 context。

整体应用入口负责 credential lock、登录、设备验证、physical drain 与 ready 发布；
直接调用低层入口时，调用者仍须拥有 onboarding files，并在完整验证与 drain 后才发布 ready/释放锁：

两个入口的 keyword-only `trust_mode` 均为 `MatrixOnboardingTrustMode | None = None`；
该 domain alias 为 `Literal["sas", "tofu"]`。`None` 在新状态选择 SAS，恢复时遵循已保存版本。

| API | 结果与边界 |
| --- | --- |
| `application.matrix_onboarding.complete_matrix_onboarding(binding, credentials_path, prompts, *, resume=False, migrate_tofu=False, trust_mode: MatrixOnboardingTrustMode \| None = None)` | Await for retained `MatrixReady` in either mode; owns the credential lock through selected-mode verification, physical drain and durable publication. |
| `application.matrix_onboarding_login.login_matrix_onboarding(binding, files, prompts, *, resume=False, migrate_tofu=False, trust_mode: MatrixOnboardingTrustMode \| None = None)` | Await for `MatrixVerifying` in SAS; TOFU returns `MatrixProvisioning` before baseline work, or `MatrixVerifying` when resuming that phase, including a withdrawn ready. Never ready; no room baseline commit at this layer. |
| `infrastructure.matrix_onboarding_tofu.onboarding_tofu_session(settings, room_id)` | Async context manager yielding `MatrixTofuSession`; owns existing crypto state and HTTP/SDK/SQL drain. |
| `infrastructure.matrix_onboarding_tofu.MatrixTofuSession.coverage(*, initialize=False)` | Await for `RoomTofuBaseline`; `initialize=True` explicitly migrates and initializes only if absent, otherwise compares the committed baseline. Default requires an existing baseline. |
| `application.matrix_credentials.matrix_credentials_context(config_path, credentials_path)` | Return `MatrixCredentialsContext(environment, required_room)`: a process-local mapping and v2 `RequiredMatrixRoom`, or `None` for v1. No `os.environ` mutation. |
| `application.matrix_credentials.matrix_credentials_environment(config_path, credentials_path)` | Preserved `Mapping[str, str]` return type; returns only the context's environment, not required-room intent. |
| `domain.matrix_trust.RequiredMatrixRoom(connection, crypto_store_path, room_id)` | Immutable typed intent scoped to connection, normalized store path and exact room; not serialized into configuration or snapshots. |
| `application.matrix_runtime.create_matrix_session(options, connection, *, proxy=None, required_matrix_room=None)` | Return `MatrixSession`; lazily constructs Nio and binds the required room only when connection/store match. |
| `infrastructure.matrix_session.NioMatrixSession(options, connection, *, ssl_context=None, proxy=None, required_room=None)` | Inert handle; `required_room` is an optional room-ID string. No state/network until send. |
| `infrastructure.matrix_preparation.prepare_matrix_room(client, state, connection, *, required=False)` | Await for `PreparedMatrixRoom`; boolean `required=True` rejects an absent baseline before sharing or room send, while any present baseline is always enforced. |
| `application.matrix_onboarding_verification.verify_matrix_onboarding(settings, room_id, prompts)` | Await for `MatrixVerificationReport`; called by the v1/SAS complete path, with store-global TOFU guards, fresh coverage, native verification for pending devices and physical drain. Doesn't publish credentials. |

## Operator And State Contracts

原有独立手工 CLI 为 `matrix provision / inspect / devices / trust / untrust`，完整 flags 与例子见
[运行手册](../matrix-e2ee-runbook.md)。此模式由操作人员提供专用 token/device，不执行 login/password/SAS，
也不替代 onboarding 完成。各模式都不实现账号创建、OAuth、cross-signing、server key backup 或 Matrix backup/rekey/import。
不得复用已发布 E2EE keys 的 Element device 或复制其他 SDK 状态。

provision 先验证精确 `whoami` 与 fresh remote device absence，才在新空私有目录建 account。
只有显式 `--resume` 能在不确定 upload 后重用完整既有身份，不能重生 keys；
本地 `shared` 而远端身份丢失必须人工处理。`inspect` 的 shared marker 仅为本地 SDK 状态。
`devices` 只列 authenticated candidates，`trust` 必须独立核对完整未分组 Base64 Ed25519 与
Curve25519，不能盲抄 server query。active pin 变更须先离线 `untrust`，再 fresh 人工核验；
pin、SDK keys/trust 原子提交，失败回滚。`untrust` 幂等，但不能撤回已分享的历史 keys。
这些手工操作不扩充 TOFU room roster；手工 retrust 也不能使与冻结 baseline 不同的 keys 合法。

network commands 选择 client 与 target；offline `inspect/untrust` 只选择 client，
无需 room secret 或 HTTP，但仍解析该 client 的五个连接环境值，包括非空 token。
离线 token 可已撤销。无关 secrets、plugins 与 inbox 均不需要。
所有 operator commands 均不发送 room data 或 group keys，provision 仅可上传公共 device/one-time keys。
成功报告允许公共身份和指纹，不包含 homeserver 完整 URL、token、pickle key 或 payload。

应用 API 位于 [application/matrix_operations.py](../../src/relay_engine/application/matrix_operations.py)：

| API | 结果与执行方式 |
| --- | --- |
| `provision_matrix(selection, *, resume=False)` | Await for `MatrixIdentityReport`. |
| `inspect_matrix(selection)` | Synchronous offline `MatrixIdentityReport`. |
| `matrix_devices(selection)` | Await for `MatrixDevicesReport`. |
| `trust_matrix(selection, proof)` | Await for `MatrixDeviceReport`. |
| `untrust_matrix(selection, user_id, device_id)` | Synchronous offline `MatrixUntrustReport`. |

`selection` 为 `MatrixOperationSelection(config_path, client_id, target_id=None)`；
网络 API 要求 target，`proof` 为 `MatrixTrustProof(user_id, device_id, ed25519, curve25519)`。
这些短流程拥有各自的 state lock 与 cleanup，不启动 Runtime。

crypto 目录独立使用 `0700`，其 `crypto.db`、`owner.lock`、WAL/SHM 使用 `0600`，
绑定 Linux effective UID，不接受 symlinks/hardlinks 或其他文件。
稳定 lock 保持至 HTTP/SQL physical drain，`WAL + FULL`、SDK schema `2` 与 identity version `1`
均受验证。crypto schema v1 保持原格式；TOFU 使用精确 additive crypto schema v2，
只由 onboarding 在同一 `owner.lock` 下显式迁移，普通 open 不迁移。
room row version 仍为 `1`，包含 canonical roster/device arrays，并以 triggers 拒绝覆盖、更新与删除。
crypto schema 与私有 credentials schema 是独立版本，不得只改 JSON 版本来转换。
未知或不完整格式 fail closed。维护前停 Runtime，锁忙不覆盖，不删除锁文件。

## Recovery Risks

**`db backup` 只备份 inbox，不备份 crypto。不能恢复旧 crypto-state backup 后沿用同一设备。**
即使 SQLite/schema/pickle 校验通过，合法旧状态回滚仍可能造成 Olm ratchet rollback/key reuse，
adapter 没有这种 rollback 的检测机制。旧副本仅用于取证或历史，不能自动恢复续跑。
保留当前 state 与持久高熵、至少 32 字符的 pickle key；丢失、损坏或回滚后须人工取得
新专用 device、新 state，并由接收方明确核验新发送身份，再建立本地接收 pins，不自动修复。

恢复 inbox 前停止/drain 全部 writers，使用 Online Backup 而不是 live `.db` copy，
保留**当前** crypto state，不能随 inbox 一同回滚。
禁止 stale clones、live path swaps、forks、不合作 writers、替换 `owner.lock` 或 reset 数据。
恢复及重试可能重复发送，必须对账。设备修正后的历史 DLQ 走既有 inspect/requeue，保留 IDs/history，
旧 requeued ID 为 no-op；requeue 不直接发送，但 live workers 可立即处理。
这条人工修正路径适用于普通 manual rooms；它不授权接受变更后的 TOFU roster 或 baseline keys。

## Verification And Limits

当前组件证据范围是 Python `3.14.7/Linux`、合成 TLS loopback 与独立 nio receiver 的真实
Olm/Megolm 加解密，不是 live provider 或 UI 互通批准。可核对现有测试定义：

- [Source behavior](../../tests/sources/test_polymarket_top10.py) 与
  [boundaries](../../tests/sources/test_polymarket_boundaries.py)：有序 IDs、A-B-A、metadata 抑制与错误拒绝。
- [Generic parsing](../../tests/sources/test_polymarket_generic_parsing.py) 与
  [evidence](../../tests/sources/test_polymarket_generic_evidence.py)：两种数组形式、Decimal 报价、结构与可用性分离、原始计数及子项错误隔离。
- [Summary selection](../../tests/sources/test_polymarket_summary_selection.py)、
  [per-parent fallback](../../tests/sources/test_polymarket_summary_fallback.py) 与
  [byte budgets](../../tests/sources/test_polymarket_summary_budget.py)：通用结构选择、子项恢复、rank/title-only 边界与完整 block 预算。
- [Date ladders](../../tests/sources/test_polymarket_date_ladders.py)、
  [date evidence](../../tests/sources/test_polymarket_date_evidence.py) 与
  [time API](../../tests/sources/test_polymarket_date_time_api.py)：固定 aware 时间的日期语法、时区冲突、边界、原始节点及过期选择。
- [Numeric ladders](../../tests/sources/test_polymarket_numeric_ladders.py)、
  [quantities](../../tests/sources/test_polymarket_numeric_quantities.py) 与
  [numeric evidence](../../tests/sources/test_polymarket_numeric_evidence.py)：精确 Decimal 数值语法、独立家族证据、共同窗口与相邻 pivot 选择。
- [Summary delivery](../../tests/application/test_polymarket_summary_delivery.py)：合成十父项覆盖五类、恢复子项与重复 ID 排除，loopback HTTPS 经 durable intake、routing 和 fake Client 核对 Source、持久化与投递正文相等，不是 live Matrix 验收。
- [Durable checkpoint](../../tests/application/test_polymarket_checkpoint.py)：原子 intake、持久 baseline，以及重启后同 IDs 的价格、kind、日期节点变化不改写既有 pending 正文。
- [CLI provision](../../tests/application/test_matrix_operator_provision.py)：专用身份、upload 不确定恢复与离线 inspect。
- [CLI device trust](../../tests/application/test_matrix_operator_devices.py) 与
  [rotation](../../tests/application/test_matrix_operator_rotation.py)：逐设备双 key、真实解密与撤销后再授权。
- [Session device gates](../../tests/infrastructure/test_matrix_session_devices.py)：未知、changed 与跨用户 ID 冲突拒绝。
- [Onboarding login resume](../../tests/application/test_matrix_onboarding_login_resume.py)：保留登录、显式恢复及重验前撤回 ready。
- [Mode selection](../../tests/application/test_matrix_onboarding_modes.py) 与
  [store assurance](../../tests/application/test_matrix_onboarding_mode_assurance.py)：默认/显式模式、按版本恢复、转换幂等及任意 room TOFU row 对 public SAS session/coverage 的阻断。
- [Real CLI modes](../../tests/unit/test_matrix_onboard_cli_modes.py)：cold flags、默认省略模式时的 SAS、显式两种模式、按版本恢复与修改凭证/网络前的冲突拒绝。
- [TOFU resume](../../tests/application/test_matrix_onboarding_tofu_resume.py)、
  [roster](../../tests/application/test_matrix_onboarding_tofu_roster.py) 与
  [keys](../../tests/application/test_matrix_onboarding_tofu_keys.py)：提交/checkpoint 间隙、不重建 baseline、成员/设备/双 key 变化拒绝。
- [TOFU conversion](../../tests/application/test_matrix_onboarding_tofu_conversion.py) 与
  [denials](../../tests/application/test_matrix_onboarding_tofu_denials.py)：显式 v1 转换保留身份且不复活既有拒绝状态。
- [Room schema](../../tests/infrastructure/test_matrix_room_schema.py)、
  [baseline reads](../../tests/infrastructure/test_matrix_room_reads.py) 与
  [atomic denials](../../tests/infrastructure/test_matrix_room_denials.py)：精确迁移、malformed baseline 与信任原子回滚。
- [Runtime binding](../../tests/application/test_matrix_tofu_runtime_binding.py) 与
  [roster gates](../../tests/application/test_matrix_tofu_runtime_roster.py)：默认工厂私有 intent、missing/malformed baseline、device-less users、query/signature 拒绝及 manual 策略不变。
- [Frozen-room sends](../../tests/infrastructure/test_matrix_room_sends.py)：新增已 pin 成员、设备增减和手工 repin 后仍拒绝变化。
- [Run-only credentials](../../tests/application/test_matrix_credentials_validation.py)：非 ready、绑定、ambient conflict 与 aliases 拒绝。
- [Modern handshake](../../tests/application/test_matrix_onboarding_modern_handshake.py) 与
  [native roles](../../tests/application/test_matrix_onboarding_modern_roles.py)：Request/Ready/native SAS/Done、双角色与同时 Start 排序。
- [Modern binding](../../tests/application/test_matrix_onboarding_modern_binding.py)、
  [controls](../../tests/application/test_matrix_onboarding_modern_controls.py) 与
  [diagnostics](../../tests/application/test_matrix_onboarding_verification_diagnostics.py)：精确 peer/flow、控制帧拒绝、Done 失败时保留合法 native pins 与安全失败诊断。
- [Modern resume](../../tests/application/test_matrix_onboarding_modern_resume.py) 与
  [modern coverage](../../tests/application/test_matrix_onboarding_modern_coverage.py)：中断后新 flow、不重放旧控制帧及 fresh coverage。
- [Native SAS](../../tests/application/test_matrix_onboarding_verification.py) 与
  [coverage](../../tests/application/test_matrix_onboarding_verification_coverage.py)：真实密码学交换、本人其他设备与 fresh coverage。

这些链接标明当前组件自测范围，不是此文档执行了这些测试或最终验收的证明。
既有加密 loopback 证据不证明本次 bounded summary 变更已完成 QA；本文不新增执行结果或 live Matrix 验收结论。
peer fixtures 手工实现控制帧，围绕真实、未改动的 provisioned native SDK 密码学交换运行，不是真实 Element X 客户端。
Matrix 对 same-user to-device 与 cross-user 优先 in-room 的建议是 SHOULD，不是 MUST；
当前 SAS 组件只有 exact to-device/device-key SAS，没有 in-room/cross-signing 或 legacy direct-start fallback。
控制帧实现不证明所有跨账号 Element X 场景可用；live Element X `26.09.1`、实际 account/provider 与其他平台未验收。
Web trust/cross-signing 不会自动传给专用 Python `relay-engine` device/store。
验证可区分跨用户相同 device ID，但不会解除 native delivery sharing 的碰撞限制，发送仍可 fail closed。

验收入口按实际 surface 分离，命令与证据边界见
[运行手册](../matrix-e2ee-runbook.md#7-超时关闭与验收限制) 与
[测试手册](../../tests/manual/README.md#matrix-onboarding-pty-acceptance)：

- [matrix_onboard_sas_flows](../../tests/manual/matrix_onboard_sas_flows.py) 提供 PTY helpers
  `complete_native()` 与 `interrupted_sas_resume()`，不是独立 acceptance runner；目前没有新的 SAS runner 命令。
  real CLI mode tests 使用这些 helpers；测试定义与 TOFU runner 的结果都不是完整验收或真实 Element UI 证明，TOFU 也不证明 SAS。
- [matrix_onboard_acceptance](../../tests/manual/matrix_onboard_acceptance.py) 驱动真实 PTY no-SAS 登录、
  baseline 提交前后中断、重复 resume 和显式 legacy 转换；随后经 mapping-only seam 与真实 Client factory
  交接同一 store，由两个 native peers 解密，包括 own-account sibling。它不启动 Runtime，也不覆盖所有 Runtime/DLQ/malformed cases。
- [matrix_tofu_runtime_acceptance](../../tests/manual/matrix_tofu_runtime_acceptance.py) 通过真实默认
  `run --matrix-credentials` 检查缺失 v2 baseline 的 `send_permanent` DLQ 与零 shares/room writes，
  有效 baseline 包含 device-less joined member 的解密，以及随后已 pin outsider 加入被拒绝。
  两个 daemon 都在 DLQ 后继续运行，并在单次 `SIGTERM` 后正常 exit `0`。
- [polymarket_matrix_acceptance](../../tests/manual/polymarket_matrix_acceptance.py) 是独立 legacy/manual 场景，
  不使用 TOFU baseline；19 项限定检查覆盖榜单、optional-detail 标题兜底、重启、unknown ACK、
  人工 trust/requeue、独立解密、持久历史与子进程来源。

两个 TOFU runners 的临时状态、TLS 文件和安全 JSON 报告位于 `runtime/`，不保存秘密或终端录屏。
其他 denial、key-change、malformed baseline 与 migration/rollback cases 属于上述 focused tests，
不是某一个 runner 全覆盖的结果。最终 gates、源码/工件身份与结果须绑定当次执行记录，
不从入口存在、本文链接或既有 SAS/manual trust 验收推定 PASS。
没有本功能的 10k stress 结论，旧 Phase 8 的 PASS、负载结果与 candidate 批准不能继承。
既有记录中的公开 Gamma 只读 probe 为 connect timeout，没有获取数据；当时真实 Matrix credentials
缺失，未进行真实 login/send/trust。Python `>=3.12` 是声明要求，当前环境未提供 Python `3.12`；
实际解释器证据仅为 `3.14.7/Linux`。外部接受性验收待完成，其他 Python、平台和 UI 仍未验证。

### Prior Gamma Evidence (2026-11-26)

上段 connect-timeout probe 是更早的记录，保留其原有结论。后续接口评估引用了以下文档，
本次文档更新没有重新联网或运行 provider 验收：

- [Events reference](https://docs.polymarket.com/api-reference/events/list-events)
- [Gamma OpenAPI](https://docs.polymarket.com/api-spec/gamma-openapi.yaml)
- [OpenAPI form/explode rules](https://spec.openapis.org/oas/v3.0.3.html#parameter-object)

此前取得的上游文档将 `exclude_tag_id` 描述为 integer-array query；默认 form/explode
序列化使用重复 keys。文档未完整保证 OR、missing-tag 语义或 filter-before-limit 行为。

后续评估于 2026-11-26 约 14:23 至 14:27 Asia/Shanghai 获取的有限 live samples 中，
原十条有六条 distinct excluded events，剩四条 eligible originals；sports 命中五条、crypto 一条、
games 四条，命中有交集。服务端过滤响应为十条，无配置的 banned IDs，保留原四条并加入原边界以下六条；
样本符合 active/open/unarchived 与 volume 降序。games-only 没有独立证据，pagination control 也不是原子快照。
这些先前样本不是本次调用、live acceptance 或上游永久 OR/filter-before-limit 保证。
完整 page 校验仍是客户端合同；允许 missing/null/empty tags 不证明上游分类完整。
