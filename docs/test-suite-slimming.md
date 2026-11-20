# 测试套件精简报告

日期：2026-11-19。验证环境：Python 3.14.7 / Linux、pytest 9.2.0。

## 结论与范围

本次采用保守精简：减少 11 个重复执行项，合并 FIN/RST 测试主体但保留两个独立参数场景，
另减少 4 个普通成功输入的 CLI 子场景。没有修改生产代码、依赖、Fixture 实现或存储格式，
没有增加 Mock、skip、xfail，也没有删除当前失败的测试。

全量复测没有新增失败身份，但套件不是全绿：一个原有日志测试的 INFO/ERROR 子场景仍失败。
抽样发现一个拟删除测试有独立检测价值，已原样恢复；最终 7 类故障均能检出。
这不是对所有可能故障的等价性证明。

所有本地测量产物位于 `runtime/test-slim-20261119-8K0aQa/`，以下称为证据目录。
完整基线之前有一次运行触及终端的 600 秒上限，该不完整运行不参与比较。
后台审计结果读取失败，续接也因无活动超时，未取得可用的独立子代理审阅；
本报告依据直接代码审计与实际运行产物，不声称获得独立批准。

## 基线与结果

数量采用 pytest 收集项口径，同时单列函数定义和子场景，避免通过参数化制造数量下降。
pytest 9.2 的 JUnit suite `tests` 属性包含子场景，不能直接作为独立用例数；
本报告的收集项数由 collection 日志及 JUnit `testcase` 元素核对。

| 指标 | 修改前 | 修改后 | 变化 |
| --- | ---: | ---: | ---: |
| pytest 收集项 | 2,815 | 2,804 | -11 |
| `test_*` 函数/方法定义 | 2,626 | 2,618 | -8 |
| `test_*.py` 文件 | 396 | 395 | -1 |
| `test_*.py` 物理行数 | 53,817 | 53,705 | -112 |
| `tests/` 全部 Python 物理行数，含 Fixture/manual | 66,883 | 66,771 | -112 |
| `tests/` 非空、非 `#` 注释行数，含 docstring | 57,131 | 57,048 | -83 |
| 全量串行耗时 | 826.33 s | 786.63 s | -39.70 s，约 4.8% |
| 同口径受影响集合耗时 | 26.60 s | 24.75 s | -1.85 s，约 7.0% |
| 同口径受影响集合收集项 | 211 | 200 | 全部通过 |
| 全量通过的子场景 | 4,558 | 4,552 | -6 |
| 普通测试失败 / 失败子场景 | 2 / 2 | 0 / 2 | 无新增失败身份 |
| 跳过 | 1 | 1 | 原有权限条件 |
| 代码覆盖率 | 不可获得 | 不可获得 | 未安装 coverage/pytest-cov |

上述耗时各为单次同环境观测，不是重复采样的性能基准。代理 CLI 失败未在复测中重现，
其他未修改的慢测试也有耗时波动，不能把全部 39.70 秒差额归因于本次精简。
CLI 成功输入检查本身的 call duration 从 6.32 秒降至 4.52 秒；
同口径受影响集合中该检查从 6.29 秒降至 4.50 秒。

### 模块分布

完整的 396 个测试模块逐文件收集数量见证据目录的 `module-distribution.json`，
包含零收集项的辅助模块及删除的测试文件；下表仅按目录聚合。

| 目录 | 收集项：前 → 后 | Python 物理行数：前 → 后 |
| --- | ---: | ---: |
| `tests/application/` | 799 → 799 | 22,599 → 22,599 |
| `tests/architecture/` | 42 → 42 | 828 → 828 |
| `tests/clients/` | 71 → 71 | 1,509 → 1,509 |
| `tests/infrastructure/` | 830 → 830 | 16,577 → 16,577 |
| `tests/sources/` | 329 → 329 | 6,329 → 6,319 |
| `tests/unit/` | 744 → 733 | 12,470 → 12,368 |
| `tests/manual/` | 不参与自动收集 | 6,571 → 6,571 |

### 慢测试保留

主要成本来自真实 CLI、TLS、加密和持久化场景，而非被删除的 smoke checks。
以下基线慢测试均保留，没有按耗时直接删除：

| 基线用例 | call duration | 保留理由 |
| --- | ---: | --- |
| `test_polymarket_matrix_acceptance.py::test_reconciles_pipeline_when_cli_runs_restart_retry_and_dlq_recovery` | 30.84 s | 真实 CLI、独立解密、重启、未知 ACK、DLQ/requeue 的端到端联系 |
| `test_phase7_cli_controls.py::test_requeues_only_failed_targets_when_real_sdk_returns_false` | 26.22 s | 失败目标独立重投，成功兄弟不能重发 |
| `test_phase7_cli_controls.py::test_preserves_ids_when_killed_cli_and_online_backup_restart` | 24.64 s | 故障恢复、在线备份、原 ID 与待办工作连续性 |
| `test_cli_logging_acceptance.py::test_accepts_logging_when_public_runner_drives_real_tls_cli` | 23.48 s | 真实日志输出、私有信息边界及重启 append |
| `test_matrix_tofu_runtime_cli.py::test_dlqs_without_sharing_when_v2_required_baseline_is_missing` | 13.03 s | 缺少 TOFU baseline 时不得分享 group key 或写 room |

## 删除与合并依据

以下名称均省略所在文件中的 class 前缀；表内文件路径和方法名称可定位具体用例。
每项删除都以实际调用路径和保留见证为依据，而非代码相似度或覆盖率。

| 删除/缩减项 | 保留见证与理由 |
| --- | --- |
| `tests/unit/test_processor_options.py::test_keeps_shipped_snapshot_hash_when_processor_schemas_move` | `tests/unit/test_matrix_snapshot_compatibility.py::test_preserves_historical_bytes_when_matrix_schema_is_registered` 对同一 MINIMAL/example、同一解析入口、同一两个固定哈希，还检查历史 JSON 字节及客户端默认值；历史兼容性回归仍保留。 |
| `tests/unit/test_processing_processors.py::test_creates_runnable_protocol_adapter_when_factory_is_typed` | 将 `PluginFactory[PrefixOptions, Processor]` 类型赋值保留到 `test_prefixes_literally_when_prefix_contains_template_syntax`；同一 factory/create/process 路径使用更有区分力的字面前缀，mypy 继续检查类型契约。 |
| `tests/unit/test_routing_contracts.py::CompiledRoutingTests.test_runs_adapter_when_compiled_config_is_consumed` | 原例只取出 dataclass 中的本地 `ContentProcessor` 并调用它；`test_processing_router.py::test_preserves_order_when_multiple_routes_and_targets_match` 和 `tests/application/test_routing_compiler.py::test_preserves_order_when_historic_routes_and_chains_are_compiled` 观察真实路由、真实转换、处理器与目标顺序；frozen/slots 的独立测试保留。 |
| `tests/unit/test_source_factory.py::test_keeps_construction_cold_when_default_factory_is_used` | 同文件 `test_maps_settings_when_factory_receives_validated_options` 已对 create/close 使用相同 SDK 禁用 guard，检查零 secret lookup，并额外验证含 secret header 的设置映射和隔离；冷构造路径没有依赖普通 timeout 值的分支。 |
| `tests/unit/test_runtime.py::test_rejects_missing_configuration_when_runtime_runs` | `tests/application/test_runtime_configuration.py::test_import_stays_cold_when_configuration_is_missing` 在新子进程调用相同 `Runtime.run()`，要求相同异常且不得加载 SDK；同文件另保留进程内无资源副作用的非法配置检查。删除无其他内容的旧测试文件。 |
| `test_network_proxy_enabled.py::test_skips_proxy_values_when_proxy_is_omitted_or_disabled` 的 2 个参数 | 同文件 `test_skips_proxy_names_when_proxy_is_omitted_or_disabled` 同时使用无环境名称的 mapping 和不可读取的 SecretProvider，得到相同 disabled ProxyConfig，并验证 resolve 返回 None；名称存在不增加该早返回路径的故障类别。 |
| `test_network_proxy_enabled.py::test_requires_proxy_names_when_proxy_is_explicitly_enabled` 的 2 个参数 | `test_network_configuration.py::test_reports_missing_name_when_proxy_authentication_environment_is_incomplete` 对同一显式 enabled 配置逐个缺失名称，还检查名称及秘密不泄漏；将保留用例的路径断言从 suffix 检查加强为精确相等。 |
| `test_network_proxy_enabled.py::test_preserves_snapshot_when_proxy_enabled_flag_changes[True]` | `test_network_configuration.py::test_preserves_snapshot_when_proxy_url_references_or_values_change` 已包含同一 enabled/auth 配置及更完整的变化矩阵；omitted/False 两个不同政策状态仍单独保留。 |
| `test_network_configuration.py::test_preserves_legacy_wire_defaults_when_no_proxy_is_configured` 的空 suffix 参数 | 无 network 的原始 MINIMAL/example 字节、哈希和客户端默认值已由历史快照见证检查；此处保留显式 `network: {}` 场景及全部原有断言。 |
| `tests/sources/test_socks_wire_faults.py` 的两个 closure success 函数 | 合并为 `test_marks_closure_when_reader_reports_fin_or_reset[fin/reset]`；保留真实 StreamReader、FIN 与 ConnectionResetError 两个分支及同一 closure 断言，收集项不减少。 |
| `tests/unit/test_cli.py::test_validates_polymarket_when_supported_intervals_and_dedup_are_selected` 中 30/60 秒输入 | 两者只是正整数有效域内的普通值，没有新增验证分支；仍对省略值、最小值 1、3599/3600、7200 及两种 dedup 做真实 CLI 检查。4 个重复子场景减少，但该测试仍被收集。 |

### 撤回的删除

`tests/unit/test_processing_pipeline.py::test_propagates_typed_error_when_plugin_fails`
最初被视为异常对象身份测试的重复项，但 `RoutingError` 的 `code` 字段可变。
注入“原位改写错误码后仍抛出同一个对象”时，
`test_pipeline_evaluation.py::test_raises_original_error_when_legacy_pipeline_is_used` 仍通过，
而原测试的固定错误码断言失败。因此身份和错误码是两个独立故障维度，不能相互替代。

已原样恢复该测试及 import，没有修改其断言；该文件最终 Git diff 为空。
上述最终指标来自恢复后的 200 项相关检查和 2,804 项全量复测，不使用恢复前的中间结果。

## 保留的关键行为与争议项

- 历史快照固定字节/哈希、默认值、secret-free 投影、历史路由绑定和 API 兼容边界均保留。
- 路由隔离、JSON 所有权、错误身份、取消、超时前后状态、反复取消下的 physical drain 均保留。
- SQLite 事务回滚、checkpoint 原子提交、显式 null/无更新、并发、claim token、独立目标重试与 DLQ 恢复均保留。
- SOCKS 的 FIN、RST、活连接、意外数据、取消和非 reset 错误仍独立检查；TLS、远端 DNS、认证、分片和禁止直连回退的 wire 测试均保留。
- Matrix 的 SAS/TOFU、两把 key、成员/设备变化、提交后最终刷新与 ready resume 是不同授权或状态路径，未按相似代码合并。
- `test_delivery_retry.py` 与 `test_routing_retry.py` 虽有相似 backoff 检查，但实现独立、默认预算分别为 6/3，且 delivery 独有 Retry-After，因此保留。
- `test_phase7_cli_loopback.py` 中 runner CLI、数据身份损坏但计数相等、删除 durable delivery 等昂贵用例检测不同故障，保留。
- 普通 API 与带 trace 的 evaluation API 的返回值、异常和 trace budget 契约不同，保留；异常对象身份和固定错误码检查均保留。
- 架构 import 语法矩阵及注入非法 source-to-client import 的负向检查保留。
- 不能确认冗余的复杂 Fixture、Mock 和多阶段集成场景默认不动；未进行全套 Fixture 迁移或把 unittest 强行改写为 pytest。

## 故障检测抽样

变异仅在隔离进程内重载对应模块，不改写 `src/` 文件。前 6 类变异分别执行精简前的
拟删组、精简前的保留组、精简后的保留组，要求产生测试失败且没有 collection error。
第 7 类额外对比身份检查与恢复后的原错误码检查，直接验证撤回删除的必要性。

| 注入的故障 | 原拟删检查 | 原替代检查 | 最终保留检查 |
| --- | --- | --- | --- |
| 快照哈希错误 | 是 | 是 | 是 |
| TextPrefix 丢失前缀 | 是 | 是 | 是 |
| `run_pipeline` 吞掉 typed error | 是 | 是 | 是 |
| disabled proxy 仍解析凭证 | 是 | 是 | 是 |
| enabled proxy 接受缺失凭证名称 | 是 | 是 | 是 |
| routing snapshot 泄漏 network 配置 | 是 | 是 | 是 |
| 异常对象的错误码被原位改写 | 检出，恢复后复验 | 漏检 | 恢复原测试后检出 |

证据为 `mutation-comparison.json` 及 20 组 `mutation-*.log/.xml`。
确实发现过拟删方案会降低检测能力的证据，已据此恢复测试；最终 7 类故障均被检出，
全量也未出现新的失败身份。
没有覆盖率数据，也没有执行全量变异测试，因此不声称整体故障检测能力得到形式化证明。

## 失败、跳过与验证

- 基线两个普通失败位于 `tests/application/test_global_proxy_cli.py`：
  `test_fails_cold_when_global_proxy_coexists_with_enabled_apprise` 和
  `test_provisions_sender_when_global_authenticated_proxy_is_configured`，均在 provision 返回码检查失败。
  未修改它们；精简前定向复测和最终全量都通过，记录为已有不稳定迹象，未定位根因或宣称修复。
- `tests/application/test_polymarket_runtime_logging.py::test_reaches_owned_stderr_and_file_when_default_runtime_reports_fallback`
  的 INFO/ERROR 子场景在基线、精简前定向复测及最终全量均失败：文件有日志，而捕获的 stderr 为空。
  保留原断言与测试，没有为了全绿删除、弱化或 skip。
- `tests/infrastructure/test_matrix_state.py` 原有 `needs chown` 测试因非 root 权限跳过；未增加跳过或 xfail。
- 第一批相关检查为 63 passed / 83 subtests；第二批为 133 passed / 24 subtests；
  第三批含真实 proxy wire 使用者为 90 passed / 15 subtests。恢复后的最终相关集合为 200 passed / 98 subtests。
  分批日志反映对应批次，最终状态以恢复后的相关集合和全量为准。
- 直接 unittest 入口对相关模块运行 62 项测试，全部通过，见 `unittest-focused.log`；未强制迁移既有 unittest 测试。
- `python3 -m ruff check .`、`python3 -m mypy` 和 `python3 -m pip check` 通过；mypy 检查 783 个文件。
  所有修改后的测试模块 LSP diagnostics clean，均少于 250 个非空、非注释行。
  Markdown 未配置 LSP，报告与变更记录已人工核对，没有安装服务器。
- 245 个生产 Python/SQL 文件前后 SHA-256 一致，生产路径及依赖配置的 Git diff 为空。
  没有安装工具或依赖、推送或创建 worktree。

全量使用同一命令形态，仅分配不同的 JUnit/log/basetemp 文件名，始终串行：

```bash
python3 -m pytest -vv --durations=40 --junitxml=REPORT.xml \
  -o cache_dir=UNIQUE_RUNTIME_DIRECTORY/pytest-cache \
  --basetemp=UNIQUE_RUNTIME_DIRECTORY/test-tmp
```

实际两次运行均将 `TMPDIR` 设置为证据目录下已创建的 `tmp/`，stdout/stderr 保存为
`baseline-complete.log` / `final-restored.log`。报告中的占位路径不是新的可直接复用运行目录。
`final.log/.xml` 与 `focused-after.log/.xml` 是恢复测试前的中间产物，不参与最终对比。

复核入口：`comparison.json`、`module-distribution.json`、`baseline-inventory.json`、`final-inventory.json`、
`baseline-complete.xml`、`final-restored.xml`、`focused-before.log`、`focused-restored.log`、`batch1/2/3.log`、
`baseline-failure-recheck.log`、`mutation-comparison.json`、`ruff-full.log`、`mypy-full.log`、
`pip-check.log`、`unittest-focused.log`。`manual-qa.json` 另记录直接 CLI help、有效/缺失配置及真实 PureRouter
成功路由/错误历史哈希的驱动结果；不是 provider 或其他 Python 版本/平台的验收。
