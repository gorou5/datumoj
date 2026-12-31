---
id: DATUMOJ-CHRYSANTHEMUM-114
title: 云端补嵌达到失败上限时写进来源健康记录（#109）
project: DATUMOJ
status: ready
priority: 2
depends_on: ["DATUMOJ-CHRYSANTHEMUM-111"]
runner: claude
model: null
tier: medium
resources: {mem_gb: 6, disk_gb: 2, api: [], port: 0}
scope: ["src/datumoj/rikolto/cloud.py", "tests/test_cloud_run.py", "tests/regressions/test_audit_chrysanthemum_114.py", "results/DATUMOJ-CHRYSANTHEMUM-114/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "sources/**", "docs/**", ".github/**", "scripts/**", "src/datumoj/rikolto/core/**", "src/datumoj/rikolto/crawlers/**", "src/datumoj/rikolto/parsers/**"]
protected: ["tests/fixtures/**", "eval/questions/**"]
acceptance:
  automated:
    - cmd: make check T="tests/test_cloud_run.py tests/test_cloud_embed.py tests/regressions/test_audit_chrysanthemum_111.py tests/regressions/test_audit_chrysanthemum_114.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-114/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交，不写本机绝对路径、账号或密钥"]
  review: {by: other_family, checklist: ["run 模式补嵌失败的来源在 source_health 里有 embedding_failed 记录", "本轮已经有健康记录的来源是合并，不是另起一行或覆盖", "scripts/source_issues.py 不用改就能为它开 issue", "独立补嵌（embed_only）行为不变", "测试是否覆盖每条要求", "是否越界"]}
  human: sampled
max_attempts: 3
---
# 目标
run 模式下补嵌达到失败上限的来源，和其他失败一样出现在 `source_health` 里，能被 `scripts/source_issues.py` 自动开 `[source-broken]` issue。

# 背景
- issue #109。`src/datumoj/rikolto/cloud.py` 的 `_backfill` 在非 embed_only 时，达到 `VECTOR_FAILURE_LIMIT` 只把 `embedding_failed` 计数写进 `result["failed_sources"]`，不写 `result["source_health"]`。本轮退出码是 1，但不到期的来源在 `source_health` 里没有对应行，issue 脚本感知不到。
- `docs/deploy/runners.md` 第 43 行写的是"达到嵌入失败上限记 `embedding_failed`"，实现与说明不一致。
- 单来源运行时的健康记录行结构见 `_source` 里 `health` 的构造（`source_id`、`status`、`phase`、`categories`、`consecutive_failures`、`first_failure_at`）；轮末 `_source_health` 还会重算 `consecutive_failures`。补嵌失败不在运行账本里，重算会得到 0，而 issue 脚本只给连续失败达到门槛（2）的 `failed` 行开 issue，所以新增的行要按要求 1 另设这个数。

# 要求
1. run 模式补嵌失败时：该来源本轮已有健康记录的，在它的 `categories` 里加 `embedding_failed` 计数，状态至少为 `degraded`（已是 `failed` 的不降级）；没有记录的，新增一行，`status="failed"`、`phase="embedding"`、`categories={"embedding_failed": n}`，`consecutive_failures` 为 max(账本值, `VECTOR_FAILURE_LIMIT`)，`first_failure_at` 保持账本值，轮末重算后仍保留；代码里用一行注释写明这里的数字指嵌入失败次数。写测试。
2. 端到端测试：一个不到期的来源补嵌达到上限，跑一轮后 `source_health` 有它的行，`scripts/source_issues.py` 的 `issue_text` 渲染出 `embedding_failed`，并且脚本确实会为这一行开 issue。
3. `failed_sources`、退出码、独立补嵌（embed_only）的行为不变。写测试或指明已有测试。
4. 回归测试放在 `tests/regressions/test_audit_chrysanthemum_114.py`。

# 不做
- 不改 `scripts/source_issues.py`、`docs/`、工作流。
- 不改嵌入失败上限和重试策略。
- 不改已知限制，写进结果说明：本轮首次抓取失败（账本计数 1）的来源同轮又补嵌达到上限时，只合并类别、不提高计数，要等下一轮抓取仍失败才开 issue；合并后为 `degraded` 的来源不会开 issue，已开的会被关掉；来源下次正常运行时，自动开的 issue 会被关掉，即使那篇仍没嵌入。
- 不碰 #134（独立补嵌的失败计数），那条先暂缓。
