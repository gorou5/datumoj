---
id: DATUMOJ-CHRYSANTHEMUM-107
title: 身份迁移脚本：gold 条目的 id、indicator_key、series 按同一条目取，不沿用上一条
project: DATUMOJ
status: ready
priority: 3
depends_on: []
runner: claude
model: null
tier: medium
resources: {"mem_gb": 6, "disk_gb": 6, "api": [], "port": 0}
scope: ["scripts/eltiro_identity_migrate.py", "tests/test_eltiro_identity_migrate.py", "tests/regressions/test_audit_chrysanthemum_107.py", "results/DATUMOJ-CHRYSANTHEMUM-107/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "docs/**", ".github/**", "eval/eltiro/**"]
protected: ["tests/fixtures/**", "eval/questions/**", "src/datumoj/rikolto/testing/**", "tests/regressions/test_audit_chrysanthemum_105.py"]
acceptance:
  automated:
    - cmd: make check T="tests/test_eltiro_identity_migrate.py tests/regressions/test_audit_chrysanthemum_105.py tests/regressions/test_audit_chrysanthemum_107.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-107/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交"]
  review: {by: other_family, checklist: ["不加引号、单引号、双引号三种 id 写法都取到本条目的 indicator_key", "同指标同迁移后身份的条目仍报 collision", "105 的回归测试不改", "是否越界"]}
  human: sampled
max_attempts: 4
---
# 目标
`scripts/eltiro_identity_migrate.py` 的 `_gold` 把每个 gold 条目的 id、`indicator_key` 和 `series` 关联到同一个条目，id 怎么写都不会把上一条的指标套到下一条上。

# 背景
- 来自 PR #239 的 CodeRabbit 评论（`scripts/eltiro_identity_migrate.py:110`）。主对话 2026-12-11 已对照代码核实：`_ID` 只认 `- id: "..."`（双引号）；遇到不加引号或单引号的 id 时 `ident` 不更新，`indicator_key` 按上一条的 id 去查。
- 例：依次是 `a`（exports，带 checksum=1）、`b`（other）、`c`（exports，带 checksum=2），只有 c 的 id 不加引号。c 会被记成 `other`。删掉 checksum 后 a、c 本应报 collision，却因为 105 加的“指标进分组键”被分到不同组，`unmatched.json` 漏报；输出文件之后仍会被 `GoldSet._unique` 拒绝。
- `eval/eltiro/gold/` 现在全用双引号 id，目前不触发；影响限于以后迁移其他写法的文件。

# 要求
1. 先写测试复现上面的 a/b/c 例子，确认改代码前失败（c 的 `indicator_key` 错、collision 漏报）。
2. id、`indicator_key`、`series` 都从同一个解析出的条目取，支持不加引号、单引号、双引号三种 id 写法；改写输出时保留原行写法（引号、顺序、注释）不变，与现在一样只替换 `series:` 那一行。
3. 双引号 id 的现有行为不变；105 的回归测试不改。
4. 回归测试 `tests/regressions/test_audit_chrysanthemum_107.py`。

# 不做
- 不改 `eval/eltiro/` 下的任何文件，不重跑迁移。

# 通用约束
- 任务分支从 `feature/chrysanthemum` 拉出，合并回它。不新增依赖；测试全部离线，不访问真实 R2、GitHub 或任何来源；验收不接受 `skip` / `xfail`。
- 先写一个能复现问题的测试，确认在改代码前失败。**复现不了就不改产品代码**：在 summary 里写明怎么试的、为什么不成立，只提交测试（断言现状正确）。
- 已有测试只改锁定被修行为的断言，summary 里逐条写旧断言、新断言和原因。不许用 `continue`、`skip` 或过滤让测试绕开。
- 完成说明写在 `results/<任务ID>/summary.md`，**随代码提交**；不写本机绝对路径、账号或密钥。
- 会话时限一小时：先写代码和本任务的测试，用验收第一条命令自查，通过后立即提交；集成测试合成一条命令只跑一次（`-x --tb=short`），有失败只用 `-k` 重跑那一个。到 40 分钟还没收尾就提交现状并在 summary 里写清剩余。
