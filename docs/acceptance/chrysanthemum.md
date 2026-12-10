# 验收记录：CHRYSANTHEMUM 真实验收（902）

结论：**待填**（尚未运行）。本文件是骨架：所有“结果”栏都由主对话在真实运行后填写。

离线检查点见 [`chrysanthemum-m1.md`](chrysanthemum-m1.md)；计划见 `docs/plans/chrysanthemum-wisteria-followups.md`。

**本文件在公开仓库里**：只记运行号、代次、计数、来源 ID 和代码。观测值只允许来自 `raw_ok` 来源（这 4 个需求涉及的来源里现为 `intl-imf-weo`、`intl-wto`）。

## 0. 前置条件

| 项 | 内容 | 状态 |
|---|---|---|
| H2 合并 | CHRYSANTHEMUM 已合进 `main` | 待填 |
| H2 授权 | `cloud-run`、`eltiro-run` 每次运行前由项目负责人逐次授权，主对话执行；两个工作流不同时跑 | 待填 |
| H2b 确认名单 | #003、#004 现在没有确认名单，确认后运行和闸门不会执行。要在新画像上核实候选、建确认名单（`eval/eltiro/bindings/` 下的新文件，4 个需求写在一份里）并合进 `main` | 待填 |
| B1 | Comtrade 的 `842`、毎月勤労統計的 `00000` 认不出地区码体系，整条序列丢弃（`unknown_area_scheme`）：#003 缺进口一侧，#004 全空 | 901 发现；**已修**（303、304、403，同一检查点 PR） |
| B2 | `mirror_diff` 按观测的国家对齐，出口行和进口行配不上：#003 镜像差全空 | 901 发现；**已修**（303、304、403，同一检查点 PR） |
| B3 | 确认名单要求非空 `indicator_code`，毎月勤労統計没有代码：#004 当时建不出确认名单（403 后可写 `indicator_code: null`） | 901 发现；**已修**（303、304、403，同一检查点 PR） |

本骨架写于 901 合并（64633d3）时，那时 B1–B3 都还在。之后 303（地区码体系）、304（`mirror_diff` 互换对齐）、403（名单允许 `indicator_code: null`）已修好并随检查点 PR 进 `main`；修复只有离线测试，真实代次上的效果由本次验收确认。

#004 的名单条目写 `indicator_code: null`（空字符串仍报错）；一条对不上，整次运行就以 `invalid_bindings` 或 `bindings_unmatched` 失败。

## 1. 步骤

需求参数（`demands`）：`three-gdp-reconciliation,greece-deficit-revision-chain,trade-mirror,japan-monthly-earnings-revisions`

| 步 | 运行 | 输入 | 运行号 | commit | 代次 | 结果 |
|---|---|---|---|---|---|---|
| S1 | `cloud-run` 产生新代次 | `enable=intl-wto`；`run_now=intl-wto,intl-imf-weo,intl-comtrade,jp-estat-files` | 待填 | 待填 | 待填 | 待填 |
| S2 | `eltiro-run` 不带名单 | 4 个需求，`mode=run`，`bindings` 空 | 待填 | 待填 | 待填 | 待填 |
| S3 | H2b：核对候选、建名单、PR 合进 `main` | 按 S2 的摘要 | PR 待填 | 待填 | 同 S2 | 待填 |
| S4 | `eltiro-run` 带名单 | 4 个需求，`bindings=<S3 的文件名>` | 待填 | 待填 | 待填 | 待填 |
| S5 | 产物检查（第 4 节） | S2、S4 的产物和日志，S1 的日志 | — | — | — | 待填 |

`enable` 会改云端的来源开关并保留下来，授权 S1 时一并说明。`cloud-run` 一轮抓取预算有限，点名的来源没跑完就再授权一轮，每轮各记一行。

### 每步要核对的数字

| 步 | 核对 | 期望 | 实际 |
|---|---|---|---|
| S1 | 结果 JSON 的 `enabled_sources`、`run_now`、`run_now_skipped` | `run_now` 含 4 个点名来源，`run_now_skipped` 为空 | 待填 |
| S1 | 结果 JSON 的 `enable_note` | 不出现（出现 `control_disabled` 见 D1） | 待填 |
| S1 | 4 个来源各自的 `new` / `unchanged` / `parsed` / `failures`，有无 `budget_exhausted` | 失败逐项解释（第 3 节） | 待填 |
| S1 | 发布了新代次 | 代次号大于上一代 | 待填 |
| S2、S4 | 日志末行 JSON 的 `exit_status`、`error_code`、`phase` | `0`、`null`、`complete` | 待填 |
| S2、S4 | `generation` | 等于 S1 发布的最新代次，且 S2、S4 相同（不同就重核名单） | 待填 |
| S2、S4 | `demands`、`accepted` | 都是 4 | 待填 |
| S2、S4 | `skipped_units` | 记数，与上次（第 97 代为 6，见 m3 记录）比较，新增的查原因 | 待填 |
| S2 | `confirmed`、`runs`、`refused`、`packages` | `confirmed=0`、`runs=4`、`refused=0`、`packages=0` | 待填 |
| S2 | `intl-wto`、`intl-imf-weo`、`jp-estat-files` 在对应需求 `preferred_sources.<来源>.profiles` 里 | 有 `observations` 画像（计划第 3 节第 5 条）。IMF 旧版本的画像不代表当前版已抓到，以下一行和 D2 为准 | 待填 |
| S2 | #002 `gdp_usd` / `gdp_lcu` 的 IMF 候选 | D2 抓取成功时出现 `NGDPD` / `NGDP`；D2 被挡时记缺口 | 待填 |
| S2 | #004 的 `jp-estat-files` 候选 | 出现毎月勤労統計现行与従来两张表 | 待填 |
| S2 | #003 的 Comtrade 候选 | 见第 3 节 D3；不符就停，不做 S3 | 待填 |
| S2 | 候选来源 | 没有 `eu-data-europa`、`fr-data-gouv` | 待填 |
| S4 | 各需求 `bindings[].candidates_hit`；`confirmed` | 每条命中数符合 S3 的预期（通常为 1）；`confirmed` 与命中的候选数一致 | 待填 |
| S4 | `runs` | 4 加上有名单的需求数 | 待填 |
| S4 | `refused`、`packages` | 与第 2 节一致 | 待填 |
| S4 | 各需求 `confirmed_run.row_count`，`series[]` 的 `rows`、`non_null` | 确认过的每个指标和来源都有行、`non_null` 大于 0；为 0 的逐项对应缺口 | 待填 |
| S4 | 各需求 `confirmed_run.gaps[].reason`、`indicators[].gap_report.gaps` | 逐项记代码；第 2 节没列的缺口要解释 | 待填 |
| S4 | #002 的 `spread_lcu` | 不再全部 `unit_mismatch`（德、法除外，N3） | 待填 |
| S4 | #003 | 有美国进口一侧，`mirror_gap` 的 `non_null` 大于 0（B1、B2 已修）；为 0 就逐项对应缺口 | 待填 |

## 2. 4 个需求的预期结论

“有结论”指带名单的运行里出现 `license_gate`，并且是以下之一：`status=refused` 且列出来源；`status=passed` 且 `row_count` 大于 0。**零行的包、没有 `license_gate`，都算未达标。**

预期来自 901 的离线回放和 `sources/*.yaml` 的 `outflow`，不是真实结果。

| 需求 | 预期闸门结论 | 已知会看到的缺口（不当作新问题） | 实际结论与来源 | 是否达到需求目的 |
|---|---|---|---|---|
| #002 `three-gdp-reconciliation` | 拒绝：`eu-eurostat`、`intl-oecd`、`intl-wdi`（IMF 为 `raw_ok`，即使确认也不点名） | 德、法本币差预计仍 `unit_mismatch`（Eurostat `CP_MEUR` 不在单位表，901 N3，未端到端验证）。D2 为被挡时 `gdp_usd` 来源不足照旧 | 待填 | 待填 |
| V07 `greece-deficit-revision-chain` | 拒绝：`eu-eurostat`（IMF 不点名） | 需求没声明 `revision_chains`，修订差在 `GGB_NGDP`→`GGXCNL_NGDP` 处重新起算（N1） | 待填 | 待填 |
| #003 `trade-mirror` | 拒绝：`intl-comtrade` | B1、B2 已修，离线已有美国进口和镜像差，真实代次待验证。WTO 只有对世界合计，需求不允许拿它替代，**不要确认**，缺口照实记。`valuation` 恒空（N2） | 待填 | 待填 |
| #004 `japan-monthly-earnings-revisions` | 拒绝，含 `jp-estat-files`（`no_outflow`；若确认了 OECD 序列还含 `intl-oecd`）。B1、B3 已修；名单写 `indicator_code: null` | 需求没声明 `revision_chains`，现行与従来是两张表，修订差全是 0（N1） | 待填 | 待填 |

## 3. 501、502 及本版改动的真实运行诊断项

501、502 的根因离线没有定论或只能部分确认，下面要靠真实运行看。属于来源侧的问题提 issue，不在本版硬修。

| 号 | 看什么 | 怎么判断 | 结果 |
|---|---|---|---|
| D1（501，WTO） | **第一轮** S1 的 `enabled_sources`（只列本轮新打开的来源；后续轮次为空只说明该轮开始时已打开，不用来判断） | 含 `intl-wto`：此前云端没有打开这个来源（第 97 代没有画像的一个可能原因）。不含且没有 `enable_note`：开关原本就开着，原因在别处。`enable_note=control_disabled`：总开关关着，`enable` 没生效（`run_now` 也会全部跳过），不下结论，先停下问负责人 | 待填 |
| D1 | S1 日志里的 `{"event": "wto_parse", ...}` 行 | `status=ok` 且 `observations` 大于 0：解析正常；`ok` 但 `observations=0`：过滤范围对不上（记 `csv_rows`）；`failed`：记 `error`、`stage`（`scope`/`zip`/`decode`/`header`/`rows`）、`csv_rows`；没有这一行：本轮没有解析（没抓到，或快照早已解析过），看该来源的 `new`/`unchanged`/`failures` | 待填 |
| D1 | `wto_parse` 为 `ok` 之后仍没有画像 | 看解析之后的步骤：该来源的 `failures`、`stop_reason`（`ok` 只表示解析器返回，时间预算和入库在后面） | 待填 |
| D2（502，IMF） | S1 里 `intl-imf-weo` 的失败分类和计数 | `blocked_by_robots`：以往是 `api.imf.org/robots.txt` 返回 502，抓取器按全部禁止处理，**不绕过**，提 issue。`http_error` 等：记分类和次数。全部成功：确认 S2 有 `NGDPD` 候选 | 待填 |
| D2 | 具体错误文本 | `cloud run` 屏蔽日志，抓取器的告警看不到；要看 manifest 里该快照的 `error`（区分 robots 读不到和真的 Disallow）。只读需要的文件，整代拉取先问 | 待填 |
| D3（102/103，**未核实的风险**） | S2 的 Comtrade 候选 | 期望：没有任何 `table_key` 带年份的 Comtrade 候选（应为 `total_<报告方>_<伙伴>`），`omitted_dimensions=0`。风险：新表写入不会替换带年份的旧表，旧表可能留在代次里；另外 `UnComtradeParser.version` 现为 `"1"`，若数据 URL 和 getDA 记录都与上次抓取相同，不会重抓，也不会重解析（都是从代码推断，没有验证）。不符就停在 S3 之前，另开任务 | 待填 |
| D4（503） | S1 里 `jp-estat-files` 的 `parsed`、`failures`；S2 里 #004 的 `preferred_sources.jp-estat-files`（`profiles`、`missing_evidence`）和候选 | 两份毎月勤労統計累积 CSV 解析成功；有 `observations` 画像，候选里有现行与従来两张表 | 待填 |

## 4. 产物检查清单

检查对象：S2、S4 的 `eltiro-run` 产物（保留 7 天，下载到新的空目录，查完删本地副本）和完整步骤日志，S1 的日志和它开出的来源健康 issue。`no_outflow` 来源以运行时 `sources/*.yaml` 为准。

脚本自带的摘要检查只认 7 位以上的数（901 N4），百分比、六位日元看不见，所以下面要人工看，不能只凭 `no_observation_values: true`。

| # | 检查 | 方法 | 结果 |
|---|---|---|---|
| A1 | 摘要不含观测值：维度 | `summary.json` 每个 `fixed_dimensions`、`bindings[].dimensions` 的键都在 `eltiro/report_safety.py` 的 `SUMMARY_DIMENSIONS` 里，值是代码或年份，没有金额、校验和 | 待填 |
| A2 | 摘要不含观测值：文字字段 | 逐条看 `reason`、`scale.evidence`、`skipped_units`，没有引用来源的数值 | 待填 |
| A3 | 摘要不含观测值：扫数字 | 对 `summary.json`、`summary.md` 搜 `[0-9]{5,}` 和 `[0-9]+\.[0-9]+`，每个命中都能解释为代码、ID、计数、耗时、置信度或倍率 | 待填 |
| A4 | 日志和 issue | `eltiro-run`、`cloud-run` 日志和来源健康 issue 里只有阶段、代码和计数 | 待填 |
| P1 | 产物里没有 `no_outflow` 数值：被拒的需求 | 没有 `packages/<需求>` 目录；产物里只有 `summary.json`、`summary.md` 和闸门通过的包 | 待填 |
| P2 | 同上：交出的包 | `license_gate.lineage` 全是 `raw_ok`；`data.parquet` / `data.csv` 的 `source` 列、`provenance.json`、`diff.json` 里没有其他来源 | 待填 |
| C1 | 闸门通过的包附通知文件 | `packages/<需求>/NOTICE.md` 存在，列在 `delivery.json` 的 `files` 里且 sha256 相符；含各来源的署名、许可名、链接和条款（WTO：ODbL；IMF：使用条件） | 待填 |
| C2 | 通过但没上传 | `uploaded=false` 时记 `not_uploaded_reason`（`no_rows` / `non_raw_ok_source`），产物里没有该目录 | 待填 |

按需求原文和第 2 节的预期，4 个需求可能一个包都不交。这时 P2、C1 记“**不适用（没有交包）**”，不记通过；通知文件只有离线证据（901 对照测试）。要在真实代次上验证，需另行授权一次只确认 `raw_ok` 来源的运行。

## 5. 发现与遗留

待填。

本次不覆盖：`refresh` 模式和旧代次恢复（601）、评分（401）。
