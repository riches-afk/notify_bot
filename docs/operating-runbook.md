# Operating Runbook / 运行手册

本手册面向已有授权配置的操作人员。当前引擎为单进程 `asyncio` + SQLite，
已接收工作、路由和投递历史以数据库为准。能力概览见 [README](../README.md)，
专题入口见[文档目录](README.md)。

## 1. 准备配置、路径与凭证

使用已准备好依赖的 Python `>=3.12` 环境，从仓库根目录执行下列源码命令。
只有已安装在预期环境中时，才把 `PYTHONPATH=src python3 -m relay_engine`
替换为等价的 `relayctl`；各命令应使用同一工作目录、配置和预期版本。

- `PATH` 是操作 YAML 的替换标记，不是给 shell 的 `PATH` 环境变量赋值。
- `DEST` 是位于已有父目录中的新备份文件名；`DEAD_LETTER_ID` 从 DLQ 查询取得。
- 实际文件名需要时加引号。相对路径按**进程工作目录**解析，不按 YAML 所在目录解析。
- 操作配置、数据库及 sidecars、锁、日志、凭证和备份均放在 `runtime/` 下；
  受版本管理的示例仍在 `configs/`，不要直接拿示例 provider 地址运行。

启动前核对 `storage.sqlite_path`、启用的 Sources/Clients、路由与真实接收目标。
数据库父目录必须已存在、可信、由有效运行 UID 拥有且私有可写，不能允许组或其他用户写入；
使用支持 SQLite WAL 锁的可靠本地持久存储。路径中的符号链接、硬链接数据库不被接受，
运行中不切换数据库路径。数据库和备份含消息内容，须限制访问。

保留稳定的 Source/Client/route/target IDs、兼容插件及目标引用含义。
同一接收目标的凭证轮换不能变成把原 target 指向另一接收者。
Source 凭证用 `${ENV:NAME}` 引用；Apprise 的 `destination.url_env` 保存环境变量**名称**，
其值为 URL。环境名称示例见 [.env.example](../.env.example)。**`.env` 不会自动加载**，
这些实际值由进程环境或 secret manager 注入。
Matrix 直接读取各 client 的受管身份文件，不使用全局 Matrix 环境映射或凭证选择。
根 `matrix.base_path` 默认 `runtime/matrix`，`matrix: {}` 有效，根须预先存在且为当前 UID 所有的 `0700` 目录。
This existing-root requirement applies to direct mutating provider operations. The
controller may offer explicit first-use creation of a needed root only when no Matrix
clients, including disabled clients, are registered; it never recreates existing identity crypto.
`run/start/login/resume` 按需创建 `credential/`、`crypto/` 子目录，目录 `0700`、文件 `0600`；
已有身份丢失 crypto state 时拒绝重建。自动生成的 ID 为须引用的 uint64 十进制字符串，路径由 ID 派生，
详情和首次 bootstrap 见 [Matrix 手册](matrix-e2ee-runbook.md#2-受管身份与只读检查)。
不要把 token、授权值或完整 URL 写入 YAML 字面量、日志、终端记录或工单。

```bash
PYTHONPATH=src python3 -m relay_engine config check -c PATH
```

`config check` 只读校验 YAML、schemas、引用、binder metadata、规范化路由快照，
并读取已登记 Matrix client 的本地 Ready 文件与绑定；其他插件仍检查所需环境名称。
不解析其他秘密值、不调用工厂、不加载 Matrix SDK、不打开 inbox/crypto DB、不创建目录或访问网络，
但可能导入受信任的插件 Entry Points。缺失 Matrix 根目录会报错，不由检查创建。
成功不证明凭证有效、代理可用或目标可达。完整配置边界见[配置校验指南](configuration-validation.md)。
以下 placeholder **仅用于示例的只读检查**，不能用于 `run` 或其他 provider 操作：

```bash
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

全局 SOCKS5 仅在显式启用时生效，不支持的绑定会拒绝启动，代理失败不回退直连；
支持范围、凭证与 TLS 边界见[代理指南](network-proxy.md)。
Matrix 身份、设备信任与专用启动方式见 [Matrix 手册](matrix-e2ee-runbook.md)。

## 2. 运行、停机与崩溃恢复

固定 workspace 的后台启停、配置选择与恢复观察见
[notify_bot_ctrl 操作指南](notify-bot-ctrl.md)。以下命令保留原有前台运行方式。

For controller local setup failures, inspect the concrete diagnostic and
[exact-`y` repair plan](notify-bot-ctrl.md#controller-diagnostics-and-local-repair).
Eligible setup covers controller storage, the selected database parent and any needed
Matrix root before launch; reload checks candidate prerequisites before stopping the old launch.
Consent is bound to the selected configuration. Lost historical database parents or stable
locks are refused, and failed or partial repair preserves changes in its receipt for inspection.
Only successful apply and cleanup permit a safe setup recheck, then the original command
once; there is no automatic restart or side-effect replay. Direct engine `config check`
and `run` do not acquire controller repair prompts.

Linux inbox 所有权锁只协调 Runtime 与 `db migrate`，不能阻止显式 API openers、DLQ 写操作
或任意 SQLite 写入者。先识别所有写入者，**绝不删除或替换 inbox `owner.lock`**，
即使运行观测已过期；锁的 inode 必须稳定保留到实际收尾完成。
Matrix 终结删除仅在证明实例完全停止并持根独占 gate 后清理该 ID 的锁，
不清理根 gate、退休记录或 inbox 锁，详见[删除边界](matrix-e2ee-runbook.md#7-列出与终结删除-id)。

```bash
PYTHONPATH=src python3 -m relay_engine run -c PATH
```

`run -c PATH` 先做运行前校验，随后可能创建或迁移所选 SQLite，持久化路由快照，
并启动真实的采集、路由和发送流水线。已有 pending 工作可能立即续跑。
必须使用获准的实际配置和凭证，不使用上述 placeholder。
需要有意单独创建或迁移数据库时，先停止全部写入者，再执行：

```bash
PYTHONPATH=src python3 -m relay_engine db migrate -c PATH
```

`db migrate` 是明确的写操作，不需要 provider secrets、插件或 SDK；不要与 `run` 并行。
只读查询报缺库或 schema 错误时，先查工作目录、路径与版本，不用迁移掩盖选错库。

停机时在前台按 Ctrl-C，或向核实后的所属进程发送 `SIGTERM`。
先停止接纳新工作，再等待收尾和进程退出。重复信号共用首次宽限预算，不重置计时；
**宽限到期只请求取消，不是硬停止期限**。SDK、DB 和日志的实际工作可能更晚结束，
重复取消也须等待这些尾部工作排空，之后才能关闭资源、释放所有权或切换数据库。
不要因超时删除锁、替换文件或把未完成发送标为成功。
正常停机并排空后退出 `0`，致命运行错误退出 `1`，用法错误退出 `2`。

崩溃后先确认旧进程和所有写入者均已停止、存储正常，再以相同数据库、配置和兼容绑定启动。
只恢复真正到期的 claim，等待持久化租约到期与周期扫描，不修改 lease 时间戳。
排队后的 `COMMIT` 即使遇到取消也可能已成功，应以持久状态和 checkpoints 判断。
投递为 at-least-once：不确定发送可记为 `unknown`，远端可能已收到，重试或租约恢复可能重复；
不保证 exactly-once 或严格顺序。

## 3. 冷查询、健康与积压

```bash
PYTHONPATH=src python3 -m relay_engine status -c PATH
PYTHONPATH=src python3 -m relay_engine health -c PATH
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50 --status retry
```

这些命令与 `dlq list/show` 只读打开**已有且兼容**的数据库，可读取已提交的 WAL 数据；
不创建或迁移数据库、不创建 runtime sidecar 或日志文件，不读取 Matrix 凭证、不解析 secrets、不发现插件或 SDK。
Through the controller, help and one-shot cold forwarding also skip controller creation,
repair prompts and operation admission, including `config check` and `matrix lsid`.
The usual explicit/session/saved configuration precedence still applies. `config check`
retains its separate local Ready-file and trusted-plugin validation described above.
`queue list` 省略 `--status` 时查看全部活动工作；可选值为 `pending`、`sending`、`retry`。
queue/DLQ list 的 `--limit` 默认 `50`，范围 `1..1000`，输出安全元数据而非消息正文。

`status` 只要数据库读取有效就退出 `0`，即使 Runtime 已停。
`health` 仅在运行观测通过校验、phase 为 `running`、心跳年龄在 `0..15` 秒内且
只读数据库探测成功时退出 `0`，否则退出 `1`。新鲜观测不是即时存活或 provider 健康证明，
安静的 WebSocket 也不自动表示故障。观测缺失或无效时仍应查看 SQL gauges，不手改 sidecar。

持续观察最老 pending、重试、open DLQ、数据库/WAL 大小和剩余空间。
积压包含 pending events 和 pending/retry/sending deliveries，也包含尚未到期的重试。
达到 soft 阈值后暂停采集或关闭并排空流，routing/delivery 继续处理；低于 soft 后恢复采集，
hard 压力会被报告。阈值不是容量预留，也不保证磁盘或内存的硬上限。
通用 `ws_json` 没有 replay/checkpoint，断连、积压暂停或停机都可能丢失期间消息；
`gap_risk` 表示可能有缺口，重连不等于补采。

排错先记录时间、退出码、安全错误类别及 event/delivery/target IDs。
存储 `busy`、`full`、`io` 错误应检查竞争写入、空间与文件系统，保留 DB/WAL，避免破坏性 SQL。
日志位置、级别和诊断步骤见[日志指南](logging.md)；日志与进程计数不能替代持久状态或远端收取确认。
插件与 Entry Points 是受信任代码，不是沙箱，日志保护不保证任意插件输出都不含秘密。

## 4. DLQ 检查与受控重投

```bash
PYTHONPATH=src python3 -m relay_engine dlq list -c PATH --limit 50
PYTHONPATH=src python3 -m relay_engine dlq show -c PATH DEAD_LETTER_ID
PYTHONPATH=src python3 -m relay_engine dlq requeue -c PATH DEAD_LETTER_ID
```

先用 `list/show` 确认失败来自 routing 还是 delivery，再修正相关凭证或兼容性问题。
`show` 提供安全元数据与有限的尝试历史，并标明截断；不输出消息正文、目标地址或原始错误文本。

`requeue` 会写数据库，校验历史快照 hash/graph、相关当前 Client/target 绑定与 secrets；
routing 重投还需要兼容的历史 Processors。重投保留原 IDs 和完整历史，只重置重试周期，
投递只重投失败目标，不重发已成功的兄弟目标。不能用当前规则兜底或改写历史快照修复不兼容；
应先排空相关工作或执行获准的显式迁移，保持原目标与引用含义。

重投本身不发送，但运行中的 workers 可能立即处理；需要控制发送时点时，先停止并排空相关 workers。
已重投的旧 DLQ ID 永久为 no-op；再次失败会生成新 DLQ ID。
`requeued` / `already_requeued` 退出 `0`；未找到、冲突或已知错误退出 `1`。
DLQ show 未找到也退出 `1`，参数用法错误退出 `2`。

## 5. Online Backup 与恢复

```bash
PYTHONPATH=src python3 -m relay_engine db backup -c PATH --output DEST
```

使用 SQLite Online Backup，源数据库须已存在且 schema 兼容；命令只读打开源库，
不创建或迁移源库，可在 Runtime 运行期间备份已提交工作。
`DEST` 必须是**已有可信本地父目录中的新文件**，留足空间并限制访问，不能是源库别名或已有文件。
**不要单独复制运行中的 `.db`**，也不要覆盖 live DB、WAL、锁或已有备份。

私下记录源配置、工作目录、备份位置、时间和完成结果。正常成功为退出 `0` 及
`{"result": "completed"}`；失败或取消的工件一律不是有效备份，即使文件存在且有内容。
重试要另选新 `DEST`。备份成功或完整性检查通过仍不足以证明待办工作能够恢复；
应核对所选备份自身的 pending 清单、checkpoints 与历史绑定，不能拿另一时刻的 live 状态代替。

**inbox backup 不含 Matrix crypto state 与 pickle key。恢复 inbox 或回退代码时，
必须保留当前 crypto state，绝不能恢复旧 crypto 副本后沿用同一设备。**
状态丢失、损坏或回滚后的身份处置见 [Matrix 恢复说明](matrix-e2ee-runbook.md)，不要清空后复用旧身份。

没有 `restore` CLI。通过新操作配置的 `storage.sqlite_path` 选择恢复工作库，不替换 live 路径：

1. 停止并等待**全部写入者**实际排空退出，包括 Runtime、显式 openers、DLQ 写操作及其他 SQLite 写入者。
   保留原 DB/WAL、配置、工作目录与兼容代码/插件；合作锁不能替代这一步。
2. 保留受保护的成功备份。可让临时操作配置指向备份，再用 `db backup` 和新 `DEST` 建立工作副本。
   新操作配置应保留稳定 IDs、原目标与 secret-reference 含义，继续使用当前 Matrix crypto state；
   不复制旧 runtime sidecar 或 `owner.lock`，由新 Runtime 建立自己的运行状态。
3. 用新配置执行冷 `status`、`queue list`、`dlq list/show`，并在受控只读核对中比较原 pending IDs、
   checkpoints、snapshot hashes 和历史绑定。不要插入替代事件来证明恢复成功。
4. 完成授权配置检查后启动恢复库，可能立即发送。核对 health，并验证**原有 pending IDs 实际继续推进**；
   新输入、文件存在、空库或单独的收取通知均不足以证明恢复成功。
5. 若需回退，先停掉并排空恢复库的全部写入者，再选择保留的原库；核对备份点之后的远端发送，
   数据库回退不能撤回它们。不要同时运行旧库与恢复库，独立文件和锁不能阻止同一工作被重复发送。

## 6. 升级、配置变更与 retention

当前没有 hot reload。维护前核对目标版本的 schema、插件 API、历史快照及 Matrix state 兼容性，
保留私有 Online Backup、原 pending IDs、配置、工作目录和原代码资料，不假定可安全降级。
先停止并排空所有旧写入者，再切换版本、执行 `config check -c PATH`；
只在有意迁移时执行 `db migrate -c PATH`，重启后查看 health/queue/DLQ 和原 pending IDs。
回退前同样先排空新写入者，当前 Matrix crypto state 不随代码或 inbox 回退。

新输入绑定当前路由快照，旧工作继续使用其历史 `route_config_hash`，不能改用当前规则。
单纯轮换 secret 值不会改变该 hash，但快照不固定插件 binary；缺失旧插件、改变 target 或引用含义，
须先排空相关工作或显式迁移，不能重写历史快照或重置数据。

Polymarket Top N 的 `options.top_n` 默认 `10`，仅接受严格整数 `10..100`。
N 控制 `/events` 单次请求数量及通知标题中的数字，实际返回可为 `0..N`，全部按原顺序排名，不 refill 或分页。
保留 legacy plugin key `polymarket_top10` 和既有 source/route IDs；checkpoint v1 与 pending 正文不变，
source options 不进入 routing snapshot。正常模式下，仅改 N 或预算而返回的有序 IDs 相同不会补发或重置 baseline。
`options.event_budget_bytes` 为严格正整数，默认 `500`；启动时共享总预算为该值乘配置的 `top_n`，不随返回数缩小。
默认 Top 10/20/100 为 `5000`/`10000`/`50000` UTF-8 bytes，`500` 不是单个父事件硬上限。
最终纯文本的标题头、排名、标题、链接、统计、报价、换行全部精确计入；先保留所有父事件标题/链接位，
再按排名贪心放入完整详情块，每块可使用全部剩余空间。LLM 关闭时采用同一预算，引擎序列化事件硬上限仍独立生效。
标题精简或原文回退完成后，最终必需标题基底仍超限则整轮失败，不截断、不推进 checkpoint。
回退前移除旧 binary 不支持的 `event_budget_bytes`、`top_n` 及其他字段，再用旧版执行只读 `config check`。
完整字段与观察语义见[配置指南](configuration-validation.md#polymarket-observation-and-dedup)。

Runtime 按 `storage.retention_days` 自动清理符合条件的完整 event family；活动子任务、未关闭的
family DLQ、近期或缺失的完成时间、未结束尝试历史都会保护整组数据。
清理原子删除合资格的 events/deliveries/attempts，保留全部 DLQ markers、snapshots 和 checkpoints。
删除后相关 IDs 失去去重保护；content-window 去重跨时间桶本就较弱，旧重投 DLQ ID 仍是 no-op。
**没有手工 retention 命令，也不自动 `VACUUM`**。清理不保证行数、耗时或磁盘硬上限，
也不自动归还所有文件空间；持续监控 DB/WAL、日志与可用空间，提前安排容量和私有备份。

## 独立 LLM 服务

`open_llm(config_path, *, environment=None)` 是异步 context manager，使用同一 relay 文件中的
`llm`；真实端点、model 与凭证要求见[配置指南](configuration-validation.md#independent-llm-nodes)。
独立进入时只创建本地客户端，不探测 provider、不打开 pipeline 或 SQLite。
默认 Runtime 也会在显式启用 [Polymarket 标题精简](#polymarket-标题精简)时组合此服务，功能默认关闭。
异步接口为 `complete(prompt, *, system=None, node=None) -> LlmReply`，每次只有一条 user 消息和可选 system，
不保存历史、不提供流式输出或工具执行。prompt 和提供的 system 必须是非空白有效 Unicode，接受后原样发送。
`node=None` 使用 `default_node`；显式名称选择对应节点，未知名称报错，失败不自动切换节点。

```python
import asyncio
from pathlib import Path

from relay_engine.application.llm import open_llm
from relay_engine.domain.llm import LlmError


async def main() -> None:
    async with open_llm(Path("runtime/relay.yaml")) as service:
        try:
            reply = await service.complete("Explain why TLS verification matters.")
        except LlmError as error:
            print(f"{error.code}: {error.message} (status={error.status_code})")
            return
        print(reply)


asyncio.run(main())
```

`LlmReply` 提供 `text`、`node`、`finish_reason` 与 `complete`：`stop` 对应 `complete=True`，允许空文本；
`length` 保留部分文本并设为 `False`，null content 转为空部分文本，不自动续写。
可选 `model`、`response_id`、`usage` 只保留可用 provider 数据；`LlmUsage` 的 `prompt_tokens`、
`completion_tokens`、`total_tokens` 各自可为 `None`，不推算缺失总数。repr 隐藏正文、元数据与计数；
业务正文须显式读取 `reply.text`；默认不写入诊断日志，完整调用记录仅由下述显式 opt-in 开启。

预期失败为 `LlmError`，只含安全 `code`、可选最终 HTTP `status_code` 与固定 `message`；
`str(error)` 不含 provider 原文或 SDK 响应。调用方取消和未识别的程序错误继续传播。
配置或凭证预检失败使用 `ConfigurationError`；成功进入 context 不证明凭证有效或 provider 可用。

根 `llm.debug` 是严格布尔值，默认 `false`，与 Source `options.debug` 无关。
显式设为 `true` 才记录完整 prompts、请求参数、实际 HTTP attempts/重试及不截断的 response/error body，
并附实际可用的状态、安全 headers、耗时与 provider 元数据；凭证、授权和 cookie 值始终脱敏，
普通内容可能包含敏感信息。没有 HTTP response 时明确标记，不编造 provider status 或 SDK 元数据。
Runtime 写入既有配置的 JSON sink，独立于 `engine.log_level`；独立 `open_llm()` 向 stderr
输出相同记录 schema。关闭时保留 SDK 日志抑制及现有安全报告、`LlmError`；引擎 DEBUG 本身不会开启正文。
完整字段与隐私例外见[LLM 调用诊断](logging.md#llm-完整调用诊断)。

离开 context 前须停止提交新调用，并等待全部在途调用完成，或逐个 `cancel()` 后
`await asyncio.gather(*tasks, return_exceptions=True)`。服务不登记或自动排空业务调用；
它负责关闭自有客户端，反复取消仍须等待实际关闭完成，不保证并发 close 安全。

`llm.nodes.<node>.max_concurrency` 限制同一服务中所有调用方共享的实际节点请求并发。
`timeout_seconds` 包含排队、网络与 SDK 重试退避，`request_timeout_seconds`
只约束 SDK 网络阶段。超时和取消是协作式的，清理可能超过预算，也不证明 provider 已停止执行。
`max_retries` 只由 SDK 执行，重试可能重复生成和计费，没有远端恰好执行一次保证。
响应由原生库缓冲，没有项目设置的响应字节上限；`max_output_tokens` 不是内存上限。

服务仅直连经证书校验的 HTTPS，不跟随重定向，不使用 `network.proxy` 或环境代理；
同文件启用 pipeline 代理不阻止打开服务。代理兼容性边界见[代理指南](network-proxy.md#当前支持范围)。

## Polymarket 标题精简

先在操作 YAML 配置实际 `llm.nodes`，再为目标 `polymarket_top10` Source 显式设置
`options.llm_summary.enabled: true` 和 `node`。默认关闭，完整字段、共享预算与逐事件回退
见[配置指南](configuration-validation.md#polymarket-llm-title-shortening)。启用意味着 provider
会处理每个父事件标题和全部已选 market labels（每个父事件最多 `3` 个），包括最终被预算省略的详情；
它使用独立服务的直连 HTTPS，不受 Matrix E2EE 或 pipeline 代理保护。

默认 native composition 的 `application.polling.open_polling()` 和
`application.streaming.open_streaming()` 都接受 keyword-only `llm_service`、
`llm_config_path`、`llm_environment`：

- 提供 `llm_service` 时优先借用，opener 不关闭它；调用方保留服务生命周期责任。
- 未提供服务且有启用精简的 native Source 时，必须提供 `llm_config_path`。opener 在构造
  Sources、打开 SQLite 前进入一次共享 `open_llm()` context；缺少路径或凭证预检失败会拒绝启动。
  `llm_environment` 原样转交，`None` 使用进程环境，显式 `{}` 保持空映射。
- 没有符合条件的 native Source 时不为此功能打开服务；supplied registry/factory 负责自己的组合。
  进入 context 不启动采集、推理或 provider 探测，调用方仍须显式运行 session。

默认 Runtime 绑定当前配置路径与其他插件所需的 effective environment；Matrix 各自读取受管身份文件，
不形成全局 credential overlay，也不修改进程环境。显式 opener 调用方须自行传入
借用服务或 owned 路径及所需环境。修改配置、node 或凭证后，按停止、drain、重启流程重新打开。

提示词独立存放于 `src/relay_engine/infrastructure/prompts/polymarket_shortening.txt`。
启用 native 精简时，每次启动在服务、Sources 和 SQLite 创建前读取一次 UTF-8 文本，
同一会话的所有来源与轮询复用它。修改文件后按停止、drain、重启流程生效；运行中不自动重读。
文件缺失、不可读、UTF-8 无效或内容为空会拒绝启动；只读 `config check` 不读取提示词。
使用已安装包时须修改实际部署包内对应的 `prompts/polymarket_shortening.txt`。

精简在详情选择后、预算分配前执行，不预先裁掉详情，也不为构造 prompt 生成超限 `SourceEvent`。
`sources[].options.llm_summary.max_concurrency` 是严格正整数，
默认 `1` 保留按父事件顺序处理，缓存未命中的调用耗时会累加；大于 `1` 时，限制单个来源一次观察内
并发的父事件请求。该本地限制独立于 `llm.nodes.<node>.max_concurrency`，后者仍由同一服务的
所有调用方共享；两者均不提供独立的 provider 速率配额，调高本地值不保证提速。
命中会话缓存时复用已验证标题替换，未命中时独立调用；缓存不保存详情省略选择，始终按本轮观察重新分配预算。
处理工作量随实际返回的父事件数量增长。
每个事件默认八秒预算从取得本地槽位开始，不含本地待接纳队列，
但包含等待 node 并发许可；node 自身超时可更早生效。请求与回复均为
`title` 和 `markets[{id,label}]`，ID 沿用当前父事件内原始子项序号，必须原样返回且顺序一致。
一个 logical call 可含 native SDK 重试，功能自身不重试或补问。
预算到期后须取消并等待该调用实际排空，随后才回退当前事件并释放本地槽位；
physical drain 期间仍占用该槽位。外部取消停止新接纳，取消并排空所有活跃调用后再传播。
不能提前释放单来源执行占用。退出 opener 前先 drain 已接纳的 poll/completion work，再清空标题缓存并关闭自有服务，
反复取消也不能跳过 physical drain。其他已入库投递仍可继续处理。

预期失败只保留当前父事件原文，其他成功事件仍保留精简结果；所有替换或回退确定后才分配共享预算，
无论完成先后，最终按原排名合成一份通知，
正文与 checkpoint 原子提交。checkpoint v1、有序 parent IDs signature、
revision 与 external ID 行为保持原样，LLM 配置和 prompt 不进入 routing snapshot。
并发与预算选项不改变这些存储格式，无需存储迁移。
正常模式的相同有序 IDs 仍在精简前抑制；已提交回退后，provider 恢复或修改 node、prompt、标题
或仅调整预算不会补发。`options.debug: true` 仍为每次有效观察生成新 revision 并采用该 Source 的 `external_id` 去重，
可复用缓存标题并按本轮观察重建摘要，空列表零调用。正常模式 `content_window` 仍按正文弱去重，精简可改变内容 hash。

投递重试和重启续跑复用已接纳的 durable 正文，不重新调用模型。
新会话或进程重启从冷缓存开始，即使再次借用同一个 `llm_service`；推理完成但提交前崩溃则可能再次推理和计费。
将 `enabled` 改回 `false` 只影响未来观察，不重写 pending work。
将 `max_concurrency` 改回 `1` 可恢复顺序调用，也不改变已存 pending 正文。
回退不支持新选项的旧 binary 前须先移除 `llm_summary.max_concurrency`，即使其值为 `1`；
同时移除旧版不支持的其他 `llm_summary` 或根 LLM 字段，再执行旧版只读配置检查。
保留数据库、Source IDs、checkpoints、snapshots 和当前 Matrix crypto state，不重置 baseline 强迫发送。
安全回退报告及其观察限制见[日志指南](logging.md#polymarket-标题精简回退)。
