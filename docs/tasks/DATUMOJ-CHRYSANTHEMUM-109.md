---
id: DATUMOJ-CHRYSANTHEMUM-109
title: 按新版本重解析后，撤下旧版本独有、仍指向本快照的文档，撤完才记 published
project: DATUMOJ
status: ready
priority: 2
depends_on: []
runner: claude
model: null
tier: medium
resources: {"mem_gb": 6, "disk_gb": 6, "api": [], "port": 0}
scope: ["src/datumoj/rikolto/pipeline.py", "src/datumoj/rikolto/core/manifest.py", "src/datumoj/rikolto/core/contracts.py", "src/datumoj/rikolto/testing/fakes.py", "src/datumoj/rikolto/store/**", "tests/rikolto/**", "tests/regressions/test_audit_chrysanthemum_109.py", "results/DATUMOJ-CHRYSANTHEMUM-109/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "docs/**", ".github/**", "eval/eltiro/**", "src/datumoj/rikolto/parsers/**"]
protected: ["tests/fixtures/**", "eval/questions/**", "tests/regressions/test_audit_chrysanthemum_104.py", "tests/regressions/test_audit_chrysanthemum_106.py", "tests/regressions/test_audit_chrysanthemum_108.py"]
acceptance:
  automated:
    - cmd: make check T="tests/regressions/test_audit_chrysanthemum_104.py tests/regressions/test_audit_chrysanthemum_106.py tests/regressions/test_audit_chrysanthemum_108.py tests/regressions/test_audit_chrysanthemum_109.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-109/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交"]
  review: {by: other_family, checklist: ["旧版本独有、仍指向本快照的文档在新版本发布并索引后被撤下（当前指针、关键词）", "撤下没做完时快照不记 published，下一轮补完", "新版本发布失败时旧文档照常可读", "指向其他快照的同名文档不动（检查与撤下同一条件）", "manifest/contract/fake 只加不改", "104、106、108 的回归测试不改", "是否越界"]}
  human: sampled
max_attempts: 4
---
# 目标
一个快照按新解析器版本重解析并发布后，旧版本产出过、新版本不再产出、而且当前版本仍指向本快照的文档被撤下；撤下做完之前，快照不记为 `published`。

# 背景
- 108（#252）的遗留，交付机器人的审查、本地 CodeRabbit 和 #252 上的 CodeRabbit 评论都指出过，验收记录 `docs/acceptance/chrysanthemum.md` 第 5 节第 6 条也记了。主对话 2026-12-12 对照代码核实过。
- 场景：旧版本解析出 A、B，发布后关键词写入失败，快照停在 `staged`。解析器升版后，108 把它交给正常循环，新版本只产出 B。正常循环只发布、索引 B，就把整个快照记为 `published`。A 仍是 current，却没有关键词索引，以后的恢复扫描也不会再选中这个快照，这个缺口再也发现不了。
- 更一般地，任何“新版本产出的 doc_key 比旧版本少”的重解析，旧版本独有的 current 文档都没人撤下。
- 现有接口找不到旧版本的 doc_key：`ManifestStore.get_parse` 只能按确切版本查，`ChunkStore` 也不能按快照列出 current 文档。

# 要求
1. 先写测试复现上面的场景，确认改代码前失败：A 仍是 current、关键词里没有 A，快照却是 `published`。
2. 新版本发布并索引成功后，对旧版本独有、而且 current 仍指向本快照 sha256 的 doc_key 做撤下：撤下当前指针（`unpublish`），并删掉关键词。指向其他快照的同名文档一概不动：撤下以“current 仍指向本快照 sha256”为条件，检查和撤下之间不能让同名 doc_key 的另一次发布插进来（用现有的写入边界，或者“比较后再撤”的存储方法；只加不改）。条件不成立时，指针和关键词都保持原样；写一个“检查后另一快照发布了同名 doc_key”的测试。
3. 撤下中途失败时，快照不记为 `published`（保持 `staged` 或等价状态），下一轮能补完；写测试。
4. 新版本解析或发布失败时，旧文档照常可读，不能先撤后发；写测试。
5. 如果为了拿到旧版本的 doc_key 需要新的查询（比如按 sha256 列出全部解析记录，或按快照列出 current 文档），只加只读方法：`core/manifest.py` 的实现、`core/contracts.py` 的协议、`testing/fakes.py` 的假实现同步加；不改已有方法的签名和行为。summary 写明加了什么、为什么。
6. 回归测试 `tests/regressions/test_audit_chrysanthemum_109.py`。

# 不做
- 不改任何解析器和解析器版本号，不改 `parsers/`。不访问真实 R2，不做云端清理。
- 不改 Comtrade 年度表的撤下逻辑（104、106）。

# 通用约束
- 任务分支从 `feature/chrysanthemum` 拉出，合并回它。不新增依赖；测试全部离线，不访问真实 R2、GitHub 或任何来源；验收不接受 `skip` / `xfail`。
- 先写一个能复现问题的测试，确认在改代码前失败。**复现不了就不改产品代码**：在 summary 里写明怎么试的、为什么不成立，只提交测试（断言现状正确）。
- 已有测试只改锁定被修行为的断言，summary 里逐条写旧断言、新断言和原因。不许用 `continue`、`skip` 或过滤让测试绕开。
- 完成说明写在 `results/<任务ID>/summary.md`，**随代码提交**；不写本机绝对路径、账号或密钥。测试日志不提交。
- 会话时限一小时：先写代码和本任务的测试，用验收第一条命令自查，通过后立即提交；集成测试合成一条命令只跑一次（`-x --tb=short`），有失败只用 `-k` 重跑那一个。到 40 分钟还没收尾就提交现状并在 summary 里写清剩余。
