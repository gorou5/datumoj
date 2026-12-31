# DATUMOJ-CHRYSANTHEMUM-111 来源健康记录写出 HTTP 状态码

改动在 `src/datumoj/rikolto/cloud.py` 的单来源运行函数。测试均在 `tests/regressions/test_audit_chrysanthemum_111.py`（下称“回归文件”），只请求本地测试服务器。

| 要求 | 改了什么 | 对应测试 |
|---|---|---|
| 1. 按状态码另加 `http_<状态码>` 计数，原计数与状态判定不变 | 本轮新增的 `http_error` 快照逐个计入 `health["categories"]`；`http_error` 计数、运行记录 `failures`、状态判定的代码未改 | `test_statuses_counted_separately_without_changing_verdict`（failed 与 degraded 两种判定） |
| 2. 只统计本轮新增快照 | 复用计算 `repeated` 时的“本轮新增失败快照”列表（不在 `seen` 里） | `test_previous_round_snapshots_are_not_recounted` |
| 3. 类别名只由状态码拼出；空值或超范围不加、不报错 | `f"http_{snap.http_status}"`，仅当值在 100–599 | `test_unusable_status_adds_no_category`（None、99、600） |
| 4. 端到端：403 进入 `source_health` 和 issue 正文 | 无需改 `scripts/source_issues.py` | `test_403_reaches_source_health_and_issue_text` |
| 5. 回归测试位置 | 新增回归文件 | 本文件列出的全部用例 |

## 验证
- 改代码前运行回归文件：4 个失败、3 个通过（通过的是要求 3 的“不加类别”用例，改前本来就不加）。
- 改后：`make check T="tests/test_cloud_run.py tests/regressions/test_audit_chrysanthemum_111.py"` 104 个通过；`make lint` 通过。
- 全量命令：7255 通过、2 失败、1 deselect。失败的是 `tests/regressions/test_audit_130.py` 与 `test_audit_138.py` 里对 `categories` 的精确相等断言（旧值 `{"http_error": 1}`，改后多出 `http_503` / `http_404`）；协调方同意后把这两个文件加入 scope 并更新这两处断言（见下）。更新后的全量命令由协调方运行。

## 变更文件
- `src/datumoj/rikolto/cloud.py`
- `tests/regressions/test_audit_chrysanthemum_111.py`（新增）
- `results/DATUMOJ-CHRYSANTHEMUM-111/summary.md`（新增）
- `tests/regressions/test_audit_130.py`、`tests/regressions/test_audit_138.py`（各改一处断言）

## 改过的已有测试
原因相同：这两个用例经本地服务器真实抓到 HTTP 错误，按要求 1 类别里必然多出对应状态码。仍用精确相等，其他内容未动。

| 位置 | 旧断言 | 新断言 |
|---|---|---|
| `test_audit_130.py:22` | `{"http_error": 1}` | `{"http_error": 1, "http_503": 1}` |
| `test_audit_138.py:245` | `{"http_error": 1}` | `{"http_error": 1, "http_404": 1}` |

## 未核对
- 没有请求真实来源；`jp-abr` 实际返回的状态码要等下一次云端运行才能看到。
