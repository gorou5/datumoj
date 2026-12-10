# DATUMOJ-CHRYSANTHEMUM-601：保留代次恢复所需的 raw 不被清理

## 合并前需要项目负责人决定或留意的三件事

1. **NAS 回执确认过的 raw 仍会提前删，哪怕保留期内的上一代还需要它。** 这种情况下 refresh 恢复上一代依旧失败（`restore_previous_failed`）。
   原因：回执提前删是现有清理规则（本任务只加不改），而且现有测试明确要求这个行为：受保护的 `test_audit_katabami_111.py::test_rollback_missing_protected_raw_is_distinct_from_current`、
   `test_audit_katabami_113.py::test_unavailable_retained_manifest_skips_only_orphan_class`，以及 `tests/core/test_state_nas_receipt.py`。
   如果要让保护也盖过回执，需要另开任务改规则和这些测试。
2. **R2 实际增量没有量过**（任务内不访问真实 R2），见下面“R2 用量”。
3. **清理可能超时。** 有待删 raw 时，要读保留期内、manifest 内容和当前代不同的每个代次（内容相同的不读）；同时有孤儿 raw 时，这些 manifest 会读两遍（孤儿判定一遍、新保护一遍）。
   发布轮有块缓存，`cloud-usage` 和单独清理没有缓存时要下载。超过清理的 600 秒上限时，代次、副本、raw 都不删；保留代次数量每轮相近，所以可能每轮都超时、不会自己好；
   停止档下 `timed_out` 还会让作业失败（`capacity_stop_cleanup_failed`）。没有用真实大小的数据量过耗时，**合并后第一轮真实运行请看 `cleanup.timed_out` 和 `elapsed_s`**。

## 逐条对应

| 要求 | 改动（`src/datumoj/rikolto/core/state.py`） | 测试 |
| --- | --- | --- |
| 1 新增一类 raw 保护 | `_retained_restore_needs` + `plan_cleanup`：对保留期内的非当前代次，按它自己的 manifest 跑现有 `_raw_policy`，受保护的 raw 从待删里拿掉（`held_raw`）。保留判断直接用 `plan_cleanup` 里现成的 `retained`。`generation_raw_references` 多一个可选参数 `specs` | `test_state_raw_policy.py::test_only_what_a_retained_restore_needs_is_held`、`test_expired_generation_holds_nothing_and_is_not_read`；`test_eltiro_cloud.py::test_refresh_restores_the_previous_generation_after_raw_cleanup` |
| 2 只读估算函数 | `StateManager.retained_raw_estimate(specs, now=...)`，返回 `{objects, bytes, unreadable}` | 同上第一条（核对字节数、存储清单不变）；回归测试 |
| 3 读不到就保护 | 任一保留代次的 manifest 读不到（缺失、损坏、没有读取器）→ 本轮未经回执确认的过期 raw 全部不删，记一条 warning。**例外：回执确认过的 raw 此时仍会删**（受保护的 katabami_113 要求）。超时照旧向上抛 | `test_state_raw_policy.py::test_unreadable_retained_manifest_protects_all_unconfirmed_raw`（3 种）、`test_receipt_confirmed_raw_is_not_held` |
| 4 回归测试 | — | `tests/regressions/test_audit_chrysanthemum_601.py`：两代次替换快照，保留边界上第一代 local/remote 都能恢复；过 1 微秒后旧 raw 按期限删除 |
| 5 R2 用量 | 见下 | — |

`scripts/eltiro_cloud.py` 没有改：保护在清理侧补上后，refresh 的现有流程就能恢复上一代。

## 对“恢复必需的 raw（已有允许缺失标记的除外）”的理解

恢复时要求的是“未标记的引用 ∪ 按策略受保护的哈希”，后者即使带标记也要在。`mark_raw` 发布前给所有哈希打标记，所以如果按字面把带标记的一律排除，要求 4 就做不到。
- 按策略受保护的部分：本任务新增。
- 未标记的部分：现有规则已经挡住（保留代次早于打标时间就不删），没有重复实现。

## R2 用量

**估算方法（测试数据）**：`retained_raw_estimate` 用同一个 `plan_cleanup` 算出“此刻按旧规则会删、现在因保留代次而留下”的对象，按对象清单里的实际大小求和。
回归测试里是 1 个对象，字节数等于被替换快照的大小；`test_eltiro_cloud.py` 的录制样本里是被替换的那一份 IMF raw（38,449 B）。这些数只说明算法正确，不代表真实规模。

**含义**：每份被替换的 raw 最多多留到“还需要它的最后一个代次”过期（24 小时），之后第一次清理时删掉。不是持续累积。

**真实值：未测量。** `docs/acceptance/katabami.md` 里最近记录的桶总量是 6.86 GB，距 7 GB 报告线只有约 0.14 GB（这个数可能已经过时），**有越线的可能**。
建议合并前后各跑一次 `cloud-usage`（看 `total`、`prefixes.raw`、`reclaimable.raw`）。`retained_raw_estimate` 没有接 CLI 或工作流（不在 scope），要对真实 R2 调用需要人手动写一小段脚本，且本地目录里放当前代次的 manifest。

## 风险和限制

- **上一代超过 24 小时**：代次保留期没改。两次发布间隔超过 24 小时时，清理会照常删掉上一代，refresh 仍报 `previous_generation_missing`。定时停着、手动触发时容易遇到。
- **清理多了读取、可能超时**：见最上面第 3 条。
- **读不到时清理报告看不出来**：报告字段被现有测试固定，没有加键；云端静默日志下 warning 也看不到。用 `retained_raw_estimate` 的 `unreadable` 可以查。

## 变更文件

- `src/datumoj/rikolto/core/state.py`
- `tests/test_state_raw_policy.py`（新）
- `tests/regressions/test_audit_chrysanthemum_601.py`（新）
- `tests/test_eltiro_cloud.py`（加一个用例和 `import contextlib`）
- `results/DATUMOJ-CHRYSANTHEMUM-601/`

## 测试输出

验收命令：

```
make check T="tests/test_state_raw_policy.py tests/test_eltiro_cloud.py tests/integration/test_state_roundtrip.py tests/regressions/test_audit_chrysanthemum_601.py"
70 passed in 51.15s

make lint
All checks passed!
```

第 3 条（全量 `make check T="tests --deselect=..."`）：**按项目规定没有在会话里跑**，由调度器验收时跑。

改动相关的现有测试（`.venv/bin/pytest ... -q`）：

| 范围 | 结果 |
| --- | --- |
| `tests/core`、`test_capacity.py`、`test_capacity_gate.py`、`test_db_retention.py`、`test_state_capacity_upload.py`、`test_cloud_{capacity,cleanup_only,cleanup_report,db_retention,mark_only}.py` | 1948 passed |
| `tests/regressions/test_audit_{131,134,135,143}.py`、`test_audit_katabami_*.py` | 230 passed |
| `test_cloud_run.py`、`test_cloud_embed.py`、`test_cloud_qa.py`、`test_pipeline_content_state.py` | 155 passed |
| `test_cloud_usage.py`、`test_cloud_usage_db.py`、`test_workflows_cloud_usage.py` | 41 passed |

另外起过一次整个 `tests/regressions` 加上表第 3 行那几个文件的后台运行，到后台时限被停止（输出末尾是 `[killed]`），**未跑完**，停止前约四分之一、没有失败标记。它不是验收命令；其中和清理有关的文件已在上表单独跑完。进程是否有残留没有另外核对（`ps` 不在可用命令内），只依据调度环境的停止通知。

跳过：真实 R2 测量、全量测试、清理耗时实测、给估算函数接 CLI。主要风险见最上面三条。

