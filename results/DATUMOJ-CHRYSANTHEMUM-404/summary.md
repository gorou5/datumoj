# DATUMOJ-CHRYSANTHEMUM-404 完成说明

## 逐条对应要求

1. **复现**：新增回归测试后、改产品代码前跑验收第一条命令，结果为 1 failed、627 passed：
   `test_us_dollar_series_agrees_with_both_readings[USD]`，实得 `(0.75, 'same', '…unit different -0.05')`，应为 0.85。
2. **评分接受两种表示**：`matching.py` 新增 `_unit_codes`（按国家读的码和按原文读的码），`_unit_adjustment` 与
   `_compatibility` 共用，任一与需求单位相同即算相同。记录评分和读证据前的截断排序都走 `_unit_adjustment`。
   - 取舍：任一相同记作 `unit same +0.05`（不只是不扣分），与 `compatibility.unit == "same"` 一致。
3. **其他规则不变**：`_listed_unit` 这道闸保留，未登记单位仍不推断；`units.py` 未改。`MATCH_ALGORITHM` 4 → 5。
4. **回归测试** `tests/regressions/test_audit_chrysanthemum_404.py`：美国 USD 对需求 `USD` / `XDC` 都是 0.85；
   日本、德国本币对 `USD` 仍是 0.75；多国别、国别由模型生成、非货币编码来源的裸 `USD` 仍是 0.8。

## 已有测试的断言改动

| 文件 | 旧断言 | 新断言 | 原因 |
| --- | --- | --- | --- |
| `tests/eltiro/test_matching_scale.py` | `test_algorithm_version_is_four`：`== 4` | `test_algorithm_version_is_five`：`== 5` | 评分改了，版本号递增 |
| `tests/integration/test_wisteria_m1.py` | OECD `USD_EXC` 最高分 `>` `XDC` 最高分 | 日本：`USD_EXC > XDC`；美国：两者相等 | 美国的 `XDC` 序列就是美元，两组最高分并列 |
| 同上 | 所有 OECD `XDC` 记录都是 `unit different -0.05` | 日本 `unit different -0.05`；美国 `unit same +0.05` | 同上 |
| 同上 | 前五名恰好是五条美元序列 | 前六名恰好是六条美元序列（多了美国的 OECD `XDC`） | 它现在与美国 `USD_EXC` 同分，旧断言只靠并列时的顺序通过 |

## 变更文件

- `src/datumoj/eltiro/matching.py`
- `tests/eltiro/test_matching_scale.py`
- `tests/integration/test_wisteria_m1.py`
- `tests/regressions/test_audit_chrysanthemum_404.py`（新增）
- `results/DATUMOJ-CHRYSANTHEMUM-404/summary.md`（新增）

## 测试输出

- `make check T="tests/eltiro tests/regressions/test_audit_chrysanthemum_404.py"`：628 passed。
- `make lint`：All checks passed。
- 专项：`test_wisteria_m1.py`、`test_chrysanthemum_m1.py`、`test_wisteria_m2.py`、`test_wisteria_m3.py` 一次跑完为
  1 failed、78 passed（失败的是 `USD_EXC` 最高分严格 `>` `XDC` 最高分那条旧断言）；改断言后用 `-k` 重跑该测试通过。
- 其他用到匹配器的测试：`tests/test_eltiro_cloud.py`、`tests/test_cloud_workflow.py`、`tests/regressions`（按
  `-k` 选 eltiro / cloud / audit_wisteria / audit_chrysanthemum），连同前六名断言改后的该集成测试：1381 passed。
- 验收第三条（全量 `tests`）**未在会话内跑**（单次超过会话时限），由调度器验收。

## 备注与风险

- 验收第三条仍 deselect `test_us_dollar_series_ranks_first_for_gdp_usd`；本次改动后它单独跑是通过的。
  改动前它是否通过没有实跑核对。
- 算法版本递增后，旧版本存下的匹配结果不再复用。
