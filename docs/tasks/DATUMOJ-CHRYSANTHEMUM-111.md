---
id: DATUMOJ-CHRYSANTHEMUM-111
title: 来源健康记录写出 http_error 的 HTTP 状态码
project: DATUMOJ
status: ready
priority: 1
depends_on: []
runner: claude
model: null
tier: medium
resources: {mem_gb: 6, disk_gb: 2, api: [], port: 0}
scope: ["src/datumoj/rikolto/cloud.py", "tests/test_cloud_run.py", "tests/regressions/test_audit_chrysanthemum_111.py", "results/DATUMOJ-CHRYSANTHEMUM-111/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "sources/**", "docs/**", ".github/**", "scripts/**", "src/datumoj/rikolto/core/**", "src/datumoj/rikolto/crawlers/**", "src/datumoj/rikolto/parsers/**"]
protected: ["tests/fixtures/**", "eval/questions/**"]
acceptance:
  automated:
    - cmd: make check T="tests/test_cloud_run.py tests/regressions/test_audit_chrysanthemum_111.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-111/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交，不写本机绝对路径、账号或密钥"]
  review: {by: other_family, checklist: ["只加 http_<三位状态码> 类别，原有 http_error 计数和来源状态判定不变", "只统计本轮新增的失败快照，旧快照不重复计", "类别里不出现 URL、响应头、正文或其他来自对方站点的文本", "scripts/source_issues.py 不用改就能渲染新类别", "测试是否覆盖每条要求", "是否越界"]}
  human: sampled
max_attempts: 3
---
# 目标
来源抓取得到 HTTP 错误时，来源健康记录（进而自动开的 `[source-broken]` issue）能看到具体的状态码，例如 `http_403: 1`。

# 背景
- `jp-abr` 从 2026-11-01 起在 Actions 上连续失败（#142，到第 103 代已连续 6 次），每次 5 秒内结束，类别只有 `http_error: 1`。2026-12-14 从日本境内用项目的 User-Agent 请求同一地址返回 200、561 字节，robots.txt 返回 404（不限制）。怀疑下载站拦了境外或数据中心 IP，但现在日志、issue、运行产物里都没有记下状态码，没法确认。
- `src/datumoj/rikolto/cloud.py` 的单来源运行函数里，抓取阶段的 `report.failures` 按 outcome 计数，经 `_health_failure` 写进 `health["categories"]`。本轮新增的快照可以用 `deps.manifest.snapshots_for(spec.id)` 减去函数开头记下的 `seen` 得到（计算 `repeated` 的地方已经这样做）；快照的 `http_status` 在 `outcome=http_error` 时必填。
- `scripts/source_issues.py` 把 `categories` 原样渲染进 issue，类别名只接受 `[A-Za-z_][A-Za-z0-9_]{0,79}`，计数要求是非负整数。

# 要求
1. 抓取阶段，对本轮新增、`outcome=http_error` 的快照，按状态码在 `health["categories"]` 里另加 `http_<三位状态码>` 计数（例如两个 403、一个 503 → `http_403: 2`、`http_503: 1`）。原有的 `http_error` 计数、运行记录里的 `failures`、来源状态判定（failed / degraded / ok）都不变。写测试。
2. 只统计本轮新增的快照；之前轮次留下的失败快照不计。写测试。
3. 类别名只由状态码拼出，不带 URL、响应头、正文或错误文本；`http_status` 为空或不在 100–599 时不加类别、不报错。写测试。
4. 端到端测试：用假抓取器让一个来源返回 403，跑一轮后 `source_health` 里同时有 `http_error: 1` 和 `http_403: 1`，并且 `scripts/source_issues.py` 的 `issue_text` 渲染出的正文包含 `http_403`。
5. 回归测试放在 `tests/regressions/test_audit_chrysanthemum_111.py`。

# 不做
- 不修 jp-abr 本身（换主机、走代理、改运行位置），等看到状态码再定。
- 不改 `scripts/source_issues.py`、工作流和任何来源配置。
- `network_error`、`blocked_by_robots` 等其他 outcome 不加细分类别。
