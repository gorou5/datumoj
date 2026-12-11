---
id: DATUMOJ-CHRYSANTHEMUM-106
title: Comtrade 年度投影在合并投影发布并索引之后再撤下，撤下可重试
project: DATUMOJ
status: ready
priority: 2
depends_on: []
runner: claude
model: null
tier: medium
resources: {"mem_gb": 6, "disk_gb": 6, "api": [], "port": 0}
scope: ["src/datumoj/rikolto/pipeline.py", "src/datumoj/rikolto/store/**", "tests/rikolto/**", "tests/regressions/test_audit_chrysanthemum_104.py", "tests/regressions/test_audit_chrysanthemum_106.py", "results/DATUMOJ-CHRYSANTHEMUM-106/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "docs/**", ".github/**", "eval/eltiro/**"]
protected: ["tests/fixtures/**", "eval/questions/**", "src/datumoj/rikolto/testing/**"]
acceptance:
  automated:
    - cmd: make check T="tests/regressions/test_audit_chrysanthemum_104.py tests/regressions/test_audit_chrysanthemum_106.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-106/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交"]
  review: {by: other_family, checklist: ["合并投影暂存、发布或索引失败时，旧年度文档的当前指针、目录条目和关键词都还在", "成功路径上旧年度表、目录条目、文档和关键词仍全部撤下（104 的测试不放宽）", "撤下中途失败后，下一次运行能把剩下的撤完", "发布历史和 raw 不丢", "是否越界"]}
  human: sampled
max_attempts: 4
---
# 目标
Comtrade 合并表写入后，旧年度投影（目录条目、当前文档指针、关键词）只在合并投影发布并索引成功之后撤下；撤下中途失败时，下一次运行能补完。

# 背景
- 来自 PR #239 的 CodeRabbit 评论（`src/datumoj/rikolto/pipeline.py:603`）。主对话 2026-12-11 已对照代码核实：104 加的 `_retire_yearly_tables` 在 `_dispatch` 里、写完观测表后立即执行，删掉年度表的目录条目、当前文档指针（`unpublish`）和关键词；这时合并投影还没 `put_document(..., publish=False)`，更没经过调用方的 `_publish_current` 和 `_index_document`。
- 后果一：其后的暂存、发布或索引任何一步失败，快照按坏快照隔离，旧年度检索入口已经没了，合并投影又没发布，要等下一次重解析成功才恢复。
- 后果二：`retire_tables` 一返回，年度表就已撤掉；之后删目录、文档或关键词时中途出错，下次调用 `retire_tables` 不会再返回这些键，剩下的清理永远做不完。
- 观测行本身没有问题：合并表先写入，年度表的行已经并进合并表。

# 要求
1. 先写测试复现，确认改代码前失败：
   - 代次里已有某报告方-伙伴的年度表和它的年度投影；写入合并表时，让合并投影的 `put_document(..., publish=False)` 抛错；断言旧年度文档的当前指针、目录条目和关键词都还在。
   - 同样的场景，改成合并投影的发布或索引失败，断言同上。
2. 成功路径：合并投影发布并索引之后，年度表、目录条目、文档和关键词全部撤下，与 104 的行为一致。`tests/regressions/test_audit_chrysanthemum_104.py` 里“撤下后只剩合并表、退役记录和发布历史在”的断言不放宽；它末尾直接调 `pipeline._dispatch` 并断言当场撤下，锁定的正是本任务要改的时机，可以改成走完整发布流程再断言，summary 写明旧断言、新断言和原因。
3. 可重试：撤下中途失败（例如删关键词抛错）不能让剩下的键再也清不掉；下一次运行时把它们撤完。待撤下的状态放在哪里由实现决定（例如代次元数据或 manifest），summary 写明放在哪、为什么。
4. 只对 Comtrade、只对被同一报告方-伙伴合并表取代的年度表；其他来源和其他表不动。
5. 回归测试 `tests/regressions/test_audit_chrysanthemum_106.py`。

# 不做
- 不访问真实 R2，不做云端清理（H2 由主对话授权后执行）。
- 不改 Comtrade 身份规则和表名规则，不改 `write_table` 契约。

# 通用约束
- 任务分支从 `feature/chrysanthemum` 拉出，合并回它。不新增依赖；测试全部离线，不访问真实 R2、GitHub 或任何来源；验收不接受 `skip` / `xfail`。
- 先写一个能复现问题的测试，确认在改代码前失败。**复现不了就不改产品代码**：在 summary 里写明怎么试的、为什么不成立，只提交测试（断言现状正确）。
- 已有测试只改锁定被修行为的断言，summary 里逐条写旧断言、新断言和原因。不许用 `continue`、`skip` 或过滤让测试绕开。
- 完成说明写在 `results/<任务ID>/summary.md`，**随代码提交**；不写本机绝对路径、账号或密钥。
- 会话时限一小时：先写代码和本任务的测试，用验收第一条命令自查，通过后立即提交；集成测试合成一条命令只跑一次（`-x --tb=short`），有失败只用 `-k` 重跑那一个。到 40 分钟还没收尾就提交现状并在 summary 里写清剩余。
