# DATUMOJ-CHRYSANTHEMUM-114 补嵌达到失败上限时写进来源健康记录（#109）

改动在 `src/datumoj/rikolto/cloud.py`。测试在 `tests/regressions/test_audit_chrysanthemum_114.py`（下称“回归文件”），离线运行，对象存储用 moto，`gh` 用假实现。

## 对任务文件的更正（写任务的会话确认）
- 新增行的 `phase` 用 `embedding`，不是 `embed`：`scripts/source_issues.py` 只接受前者，`embed` 会抛 `invalid_state`，使整次 issue 同步失败。
- 因补嵌达上限而新增的行，`consecutive_failures` 取 `max(账本值, VECTOR_FAILURE_LIMIT)`：脚本只在该值不小于 2 时开 issue，而补嵌不在运行账本里，账本值可以是 0。这种行里的数字指嵌入失败次数。`first_failure_at` 保持账本值。

| 要求 | 改了什么 | 对应测试（回归文件） |
|---|---|---|
| 1. 已有记录则合并、不降级；没有则新增 | `_backfill` 在非 embed_only 时写 `source_health`：已有行累加 `embedding_failed`，非 `failed` 的置 `degraded`，计数不动；没有行则新增 `failed` / `embedding` 行。`_source_health` 重算后保留新增行的次数 | `test_backfill_limit_merges_into_this_rounds_row`（ok、deadline、degraded、failed） |
| 2. 不到期来源端到端能开 issue | 脚本未改 | `test_backfill_limit_adds_source_health_row_for_source_not_due`（`sync_issues` 加假 `gh`） |
| 3. `failed_sources`、退出码、embed_only 不变 | 相关代码未改 | 上一条断言 `failed_sources` 与退出码；`test_embed_only_failure_leaves_source_health_empty`；已有 `tests/test_cloud_run.py::test_backfill_error_reaches_limit_without_unpublishing_documents`、`tests/test_cloud_embed.py` |
| 4. 回归测试位置 | 新增回归文件 | 本文件列出的回归用例 |

合并用例通过在进入补嵌前预置本轮记录来构造，不是由真实抓取产生。

## 已知限制（本次不改）
- 合并后为 `degraded` 的来源不会因此开 issue，已开的 issue 会被关掉。
- 达到上限的内容不再重试，来源下次正常运行时 issue 会被关掉。
- 本轮已是 `failed` 的行不改计数，是否开 issue 仍看账本的连续失败次数。
- 补嵌失败不进运行账本，`consecutive_failures` 不会跨轮累加。
- 新增行状态为 `failed`，同一来源同时缺跑时显示嵌入失败，不再显示 `missing`。

## 验证
- 改代码前运行回归文件：新增行和合并行的 5 个用例失败。embed_only 用例检查的是不变行为。
- 改后：`make check T="tests/test_cloud_run.py tests/test_cloud_embed.py tests/regressions/test_audit_chrysanthemum_111.py tests/regressions/test_audit_chrysanthemum_114.py"` 134 个通过；`make lint` 通过。
- 另跑调用方相关测试（source_issues、cloud workflow、weekly report、maintenance diagnostics、mark only、cleanup only、capacity、audit 110 / 112 / 125 / 130 / 138 / 139），均通过。
- 全量命令由协调方运行。

## 变更文件
- `src/datumoj/rikolto/cloud.py`
- `tests/regressions/test_audit_chrysanthemum_114.py`（新增）
- `results/DATUMOJ-CHRYSANTHEMUM-114/summary.md`（新增）

未改任何已有测试。
