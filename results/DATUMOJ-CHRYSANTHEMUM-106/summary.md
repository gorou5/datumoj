# DATUMOJ-CHRYSANTHEMUM-106

撤下 Comtrade 年度投影的时机，从“写完观测表后立即”改为“合并投影发布并索引之后”。

## 改动文件
- `src/datumoj/rikolto/pipeline.py`
- `tests/regressions/test_audit_chrysanthemum_106.py`（新增）
- `tests/regressions/test_audit_chrysanthemum_104.py`
- `results/DATUMOJ-CHRYSANTHEMUM-106/summary.md`

## 逐条对应
测试都在 `test_audit_chrysanthemum_106.py`，离线走完整链路（采集 → 解析 → 真实存储）。

1. **先复现**：`test_yearly_projection_survives_until_the_merged_one_is_published[stage|publish|index]`。改代码前三条都失败（旧年度条目已经没了），改后通过。
2. **成功路径**：`_dispatch` 里不再撤下；`_parse_pending` 在发布和索引之后调 `_retire_yearly_tables`。同一测试的第二次运行断言只剩合并表；104 的测试仍断言年度表、目录条目、文档、关键词、画像里的旧键全部撤下，发布历史、raw 和快照记录还在。
3. **可重试**：`test_a_cleanup_that_fails_halfway_is_finished_by_the_next_run[keyword-delete|chunks-unpublish|catalog-delete_dataset]`。
   - 待撤下状态没有新增存储：用 manifest 里快照的发布状态。撤下在记为 `published` 之前执行，失败时快照停在 `staged`，下一次运行由 `_recover_staged` 重新索引并重跑撤下。
   - 需要撤下哪些键由 `retire_tables` 给出：它根据清空后的年度表文件尾记录，把以前撤下过的键再报一次。manifest 和观测代次都随发布代次持久化。
   - 与任务背景第二条的出入：旧代码里 `retire_tables` 其实会再返回已撤下的键。这三条测试在改代码前就通过（旧代码靠重解析补完），它们守的是改时机之后的重试路径。
4. **范围**：只处理当前文档里 survey 为 UN Comtrade、表名形如 `total_<报告方>_<伙伴>` 的合并投影；撤下对象仍由 `retired_table_pattern` 限定。其他来源和其他表由 104 的测试断言不动。
5. 回归测试即上面的文件。

## 改过的已有测试
`test_audit_chrysanthemum_104.py` 末尾“经流水线”一段：
- 旧断言：直接调 `pipeline._dispatch`，用表 `t` / `t_2021`；其他 survey 时两表都在，Comtrade survey 时当场撤下 `t_2021`。
- 新断言：记录一个合成快照后走 `parse_pending` 完整发布流程，表改为 `total_1_2` / `total_1_2_2021`；其他 survey 时两表都在，Comtrade survey 发布后 `total_1_2_2021` 撤下、`total_1_2` 在。
- 原因：撤下时机移到发布之后，直接调 `_dispatch` 不再触发；`t` 不是 Comtrade 合并表名。

前半段撤下结果的断言一条没动。

## 没核对的风险
- 合并投影发布前失败时，观测表里合并行和年度行会同时存在，直到下一次运行成功。
- 向量写入失败只算降级（沿用现状），不推迟撤下。
- 撤下失败的快照会记进 `failed`，并写一条 `parse_failed` 变化事件（与关键词索引失败的现有处理一致）。
- 没访问真实 R2，没在真实数据上跑。

## 测试结果
- 验收 1 `make check T="tests/regressions/test_audit_chrysanthemum_104.py tests/regressions/test_audit_chrysanthemum_106.py"`：8 passed。
- 验收 2 `make lint`：通过。
- 验收 3（全量，deselect 一项）：**没有跑完，不能算通过**。收集到 7209 项。
  - 最后一次运行按顺序过了前 4520 项，没有失败；之后在 `test_audit_148.py::test_raw_and_parser_failures_keep_their_reasons[fr-data-gouv-missing]` 处超过 10 分钟没有输出，手动停掉。
  - `test_audit_148.py` 单独跑：72 passed（6 秒）。
  - 其后的 132 个文件没跑完。单独跑 `test_audit_149.py` 限时 60 秒超时，栈停在 `test_tachibana_m3.py` 夹具里的 `reindex` → `backfill_projections`（本次没改的路径）；没有在改动前的基线上对照耗时。
  - 同一时间另一个 worktree 也在跑全量；变慢是否由它引起没有核实。
