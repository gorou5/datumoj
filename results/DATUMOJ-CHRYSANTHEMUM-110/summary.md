# DATUMOJ-CHRYSANTHEMUM-110 完成说明

## 原因

109 的撤下有两处问题：只比较 current 的 sha256，不看是谁写的，同样字节的另一个 URL 的文档会被撤掉；
撤下后发布水位还在，同一快照后续的解析再产出这个 doc_key 时 `publish_current` 返回 `False`，回不来。

## 复现

回归测试在改产品代码前 10 个失败、5 个通过（之后又补了 1 个 `db_usage` 兼容性测试）。通过的 5 个是保护性用例（旧快照不覆盖新快照两项、另一个 URL
带不回来、年度表不恢复两项），改前没有恢复路径，本来就成立。

## 逐条对应要求

测试都在 `tests/regressions/test_audit_chrysanthemum_110.py`。

1. 撤下前核对写入方：同样字节也作为别的资源抓到过时，只撤 `last_writer` 是本解析上下文的版本；没有别的资源时，
   本内容的写入方都是自己（解析预算变了指纹会变，沿用 109 的判断）。撤下的写事务里（`retract_current` 的
   `before_commit`）重算一次，不过就抛异常回滚，什么都不改。
   测试：`test_the_document_another_url_wrote_last_is_left_alone`、
   `test_writer_is_checked_again_inside_the_retraction`。
2. 撤下后可恢复：撤下前先记一条“撤下记录”（sha256、解析上下文、当时的发布水位）。`publish_current` 返回
   `False` 时，只有记录仍匹配且没有 current 才恢复指针；水位不清、不改。水位一变记录就失效。
   复用旧解析记录的路径（版本回退、再升回去）也会进入 `staged`，按当前版本恢复或再撤下。
   测试：`test_a_later_version_brings_the_retired_document_back`、
   `test_switching_versions_back_and_forth_follows_the_running_one`、
   `test_an_interrupted_restore_is_finished_by_the_next_run`（升版、回退 × 抛错、进程中断）、
   `test_a_restore_never_covers_a_newer_snapshot`、
   `test_a_document_retired_from_the_newer_snapshot_does_not_return_as_the_old_one`、
   `test_another_url_with_the_same_bytes_does_not_bring_it_back`。
3. 年度表除外：104、106 撤下时不记录，并且作废此前 109 留下的记录。
   测试：`test_retired_yearly_tables_are_not_restored`（两种先后顺序）。
4. 只加的方法：`ChunkStore.note_retraction`、`retracted`、`restore_retracted`、`forget_retraction`
   （协议、SQLite 实现、假实现同步）。已有方法的签名和行为没有改。
   测试：`test_only_a_noted_retraction_can_be_restored`（假实现和 SQLite）。
5. 109 的 shortcut 注释已删。
6. 回归测试即上述文件。

## 存放位置的取舍

撤下记录是 `published_orders` 上新增的可空列 `retracted`（第一次撤下时才加），不是新表：`db_usage` 只认固定的
表名，新表会让它拒收 `chunks.sqlite`，而 `db_usage.py` 不在本任务 scope。
测试：`test_the_note_keeps_the_store_measurable`。

## 已有测试

没有改动。

## 没做、没核对的风险

- 回退版本时，只有新版本新增、旧版本没有的文档仍不会撤下（复用旧记录且快照已 `published` 时 109 本来就不撤）。
  本任务只让这条路径处理有撤下记录的文档。
- 同样字节的多个 URL：最后写入方撤下 A 时，另一个仍产出 A 的 URL 如果本轮还没重解析（按来源过滤、到了截止时间），
  之后它的水位较旧、上下文不同，带不回 A。
- 别的资源的快照行已被 `db_retention` 删掉、解析记录还在时，按“没有别的资源”处理，不核对写入方。
- 用 109 原代码撤下过的文档没有记录，不能恢复（109 还没进 `main`；本机和云端有没有这种数据没有核对）。
- `backfill_projections` 不走恢复路径。
- 向量没删等 109 审查提到的其他缺口按任务要求未处理。
- 只在离线合成数据上测过，没有访问真实 R2 或任何来源。

## 测试

- 验收一（104、106、108、109、110）：45 passed。
- `make lint`：通过。
- 全量（deselect `gdp_usd` 一项，`-x --tb=short`）：7250 passed，1 deselected，用时 1 小时 4 分；代码在运行期间没有改动。

## 变更文件

- `src/datumoj/rikolto/pipeline.py`
- `src/datumoj/rikolto/core/contracts.py`
- `src/datumoj/rikolto/store/chunks.py`
- `src/datumoj/rikolto/testing/fakes.py`
- `tests/regressions/test_audit_chrysanthemum_110.py`
- `results/DATUMOJ-CHRYSANTHEMUM-110/summary.md`
