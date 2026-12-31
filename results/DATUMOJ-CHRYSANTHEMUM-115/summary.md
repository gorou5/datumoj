# DATUMOJ-CHRYSANTHEMUM-115（#132）

改动：`src/datumoj/rikolto/parsers/estat_api.py` 的 `TABLE_INF` 循环。测试：`tests/regressions/test_audit_chrysanthemum_115.py`（离线）。

| 要求 | 改了什么 | 对应测试 |
|---|---|---|
| 1. 缺或无效的 `@id` 跳过并告警 | 缺失、null、空串、全空白、布尔、数组、对象，以及记录本身不是对象时跳过，warning 为 `TABLE_INF[{i}] missing or invalid @id, skipped`，不含记录内容 | `test_invalid_id_skips_only_that_record` |
| 2. 前后有效记录照常产出 | `continue` 只跳过当前记录，序号与 locator 不变；数字 `@id`（含 0 与浮点数）仍接受 | 同上；`test_non_object_record_skipped`、`test_zero_and_float_ids_are_kept` |
| 3. 重复 `@id`、`STATUS`、统计数据响应不变 | 未改这些分支 | `test_duplicate_handling_unchanged`；`tests/parsers/test_estat_api.py` |
| 4. 离线回归测试 | 新增测试文件 | 同上 |

首次改动前当时的 11 项全部失败；审查后补的非对象记录 4 项在修复前失败（抛 AttributeError），数字 0 与浮点数用例修复前已通过。改后指定的三组测试 67 项通过，`make lint` 通过。
