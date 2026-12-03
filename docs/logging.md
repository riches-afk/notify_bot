# 日志操作指南

日志用于定位阶段和关联工作，**SQLite durable inbox 才是已接收工作及其状态的事实来源**。
日志是有界、有损的观察，不是任务队列或无损审计记录。文档入口见[文档导航](README.md)，
启停、状态查询、DLQ 与恢复命令见[运行手册](operating-runbook.md)。

## 输出配置与文件安全

`engine.log_level` 默认 `INFO`；`engine.log_file` 省略或为 `null` 时，引擎向 stderr 输出
结构化 JSON。配置文件后，该文件是**唯一的引擎 JSON 输出位置**，常规报告、运行阶段、
周期 metrics 和诊断记录均不再复制到 stderr。这不改变外部、root 或 SDK logger 的既有行为。

将以下片段合并到 `runtime/` 下的操作配置中；它不是完整配置：

```yaml
engine:
  log_level: INFO
  log_file: 'runtime/logs/relay.jsonl'
```

相对路径按进程**工作目录**解析，不按 YAML 所在目录解析；源码操作从仓库根目录执行。
由运行用户预先准备私有、可写的 `runtime/logs/`，建议目录权限 `0700`、创建时使用 `umask 077`。
已有目录须核查所有者与权限，不使用共享目录或符号链接，不通过放宽权限解决错误。

- 文件采用 UTF-8 JSONL，每行一条 JSON，追加打开，不截断旧内容。
- Runtime 不自动创建父目录，也没有自动 rotation 或文件大小上限；日志不受 inbox retention 清理。
- 新文件权限为 `0600`；已有文件保留原权限，不会自动收紧，须自行核查所有者与访问权限。
- 空白或含 NUL 的路径、符号链接或硬链接端点、目录和 FIFO 等非普通文件会被拒绝。
- 日志使用独立目录，不放入 Matrix crypto 目录；当前数据库及其 WAL/SHM/journal、
  runtime owner 目录内的任何路径也不能用作日志文件，包括 `owner.lock`、`snapshot.json`。
  不得覆盖或删除这些工件来绕过检查。

`config check` 只校验日志路径的配置形态，不验证父目录存在、可写或文件能安全打开，也不创建日志。
日志文件在 Runtime 取得所有权后、允许流水线工作前打开；打开失败时 CLI 退出 `1`，
stderr 输出 `invalid runtime configuration`，不附路径或操作系统错误原文。
更早的参数、配置或所有权错误可能发生在 logger 建立前，不能要求启动失败总有 JSON 或日志文件。

Controller command errors are reported to stderr even before an engine log exists. They retain
`result`, `category` and `next_action`, with an additive `diagnostic` for the observed local
cause and effects. Lifecycle reports may include a separate `log_reference` to captured
launch output; it is not the configured engine JSON sink and does not prove the child is ready.
Diagnostic paths are safe relative display references; unavailable details are omitted,
not evidence of success or rollback. Typed `os_cause` values do not contain raw OS errors.
The [controller guide](notify-bot-ctrl.md#controller-diagnostics-and-local-repair) explains
the fields, permission examples and exact-`y` repair preview/receipt on stderr. Share only
reviewed, necessary fields; controller diagnostics do not enable payload or SDK tracing.

## 选择级别

常规引擎记录按 `DEBUG < INFO < WARNING < ERROR < CRITICAL` 阈值过滤，仅减少输出，
不改变重试、DLQ、持久化或退出码。配置不支持 hot reload，修改级别或路径须停止、drain 后重启。
显式 `llm.debug: true` 的调用诊断独立于此阈值，见下文。

| `engine.log_level` | 保留的级别 | 用途与盲区 |
| --- | --- | --- |
| `DEBUG` | 全部五级 | 短时排错，增加白名单阶段细节，输出量更大；隐私限制不变。 |
| `INFO` | `INFO` 及以上 | 日常默认，包含正常阶段、操作报告和周期聚合。 |
| `WARNING` | `WARNING` 及以上 | 关注失败、重连和积压，隐藏正常进展与 INFO 聚合。 |
| `ERROR` | `ERROR`、`CRITICAL` | 隐藏可恢复失败等 WARNING，不能据此判断来源或重试正常。 |
| `CRITICAL` | 仅 `CRITICAL` | 也会过滤 ERROR；当前路径不保证产生此级别记录，不适合常规监控。 |

## 读懂观察与隐私边界

按 `event_id` 关联处理，再按 `delivery_id`、`target_id` 查看各目标尝试。
阶段的 `succeeded` 必须结合该阶段含义阅读：发送调用正常返回后仍需结果落库，
落库操作成功也可能只是保存失败结果，不能当作所有目标已送达或远端已读。
重试、终态和不确定发送须对照持久化队列与 DLQ 历史；没有 ERROR 不等于投递成功。

`engine.log_level: DEBUG` 仅增加安全 ID、数量、内容种类和实测耗时等白名单细节，不是原始协议跟踪。
日志时间可能是观察时间或批次发布时间，不是远端收取时间；不能据此推算单条工作的端到端延迟，
未测量的耗时也不是 `0`。取消或缺少完成记录不证明事务已回滚。
Apprise 的 Boolean 失败不能证明 HTTP 状态、Retry-After 或远端消息 ID。

**除下述用户显式启用的 LLM 调用诊断外，即使 DEBUG，也不得记录请求/响应正文、完整消息或
payload、授权值、token、凭证、完整 URL，以及预期 SDK 错误字符串原文。** 配置 ID 本身也不能含秘密。
仅使用可信插件；引擎白名单与 SDK 日志保护不是第三方日志或 traceback 的沙箱。
分享记录前人工核查，只保留时间、退出码、安全类别及必要的关联 ID。

### LLM 完整调用诊断

根 `llm.debug` 是严格布尔值，默认 `false`，与 Source `options.debug` 无关。
关闭时继续抑制 owned SDK/HTTP logger，保留现有安全报告与错误；引擎 DEBUG 不会开启正文记录。
显式设为 `true` 后，同一次 logical call 通过 `call_id` 关联以下完整调用记录：

- 完整 system/user prompts 与实际请求参数；每次实际 HTTP attempt（含 SDK 重试）带 attempt ordinal，
  不把配置的 `max_retries` 当作已发生次数。
- 收到的完整 response/error body，不截断；实际 HTTP status、安全 headers 与实测耗时。
  没有 HTTP response 的错误明确标记，不编造 status、body 或 provider/SDK metadata。
- 可用的 model、response ID、usage、finish reason 和 provider extras，只记录实际返回或观察到的数据，
  不补造缺失信息。
- 调用成功、失败、超时或取消的终态；预期 SDK 失败的底层异常链保存在终态
  `payload.sdk_errors` 中，错误正文与凭据先脱敏，公开 `LlmError` 仍只含安全信息。

每条记录包含 `stage`（`call`、`request`、`response`、`result`）、`timestamp_ms`、`duration_ms`、
node 和 `call_id`；HTTP 尝试另带 `attempt_no`。`body` 保留完整正文，`payload` 保留解析后的内容。
`body_complete: false` 表示响应正文读取中断；非 UTF-8 正文用可逆的 Latin-1 表示，并注明 `body_encoding`。
同次调用的记录在调用结束后统一脱敏、按观察顺序写入，以遮蔽稍后响应中识别出的凭据回显；
调用进行中尚未写出记录，不代表没有发起请求。不同调用仍按各自 `call_id` 关联。

Runtime 使用既有配置的 JSON sink，不受 `engine.log_level` 阈值过滤；独立 `open_llm()`
向 stderr 输出相同记录 schema 的 JSON。凭证、授权和 cookie 值始终脱敏，包括认证 header
及 `Cookie` / `Set-Cookie`；普通 prompt/response 内容按设计完整保留，可能包含敏感信息。
此 opt-in 仅放开 LLM 调用正文与 provider 元数据，不改变其他日志、inspection 或安全 `LlmError` 的边界。

### Polymarket 可选详情解析回退

默认 Runtime 的 `parent_parse_fallback` 是 ERROR，`error_code=optional_details_invalid`，
表示 `polymarket_top10` 的可选详情存在格式缺陷。受影响条目可能只保留排名和标题，
健康子项仍可提供详情；部分恢复不代表所有原始数据均有效。
普通分类不确定、缺少报价、空 markets、日期过期或详情预算省略本身不是此类解析错误。
这条报告不等于整轮采集失败；即使榜单未变、没有生成新事件，也可能出现，且不单独触发重复投递。
它受级别阈值过滤，不携带原始解析数据，也不证明摘要已投递。

### Polymarket 标题精简回退

可选 `llm_summary` 的预期调用失败、独立超时或结果校验失败，报告
`code=summary_shortening_fallback` 并保留当前父事件原文，其他事件的有效精简继续使用。
每个失败父事件至多一条有界 ERROR，只报告该事件的首个确定问题。
默认 Runtime 使用既有 JSON sink、级别过滤和有界 observation buffer；
`CRITICAL` 会过滤此记录，显式 opener 的 reporter 输出由调用方负责。

详情只含配置的安全 `source_id`、固定 `fallback: true`、枚举 `stage` / `failure_code`、
静态字段类别、有界 parent/child 显示位置、数量和实测耗时，未观察值保持 `null`。
`parent_slot` 指原榜单位置，`parent_count` 为 `1`，`child_count` 为当前事件在预算分配前的已选子项数（最多 `3`）。
JSON 语法位置可含行列，不含片段。独立服务的 `LlmError` 仅提供安全 `code` 和可选
`status_code`；不能据此推断 SDK attempts、退避时间或远端执行次数。
这条安全回退报告即使在 DEBUG 下也不记录标题、prompt、模型输出、上游或 provider response IDs、
model metadata、完整 URL、凭证、原始异常、校验输入或 traceback。
显式开启 `llm.debug` 时，完整调用信息由上述调用诊断记录输出。
provider 会收到全部已选 market labels，即使其详情随后被共享预算省略；开启完整调用诊断也会记录这些 labels。

该逐事件回退本身与 `parent_parse_fallback` 独立，不增加 source-fetch failure 计数或更新 last-success。
所有成功替换与原文回退确定后才分配共享预算；缓存只复用标题替换，当前观察仍须重新分配。
最终必需标题基底超限会使整轮失败且不推进 checkpoint，不能当作成功回退。
回退后的摘要成功提交后仍走既有 `poll_ok`；日志本身不证明入库、投递或模型语义正确。
启动配置与凭证预检错误不属于此回退，外部取消、storage、observer 和编程异常仍传播。
超时后须等待 physical drain，实测耗时可能超过默认八秒；正常模式下回退已提交后，
相同有序 IDs 不再调用模型，因此没有新报告不证明 provider 已恢复。
配置与恢复边界见[配置指南](configuration-validation.md#polymarket-llm-title-shortening)
和[运行手册](operating-runbook.md#polymarket-标题精简)。

## 输出故障与日志维护

缓冲满或诊断记录校验、编码不通过时可能丢日志，不会因此删除 inbox 中的持久化工作。
INFO 周期聚合包含 `observation_records_dropped_total`、`diagnostic_records_dropped_total`
和 `logging_failures_total`，可辅助判断观察缺口。进程计数重启归零，不是数据库历史累计或远端成功数；
阈值过滤或输出故障使聚合不可见时，不能把缺少记录理解为计数为零。

运行中已知的写入、flush、关闭错误仅尽力计数，不递归写日志；文件故障不会回退到 stderr。
故障期间或最后一次聚合后的错误可能无法报告，计数不是完整故障审计。
持续监控日志空间及采集链路，尤其是 DEBUG 或 `llm.debug: true` 期间。

日志 I/O 在事件循环外串行执行。停止时须等待实际 SDK、数据库和日志 I/O 收尾，即物理 drain；
宽限期到期或重复取消不能跳过它。归档、替换、截断日志或修改输出路径前，
先停止 Runtime，等待 drain 和进程退出，再处理文件并正常重启；不要在线交换正在使用的路径。

## 实际排错顺序

1. 核对解释器、代码版本、工作目录和操作配置，记录退出码及安全错误类别。
   启动失败先查配置、目录所有权与权限；`config check` 成功不证明文件能打开或 provider 可用。
   For controller errors, read `diagnostic.code`, `resource`, `stage` and `operation` before
   acting on `next_action`; check `effects` and the repair receipt for changes already made.
   A pending observation or unknown exit remains unproven. Use `process status`, `wait`
   or `recover` as directed, without deleting locks or replaying a failed command.
2. 无日志或无新增内容时，检查 `engine.log_file`、相对路径基准、级别阈值、空间与采集链路。
   不另起第二个 Runtime，不删除 `owner.lock` 或修改数据库来试探日志。
3. 按[运行手册](operating-runbook.md)执行只读 `status`、`health`、`queue list`、`dlq list/show`。
   结果写到 stdout，不启动 Runtime、不创建日志或缺失数据库。`status` 成功只说明数据库读取有效；
   `health` 检查近期运行观测与数据库可读性，不代表来源、SDK 或 provider 健康。
   运行观测失效时仍应查看数据库 gauges。
4. 需要细节时，在获准维护窗口停止并 drain，切到 DEBUG 后正常重启唯一 Runtime。
   按工作 ID 和阶段关联，结合丢弃、写入失败计数及队列/DLQ 判断缺口；常规排错只使用安全字段。
   LLM 完整调用诊断须另行显式设置 `llm.debug: true`，仅切换引擎 DEBUG 不会开启。
   通用 `ws_json` 没有 replay/checkpoint，`gap_risk` 只表示可能丢失，不证明已恢复。
5. 处理后按同样启停流程恢复 INFO，并将启用过的 `llm.debug` 恢复为 `false`，继续观察队列、DLQ 和空间趋势。
   DLQ 重投是写操作，应按运行手册另行评估，不能作为检查日志的步骤。
