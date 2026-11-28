# notify_bot_ctrl 操作指南

`notify_bot_ctrl` 在固定 workspace 中提供交互控制台和一次性命令，复用既有 `relayctl`
操作，一个 workspace 管理一个后台 Runtime 绑定。SQLite 仍是已接收工作的事实来源，
消息、重试、snapshot、checkpoint 和 Matrix 身份与信任格式保持不变。
通用配置、DLQ、存储与备份恢复见[运行手册](operating-runbook.md)。

## 1. 入口与固定工作目录

使用已准备好依赖的 Python 环境，从仓库根目录执行：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl --help
PYTHONPATH=src python3 -m relay_engine.cli_ctrl
```

已安装到预期环境时，可将源码前缀替换为 `notify_bot_ctrl`；旧引擎入口和 `relayctl` 仍可用。
无命令时要求 stdin/stdout 为可用交互 TTY，否则返回 `2`；打开 `notify> ` 不启动 Runtime
或访问 provider。入口后附命令会执行一次并返回；`--help` 不创建 runtime 目录或读取凭证。
完整命令、参数和副作用以 `help`、`help start`、`help dlq requeue` 等内置帮助为准，
也可在源码入口后使用这些命令或对应的 `--help`。

workspace 默认取调用时工作目录，也可用外层 `--workspace` 显式选择，进入后固定路径与目录身份。
所有子命令和 Runtime 使用该 cwd；相对配置、凭证、日志及 `storage.sqlite_path` 按 workspace
解析，不按 YAML 所在目录解析。`--workspace` 不负责查找 Python 包。

## 2. 配置与凭证选择

先在 `runtime/` 下准备获准的操作 YAML、私有目录和真实凭证，不用示例 provider 地址或
placeholder 启动。以下是已备好配置和 ready 凭证文件后的 REPL 用法，路径须符合实际文件：

```text
config use runtime/relay.yaml
credentials use runtime/matrix-onboard/credentials.json
settings show
config preflight
start
process status
quit
```

`config use`、`credentials use` 校验本地文件引用后保存路径，不证明 YAML 可运行或凭证 ready。
`credentials clear` 只清除选择，不删除凭证、token、pins、baseline 或 crypto state。
单条命令显式参数优先于会话选择和持久默认；外层 `-c`、`--matrix-credentials` 只覆盖本会话，
交互中的 `use/clear` 同时更新当前会话。`settings show` 只显示持久路径与等待默认值。
不自动加载 `.env`，不把文件凭证写入控制台全局环境；秘密不写入 argv、YAML 字面量或历史。

`config check` 保留原有 YAML、schema、引用和环境名称检查，不消费选中的 run 凭证文件，
不解析秘密、不访问网络或 SQLite，可能导入受信任插件。
`config preflight` 按启动策略检查本地配置、ready 文件绑定、相关秘密和本地启动约束，
文件凭证仅形成局部环境映射并保留 v2 required-room 策略；不构造 live clients、不创建或迁移 inbox。
两者成功均不证明认证、provider 可达或投递成功，实际 `start/run` 仍执行 Runtime 启动检查。

`start/reload/run/config preflight` 的 `--environment-only` 显式跳过选中文件，
与该条命令的 `--matrix-credentials` 互斥；此时所需真实值必须来自当前进程环境。
新控制台须重新提供 environment-only launch 的环境，reload 会在停旧任务前检查。
Cold 查询不消费 run 凭证或发现 SDK/plugins；`db migrate/backup`、`dlq requeue` 和手工 Matrix
操作保留原有存储、环境与授权合同，选中的 run 文件不能替代它们。

## 3. 启动、观察与停止

`start` 创建独立 session 的子进程，stdin 为 DEVNULL，stdout/stderr 写入私有 launch
`output.log`。重复 start 只观察相同绑定；冲突绑定或未解决 launch 阻止重复创建。
`run` 为附着终端的前台操作，Ctrl-C 后等待 drain 和物理退出才回到提示符；存在 managed
或未解决 launch 时拒绝附着 run。两者都可能创建或迁移 inbox，并立即续跑已有 pending 工作。

`process status`、`wait`、`recover`、`stop` 使用已记录的 launch/DB 绑定，即使原 YAML 或
凭证已变更、删除仍可核验旧任务；普通 `status`、queue/DLQ 查询继续使用所选 YAML。
readiness 要求已登记且未退出的精确 child、预期 DB identity、同一 engine run_id、
phase `running`、成功的 fresh cold DB probe 和含端点 `0..15` 秒的 `CLOCK_BOOTTIME` 心跳年龄。
spawn 成功、别的健康进程或单独新鲜 sidecar 均不够，也不证明 provider 健康或消息送达。

启动观察默认 `30` 秒，stop、reload、wait 默认 `60` 秒，`--wait-seconds` 为正有限秒数。
这些是控制台观察期限，不改变 engine 默认 `30` 秒 shutdown grace，也不是硬停止期限。
启动 ready 或完成停止返回 `0`，失败或 pending 返回 `1`，参数错误返回 `2`。
timeout 仍为 pending；重复 Ctrl-C 或 stop 不撤销已保存请求，也不重置首次 engine grace。

`stop` 先保存请求，再经核验的进程句柄请求 graceful SIGTERM；child 尚未登记时等待其消费请求，
不能猜 PID 发信号。完成停止必须同时确认物理退出和 launch reservation 释放，包含解释器 finalizers；
Runtime stopped 或 engine owner 释放不够。未登记但 reservation 仍持有时也不能另启 replacement。
附着任务与身份变更同样保留 foreground reservation 到物理退出，不会隐式停旧 Runtime 做维护。

普通 `exit/quit`、空输入 Ctrl-D 保留后台 Runtime；`exit --stop` 仅在完成停止后退出，
超时或中断留在提示符。前台 run 不承诺控制台或 SSH 退出后存活。
detached session 仍受主机 logout 策略影响，`systemd-logind KillUserProcesses` 或登录 cgroup
清理可结束它；需按目标主机策略安排运行，控制器当前没有常驻 supervisor 或自动重启。

## 4. reload 与中断恢复

`reload` 默认沿用 active launch 的配置引用和凭证策略，不采用后来更改的选择或外层默认；
更换候选须在该条命令显式传 `-c`、`--matrix-credentials` 或 `--environment-only`。
它要求同一 DB 路径、父目录和文件身份；换库应先 stop，再选择配置并 start。

reload 先 preflight 并固定完整配置文件 digest，失败时保留旧进程；之后再次核验、保存停止请求，
等待旧进程物理退出及 reservation 释放，确认候选与 DB 绑定未变后 fresh start 并等 readiness。
digest 覆盖整个文件，不能用省略 source options 的 routing snapshot hash 替代。
preflight、停止和新启动共用一个观察预算。停止后文件变化、预算耗尽或新启动失败可能留下
stopped/pending；没有 rollback、旧配置自动重启、force kill 或自动重放。无 active launch 时提示 start。

中断后先看 `process status`，再用 `recover` 核对并保存观察结果；它不 signal、启动、重新登录、
requeue 或 replay。`wait` 只观察，不发信号，也不继续中断 reload 的后半段。
旧任务仍在时选择 wait 或显式 stop；确认已退出且 reservation 释放后，才显式 start。
重开控制台通常不能取得 orphan 的真实 OS exit code，应保留 unknown，不从 Runtime stopped 推定 `0`。
身份、namespace、reservation 不符或记录损坏时保留状态排错，不删锁或 force-clear。
前台副作用中断后核对原命令的持久结果；onboarding 显式 resume，备份重试选新目标，不重放命令。

## 5. Matrix login / resume

先停止并 drain 所有状态使用者，保留当前凭证、crypto store、pins 和 TOFU baseline。
`matrix login` 与 `matrix resume` 都复用既有前台 onboarding；两者必须在该命令中显式给出
输出 `--credentials` 或 `--matrix-credentials`，选中的 run 文件不充当隐式输出。例如恢复：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl matrix resume -c runtime/relay.yaml --matrix-credentials runtime/matrix-onboard/credentials.json
```

resume 自动加入 `--resume`；client 从 target 推导，无 `--client-id`。成功后只保存输出文件引用
为后续 run/start 默认。密码仅输入 onboarding 的隐藏输入，不输入 `notify> `、argv 或历史；
Ctrl-C 后等待 physical drain 和终端恢复。onboarding 不打开 inbox、不启动 Runtime 或 test-send。
新状态默认 SAS，TOFU 须显式选择，恢复遵循保存模式；同一身份、SAS/TOFU 的信任、单向转换及
crypto 恢复边界见 [Matrix 手册](matrix-e2ee-runbook.md#3-交互式-onboarding)，不删除状态重新登录。

## 6. 历史、日志与私有状态

每行只执行一个 argv 命令，不调用 shell；支持引用路径、转义空格、Tab 补全和 Ctrl-R 历史检索，
不支持管道、重定向、命令串联或 shell expansion。提示符 Ctrl-C 清除输入，wait 中 Ctrl-C 只中断观察。
历史最多 `200` 条，只保存可证明安全的完整可执行行；含路径、IDs、指纹、秘密、未知命令或
任意自由文本的整行不进入内存/磁盘，载入时再次过滤。`history clear` 同时清空内存与磁盘历史。

`logs` 仅查看当前记录 launch 的捕获输出，固定 launch 与 inode，reload 后不自动切换；
控制字符会转义，长行与读取窗口可能截断。`logs --follow` 的 Ctrl-C 只结束查看，不停后台任务。
配置 `engine.log_file` 时引擎 JSON 仍写原 sink，捕获 stderr 不等于完整引擎日志。
当前没有日志轮转或大小上限；按[日志指南](logging.md)监控空间，停止并 drain 后维护工件，
不分享凭证、完整 URL、payload 或 raw SDK logs，插件输出也不保证 secret-free。

控制器状态位于 `runtime/notify_bot_ctrl/`，只保存选择引用与生命周期绑定，不复制 YAML 或秘密。
`runtime/` 与控制器目录须为 effective-UID-owned `0700`，状态、锁和输出文件为 `0600`，拒绝
symlink/hardlink、错误 ownership/provenance 和未知格式；不手改损坏记录或删除状态绕过冲突。
锁须保留稳定 inode，绝不删除或替换；engine `owner.lock` 仍协调跨 workspace 的 Runtime/migration，
不替代 crypto locks，也不能阻止任意 SQLite writer。外部 Runtime 仅由原 owner 管理，不自动 adopt/signal。
managed lifecycle 当前要求可工作的 Linux pidfd，能力检查失败不创建子进程，查询仍可用；
SIGTERM 只发给精确身份核验后的 pidfd，没有数字 PID、进程名或进程组信号 fallback。
