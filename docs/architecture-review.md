# Phase 8 Architecture Review

**Status: IN PROGRESS. 本文是首个已授权文档切片，不是 Phase 8 完成、独立批准或发布声明。**
阶段起点由协调者提供：`master`，baseline HEAD `9cdfe74`；本切片未运行 Git 核验身份。
本次只创建本文，检查现有测试及引用，不执行测试、构建、服务或 provider 请求。
实施按 [Incremental Commit Workflow](../AGENTS.md#incremental-commit-workflow) 分片，
协调者审阅并立即提交本独立切片后，才进入下一切片；最终 QA 不作为首次提交的前置条件。

## Scope And Evidence Status

依据 [原始设计](../python_message_relay_engine_design.md) §10、§10.1、§12.2 建立逐项追踪。
编号按原文顺序固定：`F01..F19`、`I01..I08`、`D01..D14`，不是原设计已有编号。
现行接口与限定以 `AGENTS.md` 和 [Phase 7 ADR](decisions/phase-7-runtime.md) 为准，
不把设计中的示意 API、早期空 CLI 或推荐指标当成当前契约。
All test paths and commands below are relative to the repository root.
`path.py::Class::test_method` denotes an existing pytest node ID, not a recorded run.

| Code | Status | 本文中的含义 |
| --- | --- | --- |
| I | inspected-existing-test | 已读现有测试及相关断言，只证明引用和测试意图存在 |
| P | pending execution | 当前候选版尚待实际运行、人工检查或补足证据，不是通过 |
| L | accepted limitation | 按现行契约保留的语义限制，不是完整设计字面保证 |
| D | deferred | 使用者明确排除或延期，不算本阶段待安装工具问题 |
| H | missing historical external evidence | ADR 留有历史记录，原始外部工件未在本阶段重新核验 |

`I/P` 表示已检查测试、待执行；`I/P/L` 还要求按限定解释结果。所有矩阵均为初始状态。
阶段开始时 `../../tmp/opencode` 为空，旧 logs、wheel、receipts、ledger 与 verdict 原件不可用。
Phase 7 ADR 的 `1377` tests、source/wheel `10000/20000`、独立 `APPROVE / HIGH`
均为 **H：仓库记录的历史**，不是本阶段新跑结果，也不是已重新检查的原始证据。
不补造旧日志，不把新执行归为历史执行者，不从旧批准推定新 tree 或 wheel 已通过。
环境边界为已有 **Python 3.14.7/Linux**；`requires-python >=3.12` 是要求，
不是 Python 3.12、其他解释器或跨平台验证。本文未重新探测环境版本。

## Contract Qualifications

| ID | 决策与限定 |
| --- | --- |
| Q01 | SQLite 是持久化事实来源；内存 wake notifications 仅加速扫描。批次与 checkpoint、fan-out 与 routed 状态分别原子提交；取消已排队的 COMMIT 可能已成功。 |
| Q02 | 保留 at-least-once attempts，绝不承诺 exactly-once。远端已收但本地超时或崩溃后记为 unknown，租约恢复可能重复；grace 请求取消，不是物理硬停。 |
| Q03 | Generic Client 可给出可信 rate_limited / retry_after_seconds 或 permanent。Apprise 的 NotifyBase.notify 只给 Boolean，False 通常是 unknown，不能推断 429、权限 4xx、Retry-After 或 remote ID；空 body 等本地确定错误另行分类。 |
| Q04 | Generic ws_json 无 replay/checkpoint；gap_risk 的 disconnect、backpressure、shutdown 表示可能丢数，不是测得丢数或完整恢复。无限重连及最终 jittered delay <=60s 不补齐缺口。 |
| Q05 | 每条 event 保留原始 route_config_hash；快照 canonical hash 校验及 immutable UPDATE trigger 不可绕过。当前规则变化不改历史路由；Client/target/plugin/destination-reference 改义须拒绝，先 drain 或显式迁移，无 hot reload。 |
| Q06 | Retention 保护 active children、open family DLQ 与 unfinished history，保留全部 DLQ markers、snapshots、checkpoints。删除 ID 后失去去重保护；parent chunk 不是硬 SQL-row、wall-time 或 disk-size bound，也不执行 VACUUM。 |
| Q07 | Runtime/polling/operations 的 guarded storage 存续期间全局抑制共享 aiosqlite logger，包括无关使用者，直至 physical close 和首次 stop acknowledgement 收尾。旧 openers 在 guard 外不变；其他 scoped logger 保留 outside markers，不能宣称所有日志完全隔离。 |
| Q08 | Entry Points 和所有 plugins 是完全可信代码，非 sandbox。owned 输出白名单不能保证任意插件日志/traceback 无敏感内容；SQLite/backup 合法保存消息内容，需私有权限，不能宣称整库无敏感数据。 |
| Q09 | Online Backup 成功及 integrity 检查不等于恢复完成。必须恢复原有 pending event/delivery IDs、checkpoint、历史快照及绑定并真正继续处理；切换路径前停止全部 cooperating 和 legacy writers，不替换 live DB。 |
| Q10 | Runtime/显式 db migrate 的 Linux ownership 是 cooperative，不约束旧 openers 或任意 writer。health 是事件循环最近观察加只读 DB probe，不是即时存活或 provider 健康保证。 |

本切片保持 migration `0001`、版本、依赖、lock、wire/canonical hashes 与 provider example 不变。
全部 Docker、release/tag、真实 provider 流量、生产部署及完整安全审计均为 D，不产生相应工件。
常见 YAML/模板注入及 owned-output 泄漏检查仍在本次 review 范围，不等于完整安全审计。

## Existing Test Inventory

以下 `E` 引用均为 I/P，已检查相应测试实现，但未在本切片执行。矩阵复用编号以便复查。
同一行多个 node IDs 是互补证据；不得把分开的 component tests 写成已完成的整体验证。

| ID | Existing concrete test nodes |
| --- | --- |
| E01 | `tests/architecture/test_boundaries.py::ImportBoundaryTests::test_rejects_import_when_adapters_cross_layers`; `tests/architecture/test_boundaries.py::PackageArchitectureTests::test_package_obeys_boundaries_when_all_source_files_are_checked` |
| E02 | `tests/architecture/test_phase7_cli_boundaries.py::PhaseSevenCliBoundaries::test_rejects_source_client_edge_when_injected_into_a_repository_snapshot`; `tests/architecture/test_phase7_cli_boundaries.py::PhaseSevenCliBoundaries::test_rejects_import_when_cli_helpers_access_drivers_or_third_party_libraries` |
| E03 | `tests/application/test_source_runner_errors.py::SourceRunnerErrorTests::test_reports_fixed_reason_when_source_raises_an_expected_failure`; `tests/application/test_source_runner_errors.py::SourceRunnerErrorTests::test_propagates_unchanged_when_storage_commit_fails` |
| E04 | `tests/infrastructure/test_inbox_batches.py::InboxBatchTests::test_rejects_batch_when_external_id_is_missing_or_blank` |
| E05 | `tests/infrastructure/test_inbox_batches.py::InboxBatchTests::test_rolls_back_batch_when_second_insert_fails_a_real_sql_trigger`; `tests/infrastructure/test_inbox_batches.py::InboxBatchTests::test_rolls_back_events_when_checkpoint_write_fails` |
| E06 | `tests/application/test_source_runner_transactions.py::SourceRunnerTransactionTests::test_keeps_gate_through_rollback_when_insert_is_cancelled_repeatedly`; `tests/application/test_source_runner_transactions.py::SourceRunnerTransactionTests::test_recovers_persisted_cursor_when_cancellation_follows_queued_commit` |
| E07 | `tests/application/test_routing_periodic.py::RoutingPeriodicTests::test_scans_without_notifications_when_periodic_wait_completes` |
| E08 | `tests/application/test_routing_session.py::RoutingSessionTests::test_completes_without_delivery_when_no_route_matches`; `tests/application/test_routing_session.py::RoutingSessionTests::test_retries_entire_event_when_later_route_fails`; `tests/application/test_routing_session.py::RoutingSessionTests::test_exhausts_poison_event_when_fixed_clock_reaches_each_retry` |
| E09 | `tests/infrastructure/test_routing_atomicity.py::RoutingAtomicityTests::test_rolls_back_fanout_when_the_second_insert_aborts` |
| E10 | `tests/application/test_dispatcher_delivery.py::DispatcherDeliveryTests::test_finishes_siblings_independently_when_one_client_keeps_failing` |
| E11 | `tests/application/test_dispatcher_physical.py::DispatcherPhysicalTests::test_records_unknown_after_drain_when_timeout_has_a_late_success` |
| E12 | `tests/infrastructure/test_delivery_recovery.py::DeliveryRecoveryTests::test_marks_unknown_and_retries_when_expired_claim_has_budget`; `tests/infrastructure/test_delivery_recovery.py::DeliveryRecoveryTests::test_rejects_all_old_results_when_recovery_and_takeover_change_token` |
| E13 | `tests/infrastructure/test_delivery_results.py::DeliveryResultTests::test_caps_without_jitter_when_rate_limit_has_trusted_retry_after`; `tests/infrastructure/test_delivery_results.py::DeliveryResultTests::test_persists_fixed_failures_when_each_category_is_recorded` |
| E14 | `tests/clients/test_apprise_client.py::AppriseClientTests::test_maps_unknown_when_http_status_is_failure`; `tests/clients/test_apprise_client.py::AppriseClientTests::test_resolves_fresh_secret_when_validating_then_sending` |
| E15 | `tests/sources/test_ws_source.py::WsSourceTests::test_skips_invalid_messages_when_valid_message_follows` |
| E16 | `tests/application/test_ws_supervisor_reconnect.py::WsSupervisorReconnectTests::test_reconnects_forever_when_empty_attempts_keep_ending`; `tests/application/test_ws_supervisor_reconnect.py::WsSupervisorReconnectTests::test_caps_final_delay_when_jitter_would_exceed_sixty_seconds` |
| E17 | `tests/infrastructure/test_inbox_storage.py::InboxStorageTests::test_classifies_busy_when_an_external_writer_holds_the_database`; `tests/infrastructure/test_inbox_boundaries.py::InboxBoundaryTests::test_classifies_full_when_real_sqlite_page_limit_is_reached` |
| E18 | `tests/infrastructure/test_operations_retention.py::OperationsRetentionTests::test_keeps_family_when_any_child_is_active`; `tests/infrastructure/test_operations_retention.py::OperationsRetentionTests::test_protects_all_siblings_when_any_delivery_has_open_dlq`; `tests/infrastructure/test_operations_retention.py::OperationsRetentionTests::test_protects_family_when_parent_has_open_routing_dlq`; `tests/infrastructure/test_operations_retention.py::OperationsRetentionTests::test_keeps_history_when_terminal_child_has_unfinished_attempt` |
| E19 | `tests/unit/test_configuration.py::ConfigurationTests::test_rejects_config_when_environment_name_is_unset` |
| E20 | `tests/application/test_polling_preflight.py::PollingPreflightTests::test_cleans_sources_when_destination_preflight_fails`; `tests/application/test_polling_preflight.py::PollingPreflightTests::test_rejects_before_database_when_snapshot_differs_from_current_config` |
| E21 | `tests/unit/test_registry.py::RegistryTests::test_rejects_plugin_when_duplicate_or_api_is_invalid`; `tests/unit/test_registry.py::RegistryTests::test_discovers_plugin_when_entry_point_has_a_descriptor` |
| E22 | `tests/infrastructure/test_inbox_replay.py::InboxReplayTests::test_recovers_one_event_when_fake_source_replays_after_reopen`; `tests/infrastructure/test_inbox_batches.py::InboxBatchTests::test_deduplicates_when_ids_repeat_in_one_source_namespace` |
| E23 | `tests/infrastructure/test_routing_fanout.py::RoutingFanoutTests::test_keeps_existing_delivery_when_pending_event_has_the_same_target`; `tests/infrastructure/test_routing_fanout.py::RoutingFanoutTests::test_distinguishes_routes_when_target_identifiers_match` |
| E24 | `tests/infrastructure/test_delivery_results.py::DeliveryResultTests::test_changes_nothing_when_completion_is_repeated`; `tests/infrastructure/test_delivery_results.py::DeliveryResultTests::test_keeps_siblings_independent_when_one_succeeds_and_one_retries` |
| E25 | `tests/unit/test_models.py::ValueModelTests::test_retains_schema_when_message_round_trips`; `tests/unit/test_models.py::ValueModelTests::test_rejects_batch_when_limits_are_exceeded` |
| E26 | `tests/unit/test_config_normalization.py::ConfigNormalizationTests::test_hashes_equally_when_equivalent_plugin_defaults_are_explicit`; `tests/unit/test_configuration.py::ConfigurationTests::test_hash_is_canonical_when_yaml_keys_or_secret_values_change`; `tests/unit/test_configuration.py::ConfigurationTests::test_preserves_semantic_order_when_routes_or_processors_change` |
| E27 | `tests/infrastructure/test_json_logging.py::JsonLoggingTests::test_whitelists_fields_when_repository_outcomes_include_private_state`; `tests/infrastructure/test_polling_storage_logging.py::PollingStorageLoggingTests::test_hides_sql_parameters_when_root_logging_is_debug` |
| E28 | `tests/infrastructure/test_inbox_snapshots.py::InboxSnapshotTests::test_rejects_update_when_snapshot_mapping_is_modified_directly`; `tests/infrastructure/test_inbox_snapshots.py::InboxSnapshotTests::test_rejects_snapshot_when_hash_does_not_identify_the_canonical_rules` |
| E29 | `tests/infrastructure/test_inbox_storage.py::InboxStorageTests::test_keeps_snapshot_when_configuration_changes_after_ingestion` |
| E30 | `tests/application/test_routing_compiler.py::RoutingCompilerTests::test_routes_historic_bytes_when_current_configuration_has_changed`; `tests/application/test_routing_compiler.py::RoutingCompilerTests::test_revalidates_envelope_when_forged_bytes_reuse_a_cached_hash` |
| E31 | `tests/application/test_delivery_binding.py::DeliveryBindingTests::test_rejects_redirect_when_current_target_identity_changes`; `tests/application/test_delivery_binding.py::DeliveryBindingTests::test_compiles_historical_rules_when_current_processors_have_changed` |
| E32 | `tests/infrastructure/test_routing_snapshots.py::RoutingSnapshotReadTests::test_preserves_malformed_json_when_routing_reads_historic_snapshot` |
| E33 | `tests/infrastructure/test_operations_backup.py::OperationsBackupTests::test_processes_original_pending_ids_when_backup_is_restored`; `tests/infrastructure/test_operations_backup.py::OperationsBackupTests::test_restores_committed_state_when_source_has_live_wal` |
| E34 | `tests/infrastructure/test_operations_cold.py::OperationsColdTests::test_creates_nothing_when_existing_database_is_missing`; `tests/infrastructure/test_operations_cold.py::OperationsColdTests::test_imports_no_adapters_when_reader_is_used_in_fresh_process` |
| E35 | `tests/application/test_runtime_failures.py::RuntimeFailureTests::test_publishes_failed_before_drain_when_startup_fatal_is_falsy` |
| E36 | `tests/application/test_runtime_lifecycle.py::RuntimeLifecycleTests::test_holds_owner_when_repeated_cancellation_meets_physical_tail` |
| E37 | `tests/application/test_phase7_cli_controls.py::Phase7CliControlTests::test_preserves_ids_when_killed_cli_and_online_backup_restart`; `tests/application/test_phase7_cli_controls.py::Phase7CliControlTests::test_requeues_only_failed_targets_when_real_sdk_returns_false`; `tests/application/test_phase7_cli_controls.py::Phase7CliControlTests::test_retains_owner_when_repeated_signals_exceed_shared_grace` |
| E38 | `tests/unit/test_config_input_boundaries.py::ConfigurationInputBoundaryTests::test_cli_fails_safely_when_boundary_inputs_are_invalid`; `tests/unit/test_configuration.py::ConfigurationTests::test_rejects_yaml_when_keys_or_tags_are_unsafe` |
| E39 | `tests/unit/test_processing_processors.py::ProcessorSchemaTests::test_rejects_template_when_syntax_exceeds_simple_named_fields` |
| E40 | `tests/application/test_polling_session_https.py::PollingHttpsTests::test_runs_native_intervals_when_https_events_repeat_across_restart` |
| E41 | `tests/infrastructure/test_inbox_storage.py::MigrationTests::test_reopens_idempotently_when_migration_was_already_applied`; `tests/infrastructure/test_inbox_boundaries.py::InboxBoundaryTests::test_sets_pragmas_when_each_connection_opens` |
| E42 | `tests/infrastructure/test_delivery_atomicity.py::DeliveryAtomicityTests::test_rolls_back_death_and_history_when_dlq_insert_aborts`; `tests/infrastructure/test_delivery_atomicity.py::DeliveryAtomicityTests::test_rolls_back_success_when_attempt_update_aborts` |

## Design Section 10 Failure Matrix

每行都是本 review 的 P0 inventory 项，验收断言用 English 精确描述。限定见 Q01..Q10。
`P` 包括实际执行及未闭合组合场景，不能因找到测试就升级为通过。

| ID | 原设计故障 | Required assertion / inspected evidence | Initial status |
| --- | --- | --- | --- |
| F01 | Source 获取失败 | No commit or wake; persisted checkpoint unchanged; E03. | I/P |
| F02 | Batch 第 N 条校验失败 | Reject the whole batch; zero inserted events and unchanged checkpoint; E04. | I/P |
| F03 | 入站写后、commit 前中断 | Roll back events and checkpoint; drain repeated cancellation before reuse; E05, E06. | I/P |
| F04 | commit 后、唤醒前崩溃 | Recover persisted work without notify; E06, E07, E22 are component evidence, not one exact-window process-crash control. | I/P |
| F05 | 路由零 target | Mark routed with zero deliveries; repeated scans do no work; E08. | I/P |
| F06 | Processor 抛错 | Typed routing failure retries whole event, then routing DLQ; zero partial deliveries; E08. Unexpected trusted-plugin bugs propagate. | I/P/L |
| F07 | 部分 fan-out 后事务失败 | Roll back all deliveries and parent routed transition; E09. | I/P |
| F08 | A 成功、B 失败 | A sends once; only B retries/exhausts; independent attempts and DLQ; E10, E24. | I/P |
| F09 | B 超时但远端已收到 | Keep started until physical drain, then unknown/send_timeout; remote duplicate remains possible; E11, Q02. | I/P/L |
| F10 | 发送成功、记账前崩溃 | Expired sending becomes explicit unknown before retry; E12, E37. CLI control kills an admitted send, not every possible post-success instruction window. | I/P/L |
| F11 | 旧 claim 回包 | Stale token success/failure/refund returns False and changes no durable row; E12. | I/P |
| F12 | 多次 429 | Generic trusted Retry-After is capped without jitter; sibling remains independent; E13, E24. Repeated-rate-limit integration remains to verify; Apprise Boolean cannot expose 429, Q03. | I/P/L |
| F13 | 明确权限/永久 4xx | Explicit generic permanent classification creates delivery DLQ atomically; E13, E42. Apprise remote False remains unknown, E14, Q03. | I/P/L |
| F14 | WS 非法 JSON | Reject/report invalid application messages and process the following valid message; E15. SDK oversize may instead close transport. | I/P/L |
| F15 | WS 长断网且无 replay | Reconnect indefinitely with capped delay and gap_risk; no fabricated loss/recovery count; E16, Q04. | I/P/L |
| F16 | SQLite busy/disk full | Preserve batch/checkpoint on busy/FULL; propagate storage failure to stop acquisition, never discard durable work; E17, E03. Runtime alarm verification remains pending. FULL uses SQLite page-limit injection, not host-disk exhaustion. | I/P |
| F17 | 删除未完结数据 | Retention excludes pending/retry/sending, open family DLQ and unfinished history; E18, Q06. | I/P/L |
| F18 | 目标密钥未配置 | Config/preflight fails before DB work or sends; E19, E20. Real runtime command boundary still needs fresh controls. | I/P |
| F19 | 重复插件/API 错误 | Reject invalid registration/discovery; E21. Independently verify API-version rejection and safe plugin-name diagnostics, not just duplicate-name rejection. | I/P |

## Design Section 10.1 Invariants

| ID | 原设计不变量 | Evidence and required follow-through | Initial status |
| --- | --- | --- | --- |
| I01 | 相同 source/dedup_key 重复提交只保留一条 | E22 tests replay across reopen and source namespaces; audit N-repeat coverage. Content-window cross-bucket replay is not strong idempotency. | I/P/L |
| I02 | 每个 routed intent 最多一个 Delivery | E23 checks existing tuple preservation and distinct route identities; retain UNIQUE(event_id, route_id, target_id). | I/P |
| I03 | succeeded 无自动回退 | E24 rejects repeated completion; E10 never resends succeeded sibling; verify recovery paths too. | I/P |
| I04 | target attempts/next_attempt 互不串改 | E24 compares sibling rows/history; E10 checks six B failures against one A send. | I/P |
| I05 | Event/Content JSON 往返等价 | E25 covers InboundMessage JSON round trip; complete SourceEvent/text/JSON variant inventory before closing this broader invariant. | I/P |
| I06 | 同规范化规则同 hash，不同规则不同 hash | E26 covers effective defaults, secret-value independence and semantic ordering; E30 checks changed current rules and forged cache envelopes. | I/P |
| I07 | 日志/SQLite 无凭证泄漏 | E27, E26, E13, E37 cover owned logs, snapshot projection, fixed error persistence and CLI canaries. Scan resolved-secret canaries, not legitimate message content; Q07/Q08 apply. | I/P/L |
| I08 | 所有相关模块禁止跨层 import | E01, E02 cover repository AST and forbidden-edge control. Require manual indirect-I/O/call-graph review as a separate gate; AST success alone is insufficient. | I/P |

## Design Section 12.2 Definition Of Done

十四项保持原始顺序，不勾选完成；历史数字不用于关闭当前 DoD。

| ID | 原设计 DoD | Concrete trace / remaining acceptance | Initial status |
| --- | --- | --- | --- |
| D01 | Source/Processing/Client 无互导或直接具体调用 | I08, E01/E02; review dynamic imports, initializers, service locators and indirect runtime calls manually. | I/P |
| D02 | SourceBatch/checkpoint 同事务、故障回滚 | F01..F04, E04/E05/E06/E22; execute rollback and queued-COMMIT controls. | I/P |
| D03 | 不可变快照、路由/fan-out 同事务 | F07, E28/E29/E30/E31/E32; validate stored bytes before cache, old rules after current config changes, and changed-target rejection. | I/P |
| D04 | 每个 event/route/target 独立重试/死信 | F08/F13, I02/I04, E23/E24/E42; retain lifetime attempts and failed-target-only requeue, E37. | I/P |
| D05 | sending 租约/token/重启恢复 | F10/F11, E12/E37; explicit unknown, stale CAS rejection and original-ID recovery. | I/P/L |
| D06 | 不承诺 exactly-once，说明含糊超时重复风险 | F09/F10, E11/E12; wording must retain Q02 in final README/runbook. | I/P/L |
| D07 | HTTP/WS 本地上游和故障测试 | E40, E15/E16, E37; real TLS mixed source/wheel controls remain pending. | I/P/L |
| D08 | text/JSON 校验、大小限制、受限模板 | E25/E38/E39; verify storage caps for custom Sources as well as model boundaries. | I/P |
| D09 | YAML/Registry/Entry Points/密钥与脱敏 | F18/F19, E19/E20/E21/E26/E38; trusted import is not a sandbox. | I/P/L |
| D10 | Migration/外键/WAL/备份/retention 可执行 | E41/E17/E18/E33/E34; actual pending-ID resume required by Q09, not file-exists proof. | I/P/L |
| D11 | CLI 启动/config/status/DLQ 查看重投 | E35/E36/E37/E38/E34; execute real command exits 0/1/2, health freshness and real PTY; old inert openers stay explicit. | I/P |
| D12 | Telegram/飞书 env 凭证、单目标结果 | E19/E14/E10/E37 are adapter/loopback evidence only. Real Telegram/Feishu traffic is deferred; no provider delivery claim. | I/P/L/D |
| D13 | 本地 E2E 与 10,000 条/日仿真 | Existing driver `tests/manual/phase7_acceptance.py::run_acceptance`; historical Phase 7 counts are H. Fresh full source and final-wheel loads required. | I/P/H |
| D14 | README/Runbook 操作、限制、排错、备份升级 | Current README/Phase 7 ADR are context only; `docs/operating-runbook.md` is a later planned deliverable, not an existing reference or this slice's edit. | P |

## P0 Inventory And Open Evidence Gaps

这里的 P0 是 review inventory，不是仓库 pytest marker；不使用或虚构 `pytest -m p0`。
Minimum P0 selection = all nodes listed in E01..E42, traced through F01..F19 and
the invariant/DoD supplements. Expand every E row to all its listed nodes.
执行清单须逐条绑定 F/I/D、实际命令、退出码、断言、候选字节及执行者，不能只报总 tests 数。
完整 suite 不能代替下列覆盖缺口的核验；新增行为测试须先实际失败，再按批准范围修复并独立提交。

| Gap | 为何尚未关闭 | Exact verification required |
| --- | --- | --- |
| P0-G01 | import guard 不证明纯计算或无反向运行时调用 | Inspect import/from forms, relative/root-package aliases, nested/type-only imports, dynamic imports, initializers, injected concrete calls and indirect I/O in domain/contracts/processing; run E01/E02 forbidden-edge control. |
| P0-G02 | component coverage 不等于每个进程故障窗口已注入 | Resolve F04 exact commit-before-wake crash evidence, F10 post-send accounting window, F12 repeated trusted rate-limit sibling isolation, F16 runtime alarm, and F19 independent invalid-API/name diagnostics; add targeted regressions only if existing coverage is insufficient. |
| P0-G03 | 不变量和隐私尚未做最终候选扫描 | Complete I01/I05 variant inventory; run E26/E28/E29/E30/E31/E32; scan fake-secret canaries across owned logs, snapshots, sidecar, CLI and safe persisted error fields under Q07/Q08. |
| P0-G04 | 备份存在不等于恢复原任务 | Run E33/E37 and inspect `tests/infrastructure/operations_backup_fixture.py::OperationsBackupFixture::assert_restores_pending_work` plus `tests/manual/phase7_control_recovery.py::crash_backup_control`; compare original IDs, snapshots/bindings/checkpoints, then finish those pending IDs. |

## Remaining Gates

以下是后续协调者工作，不是本切片已执行的命令。先完成各独立切片的 focused checks 和立即提交，
再做阶段最终验证；发现修复使用新提交，不 amend/squash，也不累计到阶段末才开始提交。

| Gate | 状态 | Required scope |
| --- | --- | --- |
| G01 源码与边界 | P | Full pytest/unittest, architecture plus forbidden-edge control, Ruff, strict Mypy, pip check; relevant Python LSP and module-size audit; protected-byte comparison. |
| G02 人工架构与风险 | P | Close P0-G01..G04 with code inspection and real-surface evidence; review common injection/privacy boundaries, not a full security audit. |
| G03 实际运维 | P | Source/wheel API and CLI, real PTY, cold reads without plugins/secrets/create/migrate, blocked-loop stale health with DB gauges visible, DLQ privacy/requeue, lease recovery and shared-grace physical drain. |
| G04 最终工件 | P | Rebuild final README-bearing wheel without install/resolution; audit package/stubs/migration/RECORD/entrypoint, declared dependencies/Python metadata, exact UTF-8 README/METADATA body parity and wheel import origins. |
| G05 完整负载 | P/H | Fresh source and final-wheel runs: 10,000 unique inputs, 20,000 successful deliveries, <=1 KiB/input, <=1800s, <=512 MiB peak RSS and <=32 MiB drained-tail growth; reconcile identities, attempts, receipts, backlog/DLQ. |
| G06 独立审查 | P | ONE serial independent gate after primary source/wheel/manual/full-load evidence; bind exact reviewed bytes and distinguish reviewer reruns from evidence inspection. No parallel panel or inherited verdict. |
| G07 文档与交付绑定 | P | Later runbook/changelog and approved README limitations; external ledger records final doc/tree/wheel identities, parity, actual commands/results/owners and actual commit identities, never self-referential final hashes. |

### Future Source Commands

Use only already provisioned dependencies. These commands have not been run for this slice.

```bash
python3 -m pytest
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
python3 -m pytest tests/architecture
python3 -m ruff check .
python3 -m mypy
python3 -m pip check
PYTHONPATH=src:. timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path src
PYTHONPATH=.:src timeout --signal=TERM --kill-after=15s 180s python3 -m tests.manual.phase7_controls --relay-path src --scenario all
```

### Future Wheel And Load Evidence

`wheel-imports` below is a caller-selected relative extraction of the final audited wheel,
not a supplied artifact. Do not install it; keep checkout src out of wheel-mode import paths.

```bash
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports python3 -m unittest tests.application.test_phase7_cli_controls -v
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path wheel-imports
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=15s 180s python3 -m tests.manual.phase7_controls --relay-path wheel-imports --scenario all
```

这些只是 G03/G05 的既有入口，不替代完整 wheel API/metadata 审计或 source-hardcoded test 筛选。
完整负载比较 first `2000/4000` 与 final `10000/20000` 的 equivalent durable-drained checkpoints；
小样本、wire-frame 数、sink 到达或累计 attempts 不能代替唯一任务与持久化终态核对。
加速模拟不是 24-hour soak、provider 吞吐或通用内存上限证明；fixture stable-ID replay 不改变 Q04。

## Slice Handoff

本切片的可核验产物仅为本文及既有路径/测试符号的静态引用检查，没有新的行为 QA 结果。
协调者须审阅本文件后立即原子提交，记录实际 commit identity，再开始下一个独立切片。
本文不写当前文件的自引用 final hash，也不预填尚未发生的测试结果或独立 verdict。
在 G01..G07 获得真实记录并解释所有缺口前，整体状态继续为 **IN PROGRESS**。
