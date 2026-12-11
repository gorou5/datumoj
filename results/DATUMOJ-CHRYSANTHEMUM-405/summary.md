# DATUMOJ-CHRYSANTHEMUM-405 完成说明

## 问题
复现成立。`k=1`，旧代次有不合资格的 X（余弦 1）和合格的 A（0.5），新代次多了合格的 B（0.8）：
全量匹配选 B；改代码前 `refresh` 返回 `(rematched, carried) == (0, 1)`，继续保存 A。排除来源和维度冲突两种 X 都一样。

## 逐条对应要求
| 要求 | 改动 | 测试 |
|---|---|---|
| 1. 先复现，增量结果与全量一致 | 见下 | `tests/regressions/test_audit_chrysanthemum_405.py` 的 `excluded-source`、`conflicting-dimension`，改代码前两例都失败（`assert (0, 1) == (1, 0)`），改后通过 |
| 2. 资格规则一处、两边共用 | `matching.py` 新增 `_candidates`（`allowed_sources`、`match_excluded_sources`，按序列身份排序）、`_eligible`（逐指标维度冲突）、`_recall`（只在合格候选里取 top k）；`match_demand` 与 `rematch._vector_affected` 都调用它们 | 同上；`tests/eltiro` 原有测试未改 |
| 3. 回归测试 | 新增上述文件 | 同上 |

召回打分和 `k` 没有改；全量匹配的结果规则没有变，所以没有升 `MATCH_ALGORITHM`。没有改已有测试的断言。

## 变更文件
- `src/datumoj/eltiro/matching.py`
- `src/datumoj/eltiro/rematch.py`
- `tests/regressions/test_audit_chrysanthemum_405.py`（新增）
- `results/DATUMOJ-CHRYSANTHEMUM-405/summary.md`（新增）

## 测试输出
- `make check T="tests/eltiro tests/regressions/test_audit_chrysanthemum_405.py"`：`623 passed in 28.87s`
- `make lint`：`All checks passed!`
- 另跑用到 `rematch` 的测试和 402 回归（`tests/test_eltiro_cloud.py`、wisteria 807/808 回归、`tests/integration/test_wisteria_m2.py`、402）：`143 passed in 51.58s`
- 另跑其余用到匹配的测试（wisteria 803/811 回归、`test_wisteria_m1.py`、`test_wisteria_m3.py`，排除已知 xfail `gdp_usd`）：`73 passed, 1 deselected`
- 验收第三条（全量 `tests`）：**未跑**，单次超过一小时，按约定由调度器跑。

## 跳过、未核对与风险
- `refresh` 里另有三处只按 `allowed_sources` 判断（反向索引的命中过滤、`vector_changes`、传给 `_carry_safe` 的候选）。它们只会多触发一次全量重匹配，结果仍按全量规则选取，本次没有改。
- 修复前已经被错误沿用的结果不会因本次改动自动纠正：候选不再变化时会继续沿用。是否升 `MATCH_ALGORITHM` 强制重匹配，由人决定。
- 没有用真实数据核对。
