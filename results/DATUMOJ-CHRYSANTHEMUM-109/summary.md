# DATUMOJ-CHRYSANTHEMUM-109 完成说明

## 原因

正常循环只发布、索引新版本产出的 doc_key，就把快照记为 `published`。旧版本独有、仍指向本快照的文档没人撤下；
如果旧版本的关键词写入失败过，它会一直是 current 却没有索引，恢复扫描也不会再选中这个快照。

## 改动

- `pipeline.py`：正常循环在全部新文档发布、索引之后撤下旧文档，撤完才记 `published`。撤下只有这一处。
  - `_superseded_keys`：本内容的历史解析记录里有、这次没有、而且 current 仍指向本快照 sha256 的 doc_key。
  - 同样的字节如果也作为别的资源抓到过（解析上下文不同），只认指纹完全相同的记录，避免撤掉对方的文档；
    否则认本内容的全部记录（解析预算和版本一起改时指纹会变）。
  - 撤下失败时记 `staged`，不记解析失败（新版本一份文档都不产出时也一样）。
  - 恢复扫描照常补索引；发现还有要撤的文档时不记 `published`，交给同一轮的正常循环。新文档可能还没发布完，不能在这里先撤。
  - 新解析结果写进 manifest 之前先记 `staged`：否则记录写完就中断时，旧的 `published` 会让下一轮跳过撤下。
- 只加的接口（协议、SQLite 实现、假实现同步）：
  - `Manifest.parse_records(sha256)`：只读。`get_parse` 只能按确切版本查，找不到旧版本的 doc_key。
  - `ChunkStore.retract_current(doc_key, sha256, before_commit)`：比较后再撤。比较、删关键词、撤当前指针在同一个
    chunks 写事务里，别的发布插不进来；删关键词抛错时指针不动，下一轮重做。已有的 `unpublish` 没有改。

## 逐条对应要求

测试都在 `tests/regressions/test_audit_chrysanthemum_109.py`。

1. 复现：`test_document_only_the_stuck_old_version_produced_is_retired`。改产品代码前失败（快照记为 `published`，A 仍是
   current）。改前整个文件 17 failed、1 passed；通过的那个是同字节不同 URL 的保护性用例。
2. 撤下与条件：`test_published_document_the_new_version_drops_is_retired`、
   `test_same_name_from_another_snapshot_is_left_alone`、
   `test_another_snapshot_publishing_between_check_and_retire_wins`（检查后另一快照发布同名文档）、
   `test_identical_bytes_at_another_url_keep_their_documents`、
   `test_retract_current_compares_before_it_retracts`、`test_no_publication_can_slip_in_while_retracting`。
3. 中途失败可补完：`test_cleanup_stopped_halfway_is_finished_by_the_next_run`（抛错、进程中断两种）、
   `test_new_version_without_any_document_retires_all_and_survives_a_failed_cleanup`、
   `test_crash_right_after_the_new_parse_record_still_retires`。
4. 解析或发布失败时旧文档可读：`test_old_documents_stay_readable_when_the_new_version_fails`
   （解析、发布、索引三步，各跑两轮，第二轮走恢复路径）。
5. 只加的方法见上；`test_parse_records_lists_every_version_of_one_content`。
6. 回归测试即上述文件。另有 `test_parse_budget_changed_along_with_the_version_still_retires`。

已有测试没有改动。没有改解析器、版本号或 Comtrade 年度表的撤下逻辑。

## 没做、没核对的风险

- 撤下沿用 `unpublish` 的语义，保留发布水位：更新的版本又从**同一快照**产出被撤掉的 doc_key 时，不会重新发布，
  快照仍记 `published`（合成数据上复现过）。版本回退同理。新内容的快照不受影响。
- 向量没有删（要求只列了当前指针和关键词）。检索按当前块过滤，不会返回它，但会带一条“找不到当前块”的 warning，
  并占一个候选名额；全量 `reindex` 会清掉。
- 修复前已经记成 `published` 的遗留孤儿文档不会被回头清理；云端是否有这种数据没有核对。
- 撤下的投影文档，目录条目和观测值没有清理。
- 要撤的快照停在 `staged` 时，如果这一轮没跑到它的来源（按来源过滤或到了截止时间），要等下一轮；
  `staged` 期间本地状态推送会被现有检查拦下。
- 只在离线合成数据上测过，没有访问真实 R2 或任何来源。

## 测试

- 验收一（104、106、108、109）：29 passed。
- `make lint`：通过。
- 全量（deselect `gdp_usd` 一项）：7234 passed，1 deselected，用时 1 小时 10 分。运行期间只在 `pipeline.py` 加了两行注释
  （之后单独提交，验收一和 `make lint` 在加注释后重跑过）。

## 变更文件

- `src/datumoj/rikolto/pipeline.py`
- `src/datumoj/rikolto/core/contracts.py`
- `src/datumoj/rikolto/core/manifest.py`
- `src/datumoj/rikolto/store/chunks.py`
- `src/datumoj/rikolto/testing/fakes.py`
- `tests/regressions/test_audit_chrysanthemum_109.py`
- `results/DATUMOJ-CHRYSANTHEMUM-109/summary.md`
