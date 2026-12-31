# DATUMOJ-CHRYSANTHEMUM-112 清理不删回滚后保留代次恢复所需的 raw（#131）

两处改动：

1. `src/datumoj/rikolto/core/state.py`：带 `specs` 的 `generation_raw_references` 改为返回 `_raw_refs(stage, specs=specs)`，即“该代次 manifest 引用且未标记的，加上受策略保护的”。原来只返回受策略保护的部分。原因：较新的无标记代次恢复时需要的 raw，原来没有被保留（#131）。
2. `tests/regressions/test_audit_131.py`、`test_audit_134.py`：各一条用例的第一次 `push()` 时钟固定到 `T0`（见下“改过的已有测试”）。

选这个办法的理由：恢复时（`_materialize`）要求存在的 raw 就是用 `_raw_refs(stage, specs=specs)` 算的，清理与恢复用同一个口径，不会再各算各的。另一个办法（判断 `optional` 时逐代次检查标记）要为同样的结果再读一遍保留代次的 manifest。唯一的调用方是 `_retained_restore_needs`，不带 `specs` 的口径（orphan 保护）未变，读取次数未增加。

| 要求 | 怎么做的 | 对应测试 |
|---|---|---|
| 1. 非当前保留代次恢复所需的 raw 不列入删除 | 上述口径改动 | 未标记引用：`test_audit_chrysanthemum_112.py::test_cleanup_after_two_rollbacks_keeps_the_newer_unmarked_generation_restorable`；多个保留代次逐个读取（较新的带标记、不需要，更早的才需要）：`::test_every_retained_generation_is_read_not_only_the_newest`；受策略保护：已有的 `tests/test_state_raw_policy.py::test_only_what_a_retained_restore_needs_is_held` |
| 2. 两次回滚回归测试 | 发布带标记代次 → 回滚到无标记代次并发布 → 回滚到带标记代次并发布 → 清理 → 用无缓存的新 `StateManager` 从远端恢复较新的无标记代次并比对 raw 内容 | 同上；代次过期后 raw 照常删：`::test_held_raw_is_released_when_the_unmarked_generation_expires` |
| 3a. manifest 读不到时不删未经回执确认的 raw | `None` 分支未改 | 已有的 `test_state_raw_policy.py::test_unreadable_retained_manifest_protects_all_unconfirmed_raw` |
| 3b. NAS 回执确认过的照常提前删 | 未改 | 已有的 `::test_receipt_confirmed_raw_is_not_held`；回滚场景下：`test_audit_chrysanthemum_112.py::test_receipt_still_deletes_early_after_two_rollbacks` |
| 3c. 无回滚时到期 raw 照常删 | 未改 | `test_audit_chrysanthemum_112.py::test_without_rollback_expired_raw_is_still_deleted`；已有的 `test_audit_131.py::test_ten_days_bound_copies_expire_entries_and_restore_every_survivor` |
| 4. 回归测试位置 | 新增 `tests/regressions/test_audit_chrysanthemum_112.py`，离线、假存储 | — |

要求 1 的例外（沿用原行为，要求 3 保留）：NAS 回执确认过的 raw 即使被保留代次需要也会提前删，该代次届时不能只靠 R2 恢复。

## 改过的已有测试
协调者同意后把这两个文件加入 scope。只改第一次 `push()` 的时钟（`monkeypatch.context()` 内固定到 `T0`，不影响后面的步骤；`test_audit_134.py` 为此多导入 `datetime`），断言和其他代码未改。

- `test_audit_131.py::test_fresh_marker_after_unmarked_publication_restarts_grace`
- `test_audit_134.py::test_rollback_removes_marker_and_remarking_restarts_protection`

原因：第一次 `push()` 原来用真实时钟，这个无标记代次的时间晚于测试里的 `T0 + 10 天`，被当作“比标记新、仍在保留期内的无标记代次”，按要求 1 它需要的 raw 必须留下，末行的 `raw_deleted == 1` 因此得 0。用例本意是这个代次早于标记，固定时钟后即如此。

## 验证
- 改代码前运行新回归文件：两次回滚用例失败（清理后恢复报“远端缺少 manifest 引用的 raw”），其余 3 个通过。
- 改后：验收命令第 1 条 35 个通过；`make lint` 通过。
- 审查后补的多代次用例：在临时副本里把 `_retained_restore_needs` 改成只读第一个保留代次就停，该用例失败（恢复报“远端缺少 manifest 引用的 raw”），其余 4 个通过。
- 上述两条用例：在改前的 `state.py`（临时副本）和改后的 `state.py` 上都通过。
- 相关测试（涉及清理、状态、回滚的 71 个测试文件）：1181 通过、0 失败（补多代次用例之前运行）。
- 全量命令未运行，由协调者运行。

## 变更文件
- `src/datumoj/rikolto/core/state.py`
- `tests/regressions/test_audit_chrysanthemum_112.py`（新增）
- `tests/regressions/test_audit_131.py`、`tests/regressions/test_audit_134.py`（各固定一处时钟）
- `results/DATUMOJ-CHRYSANTHEMUM-112/summary.md`（新增）

## 未核对
- 没有访问 R2，没有在真实代次上跑过清理。
- 回滚后这类 raw 会多占一段 R2 空间，到无标记代次超出 24 小时保留期为止。
