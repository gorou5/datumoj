# DATUMOJ-CHRYSANTHEMUM-107

改动：`scripts/eltiro_identity_migrate.py` 的 `_gold` 不再用正则 `_ID` 跟踪 id。它按 `series:` 行号找到所在的解析条目
（`yaml.compose` 给出每条的起始行，新函数 `_entry_lines`），`id` 和 `indicator_key` 都从这一条取。

## 要求与测试（均在 `tests/regressions/test_audit_chrysanthemum_107.py`）

1. 复现 a/b/c：`test_id_and_indicator_key_come_from_the_entry_of_the_series`。改代码前 `plain`、`single` 失败（collision 漏报），
   `double` 通过。
2. 三种 id 写法、同一条目取值、改写保留原写法：同一测试（比较整份输出，只有 `series:` 行变化，行尾注释保留）。
   id 不是条目首行：`test_id_need_not_be_the_first_key_of_its_entry`（改前失败）。
   `series` 仍从原行的 JSON 读取，因为要原位替换这一行。
3. 双引号行为不变：`double` 用例通过；105 的测试未改、通过；对现有 `eval/eltiro` 跑新旧脚本，93 条对应表一致。
4. 回归测试即上述文件。

已有测试没有改动。

## 未处理（超出本任务）

- `_values` 仍用只认双引号的 `_ID`：values 条目的 id 换写法时，对应表里的 `id` 会是上一条的或为空（只影响表内标签，不影响改写）。
- `_SERIES` 不匹配写成条目首行的 `- series: {...}`，这种条目不改写、也不进对应表。当前 `eval/eltiro` 没有这种写法需要处理。

## 验收结果

- 第一条命令（本任务与 105 的测试）：16 passed。
- `make lint`：通过。
- 全量命令：**没有跑完**。第一次 30 分钟时限到被停掉；第二次到约 63%（`tests/regressions/test_audit_149.py`）时因任务截止停掉，
  已打印的部分没有失败。慢在 `test_audit_145.py` 的基线对比测试（约 15 分钟），同时另一个工作区也在跑全量。
  63% 之后的测试未验证。
