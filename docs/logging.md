# 日志操作指南

本指南面向已有授权配置的操作人员。日志用于定位运行阶段和关联工作，
**SQLite durable inbox 才是已接收工作及其状态的事实来源**，日志不是任务队列或无损审计记录。
完整启停、所有权和恢复步骤见[运行手册](operating-runbook.md)。

## 1. 配置输出位置

`engine.log_level` 默认为 `INFO`。`engine.log_file` 可省略或设为 `null`，默认只向
stderr 输出结构化 JSON。设置文件后，引擎 JSON **仅写文件**，包括常规报告、运行阶段、
周期 metrics 和诊断记录，不再复制到 stderr。
直接使用引擎 logger 时，显式提供的 stream 仅在未配置文件时保留原有输出行为；
配置文件后会忽略该 stream，不写入、不 flush，也不关闭它。
这只选择引擎 JSON 的输出位置，不改变外部、root 或 SDK logger 的状态及既有保护范围。

将以下片段合并到自己的操作配置，保留其他配置项；这不是完整配置：

```yaml
engine:
  log_level: DEBUG
  log_file: './logs/relay.jsonl'
```

相对路径按进程**工作目录**解析，不按 YAML 所在目录解析。源码命令从仓库根目录执行，
并始终使用相同的工作目录和预期配置。Runtime 不创建日志父目录。

由运行用户先确认 `./logs` 尚不存在，再在既定工作目录准备私有目录：

```bash
umask 077
mkdir -m 700 ./logs
```

若目录已存在，先核查它确实由运行用户拥有、私有、可写，且不是符号链接或共享目录；
不要直接套用创建命令或放宽权限。日志使用独立目录，不放入数据库 runtime owner 目录
或 Matrix crypto 目录。准备目录和检查配置都不需要启动 Runtime，**不要为检查日志另起第二个 `run`**。

- 文件采用 UTF-8 JSONL，每行一条 JSON，以追加方式打开，不截断已有内容。
- 新文件权限为 `0600`；已有文件保留原权限，不会自动收紧，须自行核查访问权限。
- 空白或含 NUL 的路径被拒绝；符号链接、硬链接端点和目录、FIFO 等非普通文件也被拒绝。
- 当前数据库及其 WAL/SHM/journal、runtime owner 目录内的路径不能用作日志文件，
  包括 `owner.lock` 和 `snapshot.json`。不要覆盖或移除这些工件来绕过检查。

下面只检查配置，不启动流水线。`PATH` 是待替换的操作配置文件名，不是 shell 环境变量赋值：

```bash
PYTHONPATH=src python3 -m relay_engine config check -c PATH
```

`config check` 只校验日志路径的配置形态，不验证目录存在、可写或端点可安全打开，
也不创建日志。文件在 Runtime 取得所有权后、允许流水线工作前打开；打开失败时退出 `1`，
stderr 固定输出 `invalid runtime configuration`，不附路径或操作系统错误原文。
CLI 参数、配置或所有权等更早阶段失败时，logger 可能尚未建立，仍可能使用 stderr，
不能要求每次启动失败都有 JSON 或日志文件。

Runtime 负责日志级别选择和文件 sink 的生命周期。显式 opener 即使接收 `diagnostics` observer，
也不创建或持有引擎 JSON logger、文件 sink，进入 context 不会自动启动采集、路由或投递任务。
调用方仍须显式运行 worker/session，并负责 observer 的收集与输出。

## 2. 选择级别

阈值按 `DEBUG < INFO < WARNING < ERROR < CRITICAL` 过滤，作用于所选的输出位置。
提高阈值只减少输出，不改变重试、DLQ、持久化或退出码。

| `engine.log_level` | 保留的级别 | 操作建议与盲区 |
| --- | --- | --- |
| `DEBUG` | 全部五级 | 短时排错，增加白名单阶段细节；不会解除隐私限制，输出量更大。 |
| `INFO` | `INFO` 及以上 | 日常默认，可观察正常阶段变化、操作确认和周期聚合；不含 DEBUG 细节。 |
| `WARNING` | `WARNING` 及以上 | 关注失败、重连或积压等警告，但会隐藏正常进展和 INFO 聚合计数。 |
| `ERROR` | `ERROR`、`CRITICAL` | 会隐藏可恢复失败等 WARNING，不能据此判断来源和重试是否正常。 |
| `CRITICAL` | 仅 `CRITICAL` | 连 ERROR 也被过滤；不保证当前运行路径会产生此级别记录，不适合作为常规监控设置。 |

`repository` 的 `operation=recover_expired_claims` 常规报告在 `affected=0` 时为 `DEBUG`，
默认 `INFO` 下不可见；`affected>0` 仍为 `WARNING`。这只调整空恢复报告的级别，
不改变启动或周期恢复扫描的调度、恢复行为及指标计数；周期 metrics 仍为 `INFO`。

级别不是每个业务状态的完整清单。没有 ERROR 不等于投递成功；日志为空也可能只是被阈值过滤。
配置没有 hot reload，修改级别或路径须按维护窗口停止、等待 drain，再由正常启动流程重启。

## 3. 看懂记录及 DEBUG 边界

常规记录使用固定类别和安全字段。可按已有的 `source_id`、`event_id`、`route_id`、
`delivery_id`、`target_id` 与 `attempt_no` 关联来源、路由、目标及尝试；不适用的字段可能为 `null`。
优先沿 `event_id` 查看处理，再沿 `delivery_id` 和目标查看尝试，不能把一个目标的结果当作所有目标的结果。
这些是引擎工作关联信息，不提供原始外部事件 ID、checkpoint/cursor 或远端消息 ID。

DEBUG 诊断记录另含 `run_id`、`processor_id`；诊断关联 ID 只接受 `1..64` 个 `[A-Za-z0-9_-]` 字符。
超长或不支持的配置/引擎 ID 在诊断关联中省略为 `null`，不截断，也不改变业务是否接受该 ID。
配置 ID 本身不能含秘密；字符白名单不是秘密检测器。

DEBUG 诊断增加的是**真实观察到的白名单细节**，不是把 INFO 换一个标签。阶段范围包括
启动与收尾、Source `fetch` 调用及流 iterator 推进、入站与去重、路由和处理决策、投递与结果落库。
`reason=decode`、`reason=mapping` 是安全的失败类别，不是独立协议跟踪或逐步解码/映射记录。
细节限于安全 ID、数量、内容种类及明确测量的阶段耗时，不包含消息正文；未测量的字段保持 `null`。

读时间时须区分三件事：

- 常规记录的 `timestamp_utc` 是批次发布时间，包括 DEBUG 级别的空恢复报告；
  它不是每条工作的发生时间或来源端时间，常规报告也不因级别为 DEBUG 而增加 `run_id`。
- 诊断记录的 `timestamp_utc` / `timestamp_ms` 是应用发出观察时的时间，不是批次写出或远端收取时间。
  纯路由/处理决策在 evaluation 返回后才被观察，不是 processor 进入时间。
- `duration_ms` 只表示用 monotonic clock 明确测量的阶段耗时；未提供的耗时不是 `0`，
  不能用同批记录的时间差推算单条处理或端到端延迟。

### 关键阶段与字段语义

下表用 `component.stage` 指代两个 JSON 字段的组合，不是新增字段。
`outcome=succeeded` 必须结合阶段和 `reason` 阅读，不能统一理解为消息已成功发送。

| 观察点 | 实际含义 | 不能据此推断 |
| --- | --- | --- |
| `acquisition.connect` | `started` 表示开始一次获取流 iterator 的尝试。 | 连接已建立或收到订阅 ACK。 |
| `acquisition.fetch` / `acquisition.frame` | 分别观察 `fetch` 调用或 iterator 推进；正常返回时 `item_count` 是批次事件数。`frame` 观察的是批次获取边界。 | 原始网络 frame 数、字节数或协议交互明细。 |
| `ingest.admit` 的 `succeeded` / `ingest.commit` 的 `started` | `item_count` 都是本次提供的事件数；`reason=checkpoint` 仅说明批次 `has_checkpoint=True`。 | 已插入数量、checkpoint 值或 cursor 已推进。 |
| `ingest.commit` 的 `succeeded` / `skipped` | 正常返回的 `succeeded` 记录中，`item_count` 是新增事件数；另发 `skipped`、`reason=duplicate` 时，`item_count` 是提供数减新增数。 | 重复事件又被插入，或 checkpoint 本身的内容。 |
| `ingest.commit` 的 `unknown` | 取消或存储异常时，应用没观察到确定的提交结果。 | 已回滚；取消后 queued `COMMIT` 仍可能成功。 |
| `routing.processor` | `processor_id=processor-N` 中 `N` 是处理链 ordinal，不是插件名；保留（`succeeded`）时 `content_kind` 为返回种类，丢弃（`skipped`）/错误（`failed`）时为输入种类。保留时的 `changed` **只比较内容种类是否变化**。 | 同种类正文是否改变，或单个 processor 的耗时。 |
| `routing.route` 的 `unknown`、`reason=limit` | `item_count` 是因 trace 上限而省略的决策数。 | 未执行的路由数或被丢弃的业务事件数。 |
| `routing.fanout` | `reason=request` 的 `item_count` 是请求的 intents 数；`reason=storage` 表示完成调用正常返回，数量仍是请求的 intents 数。 | 实际新增 delivery 数或已发送数量。 |
| `routing.route` 的 `reason=storage` | 路由失败记录调用正常返回的 ACK。 | 路由成功或已进入 DLQ 的精确时刻。 |
| `delivery.send` 的 `succeeded` | Client 发送调用正常返回，尚待结果落库。 | 已取得持久化 ACK、远端已读或所有目标成功。 |
| `delivery.settle` 的 `succeeded`、`changed=true` | 存储调用返回 Boolean `True` 的 ACK；`reason=response` 对应成功结果请求，`destination` 对应失败/拒绝请求，`timeout` 对应不确定失败请求。 | `succeeded` 一定表示业务发送成功，或已安排某个重试/DLQ 时间。 |
| `delivery.settle` 的 `skipped`、`changed=false` | 存储调用返回 `False`，CAS 未接受该状态更新。 | 这次结果已写入或重试状态已改变。 |
| `lifecycle.configuration` | logger 建立后记录配置已接受。 | logger 建立前的配置解析过程也有日志。 |
| `lifecycle.preflight` | session context 成功进入后才给出的 ACK。 | 独立测量的 preflight span 或 provider 健康。 |
| `lifecycle.cleanup` | session 资源收尾边界，包含 SDK close。 | 仅表示 workers 已停止，或文件 sink 已关闭。 |
| `lifecycle.drained` | 流水线/session 收尾边界的观察。 | logger 已 drain/关闭、owner 已释放或进程已退出。 |
| `maintenance.retention` | `started` 记录的 `item_count` 是请求的批次上限，当前为 `100`；正常返回的 `succeeded` 记录中，`item_count` 是已移除的 parent families 数。 | 两种数量相同，或已清完全部历史记录。 |
| `maintenance.metrics` | 实际只读 probe 正常完成后的观察，包含 reader 打开、采样与关闭的耗时。 | provider 健康或后续时刻数据库仍可读。 |

上述两个维护阶段没有单独的取消/失败完成 ACK；缺少正常返回记录不能当作回滚证明。

数据库操作 ACK 只说明观察到相应调用正常返回，不能据此编造实际重试间隔、
下一次发送时间或进入 DLQ 的精确时刻。重试和终态须结合持久化队列及 DLQ 历史确认。
Apprise 的 Boolean 失败也不能证明 HTTP 状态、Retry-After 或远端消息 ID。

**即使 DEBUG，也禁止记录请求/响应正文、完整消息或其他敏感 body、授权值、token、凭证、
完整 URL，以及预期 SDK 错误字符串原文。** 它不是原始 request/response trace，不能完整重放数据，
不承诺零丢失审计，也不证明 SDK 或通知平台健康。
仅使用可信插件；引擎白名单和现有 SDK 日志保护不是任意第三方日志或 traceback 的沙箱。
提交工单时仍须人工核查，只提供时间、退出码、安全类别及必要的关联 ID。

### Polymarket Optional-Detail Fallback

`polymarket_top10` 的 consumed parent header 或 markets container 解析失败时，
受影响 parent 只保留 rank/title。子 market 缺陷独立恢复，健康兄弟项仍可提供通用详情；
部分恢复的 parent 仍报告一次原始 ordinal。`unknown` 可展示完整问题与实际结果报价，
没有可展示项或详情预算不足时才只保留 rank/title。普通分类不确定、metadata disagreement、
缺少报价、空 `markets`、日期全部过期与预算省略不是 parse ERROR；格式错误的报价、
数组长度不匹配或非法子项 volume 仍报告，即使其他子项成功恢复。具体选择与预算见
[Source Contract](decisions/polymarket-matrix-e2ee.md#generic-compact-selection)。

Source 可接收 `on_parse_fallback` callback，只传一个 `int` ordinal，范围 `1..10`，表示该次
API parent 顺序中的位置，不是上游 event/market ID。每个 parent 每次 fetch 最多报告一次，
在 HTTP cleanup 完成后、ordered-ID unchanged 短路之前报告。因此即使这次不生成新事件或
checkpoint，也能观察到 malformed optional data；这不触发重复投递。

- 默认 polling/streaming application factory 将 callback 绑定到既有 `PollingReporter`，
  发出 `PollingReport`，`code=parent_parse_fallback`，keyword-only `parent_ordinal` 为 `1..10`，
  `reason=None`、`backlog=None`。既有 telemetry 再交给 owned JSON writer，不另建日志队列。
- JSON 记录为 `ERROR`，固定 `error_code=optional_details_invalid`；除常规固定 envelope 与 code 外，
  只带配置的 `source_id` 和 `parent_ordinal`，不携带上游身份或解析数据。与其他 owned JSON 一样，
  它受 `engine.log_level` 过滤，并写入当前选择的 sink：配置 `engine.log_file` 时仅写文件，
  否则写 stderr；`CRITICAL` 会过滤它。
- 未提供 callback 时，Source 使用标准库 module logger 发出固定 ERROR，通常可在 stderr 看见，
  也可由调用方 logger 捕获；它不调用 `basicConfig`，不重配 root 或 SDK logger，也不保证进入
  engine JSON/file sink。提供 callback 后走 callback 路径，不再额外发这条直接日志。
- supplied custom registry/factory 保留 Source 构造和输出所有权，可显式绑定 callback；
  默认组合不会替换其 factory 或事后修改 Source，否则仍使用上述直接 module ERROR。

该报告本身不增加 `source_fetch_errors_total` 或 `source_fetch_success_total`，也不更新
last-success timestamp。正常 `poll_ok` 仍只在既有 commit 成功返回后发出，计数与更新时间的
原有语义不变。报告进入既有有界、有损 observation buffer，沿用丢弃和已知 sink failure 计数，
不是 durable audit，也不证明摘要已投递。

这条路径即使在 DEBUG 也不记录 upstream IDs、title、body、payload、URL、`str(ValidationError)`、
`errors()` 或 traceback。分类/渲染 domain 不写日志；`SourceBatch`、plugin SPI 和注入
`SessionFactory` 契约不变。这里只恢复预期的 optional parse failure，不吞任意编程或 sink 故障；
cancellation、storage error、unexpected fault 及 physical drain 保持既有契约。

## 4. 缓冲、写入和容量

常规观察记录和诊断记录使用分开的有界缓冲，独立的诊断缓冲最多 `1024` 条，
不会挤占常规观察缓冲。各缓冲满会丢相应日志记录，不会因此删除 inbox 中的持久化工作。
单条诊断 JSON 编码后的上限为 `4096` bytes，包含行尾换行；超限记录会被丢弃，不截断字段。
独立缓冲与单条编码上限属于诊断记录约定，不适用于所有 DEBUG 日志；空恢复报告仍走常规缓冲。
日志缺一段不能直接判定消息丢失；反过来，有一条阶段日志也不等于整个业务流程完成。

周期聚合日志为 INFO，可查看诊断丢弃计数和 `logging_failures_total` 等写入失败计数；
常规观察丢弃使用 `observation_records_dropped_total`。诊断记录使用独立的
`diagnostic_records_dropped_total`，合计细节缓冲溢出、校验或编码拒绝造成的丢弃。
这些进程计数重启归零，不是数据库全历史累计，也不是远端成功数。
提高阈值会隐藏 INFO 聚合，缺少聚合输出不代表计数为零。

日志打开、写入、flush 和关闭在事件循环外串行执行；停止时仍要等待实际 I/O 完成，
重复取消不能跳过物理 drain。只关闭引擎自己打开的文件，不关闭 stderr 或调用方提供的 stream。
已知写入、flush、关闭错误只作 best-effort 计数，不递归写日志；
配置的文件在运行中发生故障时，不回退到 stderr 或调用方 stream。
输出故障或最后一次聚合之后的错误可能来不及报告，计数不等于完整故障审计。

配置文件输出后，按文件 sink 评估引擎 JSON 的存储和采集量；未配置文件时，
则评估 stderr 或显式 stream 的收集链路。DEBUG 会增加输出量。
**没有自动 rotation 或 size cap**，日志目录不受 inbox retention 清理。
持续监控空间。人工归档或切换前，停止 Runtime 并等到 drain 和进程退出，
再处理旧文件或修改路径，重启后重新打开文件。不要在线替换、截断或交换正在使用的路径。

## 5. 实际排错顺序

1. 确认解释器、代码版本、工作目录和 `PATH` 指向预期配置，记录退出码及安全 stderr 信息。
   启动失败先检查配置和目录权限；`config check` 成功不代表文件可打开，更不代表凭证或 provider 可用。
2. 文件缺失或没有新增内容时，核对 `engine.log_file` 是否为 `null`、相对路径基准和级别阈值。
   不通过启动第二个 Runtime、删除 `owner.lock` 或修改数据库来试探日志。
3. 使用下列只读命令核查持久化状态，再决定是否需要 DEBUG。
   `DEAD_LETTER_ID` 须替换为列出的实际记录 ID；没有记录时跳过 `show`。

```bash
PYTHONPATH=src python3 -m relay_engine status -c PATH
PYTHONPATH=src python3 -m relay_engine health -c PATH
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50 --status retry
PYTHONPATH=src python3 -m relay_engine dlq list -c PATH --limit 50
PYTHONPATH=src python3 -m relay_engine dlq show -c PATH DEAD_LETTER_ID
```

这些命令将检查结果写到 stdout，与 Runtime 的引擎 JSON 日志分开；它们不启动 Runtime，
不打开或创建配置的日志文件，也不初始化缺失数据库。
`status` 成功只说明数据库读取有效；`health` 结合近期运行观测与数据库可读性，
不是来源、SDK 或 provider 健康检查。运行观测失效时仍应查看数据库 gauges。

4. 需要细节时，在获准维护窗口停止并 drain，设为 DEBUG 后按正常流程重启唯一 Runtime。
   按工作 ID 和阶段观察点定位问题，区分应用观察时间、批次时间和实测耗时；不要索取正文或原始异常。
5. 输出仍有缺口时，核查空间、文件权限、所选输出的收集链路和丢弃/写入失败计数，
   再用 queue/DLQ 对照持久化工作。通用 `ws_json` 没有 replay/checkpoint，
   `gap_risk` 表示可能有缺口，不是已测丢失数量或已恢复证明。
6. 处理后按同样启停流程恢复 `INFO`，继续观察队列、DLQ 与空间趋势。
   重投是写操作，不是检查日志的步骤；须按[运行手册](operating-runbook.md#6-dlq-检查与受控重投)另行评估。
