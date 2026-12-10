# DATUMOJ-CHRYSANTHEMUM-304：mirror_diff 按报告方-伙伴互换对齐

## 变更文件

- `src/datumoj/eltiro/executor.py`
- `tests/eltiro/test_executor.py`
- `tests/integration/test_chrysanthemum_m1.py`
- `tests/regressions/test_audit_chrysanthemum_304.py`（新增）
- `results/DATUMOJ-CHRYSANTHEMUM-304/summary.md`

`models.py` 未改，schema 不用重新导出。`test_wisteria_m1.py`、`test_wisteria_m3.py` 未改。

## 逐条对应要求

1. **只改 `mirror_diff`**：新增独立的 `_mirror`，`_join_key` 和其他两输入运算的对齐逻辑不变。
   为此做的公共改动（`_derived` 的 `details` 参数和伙伴传递、提取 `_pair_result`）不改变其他运算的输出。
   左（A 报告，伙伴 B）配右（B 报告，伙伴 A），同期且 `align.keys` 其余键相同。结果记在 A 名下。
   伙伴可从结果行 `series` 里两条序列的 `partner` 维度看出，`citations.json` 该步的 `details` 另记 alpha-3 的 `reporter`、`partner`。
   测试：`test_mirror_pairs_swapped_reporter_and_partner_and_names_the_partner`。
2. **伙伴码按来源声明的体系转换**：只用声明的体系（来源 `scope` 或数据集 `extras`），不用从报告方代码自动识别出来的体系。
   缺伙伴维度、没有声明、代码转不了时记 `partner_unmapped`；转得了但对方没有对应行时记 `alignment_missing`。两种都保留一条空值行。
   测试：`test_mirror_without_a_pair_is_an_empty_row_and_a_gap`（含 Comtrade 体系下 `840` 不当作 USA、无声明不猜）。
3. **多个候选**：任一边同一对里有两条不同序列（声明的修订链算一条）就抛 `ExecutionError`。
   同一序列的多个发布：`revisions: latest` 两边各取最新；`revisions: all` 时左边每个发布配"发布日不晚于它的最新右边发布"。
   需要按日期比较而日期缺失时报错；`revisions: latest` 下右边只有一个发布时直接用它；`revisions: all` 下右边即使只有一个发布也按左边发布日过滤，右边发布都晚于左边时记 `alignment_missing`（检查点前补修，见 `test_mirror_all_skips_a_single_release_published_after_the_left`）。
   测试：`test_mirror_refuses_two_series_on_either_side`、`test_mirror_selects_one_release_per_side`、`test_mirror_cannot_order_undated_releases_of_two_sides`。
4. **回归测试** `test_audit_chrysanthemum_304.py`：`test_japan_korea_mirror_difference`、
   `test_trade_mirror_japan_usa_mirror_difference`（2022：-2666666666，2023：-1777555778，金额为合成值）、
   `test_a_side_without_the_partner_dimension_is_a_gap`（左右各一次）。
5. **schema**：不适用。

附带一处：派生单元格只有在全部输入的伙伴相同时才保留伙伴，避免两个不同伙伴的运算结果再进 `mirror_diff` 时被当成左边那个伙伴。

## 改掉的旧断言

| 测试 | 旧断言 | 新断言 | 原因 |
|---|---|---|---|
| `test_executor.py::test_temporal_operations_...` | `mirror == residual == 1`（2020） | `residual == 1`；`mirror` 为空并记 `partner_unmapped` | 该序列没有伙伴维度，按要求 2 记缺口 |
| `test_chrysanthemum_m1.py::test_trade_mirror_loses_the_usa_import_side` | `mirror_gap` 全空，记 `alignment_missing` | JPN 2022/2023 为上面两个差值，`mirror_gap` 无缺口 | 304 修复 |
| `test_chrysanthemum_m1.py::test_mirror_difference_does_not_align_two_reporters_...` | 有值的只有出口 JPN、进口 KOR；`mirror_gap` 两行全空，记 `alignment_missing` | 另有 `mirror_gap` JPN，等于出口减进口，无缺口 | 304 修复（函数名保留，901 记录引用了它） |

两处集成测试的注释改为说明已由本任务修复。

## 测试记录

- 验收 1 `make check T="tests/eltiro/test_executor.py tests/eltiro/test_operations.py tests/regressions/test_audit_chrysanthemum_304.py"`：58 passed
- 验收 2 `make lint`：All checks passed
- 验收 3（全量）：按项目约定未在会话里跑，由调度器跑
- 专项：`test_chrysanthemum_m1`、`test_wisteria_m1`、`test_wisteria_m3`、303/402 回归和 `tests/eltiro`（deselect 现存的 gdp_usd 一项）：696 passed
  （之后只改过 `test_executor.py`，由验收 1 覆盖）
- 其余提到镜像差的测试：`test_audit_wisteria_701`、`test_maple_eval`、`crawlers/test_un_comtrade`：59 passed
- 另外试过整个 `tests/regressions` 目录（同一条命令带 `test_maple_eval`、`crawlers/test_un_comtrade`）：约 20 分钟后被时限停止，**未跑完**（输出停在约 20% 处，停前没有失败）。它不是验收命令；其中与本改动相关的文件已在上面单独跑过。进程是否有残留没有核对（会话里查进程的命令未放开）

## 留给后续的问题（`package.py` 不在 scope，未改）

- `_RUN_REASONS` 白名单没有 `partner_unmapped`：交付包的 `gaps.json` 会丢掉这条（同时记下的 `incomplete_window` 仍在）。运行目录和云端摘要不受影响。
- `_identity_columns` 要求两条输入序列的值一致：交付包里 `mirror_gap` 行的 `reporter`、`partner` 列为空。
  #003 的输出字段没有 `country`，多组报告方-伙伴时，只能靠 `citation_id` 区分这些行。建议另开任务让镜像差行取左边序列的值。

## 风险

- `mirror_gap` 是 FOB 出口减进口原值（美国进口通常为 CIF），估价口径列仍为空（N2，另议）。
- 同一对出现两条序列时整次运行报错，而不是只空这一格。
