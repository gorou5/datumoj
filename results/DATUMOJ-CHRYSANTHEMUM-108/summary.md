# DATUMOJ-CHRYSANTHEMUM-108 完成说明

## 原因与改动

`_recover_staged` 只按当前解析器版本查解析记录，查不到就抛错并把快照留在恢复集合里，正常循环又跳过它。

改动在 `src/datumoj/rikolto/pipeline.py`（4 行）：查不到当前记录、有可用解析器且 raw 还在时，把快照移出恢复集合，同一轮由正常循环按当前版本重解析并发布。

## 逐条对应要求

测试都在 `tests/regressions/test_audit_chrysanthemum_108.py`。

1. 复现：`test_staged_by_old_version_is_reparsed_and_published`。版本 `"1"` 解析后关键词写入抛错，快照停在 `staged`；换版本 `"2"` 跑一轮，断言 `published`、有 `"2"` 的解析记录、正文和索引是新产物。改产品代码前失败（仍是 `staged`）。
2. 当前版本记录存在时走原路径，条件只在 `record is None` 时生效；现有测试没有改动。
3. `test_old_published_content_stays_until_the_new_version_succeeds`：旧快照已发布，新快照在 `staged` 后进程中断；版本 `"2"` 解析失败时旧内容和索引仍可查，快照记为 `failed`；修好后下一轮发布。改前失败。
4. 选了“直接交给正常循环重解析”。原因：先用旧版本记录收尾，需要找出旧版本号，`Manifest` 契约只能按确切版本查，要改契约（越出 scope）。
5. 回归测试即上述文件。另有 `test_missing_optional_raw_keeps_reporting_the_stuck_snapshot`：raw 已按策略删除时无法重解析，保持原行为（留在 `staged` 并报失败）；改前改后都通过。

## 残留产物与风险

- 旧版本写出、新版本不再产出的 doc_key 没有专门清理：未发布的版本槽会一直不可见地留着；已经切为 current 的仍可查。只有 Comtrade 逐年表由现有的 `_retire_yearly_tables` 退役。db 保留策略是否会清掉这些版本槽，未核对。
- 若旧版本中断在关键词写入（current 已切换、索引缺失），而新版本又解析失败，该文档正文可查但搜不到，直到重解析成功。失败记录按现有规则重试；`empty_content` 和非时长的超预算失败不重试，要等新快照。
- raw 已删（云端 raw 最多留 48 小时）的旧版本 `staged` 快照仍然卡住，需要重新抓取到新快照才能更新内容。
- 解析上下文指纹变化（如解析预算调整）造成的查不到记录，现在也会重解析。

## 测试

- 验收一（104、106、108）：11 passed。
- `make lint`：通过。
- 全量（deselect `gdp_usd` 一项）：7216 passed，1 deselected，用时 1 小时 4 分。

## 变更文件

- `src/datumoj/rikolto/pipeline.py`
- `tests/regressions/test_audit_chrysanthemum_108.py`
- `results/DATUMOJ-CHRYSANTHEMUM-108/summary.md`（测试日志 `test-log.txt` 被 `.gitignore` 忽略，只留在本机）
