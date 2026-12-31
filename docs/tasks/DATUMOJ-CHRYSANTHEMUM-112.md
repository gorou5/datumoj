---
id: DATUMOJ-CHRYSANTHEMUM-112
title: 清理不删回滚后保留代次恢复所需的 raw（#131）
project: DATUMOJ
status: ready
priority: 1
depends_on: []
runner: claude
model: null
tier: high
resources: {mem_gb: 6, disk_gb: 2, api: [], port: 0}
scope: ["src/datumoj/rikolto/core/state.py", "tests/core/test_state_retention_window.py", "tests/test_state_raw_policy.py", "tests/regressions/test_audit_chrysanthemum_112.py", "results/DATUMOJ-CHRYSANTHEMUM-112/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "sources/**", "docs/**", ".github/**", "scripts/**", "src/datumoj/rikolto/cloud.py", "src/datumoj/rikolto/core/state_s3.py", "src/datumoj/rikolto/core/lease.py", "src/datumoj/rikolto/crawlers/**", "src/datumoj/rikolto/parsers/**"]
protected: ["tests/fixtures/**", "eval/questions/**"]
acceptance:
  automated:
    - cmd: make check T="tests/core/test_state_retention_window.py tests/core/test_state_orphan_raw.py tests/test_state_raw_policy.py tests/regressions/test_audit_chrysanthemum_112.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-112/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交，不写本机绝对路径、账号或密钥"]
  review: {by: other_family, checklist: ["每个保留代次恢复所需、且未经 NAS 回执确认的 raw 都不会被清理计划列入删除", "保留代次的 manifest 读不到时仍然整类不删（原有 None 分支不变）", "NAS 回执提前删除的权利不变", "回归测试真的走了两次回滚的序列，并在清理后从远端恢复该代次", "测试是否覆盖每条要求", "是否越界"]}
  human: sampled
max_attempts: 3
---
# 目标
回滚之后，清理不再删掉任何保留代次恢复时需要、且未经 NAS 回执确认的 raw。

# 背景
- issue #131。已在仓库外用临时测试复现：两次回滚后，当前 manifest 恢复成带旧标记的状态（`raw_allowed_missing` 里有某个 sha），同时保留着一个较新的、没有这个标记的代次；raw 到期后清理把它删了，这个较新的代次就恢复不了。
- `src/datumoj/rikolto/core/state.py` 的 `plan_cleanup` 只按**当前** manifest 的 `marked_at` 判断 raw 能否删；用 `g.created_at >= markers[sha]` 粗略排除"比标记更早的保留代次"，但挡不住"比标记更晚、却没有标记"的代次。
- `_retained_restore_needs` 通过 `generation_raw_references(candidate, specs)` 只收集受策略保护的 raw，漏了这个代次 manifest 里没被标记的引用（`_raw_refs` 的口径：snapshots 里的 sha 减去本 manifest 的 `raw_allowed_missing`，再加策略保护）。
- 可行的修法：让带 `specs` 的 `generation_raw_references` 返回 `_raw_refs(stage, specs=specs)` 的口径；或者在判断 `optional` 时检查每个非当前保留代次的 manifest 里是否也有这个标记。选一个，在结果说明里写理由。

# 要求
1. 清理计划不把任何非当前保留代次恢复所需的 raw（按该代次自己的 manifest：引用且未标记，或受策略保护）列入删除。例外：NAS 回执确认过的 raw 按要求 3 照常提前删：回执只绕过 `_retained_restore_needs` 的保护，"存在早于标记时间的保留代次就不删"的原有检查仍然有效；这样删掉之后，依赖它的代次不能只靠 R2 恢复。写测试。
2. 回归测试复现两次回滚的序列：发布带标记的代次 → 回滚 → 发布不带标记的较新代次 → 再回滚到带标记的状态 → raw 到期 → 跑清理；清理后用无本地缓存的方式恢复那个较新的代次，恢复成功。
3. 原有行为不变：保留代次 manifest 读不到时本轮不删未经回执确认的 raw；NAS 回执确认过的 raw 照常提前删；没有回滚的正常序列，到期 raw 照常删。各有测试（已有测试覆盖的写明是哪个）。
4. 回归测试放在 `tests/regressions/test_audit_chrysanthemum_112.py`，离线，用假存储，不访问 R2。

# 不做
- 不改保留时长（raw 48h、旧代次 24h）和清理开关。
- 不改 `cloud.py`、`state_s3.py`、租约逻辑（租约竞态是 113）。
- 不改 `docs/tasks/DATUMOJ-MAPLE-134.md` 等已完成任务的副本。
