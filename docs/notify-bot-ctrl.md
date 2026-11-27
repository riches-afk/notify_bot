# notify_bot_ctrl 操作指南

`notify_bot_ctrl` 在固定 workspace 中提供交互命令行和一次性命令，复用既有
`relayctl` 的配置、队列、DLQ、数据库和 Matrix 操作。一个 workspace 管理一个后台
Runtime 绑定；SQLite 仍是工作事实来源，控制台不改变消息、重试、snapshot、checkpoint
或 Matrix 身份与信任格式。旧源码入口和 `relayctl` 继续可用。

## 1. 入口与固定工作目录

使用已由使用者准备依赖的 Python 环境，从本 checkout 根目录执行：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl --help
PYTHONPATH=src python3 -m relay_engine.cli_ctrl help
PYTHONPATH=src python3 -m relay_engine.cli_ctrl help start
PYTHONPATH=src python3 -m relay_engine.cli_ctrl
```

前三条查看帮助；最后一条仅在可用交互 TTY 中打开 `notify> `，无命令且无可用 TTY
时返回 `2`。打开控制台不会启动 Runtime 或访问 provider。附带命令时执行一次并返回
该命令状态，无需 REPL；`--help` 不设置终端、不读取凭证、不创建 runtime 目录。
[安装元数据](../pyproject.toml) 声明 `notify_bot_ctrl = relay_engine.cli_ctrl:main`；
只有使用者已安装到预期环境后，才可将源码前缀替换为 `notify_bot_ctrl`。

外层语法为 `notify_bot_ctrl [--workspace DIR] [-c PATH] [--matrix-credentials FILE] [COMMAND ...]`。
默认 workspace 是调用时的工作目录，进入后固定规范路径与目录身份，所有子命令和 Runtime
使用该 cwd。相对配置、凭证、日志及 `storage.sqlite_path` 都按该 workspace 解析，
不按 YAML 所在目录解析；显示的路径相对 workspace。`--workspace` 不负责查找 Python 包。
例如，从本 checkout 的父目录进入时，包路径和 workspace 要同时指向同一 checkout：

```bash
PYTHONPATH=notify-bot-ctrl/src python3 -m relay_engine.cli_ctrl --workspace notify-bot-ctrl help
```

此例要求该目录实际名为 `notify-bot-ctrl`。源码入口在创建子进程时固定自己的包根，
不会让相对 `PYTHONPATH` 因子进程 cwd 改变而指向另一个包。

## 2. 配置与凭证选择

先在 `runtime/relay.yaml` 准备授权操作配置及所需私有目录。以下命令使用该文件；
它不是仓库提供的可运行配置。真实凭证由进程环境或私有 onboarding 文件提供，
不写入命令行、YAML 字面量或历史，也不使用示例 placeholder 启动 provider。

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl config use runtime/relay.yaml
PYTHONPATH=src python3 -m relay_engine.cli_ctrl settings show
PYTHONPATH=src python3 -m relay_engine.cli_ctrl config check
PYTHONPATH=src python3 -m relay_engine.cli_ctrl config preflight --environment-only
```

`config use` 验证既有本地文件引用并保存默认选择，不要求 secrets，不证明 YAML 可运行。
`credentials use` 验证私有文件引用的权限和来源后保存路径，不读取、导出或复制凭证值，
也不宣称文件处于 ready。已有 ready 文件可这样选择：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl credentials use runtime/matrix-onboard/credentials.json
PYTHONPATH=src python3 -m relay_engine.cli_ctrl config preflight
PYTHONPATH=src python3 -m relay_engine.cli_ctrl credentials clear
```

若只覆盖本会话，不保存选择，可对已准备的文件执行：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl -c runtime/relay.yaml --matrix-credentials runtime/matrix-onboard/credentials.json config preflight
```

`credentials clear` 只清除持久选择，不删除文件、token、pins、baseline 或 crypto state。
外层 `-c/--config` 和 `--matrix-credentials` 是本会话的覆盖值，只有显式 `use` 才持久化；
单条命令显式参数优先于会话选择和持久默认。交互中的 `config use`、`credentials use/clear`
同时更新当前会话，替代对应的既有外层覆盖。`settings show` 显示持久路径选择和等待默认值，
不显示环境值。不自动加载 `.env`，不把凭证映射写入控制台全局 `os.environ`。

| 检查层次 | 实际含义与边界 |
| --- | --- |
| `config check` | 原有 YAML、schema、引用与环境名称校验；不消费选中的 run 凭证文件，不解析秘密值、不访问网络或 SQLite，可能导入受信任插件。 |
| `config preflight` | 按启动凭证策略检查本地配置、ready 文件绑定、相关秘密与本地启动约束；文件凭证只形成局部环境映射，保留 v2 required-room 策略；不构造 live clients，不创建或迁移 inbox。 |
| `start` / `run` 的实际启动 | 执行现有 Runtime 的启动和 provider 操作，可能创建或迁移 inbox；前两层成功均不证明认证、provider 可达或投递成功。 |

`start`、`reload`、`run` 和 `config preflight` 接受互斥的
`--matrix-credentials FILE` / `--environment-only`。后者显式跳过选中的文件，
要求本次进程环境提供实际所需值，不会把选中文件隐式转成环境值。
从新控制台重启 environment-only launch 必须重新提供环境，reload 会在停止旧任务前检查。

Cold `status`、`health`、`queue list`、`dlq list/show` 不读取 run 凭证、解析 secrets 或
discovery SDK/plugins，不创建或迁移 DB、engine sidecar。`db migrate/backup` 保留原存储
合同，也不注入 run 凭证。离线 `matrix inspect` 不消费 run 凭证或 discovery SDK，
仍遵循原有 environment binding；`matrix devices` 会访问 provider，不能作为 cold inspection。
`dlq requeue`、手工 Matrix 操作保留各自的环境与授权合同，选中的 run 文件不替代它们。
控制台自身的私有记录目录与 engine DB/sidecar 是不同对象。

## 3. 启动、观察、停止与 reload

完成本地准备后，可在 REPL 中逐行提交以下命令。代码块只包含输入，不表示执行结果：

```text
config preflight
start
process status
queue list --limit 50
dlq list --limit 50
logs --lines 100
quit
```

若采用纯环境凭证，显式使用 `config preflight --environment-only` 和
`start --environment-only`。退出后可重新打开同一 workspace，运行 `process status`、
`wait`、`recover` 或 `stop`；这些管理命令使用记录的 launch/DB 绑定，
即使当前 YAML、选中配置或凭证已修改、删除，仍可核验和管理旧任务。
普通 `status`、queue/DLQ 等配置命令继续读取所选 YAML，不会自动改成旧 launch 的配置。

`start` 创建独立 session 的子进程，stdin 为 DEVNULL，stdout/stderr 写入私有 launch
`output.log`，不会写入提示符。重复 start 只观察相同绑定；存在冲突绑定或未解决 launch
时拒绝重复创建。`run` 仍是附着终端的前台操作，Ctrl-C 后等待 drain 与物理退出才回到
提示符；不承诺它在控制台或 SSH 退出后存活。managed 或未解决 launch 存在时拒绝附着 run。

普通 `exit`、`quit`、空输入 Ctrl-D 离开控制台，后台 Runtime 继续运行。
`exit --stop` 先请求停止并等待进程实际退出与 reservation 释放，确认停止后才退出；
超时或中断仍是 pending，留在提示符，不能把退出等待当成停止完成。
`logs --follow` 是前台查看器，Ctrl-C 只结束查看并返回提示符，后台子进程不受影响。

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl process status
PYTHONPATH=src python3 -m relay_engine.cli_ctrl stop --wait-seconds 60
PYTHONPATH=src python3 -m relay_engine.cli_ctrl wait --wait-seconds 60
PYTHONPATH=src python3 -m relay_engine.cli_ctrl recover
```

startup 等待默认 `30` 秒；stop、reload、wait 默认 `60` 秒，`--wait-seconds` 必须为
正有限秒数。reload 共用一个预算，包含 preflight、旧进程退出和新进程 readiness，
不是每阶段各有 60 秒。这些是控制台观察期限，不改变默认 30 秒的 engine shutdown grace，
不构成物理硬停期限。成功 readiness/完成停止返回 `0`；失败或 pending 返回 `1`；
参数错误返回 `2`。正常 REPL exit 返回 `0`，不继承较早命令失败。

`reload` 默认沿用 active launch 的配置引用和凭证策略，重新读取候选文件进行 preflight，
不会自动使用后来 `config use`、`credentials use/clear` 或外层参数选择的新默认。
更换候选必须在该条 reload 上显式传 `-c`、`--matrix-credentials` 或 `--environment-only`。
它要求同一 DB 路径、父目录和文件身份；换库须显式 stop，选择新配置，再 start。

1. 本地检查候选并固定完整配置文件 digest；preflight 失败时旧进程继续运行。
2. 再次核验候选，持久化 stop 请求，经验证句柄发送 graceful SIGTERM。
3. 等旧进程物理退出及 reservation 释放，包括 Runtime cleanup 后的解释器 finalizers。
4. 检查剩余预算及候选文件/DB 绑定未变，再为新子进程建立新 launch，等待精确 readiness。

digest 覆盖完整文件，不能用省略 source options 的 routing snapshot hash 替代。
停止后候选变化、预算耗尽或新启动失败，可能留下 stopped/pending 状态。
没有 rollback、自动重放、旧配置自动重启或 force kill；检查 `process status`，
显式 `recover` 后按证据选择 `wait`、`stop` 或新的 `start`。
不存在 active launch 时 `reload` 返回 `1` 并提示 start。

## 4. 完整命令与帮助

以下为控制台内语法，也可接在源码入口之后执行一次。`PATH`、`FILE`、`DEST`、`ID`
等大写词只表达参数位置，实际输入须用已核验的本地文件或记录值替换。缺省 `-c` 使用
会话/持久选择。帮助、补全和 dispatch 元数据共用命令目录，旧 parser 仍负责参数合法性；
`help dlq requeue` 与 `dlq requeue --help` 到达同一原有帮助。

| 命令 | 操作合同 |
| --- | --- |
| `help [COMMAND ...]` | 分组列出命令或显示用法、选项、示例及副作用。 |
| `start [-c PATH] [--matrix-credentials FILE] [--wait-seconds N]` | detached 启动；凭证选项可换为 `--environment-only`。 |
| `stop [--wait-seconds N]` | 停止记录的 launch；已停止为成功 no-op。 |
| `reload [-c PATH] [--matrix-credentials FILE] [--wait-seconds N]` | 同 DB 完全 stop 后 fresh start；也支持 `--environment-only`。 |
| `process status` | 观察 controller/process/DB 证据，区分 pending、running、stopping、exited、unknown 和 external；不替代普通 status。 |
| `recover` | 写入显式证据核对结果；不 signal、start、re-login、requeue 或 replay。 |
| `wait [--wait-seconds N]` | 只等待现有启动/停止，不发信号，不自动完成中断 reload 的后半段。 |
| `config use PATH` | 保存本地配置引用。 |
| `config check [-c PATH]` | 原有环境名称校验。 |
| `config preflight [-c PATH] [--matrix-credentials FILE]` | 凭证相关的本地启动检查，也支持 `--environment-only`。 |
| `credentials use FILE` / `credentials clear` | 保存或清除凭证文件引用。 |
| `settings show` | 显示持久路径选择和等待默认值。 |
| `matrix login` / `matrix resume` | 前台既有 onboarding，显式输出选项及完整 flags 见下节。 |
| `logs [--lines N] [--follow]` | 当前记录 launch 的捕获输出；默认 100 行，范围 `1..1000`。 |
| `history` / `history clear` | 查看 admitted 历史，或清空内存与私有磁盘历史。 |
| `exit` / `quit` | 离开控制台，保留 detached Runtime；`exit --stop` 先等待实际停止。 |

旧命令完整转发，保留原有 flags、结果和 `0/1/2` 语义：

| 命令 | 参数与边界 |
| --- | --- |
| `run [-c PATH] [--matrix-credentials FILE]` | 前台运行；控制台另提供 `--environment-only` 跳过默认文件。 |
| `status [-c PATH]` / `health [-c PATH]` | cold DB/runtime 观察；status 成功不要求 healthy。 |
| `queue list [-c PATH] [--limit N] [--status STATUS]` | 默认 limit 50，范围 `1..1000`；STATUS 为 `pending`、`sending` 或 `retry`。 |
| `dlq list [-c PATH] [--limit N]` | 默认 50，范围 `1..1000`。 |
| `dlq show [-c PATH] DEAD_LETTER_ID` | 安全元数据与尝试历史；not found 返回 `1`。 |
| `dlq requeue [-c PATH] DEAD_LETTER_ID` | 原有历史绑定/当前秘密校验，重排不直接发送，活跃 workers 可立即处理。 |
| `db migrate [-c PATH]` | 显式创建/迁移；managed、attached 或未解决操作活跃时拒绝。 |
| `db backup [-c PATH] --output DEST` | 对已有兼容 DB 做 Online Backup，新目标须在已有父目录中；源不创建/迁移，可在线备份。 |
| `matrix provision [-c PATH] --client-id ID --target-id ID [--resume]` | 原有显式身份 provision；须 safely idle。 |
| `matrix inspect [-c PATH] --client-id ID` | 原有离线身份检查及其环境绑定要求。 |
| `matrix devices [-c PATH] --client-id ID --target-id ID` | 已认证的 provider device 查询，不自动授信。 |
| `matrix trust [-c PATH] --client-id ID --target-id ID --user-id USER --device-id DEV --ed25519 ED --curve25519 CURVE` | 独立比对后 pin；须 safely idle。 |
| `matrix untrust [-c PATH] --client-id ID --user-id USER --device-id DEV` | 本地撤销 pin，不撤回历史 keys；须 safely idle。 |

REPL 对 `dlq requeue`、手工 trust/untrust 和 `db migrate` 先展示操作与所选配置，再加一次
显式确认；one-shot 不增加通用确认。onboarding 使用自身的 homeserver/SAS/TOFU 同意流程。
身份变更命令和附着 run 持有独立 foreground reservation 直至物理退出，
包括控制台中断后仍在 finalizer 的子进程；不能隐式停旧 Runtime 来执行 Matrix 维护。
备份中断保留不确定工件，重试选择新目标，不自动覆盖、删除或续跑。

## 5. Matrix login / resume

仅使用已有账号及已加入的加密 room。先停止并 drain managed/attached Runtime；
保持当前凭证、crypto store、pins 和 TOFU baseline。以下为单独选择的新登录或恢复操作，
不应作为一组自动重放：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl matrix login -c runtime/relay.yaml --credentials runtime/matrix-onboard/credentials.json --trust-mode sas
PYTHONPATH=src python3 -m relay_engine.cli_ctrl matrix resume -c runtime/relay.yaml --matrix-credentials runtime/matrix-onboard/credentials.json
```

两条 alias 都要求在该命令内显式指定输出 `--credentials FILE` 或 `--matrix-credentials FILE`，
外层/选中的 run 凭证不充当隐式 onboarding 输出；没有 onboarding `--client-id`，client 由
可选 `--target-id ID` 推导。`matrix resume` 加一次 `--resume`，也接受显式
`matrix login --resume`。成功后只把输出文件引用存为后续 run/start 默认，失败不发布成功选择。

先退出 prompt renderer 并恢复 canonical terminal，再交给既有 onboarding 的隐藏密码输入；
不要把密码输入 `notify> `、argv 或历史。Ctrl-C 等待该操作的 physical drain 并恢复终端，
不回放已执行步骤。新状态默认 SAS；TOFU 必须显式 `--trust-mode tofu`，它只是首次使用信任，
不是 SAS 或远端相互身份认证。恢复省略模式时按保存版本 v1 SAS/v2 TOFU；显式不符失败，
唯一 v1 到 v2 转换仍是 `--resume --migrate-tofu`，与 `--trust-mode sas` 冲突。
不提供逆转换、失败 fallback 或 baseline 重学。SAS 固定 SDK build、双模式信任和备份硬边界
继续遵循 [Matrix 手册](matrix-e2ee-runbook.md)。onboarding 不发送 room data/group keys、
不打开 inbox、不启动 Runtime；ready 不证明 provider 持续健康或投递成功。

## 6. 编辑、补全、历史与日志

每次提交解析为一组 argv，只执行一个命令，不调用 shell。支持引用路径和转义空格；
不支持管道、重定向、命令串联、变量/命令替换、反引号、`!` 或 `eval`。
普通引用字符只作为字面参数。Tab 补全命令、选项、固定 choices、路径和本地安全配置中的
client/target IDs；残缺引号、光标中间编辑可补全。本地解析失败时无候选，
不掩盖执行错误；补全和帮助不访问 provider、启动子进程或 discovery SDK/plugins。

Emacs 编辑支持方向键、Home/End、Ctrl-A/E、Ctrl-U/K/W、Ctrl-R 和 Tab 选择候选。
shell/system prompt、外部编辑器和 suspend 快捷键关闭。提示符 Ctrl-C 清除当前输入，
Ctrl-D 只在空输入时退出；前台命令或 wait 中 Ctrl-C 中断当前操作/观察，
不会停止正常 detached Runtime，也不会取消已经保存的 stop 请求。

历史最多 200 条，只保存可证明安全的完整可执行行，例如 `start`、`status`、
`queue list --limit 20 --status retry` 和 `help dlq requeue`。含路径、IDs、fingerprints、
密码、未知命令或任意自由文本的整行不进入内存/磁盘，不保存缺参数的可误执行模板。
载入时再次过滤 legacy/损坏历史行。`history clear` 同时清空当前内存历史与私有磁盘文件，
没有 replay 命令或 shell expansion。

`logs` 只能读取当前记录的 detached launch `output.log`，不能传任意文件路径。
查看器固定该 launch 和输出 inode；即使别的控制台 reload，也不自动切到新日志。
控制字符转义为可见文字，读取窗口及单行长度受限，长内容可能截断/省略；
`--lines` 只是最多请求行数，不保证读到完整长行。`--follow` 独占前台直到 Ctrl-C。
若配置 `engine.log_file`，引擎 JSON 只写其原有 sink，捕获 stderr 不等于另存全部引擎日志。
没有日志轮转或大小上限；按[日志指南](logging.md)监控磁盘，停止/drain 后再处理工件。

## 7. 私有状态、身份与 readiness

以下路径均相对固定 workspace；`<id>` 为控制器生成的 launch ID，文件按需创建：

```text
runtime/notify_bot_ctrl/
  settings.json
  state.json
  history.jsonl
  controller.lock
  history.lock
  foreground.lock
  launches/<id>/
    intent.json
    child.json
    stop-request.json
    reservation.lock
    output.log
```

`runtime/` 及控制器状态目录为 effective-UID-owned `0700`，状态、锁和输出文件为 `0600`。
拒绝 symlinks、hardlinks、非正规文件、错误 ownership/provenance 和未知版本。
version-1 生命周期 JSON 有大小、深度与字段校验；损坏/不明记录阻止 mutation，保留证据，
不能通过删除文件或 force-clear 接管。settings/state/intent/child/stop-request 的发布使用
atomic replace、file fsync 和 directory fsync；锁保持稳定 inode，绝不 unlink/replace。
历史逐行重新验证并过滤不安全条目，其过滤不授权修复生命周期记录。

settings 只保存 workspace 与配置/凭证引用和等待默认值；intent 记录完整配置 digest、
cwd/interpreter、DB 路径/父目录/既有 DB 身份、凭证模式/路径及 boot/operation/launch
绑定，不复制 YAML 或秘密。child 记录精确进程、UID、reservation 身份及一次绑定的
engine run_id/DB identity，不保存 raw argv、环境值、密码、token、payload 或 raw SDK error。

每次启动先持久化 intent，再把 launch reservation 描述符继承给唯一子进程，保留到 OS
物理退出。无 registration 但 reservation 仍持有时，子进程仍可能进入 Runtime，
必须阻止重复启动；只有 verified reservation 自由后才能安全核对缺席。
child 在 graceful handlers 安装后登记；此前 stop 只存 durable request，等待 child 消费，
不能猜 PID 发信号。停止请求不因控制台期限、重复 Ctrl-C 或二次 stop 重置第一份 engine grace。

managed lifecycle 需要可工作的 Linux pidfd，能力检查失败不创建子进程，查询入口仍可用。
重新打开句柄时核验 private registration、UID 和 reservation，比较 boot/PID/start ticks、
PID/time namespaces，在 pidfd open 前后要求精确身份一致并确认未退出；
SIGTERM 只发给保留的 verified pidfd，没有 numeric PID/process-name/进程组信号 fallback。
active controller 能 reap 自己的 child 时才有真实 OS exit code；
重开控制台观察 orphan 的退出只能报告 unknown，不能从 Runtime stopped 推定 `0`。

readiness 要求非退出的已登记 child、精确 process identity、预期 DB identity、
同一个 engine run_id、phase running、成功 fresh cold DB probe，以及含端点 `0..15s`
的 `CLOCK_BOOTTIME` heartbeat age。别的健康进程、单独新鲜 sidecar 或 spawn 成功都不够；
readiness 仍不是 provider 健康或送达证明。Runtime stopped、engine owner 释放都不能
替代物理退出与 reservation 释放，解释器 finalizers 仍可能持有资源。

`controller.lock` 串行化同 workspace 的选择/生命周期写操作，锁忙返回安全失败；
foreground reservation 阻止冲突写操作穿过仍在执行的附着任务。
engine cooperative `owner.lock` 仍是跨 workspace、外部 Runtime 与 migration 的最终仲裁。
外部 Runtime 永不自动 adopt 或 signal，必须由其原始 owner 控制；
这些 cooperative locks 不替代 crypto locks，也不隔离任意 SQLite writer。

## 8. 中断后的明确操作

| 已核验的证据 | 操作含义 |
| --- | --- |
| reservation held，尚无 registration | 可能仍有启动中的 child；只能观察/wait/recover，不重复 start。 |
| child alive，尚未 ready | 使用 wait、process status 或显式 stop。 |
| stop requested，child alive | stop 请求仍有效；wait 或显式再次 verified stop，不启动 replacement。 |
| verified reservation free，无 registration | recover 可核对已无保留 child，历史结果 unknown。 |
| 旧 child 已退出，中断 reload 无 replacement intent | recover 不启动；完成检查后由操作员显式 start。 |
| replacement intent 已存在 | 按普通启动证据观察，不另建 replacement。 |
| PID reuse、旧 boot、namespace 不符或 metadata 损坏 | 不 signal 不明进程；保留证据并按安全类别排错，不能删锁绕过。 |

已登记的原进程若在两次命令之间退出，recover/wait 在验证记录、reservation release 和只读
OS 退出证据后收敛到 `exited`。没有 wait ownership 时退出码仍为 unknown，但不阻止显式
start。已经持久确认的 `exited` 不因旧 PID 后来复用或无法观察而降回 unknown；尚未确认的
身份、namespace、provenance 或 reservation 不匹配仍 fail closed。

recover 只核对，不通知、不重投、不登录、不 signal、不启动。启动/停止 timeout 是 pending
观察结果，不证明服务已失败或停止；wait 不继续已中断 reload。
DLQ、pin 或备份等前台副作用中断后，按原命令检查持久结果，onboarding 用显式 resume，
备份选择新目标。不能以重放命令替代核对。

## 9. 验证与支持边界

实际执行环境证据仅限 Python `3.14/Linux`；项目最低 `>=3.12` 未改，Python 3.12 与
其他平台未验证。依赖由使用者预先准备，直接依赖固定 `prompt_toolkit==3.0.52`，
当前 pip lock 记录其 `wcwidth==0.8.1` 依赖。解析覆盖仅为 Python 3.14/Linux；
lock 不能证明 Matrix SAS fixed build 内容。

本地 detached/session/PTY 检查不能证明目标 SSH 主机注销后仍存活。
systemd-logind 的 `KillUserProcesses` 或登录 cgroup 清理可以结束独立 session，
操作员须在授权的实际目标主机验证，当前该主机验收仍未验证。
门禁和实际操作验收须绑定对应源码与执行记录，不能从历史文档中的批准推定通过。
可复查 fixtures 与隔离要求见 [manual 说明](../tests/manual/README.md)。

控制台不编辑配置，不做 live YAML reload、autorestart、systemd 集成、常驻 supervisor、
日志轮转、provider 测试自动化或 multiworker 数据面，也不新增 engine schema。
回到旧前台入口前先 stop/drain，保留 inbox、checkpoints、snapshots 和当前 Matrix state，
不能用旧 crypto backup、删锁或清空 durable state 回退控制器。
