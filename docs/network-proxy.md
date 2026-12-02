# 全局 SOCKS5 网络代理

pipeline 全局代理仅在显式设置 `network.proxy.enabled: true` 时启用，统一作用于下述受支持的网络绑定。
`enabled` 默认 `false`；省略代理配置、仅设置 `url` 或设置 `enabled: false` 都不会启用显式代理。
它不接管其他进程或任意插件的网络访问。

## 配置与凭证

将以下块加入 `runtime/` 下的操作 YAML，与 `engine`、`storage` 同级。
示例地址须替换为实际可用的 SOCKS5 端点；无认证代理应省略两项凭证引用。

```yaml
network:
  proxy:
    enabled: true
    url: socks5://127.0.0.1:1080
    username_env: RELAY_PROXY_USERNAME
    password_env: RELAY_PROXY_PASSWORD
```

- `url` 必须是 `socks5://host:port`，端口范围为 `1..65535`；不接受内嵌用户名或密码、path、query、fragment。
  只要配置了 `network.proxy`，即使关闭代理，`url` 仍为必填。
- `username_env` 与 `password_env` 必须同时配置或同时省略，填写环境变量名称，不能填写凭证值。
  启用时，实际用户名与密码各须为 `1..255` 个 ASCII 字节，值不会自动裁剪。
- 凭证由进程环境或 secret manager 注入；程序**不会自动加载 `.env`**。
  不要把实际凭证写入 YAML、日志、终端记录或工单。
- 关闭代理时仍校验 URL 格式与引用配对，但不检查代理环境名称是否存在，也不读取或解析代理凭证值。

[Polymarket → Matrix 示例](../configs/polymarket-matrix.example.yaml) 的代理块默认全部注释。
旧配置若只有 `url` 和可选认证引用，须补上 `enabled: true` 才会继续使用显式代理。

## 当前支持范围

| 绑定 | 启用代理时的行为 |
| --- | --- |
| `http_json_poll`、`polymarket_top10` | HTTPS 采集通过全局代理。 |
| `ws_json` | WSS 流通过全局代理。 |
| `matrix_e2ee` | E2EE 发送通过全局代理。 |
| `matrix login`、`matrix resume`、`matrix provision`、`matrix devices`、`matrix trust` | 网络运维使用与发送相同的代理；已有身份从各 client 的受管文件读取。 |
| `matrix inspect`、`matrix untrust` | 保持离线，不读取或要求代理凭证值；读取本 client 的受管身份及所需 crypto state。 |
| `matrix lsid`、`matrix deleteid` | 本地操作，不访问代理或 provider；`lsid` 只读结构化 YAML，不读凭证或数据库，删除另须满足停机与交互确认要求。 |
| 独立 `open_llm` 服务 | 始终直连 HTTPS，不使用 `network.proxy`、SOCKS5 或环境代理。 |
| 可选 native Polymarket 标题精简 | 默认关闭；启用后使用同一 LLM 服务的直连 HTTPS，Gamma 采集仍遵循上面的代理策略。 |

**当前 Apprise 绑定不支持此显式 SOCKS5 策略。** 启用代理时，只要仍有已启用的 Apprise
或其他不支持的 Source/Client 插件，启动就会在打开 SQLite、创建运行任务前失败。
当前也拒绝调用者提供的 Source/Client execution registry 与 `Runtime.session_factory`，
即使其中使用内置插件名称也一样；全局配置不能约束任意插件代码的网络访问。

上述启动拒绝条件属于 pipeline。独立 `open_llm` 校验整份 relay 文件的根 schema，
但不执行 pipeline 的代理兼容性检查，也不要求代理凭证；启用 `network.proxy` 本身不会阻止它打开。
LLM 保持 TLS 证书校验且不跟随重定向，不提供 SOCKS5 远端 DNS 保证；
可选标题精简启用时也使用这条直连路径，不会因 pipeline 启用代理而改走 SOCKS5。
这与代理传输失败后的直连回退无关。独立调用与关闭责任见
[运行手册](operating-runbook.md#独立-llm-服务)，功能启用见
[配置指南](configuration-validation.md#polymarket-llm-title-shortening)。

关闭或未配置代理时，上述代理专用拒绝条件不生效，注入入口与 Apprise 保持原有行为。
第三方 SDK 自身的环境代理行为不属于本指南的显式 SOCKS5 保证范围。
Matrix 操作要求见 [Matrix 手册](matrix-e2ee-runbook.md)。

## 检查与安全保证

`config check` 离线校验配置结构、插件支持范围和启用代理时所需的环境名称，
不读取代理凭证值、不访问代理或 provider、不打开 SQLite、不创建目录；
已登记 Matrix clients 的本地 Ready 文件与 binder metadata 仍须只读校验。成功不代表代理可达或认证有效。
实际运行及 Matrix 网络运维才解析所需代理凭证值；命令用法见 [运行手册](operating-runbook.md)。

- 上述受支持的代理绑定启用后，**目标主机名由代理远端解析**；代理连接、认证或传输失败时，**不回退直连**。
  显式模式不自动发现 `HTTP_PROXY`、`ALL_PROXY` 等环境代理，也不修改进程环境或全局 socket 行为。
- **TLS 证书校验保持开启**。WSS 同源与禁止降级、Matrix 强制 E2EE、逐设备双指纹 pins
  和出口请求限制保持不变；代理不会放宽明文或 key-sharing 限制。
- 原有重试、超时、租约、重连与停机物理 drain 规则不变；代理不提供硬停止或 exactly-once 保证。
- 代理可见目标路由元数据，**使用代理不提供匿名性保证**。SOCKS5 本身不加密到代理的认证交换，
  应使用可信本地代理或受保护的代理链路；日志和检查输出中不要粘贴完整代理 URL 或目标 URL。

代理只改变运行时传输，不写入历史 routing snapshots，也不参与 `route_config_hash`。
启停代理或调整端点、凭证不会改写历史路由；已有待办仍按历史路由和当前运行时传输策略处理。
