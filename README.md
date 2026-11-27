# relay-engine

`relay-engine` 是一个消息转发引擎：从 HTTPS 轮询接口或 WSS 实时流采集事件，
按配置过滤、转换内容，再发送到一个或多个通知目标。

## 适用场景

- **API 事件通知**：定时读取接口中的新事件，将符合条件的内容转成通知。
- **实时流告警**：订阅 WSS 事件流，筛选关注的事件并转发。
- **多目标转发**：为同一来源配置不同处理规则，将结果发送给多个接收目标。

## 当前能力

- HTTPS JSON 轮询与 WSS JSON 流采集，支持配置字段映射并保持 TLS 校验。
- 按配置的正整数 `interval_seconds` 观察 Polymarket 按 `volume24hr` 排序的 parent events，
  支持服务端按配置的 tag IDs 排除，默认 `debug: false` 时仅在榜单有序 IDs 变化时生成完整摘要。
- 按关键词或 JSON 字段过滤，支持文本替换、前缀、JSON 模板转文本及紧凑化处理。
- 按规则分发到多个目标，通过 Apprise 发送通知；示例包含 Telegram、飞书目标引用。
- 独立 `matrix_e2ee` 文本投递，强制 E2EE 与逐设备信任；onboarding 新状态默认 SAS、显式选择全 room 一次性 TOFU，另保留独立人工双指纹模式；
  不会降级为 Apprise 或明文，也不改变旧 Telegram、飞书的非 E2EE 行为。
- 全局 SOCKS5 默认关闭，仅显式设置 `network.proxy.enabled: true` 才启用；
  启用后，支持的网络传输统一使用代理与远端目标 DNS，失败不回退直连。
  启用代理时，若仍启用 Apprise 则拒绝启动；配置与兼容边界见[代理指南](docs/network-proxy.md)。
- 使用 SQLite 持久化已接收事件、发送状态和尝试历史，支持重启后继续处理待办工作。
- 按目标独立重试，支持死信队列（DLQ）检查与受控重投。
- 提供前台运行、状态与队列查看、在线备份、积压控制和历史数据保留策略。
- `notify_bot_ctrl` 提供命令补全、受限安全历史、统一帮助及后台 start/stop/reload；
  旧 `relayctl` 与源码命令继续可用，详见[控制台指南](docs/notify-bot-ctrl.md)。

## 使用要求

- Python `>=3.12`。已有记录中的验证环境仅为 Python `3.14.7/Linux`，
  不代表其他 Python 版本或平台已验证。
- 依赖由使用者预先准备，具体要求以 [pyproject.toml](pyproject.toml) 为准。
  当前 [pylock.toml](pylock.toml) 仅记录 Python 3.14/Linux 的依赖解析结果。
  控制台使用已提供的 `prompt_toolkit==3.0.52` 与 `wcwidth==0.8.1`；
  managed lifecycle 需要可工作的 Linux pidfd。
- 数据库父目录须由运行用户拥有、私有且可写，位于支持 SQLite WAL 锁的可靠本地存储上。
  权限与存储准备详见[运行手册](docs/operating-runbook.md)。

下面使用源码入口。只有本项目已安装在预期环境中时，才可将
`PYTHONPATH=src python3 -m relay_engine` 替换为等价的 `relayctl`。

## 快速开始

所有源码命令均从仓库根目录执行，使用已经准备好依赖的 Python 环境。

### 1. 查看帮助

```bash
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine run --help
```

### 2. 只读检查示例配置

[配置示例](configs/relay.example.yaml) 展示来源、处理规则和通知目标的关联方式。
所需环境变量名称列在 [.env.example](.env.example)；以下占位值仅用于只读检查：

```bash
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

`config check` 校验 YAML、配置结构、引用和所需环境变量名称，不读取凭证值、
不写 SQLite，也不发起网络请求；可能导入受信任的插件代码。
检查成功不代表凭证有效或目标可达。
默认值和示例值不等于允许值范围；可配置选择与必须保留的有效性、能力和安全边界见
[配置校验指南](docs/configuration-validation.md)。

新增的 [Polymarket → Matrix profile](configs/polymarket-matrix.example.yaml) 独立于上述示例。
其中既有 `top10` 的 `options: &polymarket_options` 示例配置为
`exclude_tag_ids: ['1', '21', '100639']`，只接受严格 ASCII 正十进制字符串 ID，多个 ID 按 OR 排除；
另一个既有 `polymarket_top10` source 可用 `options: *polymarket_options` 复用，无需新增来源。
`debug: false` 时，省略 `exclude_tag_ids` 或用 `[]` 保留完整 legacy 行为。
每轮只保留一次服务端过滤响应中的零至十个 parent events 及原顺序，
不做本地删项、refill、分页或未过滤 fallback；命中排除 ID 或启用时 tags 格式无效会使整页失败。
缺失、null 或空 tags 可保留事件，不证明分类完整。精确文本与完整验证顺序见
[配置校验指南](docs/configuration-validation.md#polymarket-server-tag-exclusions)。
正常模式（`debug: false`）下，有序 IDs 不变时，策略或文本变化不会发送或重置 v1 baseline；
已持久化 pending 内容保持原样，source options 不进入 snapshot。
新 binary 可用 `[]` 或省略字段回滚排除策略；回退旧 binary 前须移除字段及旧版不支持的 `debug`，并执行旧版只读 config check，
保留数据库、source IDs、checkpoints、snapshots 与当前 Matrix crypto state。
[先前 2026-11-26 样本与上游文档](docs/decisions/polymarket-matrix-e2ee.md#prior-gamma-evidence-2026-11-26)
只是有限依据，不是本次调用、live 验收或永久 OR/filter-before-limit 保证。

现有 MXID 的交互式 onboarding、六个 Matrix 环境名称的只读检查及原有手工运维流程见
[Matrix E2EE 运行手册](docs/matrix-e2ee-runbook.md)。`.env` 文件不会自动加载。
可用私有 onboarding 凭证文件供 `run` 消费，也可继续通过进程环境或 secret manager 注入实际值。

### 3. 准备实际运行

**不要用上述 placeholder 凭证或示例 provider 地址执行 `run`。**
另行准备操作配置，确认真实来源、通知目标、环境凭证和 `storage.sqlite_path`，
并满足上述数据库目录要求，再使用下面的运行命令。
操作 YAML、日志、数据库、备份及凭证均放在 `runtime/` 下，受版本管理的示例仍在 `configs/`。
凭证不写入 YAML 字面量；启动前请阅读[运行手册](docs/operating-runbook.md)。

## Current Commands

以下为命令速查，仍需从仓库根目录执行。占位符必须替换后使用：

- `PATH`：另行准备的操作配置文件名，不是给 shell 的 `PATH` 环境变量赋值。
- `DEST`：位于已有父目录中的新备份文件名，不能指向已有文件。
- `DEAD_LETTER_ID`：通过 DLQ 查看命令取得的记录 ID。

实际文件名需要时请加引号。相对 `storage.sqlite_path` 按**工作目录**解析，而非 YAML 所在目录；
各命令应使用同一工作目录和预期配置。

| 命令 | 用途 |
| --- | --- |
| `PYTHONPATH=src python3 -m relay_engine run -c PATH` | 前台采集、处理并发送；可能创建或迁移 SQLite。 |
| `PYTHONPATH=src python3 -m relay_engine status -c PATH` | 只读查看数据库状态及运行观测。 |
| `PYTHONPATH=src python3 -m relay_engine health -c PATH` | 检查近期运行观测与数据库可读性。 |
| `PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50` | 只读查看待处理工作；可加 `--status retry` 等过滤条件。 |
| `PYTHONPATH=src python3 -m relay_engine dlq list -c PATH --limit 50` | 只读列出死信记录。 |
| `PYTHONPATH=src python3 -m relay_engine dlq show -c PATH DEAD_LETTER_ID` | 只读查看死信元数据和尝试历史。 |
| `PYTHONPATH=src python3 -m relay_engine dlq requeue -c PATH DEAD_LETTER_ID` | 校验并重新排队，不直接发送。 |
| `PYTHONPATH=src python3 -m relay_engine db migrate -c PATH` | 显式创建或迁移数据库。 |
| `PYTHONPATH=src python3 -m relay_engine db backup -c PATH --output DEST` | 对已有数据库执行 SQLite Online Backup。 |

`status` 成功只说明数据库读取有效；`health` 结合近期 Runtime 观测与数据库检查，
不是通知平台的健康检查。只读查看不会初始化缺失的数据库。
`requeue` 本身不发送，但正在运行的 workers 可能立即处理重投工作。
不要并行执行 `run` 与 `db migrate`；具体启停、排错和退出码见[运行手册](docs/operating-runbook.md)。

### 交互控制台与后台任务

从源码查看帮助、打开 TTY 控制台，或只执行一条命令：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl --help
PYTHONPATH=src python3 -m relay_engine.cli_ctrl
PYTHONPATH=src python3 -m relay_engine.cli_ctrl help reload
```

只有使用者已安装本项目到预期环境后，才使用元数据入口 `notify_bot_ctrl`。
控制台固定调用 cwd，或用 `--workspace DIR` 显式选择；所有相对路径按该 workspace 解析。
先在 `runtime/relay.yaml` 另行准备授权操作配置，再逐行输入：

```text
config use runtime/relay.yaml
config preflight --environment-only
start --environment-only
process status
logs --lines 100
```

采用 ready Matrix 文件时，用 `credentials use` 选择其引用，preflight/start 可省略
`--environment-only`。普通 `config check` 不消费该文件，local preflight 也不证明
provider 可达。`run` 保持前台；`start` 创建 stdin DEVNULL、私有输出和独立 session 的后台进程。
普通 quit/EOF 留它运行，`exit --stop` 等待物理退出，超时仍留在提示符。
reload 默认沿用 active launch 绑定，共用默认 60 秒观察预算，完全停止旧进程后启动新进程；
不做 live reload、自动重放或 force kill。配置/凭证删除后仍可按记录 stop/recover。
本地 PTY/session 证据不证明目标 SSH/logind/cgroup 注销存活，该主机验收仍未验证；
完整命令、Matrix 显式输出选择和恢复限制见[控制台指南](docs/notify-bot-ctrl.md)。

### Matrix 专用运维

使用已有 MXID 和已加入的加密 room，不注册账号。先准备 `runtime/` 下的操作配置，
再在交互终端执行，`PATH` 为该配置的替换标记：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py --help
PYTHONPATH=src python3 scripts/matrix_onboard.py -c PATH --trust-mode sas
PYTHONPATH=src python3 -m relay_engine run -c PATH --matrix-credentials runtime/matrix-onboard/credentials.json
```

脚本可加 `--credentials FILE`、`--target-id ID`；默认凭证路径如上，client 从 target 推导，
没有 `--client-id`。已有状态必须显式加 `--resume`，不得删除状态后重新登录。
新状态省略 `--trust-mode` 时选择 SAS，显式 `--trust-mode tofu` 才选择首次全 room TOFU。
恢复时省略该参数遵循已保存版本：v1 为 SAS，v2 为 TOFU；显式模式不符在修改凭证或访问网络前拒绝，不能自动转换。
唯一显式 v1 到 v2 转换为 `--resume --migrate-tofu`，与 `--trust-mode sas` 同用是 exit `2` 的用法错误；不提供 TOFU 到 SAS 转换，
SAS 失败也不会转成 TOFU。版本本身编码模式，不增加 schema 3 或模式字段。
流程先用 nio HTTPS discovery 展示并确认 homeserver origin，再隐藏输入密码；
创建专用 engine device，保留 TLS、精确 `whoami`、原始 signed device keys 与加密 room 检查。

**SAS 模式**串行向 room 内每个待核验的精确 `(user_id, device_id)` 发送带时间戳的
to-device Request，等待同一 peer/transaction 的 Ready 包含 `m.sas.v1` 后进入 native emoji SAS。
bot 可作 native initiator 或 responder，同时 Start 按 `(user_id, device_id)` 的字典序确定保留方；
双方须比较全部七个 emoji，一致后双方明确确认。
授信依赖 native commitment/MAC、精确 fresh peer binding 与明确人工比对，signed keys、发送成功或 Done 均不能替代。
fresh 核对仍有效的既有双 key pins 与 SDK trust 可复用，包括 legacy/no-row store 中合法的人工本地 pins；
v1 本身不证明这些 pins 来自 native SAS。pins 为 store-global，public SAS session 入口在 client authentication 前、
每次 coverage 在 peer I/O 前，均拒绝同一 store 中任意 room 的已持久化 TOFU row，不能将 TOFU 授权重解释为 native proof。
待核验流程还须交换 Done，最终 fresh signed room-device coverage 与 physical drain 完成后才发布 `ready`。
仅 SAS 的 Ready 与 peer Done wait 当前各为 30 秒，native SAS timers 仍由 SDK 控制；取消后须等待 physical drain，
不是硬 wall-clock 保证。合法 native trust 后的 Done 缺失、格式错误、迟到或中断不撤销已持久化 pins；
`--resume` 保留同一身份并 fresh 重验，未授权设备使用新 flow nonce，不保存或重放旧 handshake transaction IDs。

**TOFU 模式**的首次完整观察会自动信任当时所有 joined members 的当前设备，包括发送者账号的其他设备，
只排除精确的发送端自身 `(user_id, device_id)`；不发送 Request/Start、不比对 emoji，也不等待接收端确认。
每个 room 一次性冻结 joined-user roster 及精确 user/device、Ed25519、Curve25519 双 key baseline，
与设备 pins、SDK trust 原子提交前一直保持 `provisioning`；提交后进入 `verifying`，
第二次 fresh 完整覆盖重验和 physical drain 完成后才发布 `ready`。
恢复与每次 group-key sharing/send 前都须匹配既有 baseline；成员或设备增减、双 key 变化均失败，
即使新成员的设备已在别处 pin 过也不能加入。Runtime 不自动扩充或替换 baseline；
默认 Runtime 对 v2 凭证所绑定的连接、规范化 crypto path 和 room 强制要求 baseline；
缺失、格式损坏或观察不匹配使该 delivery 以 `send_permanent` 进入 DLQ，
不分享 group keys、不写 room，Runtime 继续运行。
这些是发送时的观察，不是即时监控，也不承诺零 TOCTOU。
**TOFU 只是本地首次使用信任，不是 SAS、cross-signing 或远端相互身份认证；
首次认错成员/设备或遭到中间人攻击，可能把错误 keys 固定为可信 baseline。**
SAS 凭证使用 `schema_version: 1`，TOFU 使用 `schema_version: 2`，保留原连接字段；
v1 ready 文件仍保留既有 SAS/manual `run` 策略。显式转换保留同一身份、token、pickle key、crypto store 与合法 pins，
绝不重置 keys，TOFU baseline 只允许首次初始化一次。
已有 v2 重复给转换参数按普通 TOFU 恢复处理，不重新执行 v1 转换或重建 baseline。
v2 的 `verifying`/`ready` 缺失 baseline 时必须失败，不能借恢复重新建 baseline。

两种模式都覆盖本人其他设备，只排除精确的发送端自身；均不发送 room data/group keys，
不注册账号、自动 join/create、切换加密、test-send 或启动 Runtime，也不创建/打开 inbox。
`ready` 不是登录成功、provider 健康、送达或持续在线证明。
SAS 须使用使用者提供的 `matrix-nio 0.26.0` 本地 fixed build `f8de51f`，版本号本身不足以确认修复；
TOFU 不执行 SAS，不依赖这些 SAS 修正，固定依赖版本不变，不提供安装、clone 或协议 workaround。
Request/Ready/Done 是本地 wrapper，使用未改动的该 fixed build native crypto，不表示 upstream nio 原生支持 modern framework。
SAS 没有 legacy direct-start fallback 或 QR；两种模式都不做 in-room verification、cross-signing 或 key backup。
Matrix 对 same-user to-device 与 cross-user 优先 in-room 的建议是 SHOULD，不是 MUST；当前只实现 exact to-device/device-key SAS。
Web trust/cross-signing 不会自动传给专用 Python device/store；live Element X `26.09.1`、account/provider、
Python `3.12` 及其他平台未验收，现有解释器证据仅限 `3.14.7/Linux`。
恢复阶段、私有文件与同一 crypto store 的保留要求见[完整操作说明](docs/matrix-e2ee-runbook.md#3-取得专用设备并-provision)。

原有 environment-only `run -c PATH` 与下面的人工双指纹运维模式仍可独立使用，
但不能扩充 TOFU room 的冻结 roster，也不能通过手工 retrust 使变更后的 baseline keys 合法。
**人工 trust 不是 onboarding 的 fallback 或完成替代方式**。在旧 `relayctl` 入口中，`--matrix-credentials` 仅用于 `run`；
`config check` 仍只检查环境名称，不读取该文件，cold reads 也不依赖它。

`PYTHONPATH=src python3 -m relay_engine matrix --help` 列出以下操作；
精确 flags、授权前提和完整源码命令见 [Matrix 手册](docs/matrix-e2ee-runbook.md)。

| 操作 | 用途 |
| --- | --- |
| `matrix provision` | 核对专用 token/device 后显式创建身份；不确定上传只能用 `--resume` 复用完整既有身份。 |
| `matrix inspect` | 离线查看本地公共身份与 SDK shared marker，不代表 provider 健康。 |
| `matrix devices` | 查询已认证的 room device candidates，不自动授信。 |
| `matrix trust` | 独立核对两把完整公钥后，为一个设备提交 pin。 |
| `matrix untrust` | 离线撤销一个本地 pin，不撤回已经分享的历史 keys。 |

这些命令不发送 room data 或 group keys。运行前先完成设备准备；每次启动后的首轮来源轮询
等待完整的 `interval_seconds`，没有立即 fetch/test-send 或历史补采，已有 pending deliveries 则可能立即续跑。
示例显式使用 `3600` 秒；省略该字段时仍采用通用 `SourceConfig` 默认值 `60` 秒。
`external_id` 是默认且推荐的去重模式；也可显式选择带正整数 `window_seconds` 的 `content_window`，
其同桶抑制与策略切换边界见[配置校验指南](docs/configuration-validation.md#polymarket-observation-and-dedup)。

`polymarket_top10.options.debug` 默认 `false`，示例显式关闭；正常模式的榜单不变抑制行为保持原样。
设为 `true` 后，每次成功且有效的轮询都生成摘要，包括榜单未变或有效空列表，
并递增 durable checkpoint 的 `revision`、生成新的 external ID。即使该来源配置了 `content_window`，
debug 模式也仅对该来源采用 `external_id` 去重，摘要正文格式不变，不添加 debug 标记。
采集失败不生成摘要。轮询仍遵循原有间隔及首轮等待，不触发立即 fetch/send；
E2EE、积压控制、大小限制与投递重试幂等性保持原样，生成摘要不保证远端发送成功。

## 使用边界

- 投递为 at-least-once：超时或连接中断时，远端可能已收到消息，不确定发送重试后可能重复。
- 通用 `ws_json` 没有 replay/checkpoint；断连、积压暂停或停机造成的缺口可能丢失消息，
  重连不等于补回历史数据。
- 停机宽限期到期只请求取消，不是硬停止；应等待实际工作收尾和进程退出。
- 备份应使用 SQLite Online Backup，不要单独复制运行中的 `.db`；恢复切换前须停止全部写入者。
- inbox backup 不含 Matrix crypto state；恢复 inbox 必须保留当前 crypto state。
  **不能恢复旧 crypto-state backup 后沿用同一设备**，详见 [Matrix 恢复边界](docs/matrix-e2ee-runbook.md#6-备份与恢复的硬边界)。
- 凭证、授权值和完整目标 URL 不应写入 YAML 字面量或日志；只使用可信的已安装插件，
  插件不是沙箱。

## 开发与测试

从仓库根目录执行测试。项目及开发依赖由使用者预先准备，包括 `pytest`；
并行执行还需 `pytest-xdist`。默认仍为串行，不自动启用并行：

```bash
python3 -m pytest
```

需要并行时，显式选择以下替代命令：

```bash
python3 -m pytest -n 2 --dist=loadfile
```

`-n 2` 启动两个独立 worker 进程；`--dist=loadfile` 将同一测试文件的用例分配到同一 worker。
不同文件可并发执行，不保证跨文件顺序或全局资源独占。测试还会启动嵌套 CLI 进程与本地回环服务，
需留出 CPU、内存和进程资源，因此不以 `-n auto` 作为起步标准；是否提速须实际测量。
同一时间只运行一次 pytest 调用；路径隔离与其他验证要求见 [AGENTS.md](AGENTS.md#development-and-verification)。

## 文档入口

- [控制台指南](docs/notify-bot-ctrl.md)：workspace、选择、前后台任务、完整命令、私有状态与显式恢复。
- [运行手册](docs/operating-runbook.md)：配置准备、监控、DLQ、备份恢复与启停。
- [配置校验指南](docs/configuration-validation.md)：用户选择、默认值与保留的有效性、能力和安全检查。
- [日志指南](docs/logging.md)：输出位置、级别、DEBUG 隐私边界与排错步骤。
- [全局 SOCKS5 代理](docs/network-proxy.md)：可选认证、统一传输、Apprise 限制与拒绝绕过的边界。
- [配置示例](configs/relay.example.yaml)与[环境变量名称示例](.env.example)：了解配置形态与凭证引用。
- [Polymarket → Matrix 示例](configs/polymarket-matrix.example.yaml)、[专用运行手册](docs/matrix-e2ee-runbook.md)
  与[设计决策](docs/decisions/polymarket-matrix-e2ee.md)：可配置间隔的榜单观察、强制 E2EE、信任和恢复限制。
- [AGENTS.md](AGENTS.md)：贡献开发、架构边界与验证要求。
- [设计决策与 API 示例](docs/decisions/)：各子系统的详细契约和接口用法。
- [变更记录](CHANGELOG.md#unreleased)：按日期查看后续更新。
- [历史架构审查记录](docs/architecture-review.md)：既有证据及其适用范围。
