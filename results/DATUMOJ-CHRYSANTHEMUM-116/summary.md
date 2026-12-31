# DATUMOJ-CHRYSANTHEMUM-116（#133）

改动：`src/datumoj/rikolto/crawlers/jma_feed.py` 的 `_feed_entries` 删掉“feed `updated` 为空就抛异常”两行。
空值经 `_updated_at` 得到 None，走已有的“无截止点”分支。

测试文件：`tests/regressions/test_audit_chrysanthemum_116.py`（离线）。

| 要求 | 对应处理 | 测试 |
|---|---|---|
| 1 空、只有空白、缺失时不抛异常、不设截止点 | 删除抛异常 | `test_blank_feed_time_schedules_all_unsaved_entries` |
| 2 已保存条目跳过、抓取上限、host 检查不变 | 原逻辑未改 | `test_blank_feed_time_skips_saved_entries_on_later_runs`、两个 `keeps_*host_check` |
| 3 可解析时间的截止点、缺 id/链接报错不变 | 原逻辑未改 | `test_readable_feed_time_still_cuts_off`、`test_entry_without_id_or_link_still_fails`，以及 `test_audit_141.py` |
| 4 回归测试离线 | 假抓取器与假存储 | 上述文件 |

验证：改前新测试 13 失败、1 通过；改后相关测试（jma_feed、141、116、db_retention、katabami_115、131）104 通过，`make lint` 通过。
全量测试未在本任务内运行。未改任何已有测试。

变更文件：上述源文件、测试文件、本说明。
