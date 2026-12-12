---
id: DATUMOJ-CHRYSANTHEMUM-110
title: 109 撤下前核对写入方，撤下后能被同快照的后续解析恢复
project: DATUMOJ
status: ready
priority: 1
depends_on: []
runner: claude
model: null
tier: high
resources: {"mem_gb": 6, "disk_gb": 6, "api": [], "port": 0}
scope: ["src/datumoj/rikolto/pipeline.py", "src/datumoj/rikolto/core/manifest.py", "src/datumoj/rikolto/core/contracts.py", "src/datumoj/rikolto/testing/fakes.py", "src/datumoj/rikolto/store/**", "tests/rikolto/**", "tests/regressions/test_audit_chrysanthemum_110.py", "results/DATUMOJ-CHRYSANTHEMUM-110/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "docs/**", ".github/**", "eval/eltiro/**", "src/datumoj/rikolto/parsers/**"]
protected: ["tests/fixtures/**", "eval/questions/**", "tests/regressions/test_audit_chrysanthemum_104.py", "tests/regressions/test_audit_chrysanthemum_106.py", "tests/regressions/test_audit_chrysanthemum_108.py"]
acceptance:
  automated:
    - cmd: make check T="tests/regressions/test_audit_chrysanthemum_104.py tests/regressions/test_audit_chrysanthemum_106.py tests/regressions/test_audit_chrysanthemum_108.py tests/regressions/test_audit_chrysanthemum_109.py tests/regressions/test_audit_chrysanthemum_110.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-110/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交"]
  review: {by: other_family, checklist: ["撤下只针对本上下文写入的 current，另一资源最后写入的同名文档不动", "同快照后续版本或版本回退重新产出被撤下的 doc_key 时，current 和关键词恢复", "旧快照不能借恢复路径覆盖新快照", "104、106 撤下的年度表不会被恢复", "manifest/contract/fake/store 只加不改", "104、106、108 的回归测试不改；109 的测试只改锁定被修行为的断言", "是否越界"]}
  human: sampled
max_attempts: 4
---
# 目标
109 的撤下只撤本快照解析上下文写入的 current；被撤下的文档，同一快照后续的解析（升版或版本回退）重新产出时能恢复。

# 背景
- 109（本机 `feature/chrysanthemum` 上的 d31cf7c，还没进 `main`）新增 `_superseded_keys`、`_retire_superseded` 和 `ChunkStore.retract_current`。本地 CodeRabbit 在推送前提了两条 Major，交付机器人的 Opus 审查也提过第 2 条，主对话 2026-12-12 已对照代码核实，都成立：
  1. **撤下前没核对写入方**：两个 URL 的内容 sha256 相同，两者都产出过 A，后一个 URL 最后发布了 A。前一个 URL 的新版本不再产出 A 时，它自己上下文的旧记录里有 A，能通过筛选；`retract_current` 又只比较 sha256，于是把后一个 URL 的 current 和关键词撤掉了。
  2. **撤下后恢复不了**：`retract_current` 删了 current 指针，但保留了发布水位（代码注释里写了 shortcut）。v1 产出 A，v2 撤下 A，之后 v3 又产出 A：`publish_current` 因为水位相等返回 `False`，A 回不来，快照却记成 `published`。把解析器版本退回 v1 时，`reusable` 会直接复用 v1 的记录，也不会重新发布 A。这是 109 新带进来的问题。
- `ManifestStore.last_writer(doc_key, sha256)` 能查到某个 (doc_key, sha256) 最后一次是由哪个解析上下文写入的。

# 要求
1. **撤下前核对写入方**：只有 current 仍是本快照 sha256，**并且**这份 current 是由本快照的解析上下文写入时，才撤下；另一个上下文最后写入的不动。在撤下的写事务里复核，复核不过就什么都不改。写测试：两个 URL、同一 sha256、都产出 A、后一个 URL 最后发布 A、前一个 URL 的新版本丢掉 A，结果后一个 URL 的 A 和关键词都在。
2. **撤下后可恢复**：同一快照后来的解析（升版或版本回退）重新产出被撤下的 doc_key 时，current 和关键词都要恢复，快照记 `published`。恢复只对“本快照被 109 撤下的 doc_key”放行；不能清空水位，旧快照不能借此覆盖新快照（写测试：新快照已发布时，旧快照的恢复不生效）。版本回退走 `reusable` 复用旧记录的路径也要覆盖（写测试）。
3. **年度表除外**：104、106 撤下的 Comtrade 年度表和年度投影不在可恢复范围内，不能被恢复路径带回来；写测试。
4. 需要记下“哪些 doc_key 是被 109 撤下的”时，只加只读或新增的方法和表（`core/manifest.py` 或 `store/chunks.py` 的实现、`core/contracts.py` 的协议、`testing/fakes.py` 的假实现同步加）；不改已有方法的签名和行为。
5. 109 代码里那条 shortcut 注释在修好后删掉或改写。
6. 回归测试 `tests/regressions/test_audit_chrysanthemum_110.py`。

# 不做
- 不改任何解析器和解析器版本号，不改 `parsers/`。不访问真实 R2，不做云端清理。
- 不处理 109 审查提到的其他范围外缺口（向量没删、修复前遗留的孤儿、撤下的投影文档的目录条目和观测值、撤下瞬时失败导致整轮不推送）。

# 通用约束
- 任务分支从 `feature/chrysanthemum` 拉出，合并回它。不新增依赖；测试全部离线，不访问真实 R2、GitHub 或任何来源；验收不接受 `skip` / `xfail`。
- 先写能复现问题的测试，确认在改代码前失败。**复现不了就不改产品代码**：在 summary 里写明怎么试的、为什么不成立，只提交测试（断言现状正确）。
- 已有测试只改锁定被修行为的断言，summary 里逐条写旧断言、新断言和原因。不许用 `continue`、`skip` 或过滤让测试绕开。
- 完成说明写在 `results/<任务ID>/summary.md`，**随代码提交**；不写本机绝对路径、账号或密钥。测试日志不提交。
- 会话时限一小时：先写代码和本任务的测试，用验收第一条命令自查，通过后立即提交；集成测试合成一条命令只跑一次（`-x --tb=short`），有失败只用 `-k` 重跑那一个。到 40 分钟还没收尾就提交现状并在 summary 里写清剩余。
