---
id: DATUMOJ-CHRYSANTHEMUM-115
title: e-Stat 目录跳过缺 @id 的记录，保留其他记录（#132）
project: DATUMOJ
status: ready
priority: 2
depends_on: []
runner: claude
model: null
tier: low
resources: {mem_gb: 6, disk_gb: 2, api: [], port: 0}
scope: ["src/datumoj/rikolto/parsers/estat_api.py", "tests/parsers/test_estat_api.py", "tests/regressions/test_audit_chrysanthemum_115.py", "results/DATUMOJ-CHRYSANTHEMUM-115/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "sources/**", "docs/**", ".github/**", "scripts/**", "src/datumoj/rikolto/core/**", "src/datumoj/rikolto/crawlers/**", "src/datumoj/rikolto/cloud.py"]
protected: ["tests/fixtures/**", "eval/questions/**"]
acceptance:
  automated:
    - cmd: make check T="tests/parsers/test_estat_api.py tests/regressions/test_audit_137.py tests/regressions/test_audit_chrysanthemum_115.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-115/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交，不写本机绝对路径、账号或密钥"]
  review: {by: other_family, checklist: ["缺 @id 或 @id 为空的记录被跳过并有 warning", "其后的有效记录照常产出", "warning 不带对方返回的整段内容", "重复 @id 的处理不变", "统计数据响应（STATISTICAL_DATA）的解析不变", "测试是否覆盖每条要求", "是否越界"]}
  human: sampled
max_attempts: 3
---
# 目标
`getStatsList` 返回的目录里有一条记录缺 `@id` 时，只跳过这一条，其他记录照常产出。

# 背景
- issue #132。`src/datumoj/rikolto/parsers/estat_api.py` 处理 `DATALIST_INF.TABLE_INF` 时直接 `sid = str(table["@id"])`；缺 `@id` 抛 `KeyError`，被外层 `except (..., KeyError, ...)` 转成 `ParseError`，整条响应解析失败。
- 同一循环里已有重复 `@id` 的处理：跳过并记 `TABLE_INF[{i}] duplicate @id {sid}, skipped (kept first)`。

# 要求
1. 记录缺 `@id`，或 `@id` 是空串、全空白、不是字符串或数字时，跳过这条，记一条 warning（格式照重复 `@id` 那条，写明序号 `TABLE_INF[{i}]`，不带对方返回的其他字段内容）。写测试。
2. 同一响应里缺 `@id` 记录前后的有效记录都照常产出。写测试。
3. 重复 `@id` 的处理、`STATUS` 判定、统计数据响应的解析都不变。
4. 回归测试放在 `tests/regressions/test_audit_chrysanthemum_115.py`，离线。

# 不做
- 不改 e-Stat 来源配置和抓取器。
- 不改已完成任务的历史副本。
