---
id: DATUMOJ-CHRYSANTHEMUM-116
title: JMA feed 的 updated 为空时按没有截止点处理（#133）
project: DATUMOJ
status: ready
priority: 3
depends_on: []
runner: claude
model: null
tier: low
resources: {mem_gb: 6, disk_gb: 2, api: [], port: 0}
scope: ["src/datumoj/rikolto/crawlers/jma_feed.py", "tests/crawlers/test_jma_feed.py", "tests/regressions/test_audit_chrysanthemum_116.py", "results/DATUMOJ-CHRYSANTHEMUM-116/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "sources/**", "docs/**", ".github/**", "scripts/**", "src/datumoj/rikolto/core/**", "src/datumoj/rikolto/parsers/**", "src/datumoj/rikolto/cloud.py"]
protected: ["tests/fixtures/**", "eval/questions/**"]
acceptance:
  automated:
    - cmd: make check T="tests/crawlers/test_jma_feed.py tests/regressions/test_audit_141.py tests/regressions/test_audit_chrysanthemum_116.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-116/summary.md：逐条对应要求，写明改了什么、对应哪个测试；随代码提交，不写本机绝对路径、账号或密钥"]
  review: {by: other_family, checklist: ["空的或缺失的 feed updated 不再抛异常，按没有截止点排入未保存条目", "已保存的条目仍然跳过", "抓取数量上限和 host 白名单检查不变", "非空且能解析的 updated 的截止点行为不变", "测试是否覆盖每条要求", "是否越界"]}
  human: sampled
max_attempts: 3
---
# 目标
JMA Atom feed 的 `<updated>` 为空或缺失时不再中断，按没有截止点处理，未保存的条目照常排入抓取。

# 背景
- issue #133。`src/datumoj/rikolto/crawlers/jma_feed.py` 的 `_feed_entries` 遇到空的 feed `updated` 直接 `raise ValueError("JMA Atom feed 缺少 updated")`，整个 feed 的后续条目都排不进去。
- `after_fetch` 里，`feed_lookback_days` 为正整数且 feed 时间能解析时才设截止点；解析不了的非空时间已经按没有截止点处理（`_updated_at` 返回 None）。空值应与之一致。
- 后面"`previous_updated == updated` 且没有新条目就返回"的判断，在两次都为空时也要成立，不要因此每轮重复排队已保存的条目。

# 要求
1. feed 的 `updated` 为空（`<updated/>`、只有空白）或缺失时不抛异常，不设截止点，未保存的条目照常排入。写测试。
2. 已保存的条目仍然跳过；抓取数量上限、entry id 和链接的 host 白名单检查不变。写测试。
3. 非空且能解析的 `updated` 的截止点行为不变；entry 缺 id，或选中的 `application/xml` 链接 href 为空时仍然报错（这条不在本任务放宽）；没有 `application/xml` 链接时仍用 entry id 作为 URL，并照常过 host 白名单。
4. 回归测试放在 `tests/regressions/test_audit_chrysanthemum_116.py`，离线。

# 不做
- 不改 JMA 来源配置（`sources/`）和抓取频率。
- 不改已完成任务的历史副本。
