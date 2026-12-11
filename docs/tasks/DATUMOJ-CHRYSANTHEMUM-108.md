---
id: DATUMOJ-CHRYSANTHEMUM-108
title: 解析器升版后，停在 staged 的旧版本快照能恢复或按新版本重解析，不再永久卡住
project: DATUMOJ
status: ready
priority: 2
depends_on: []
runner: claude
model: null
tier: medium
resources: {"mem_gb": 6, "disk_gb": 6, "api": [], "port": 0}
scope: ["src/datumoj/rikolto/pipeline.py", "tests/rikolto/**", "tests/regressions/test_audit_chrysanthemum_108.py", "results/DATUMOJ-CHRYSANTHEMUM-108/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "docs/**", ".github/**", "eval/eltiro/**", "src/datumoj/rikolto/parsers/**"]
protected: ["tests/fixtures/**", "eval/questions/**", "src/datumoj/rikolto/testing/**", "tests/regressions/test_audit_chrysanthemum_104.py", "tests/regressions/test_audit_chrysanthemum_106.py"]
acceptance:
  automated:
    - cmd: make check T="tests/regressions/test_audit_chrysanthemum_104.py tests/regressions/test_audit_chrysanthemum_106.py tests/regressions/test_audit_chrysanthemum_108.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-108/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交"]
  review: {by: other_family, checklist: ["旧版本 staged 快照在升版后的下一轮不再卡住，最终按新版本发布", "当前版本记录存在时恢复行为不变", "新版本发布前，旧的已发布内容一直可查", "104、106 的回归测试不改", "是否越界"]}
  human: sampled
max_attempts: 4
---
# 目标
某个快照停在 `staged`、解析器随后升了版本时，下一轮运行能把它处理完（按新版本重解析并发布），不会永远停在 `staged`。

# 背景
- 来自 PR #239 的 CodeRabbit 评论（`src/datumoj/rikolto/parsers/un_comtrade.py:119`）。主对话 2026-12-11 已对照代码核实：`_recover_staged` 只用当前 `cls.version` 查解析记录（`deps.manifest.get_parse(snap.sha256, cls.name, cls.version, fingerprint)`），查不到就抛“缺少恢复用解析记录”，快照留在 `recovering`；`_parse_pending` 的正常循环又跳过 `recovering` 里的快照。结果是升版前停在 `staged` 的快照既恢复不了，也不会按新版本重解析，而且每一轮都这样。
- 这次由 Comtrade 解析器升到 `"2"`（2941715）触发，但对任何解析器升版都成立（以前 WDI、IMF、Eurostat 升版时同样存在）。
- 不丢数据：之前已发布的版本照常可查，只是这个快照发布不出去。

# 要求
1. 先写测试复现，确认改代码前失败：用一个测试解析器类，先用版本 `"1"` 解析一个快照，并让发布在 `staged` 之后失败（例如关键词写入抛错），使快照停在 `staged`；再把解析器换成版本 `"2"` 跑下一轮；断言这一轮之后快照不再是 `staged`，并且有版本 `"2"` 的解析记录、发布的是新版本的产物。
2. 当前版本的解析记录存在时，恢复路径的行为不变（现有恢复测试不改断言）。
3. 新版本发布成功之前，旧的已发布内容一直可查，不能先撤下再重解析。
4. 由实现决定是先用旧版本记录完成中断的发布、再按新版本重解析，还是直接交给正常循环按新版本重解析；summary 写明选了哪种、为什么，以及会不会留下没发布也没人清理的 staged 产物。
5. 回归测试 `tests/regressions/test_audit_chrysanthemum_108.py`。

# 不做
- 不改任何解析器的版本号，不改 `parsers/`。不访问真实 R2。

# 通用约束
- 任务分支从 `feature/chrysanthemum` 拉出，合并回它。不新增依赖；测试全部离线，不访问真实 R2、GitHub 或任何来源；验收不接受 `skip` / `xfail`。
- 先写一个能复现问题的测试，确认在改代码前失败。**复现不了就不改产品代码**：在 summary 里写明怎么试的、为什么不成立，只提交测试（断言现状正确）。
- 已有测试只改锁定被修行为的断言，summary 里逐条写旧断言、新断言和原因。不许用 `continue`、`skip` 或过滤让测试绕开。
- 完成说明写在 `results/<任务ID>/summary.md`，**随代码提交**；不写本机绝对路径、账号或密钥。
- 会话时限一小时：先写代码和本任务的测试，用验收第一条命令自查，通过后立即提交；集成测试合成一条命令只跑一次（`-x --tb=short`），有失败只用 `-k` 重跑那一个。到 40 分钟还没收尾就提交现状并在 summary 里写清剩余。
