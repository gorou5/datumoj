# 验收记录：CHRYSANTHEMUM 真实验收（902）

结论：**通过，附已知局限**（2026-12-11，R2 第 100 代）。A1 部分不符（名单维度回显，无外流），D2 的运行时原因未核实，见第 5 节。4 个试点需求在带名单的运行里都有结论：都按许可整包拒绝，并列出了来源。任何产物里都没有 `no_outflow` 来源的数值，也没有观测值进摘要。#003 有了美国进口一侧，镜像差有值；#004 毎月勤労統計现行与従来两张表都进了运行。已知局限：IMF 当前版 GDP 没抓到（抓取全部判为 `blocked_by_robots`，不绕过，#250；事后请求 `robots.txt` 返回 502，推断运行时也是读不到，没核对 manifest），计划第 3 节第 5 条的 IMF 部分没达到；WTO 只有对世界合计，不能当 #003 的双边来源。

离线检查点见 [`chrysanthemum-m1.md`](chrysanthemum-m1.md)；计划见 `docs/plans/chrysanthemum-wisteria-followups.md`。

**本文件在公开仓库里**：只记运行号、代次、计数、来源 ID 和代码。观测值只允许来自 `raw_ok` 来源（这 4 个需求涉及的来源里现为 `intl-imf-weo`、`intl-wto`）。

## 0. 前置条件

| 项 | 内容 | 状态 |
|---|---|---|
| H2 合并 | CHRYSANTHEMUM 已合进 `main` | 完成：原 15 个任务和 303、304、403 随 #236（2026-12-09）进 `main`；104、105、404、405、106、107 和 Comtrade 解析器版本升到 2 随 #239（2026-12-11，`1ef0d10`）进 `main` |
| H2 授权 | `cloud-run`、`eltiro-run` 每次运行前由项目负责人逐次授权，主对话执行；两个工作流不同时跑 | 完成：项目负责人 2026-12-11 授权 H2；S1、S2、S4 依次执行，前一个结束后才触发下一个。`Cloud run` 平时停用，S1 按以前的做法临时启用、触发后马上停用，定时没有恢复 |
| H2b 确认名单 | #003、#004 现在没有确认名单，确认后运行和闸门不会执行。要在新画像上核实候选、建确认名单（`eval/eltiro/bindings/` 下的新文件，4 个需求写在一份里）并合进 `main` | 完成：`chrysanthemum-h2b-g100.yaml`，22 条，项目负责人 2026-12-11 确认，经 #251 合进 `main`（`d56151e`） |
| B1 | Comtrade 的 `842`、毎月勤労統計的 `00000` 认不出地区码体系，整条序列丢弃（`unknown_area_scheme`）：#003 缺进口一侧，#004 全空 | 901 发现；**已修**（303、304、403，同一检查点 PR）。真实代次确认：#003 进口一侧 6 行、#004 168 行 |
| B2 | `mirror_diff` 按观测的国家对齐，出口行和进口行配不上：#003 镜像差全空 | 901 发现；**已修**。真实代次确认：`mirror_gap` 6 行全部有值 |
| B3 | 确认名单要求非空 `indicator_code`，毎月勤労統計没有代码：#004 当时建不出确认名单（403 后可写 `indicator_code: null`） | 901 发现；**已修**。真实代次确认：`indicator_code: null` 的条目命中 2 个候选 |

本骨架写于 901 合并（64633d3）时，那时 B1–B3 都还在。之后 303（地区码体系）、304（`mirror_diff` 互换对齐）、403（名单允许 `indicator_code: null`）已修好并随检查点 PR 进 `main`；修复只有离线测试，真实代次上的效果由本次验收确认。

#004 的名单条目写 `indicator_code: null`（空字符串仍报错）；一条对不上，整次运行就以 `invalid_bindings` 或 `bindings_unmatched` 失败。

## 1. 步骤

需求参数（`demands`）：`three-gdp-reconciliation,greece-deficit-revision-chain,trade-mirror,japan-monthly-earnings-revisions`

| 步 | 运行 | 输入 | 运行号 | commit | 代次 | 结果 |
|---|---|---|---|---|---|---|
| S1 | `cloud-run` 产生新代次 | `enable=intl-wto`；`run_now=intl-wto,intl-imf-weo,intl-comtrade,jp-estat-files` | 48738715454（2026-12-11 07:43 UTC） | `1ef0d10` | 100 | 整轮记为 `failed`（`reason=source_failed`），原因只有 `intl-imf-weo` 的 `blocked_by_robots` 9 次；其余来源完成，第 100 代已发布 |
| S2 | `eltiro-run` 不带名单 | 4 个需求，`mode=run`，`bindings` 空 | 48747731015（08:45 UTC） | `1ef0d10` | 100 | 通过：`exit_status=0`，`phase=complete` |
| S3 | H2b：核对候选、建名单、PR 合进 `main` | 按 S2 的摘要 | PR #251 | `d56151e` | 同 S2 | 通过：22 条，对照 S2 候选逐条核过（#004 的维度不在摘要白名单里，按离线集成测试的写法，由 S4 确认命中） |
| S4 | `eltiro-run` 带名单 | 4 个需求，`bindings=chrysanthemum-h2b-g100.yaml` | 48787116862（12:56 UTC） | `d56151e` | 100 | 通过：`exit_status=0`，`phase=complete`，4 个需求都按许可拒绝 |
| S5 | 产物检查（第 4 节） | S2、S4 的产物和日志，S1 的日志 | — | — | — | 通过；P2、C1 不适用（没有交包） |

`enable` 会改云端的来源开关并保留下来，授权 S1 时一并说明。`cloud-run` 一轮抓取预算有限，点名的来源没跑完就再授权一轮，每轮各记一行。本次点名的 4 个来源都在第一轮跑完，没有补跑。

### 每步要核对的数字

| 步 | 核对 | 期望 | 实际 |
|---|---|---|---|
| S1 | 结果 JSON 的 `enabled_sources`、`run_now`、`run_now_skipped` | `run_now` 含 4 个点名来源，`run_now_skipped` 为空 | `enabled_sources=[intl-wto]`；`run_now` 为 4 个点名来源；`run_now_skipped=[]` |
| S1 | 结果 JSON 的 `enable_note` | 不出现（出现 `control_disabled` 见 D1） | 没有出现 |
| S1 | 4 个来源各自的 `new` / `unchanged` / `parsed` / `failures`，有无 `budget_exhausted` | 失败逐项解释（第 3 节） | `intl-wto` 1/0/1，无失败；`intl-imf-weo` 0/0/0，`crawl_failed` 9（`blocked_by_robots`，D2）；`intl-comtrade` 68/0/208，无失败（`parsed` 含升版后的重解析）；`jp-estat-files` 2/3/2，无失败。`budget_exhausted=true`：点名来源先跑，之后 `jp-gov-web` 碰到本轮时限（`stop_reason=deadline`），与本次验收无关 |
| S1 | 发布了新代次 | 代次号大于上一代 | 第 100 代（上一代 99）；容量 6.86 GB，本轮上传 raw 约 44 MB |
| S2、S4 | 日志末行 JSON 的 `exit_status`、`error_code`、`phase` | `0`、`null`、`complete` | 两次都是 `0`、`null`、`complete` |
| S2、S4 | `generation` | 等于 S1 发布的最新代次，且 S2、S4 相同（不同就重核名单） | 都是 100 |
| S2、S4 | `demands`、`accepted` | 都是 4 | 都是 4 |
| S2、S4 | `skipped_units` | 记数，与上次（第 97 代为 6，见 m3 记录）比较，新增的查原因 | 都是 6，与第 97 代相同；全是 `fr-data-gouv` 目录单元的 `ValidationError`（`literal_error`） |
| S2 | `confirmed`、`runs`、`refused`、`packages` | `confirmed=0`、`runs=4`、`refused=0`、`packages=0` | `confirmed=0`、`runs=4`、`refused=0`、`packages=0` |
| S2 | `intl-wto`、`intl-imf-weo`、`jp-estat-files` 在对应需求 `preferred_sources.<来源>.profiles` 里 | 有 `observations` 画像（计划第 3 节第 5 条）。IMF 旧版本的画像不代表当前版已抓到，以下一行和 D2 为准 | `intl-wto`：#003 有 `observations` 画像 2 个；`jp-estat-files`：#004 有 `observations` 画像；`intl-imf-weo`：有 `observations` 画像 2 个，都是旧存档（希腊 `GGXCNL_NGDP`、`GGB_NGDP`），不是当前版 |
| S2 | #002 `gdp_usd` / `gdp_lcu` 的 IMF 候选 | D2 抓取成功时出现 `NGDPD` / `NGDP`；D2 被挡时记缺口 | D2 被挡，没有 `NGDPD` / `NGDP`；记缺口（#002 `gdp_usd` 为 `below_min_sources`） |
| S2 | #004 的 `jp-estat-files` 候选 | 出现毎月勤労統計现行与従来两张表 | 现行 `000032189776`、従来 `000031981250` 都在 |
| S2 | #003 的 Comtrade 候选 | 见第 3 节 D3；不符就停，不做 S3 | 符合 D3 |
| S2 | 候选来源 | 没有 `eu-data-europa`、`fr-data-gouv` | 没有 |
| S4 | 各需求 `bindings[].candidates_hit`；`confirmed` | 每条命中数符合 S3 的预期（通常为 1）；`confirmed` 与命中的候选数一致 | #002 14 条各 1，V07 5 条各 1，#003 2 条各 3（H4、H5、H6），#004 1 条命中 2；`confirmed=27`，与命中数之和一致 |
| S4 | `runs` | 4 加上有名单的需求数 | 8 |
| S4 | `refused`、`packages` | 与第 2 节一致 | `refused=4`，`packages=0` |
| S4 | 各需求 `confirmed_run.row_count`，`series[]` 的 `rows`、`non_null` | 确认过的每个指标和来源都有行、`non_null` 大于 0；为 0 的逐项对应缺口 | #002 1530 行；V07 166 行；#003 18 行；#004 336 行。`non_null` 为 0 的只有 #002 `spread_lcu` 的 `eu-eurostat`（10 行，德、法，N3） |
| S4 | 各需求 `confirmed_run.gaps[].reason`、`indicators[].gap_report.gaps` | 逐项记代码；第 2 节没列的缺口要解释 | #002：`insufficient_sources`（`gdp_usd`，IMF 被挡）、`unit_mismatch` ×10（`spread_lcu`，德、法）。V07：`incomplete_window`（`debt_change`）、`missing_input`（`stock_flow_adjustment`），推断是窗口第一年没有上一年可减（两项都是 16 行里 15 行有值）。#003：两个指标各有 `no_matching_observations`、`entity_unavailable`、`insufficient_sources`，见下一行。#004：`insufficient_sources`（OECD 没有候选）。`gap_report` 只有 `below_min_sources`（#002 `gdp_usd`、#003 两个指标、#004） |
| S4 | #002 的 `spread_lcu` | 不再全部 `unit_mismatch`（德、法除外，N3） | 是：`intl-oecd`、`intl-wdi` 各 125 行里 115 行有值，缺的 10 行是德、法；`eu-eurostat` 10 行全空（N3） |
| S4 | #003 | 有美国进口一侧，`mirror_gap` 的 `non_null` 大于 0（B1、B2 已修）；为 0 就逐项对应缺口 | 是：`exports_usd`、`imports_usd` 各 6 行（2018–2023 每年一行），`mirror_gap` 6 行全部有值。`entity_unavailable` 是出口一侧没有美国、进口一侧没有日本（按报告方取，属预期）；`no_matching_observations` 推断来自名单命中的三个 HS 版本里窗口内没有观测的那几条（每个指标仍有 6 行，每年一行，没有重复）；`insufficient_sources` 是 WTO 没有确认（只有对世界合计） |

## 2. 4 个需求的预期结论

“有结论”指带名单的运行里出现 `license_gate`，并且是以下之一：`status=refused` 且列出来源；`status=passed` 且 `row_count` 大于 0。**零行的包、没有 `license_gate`，都算未达标。**

预期来自 901 的离线回放和 `sources/*.yaml` 的 `outflow`，不是真实结果。

| 需求 | 预期闸门结论 | 已知会看到的缺口（不当作新问题） | 实际结论与来源 | 是否达到需求目的 |
|---|---|---|---|---|
| #002 `three-gdp-reconciliation` | 拒绝：`eu-eurostat`、`intl-oecd`、`intl-wdi`（IMF 为 `raw_ok`，即使确认也不点名） | 德、法本币差预计仍 `unit_mismatch`（Eurostat `CP_MEUR` 不在单位表，901 N3，未端到端验证）。D2 为被挡时 `gdp_usd` 来源不足照旧 | `refused`（`no_outflow`）：`eu-eurostat`、`intl-oecd`、`intl-wdi`，与预期相同。德、法本币差 `unit_mismatch`（N3），`gdp_usd` 来源不足 | 部分：链路与闸门达到；三方对账缺 IMF 当前版 |
| V07 `greece-deficit-revision-chain` | 拒绝：`eu-eurostat`（IMF 不点名） | 需求没声明 `revision_chains`，修订差在 `GGB_NGDP`→`GGXCNL_NGDP` 处重新起算（N1） | `refused`（`no_outflow`）：`eu-eurostat`；`intl-imf-weo` 在 lineage 里为 `raw_ok`，没有点名。与预期相同 | 是（链路与闸门）；修订链 N1 照旧 |
| #003 `trade-mirror` | 拒绝：`intl-comtrade` | B1、B2 已修，离线已有美国进口和镜像差，真实代次待验证。WTO 只有对世界合计，需求不允许拿它替代，**不要确认**，缺口照实记。`valuation` 恒空（N2） | `refused`（`no_outflow`）：`intl-comtrade`。真实代次上有美国进口一侧和镜像差。WTO 没有确认，来源不足照实记 | 是（链路与闸门）；镜像差只有 Comtrade 一个来源 |
| #004 `japan-monthly-earnings-revisions` | 拒绝，含 `jp-estat-files`（`no_outflow`；若确认了 OECD 序列还含 `intl-oecd`）。B1、B3 已修；名单写 `indicator_code: null` | 需求没声明 `revision_chains`，现行与従来是两张表，修订差全是 0（N1） | `refused`（`no_outflow`）：`jp-estat-files`。现行与従来两张表各 84 个月（2012-01–2018-12），共 168 行；OECD 没有候选，来源不足 | 是（链路与闸门）；重算前后对比 N1 照旧 |

## 3. 501、502 及本版改动的真实运行诊断项

501、502 的根因离线没有定论或只能部分确认，下面要靠真实运行看。属于来源侧的问题提 issue，不在本版硬修。

| 号 | 看什么 | 怎么判断 | 结果 |
|---|---|---|---|
| D1（501，WTO） | **第一轮** S1 的 `enabled_sources`（只列本轮新打开的来源；后续轮次为空只说明该轮开始时已打开，不用来判断） | 含 `intl-wto`：此前云端没有打开这个来源（第 97 代没有画像的一个可能原因）。不含且没有 `enable_note`：开关原本就开着，原因在别处。`enable_note=control_disabled`：总开关关着，`enable` 没生效（`run_now` 也会全部跳过），不下结论，先停下问负责人 | 含 `intl-wto`，没有 `enable_note`：S1 开始前云端没有打开这个来源。这很可能是第 97 代没有画像的原因，但没有第 97 代时的开关记录，不能确定 |
| D1 | S1 日志里的 `{"event": "wto_parse", ...}` 行 | `status=ok` 且 `observations` 大于 0：解析正常；`ok` 但 `observations=0`：过滤范围对不上（记 `csv_rows`）；`failed`：记 `error`、`stage`（`scope`/`zip`/`decode`/`header`/`rows`）、`csv_rows`；没有这一行：本轮没有解析（没抓到，或快照早已解析过），看该来源的 `new`/`unchanged`/`failures` | `status=ok`，`csv_rows=245887`，`observations=120`：解析正常 |
| D1 | `wto_parse` 为 `ok` 之后仍没有画像 | 看解析之后的步骤：该来源的 `failures`、`stop_reason`（`ok` 只表示解析器返回，时间预算和入库在后面） | 不适用：S2 里有 WTO 的 `observations` 画像 |
| D2（502，IMF） | S1 里 `intl-imf-weo` 的失败分类和计数 | `blocked_by_robots`：以往是 `api.imf.org/robots.txt` 返回 502，抓取器按全部禁止处理，**不绕过**，提 issue。`http_error` 等：记分类和次数。全部成功：确认 S2 有 `NGDPD` 候选 | `blocked_by_robots` 9 次；不绕过，已提 #250 |
| D2 | 具体错误文本 | `cloud run` 屏蔽日志，抓取器的告警看不到；要看 manifest 里该快照的 `error`（区分 robots 读不到和真的 Disallow）。只读需要的文件，整代拉取先问 | **未核实**：没读 manifest（本机没有 R2 凭据）。运行后约 40 分钟直接请求 `https://api.imf.org/robots.txt`，返回 HTTP 502（网关错误页），与以往一致，所以推断运行时也是读不到，而不是 Disallow；运行时的实际情况要读该快照 manifest 的 `error` 字段才能确认 |
| D3（102/103，**未核实的风险**） | S2 的 Comtrade 候选 | 期望：没有任何 `table_key` 带年份的 Comtrade 候选（应为 `total_<报告方>_<伙伴>`），`omitted_dimensions=0`。风险：新表写入不会替换带年份的旧表，旧表可能留在代次里；另外 `UnComtradeParser.version` 现为 `"1"`，若数据 URL 和 getDA 记录都与上次抓取相同，不会重抓，也不会重解析（都是从代码推断，没有验证）。不符就停在 S3 之前，另开任务 | 符合：Comtrade 候选只有 `total_<报告方>_<伙伴>`（8 个报告方-伙伴组合，各有 H4、H5、H6 三个版本），`omitted_dimensions=0`。版本号的风险已在 S1 前处理：解析器版本升到 `"2"`（随 #239），撤下年度表的逻辑由 104、106 实现；S1 中 Comtrade 新抓 68 个快照、解析 208 次 |
| D4（503） | S1 里 `jp-estat-files` 的 `parsed`、`failures`；S2 里 #004 的 `preferred_sources.jp-estat-files`（`profiles`、`missing_evidence`）和候选 | 两份毎月勤労統計累积 CSV 解析成功；有 `observations` 画像，候选里有现行与従来两张表 | 符合：S1 新抓 2、解析 2，无失败；S2 `missing_evidence=0`，有 `observations` 画像，候选里有现行与従来两张表 |

## 4. 产物检查清单

检查对象：S2、S4 的 `eltiro-run` 产物（保留 7 天，下载到新的空目录，查完删本地副本）和完整步骤日志，S1 的日志和它开出的来源健康 issue。`no_outflow` 来源以运行时 `sources/*.yaml` 为准。

脚本自带的摘要检查只认 7 位以上的数（901 N4），百分比、六位日元看不见，所以下面要人工看，不能只凭 `no_observation_values: true`。

| # | 检查 | 方法 | 结果 |
|---|---|---|---|
| A1 | 摘要不含观测值：维度 | `summary.json` 每个 `fixed_dimensions`、`bindings[].dimensions` 的键都在 `eltiro/report_safety.py` 的 `SUMMARY_DIMENSIONS` 里，值是代码或年份，没有金额、校验和 | **部分不符**：`fixed_dimensions` 的键按小写比较都在白名单里，值都是代码（S2、S4）。S4 的 `bindings[].dimensions` 回显了 #004 名单条目的 `産業分類`、`規模`、`就業形態`，这三个键不在白名单里。值是代码 `TL`、`T`、`0`，来自仓库里公开的名单文件，不是观测值，没有外流；但不符合本项的检查定义，记入第 5 节 |
| A2 | 摘要不含观测值：文字字段 | 逐条看 `reason`、`scale.evidence`、`skipped_units`，没有引用来源的数值 | 通过：`reason` 只有加减分（`+0.02`、`±0.05`）和“前 50 名之外有多少条没读”的计数；`scale.evidence` 只说倍率依据（如 `UNIT_MULT=6`）；`skipped_units` 只有单元 ID 和错误代码 |
| A3 | 摘要不含观测值：扫数字 | 对 `summary.json`、`summary.md` 搜 `[0-9]{5,}` 和 `[0-9]+\.[0-9]+`，每个命中都能解释为代码、ID、计数、耗时、置信度或倍率 | 通过（S2 约 430 处、S4 约 430 处）：都是置信度、加减分、倍率 `1000000`、e-Stat 表号（`000032189776`、`000031981250`、`0003005865` 等）、e-Gov / data.gouv 的 ID 片段、commit 和代次哈希片段、候选计数（`100118`、`100168` 等） |
| A4 | 日志和 issue | `eltiro-run`、`cloud-run` 日志和来源健康 issue 里只有阶段、代码和计数 | 通过：`eltiro-run` 日志只有阶段 JSON 和最后的计数；`cloud-run` 日志只有来源事件、容量和计数；#250 只写了现象和代码 |
| P1 | 产物里没有 `no_outflow` 数值：被拒的需求 | 没有 `packages/<需求>` 目录；产物里只有 `summary.json`、`summary.md` 和闸门通过的包 | 通过：S2、S4 产物都只有 `summary.json`、`summary.md` |
| P2 | 同上：交出的包 | `license_gate.lineage` 全是 `raw_ok`；`data.parquet` / `data.csv` 的 `source` 列、`provenance.json`、`diff.json` 里没有其他来源 | **不适用（没有交包）** |
| C1 | 闸门通过的包附通知文件 | `packages/<需求>/NOTICE.md` 存在，列在 `delivery.json` 的 `files` 里且 sha256 相符；含各来源的署名、许可名、链接和条款（WTO：ODbL；IMF：使用条件） | **不适用（没有交包）**；通知文件只有离线证据 |
| C2 | 通过但没上传 | `uploaded=false` 时记 `not_uploaded_reason`（`no_rows` / `non_raw_ok_source`），产物里没有该目录 | 不适用：没有闸门通过的需求 |

按需求原文和第 2 节的预期，4 个需求可能一个包都不交。这时 P2、C1 记“**不适用（没有交包）**”，不记通过；通知文件只有离线证据（901 对照测试）。要在真实代次上验证，需另行授权一次只确认 `raw_ok` 来源的运行。

## 5. 发现与遗留

1. **IMF 当前版 GDP 没抓到**：抓取全部判为 `blocked_by_robots`，不绕过（#250）。事后请求 `robots.txt` 返回 502，推断运行时也是读不到，没核对 manifest（见第 9 条）。计划第 3 节第 5 条的 IMF 部分没达到，#002 的 `gdp_usd` 来源不足照旧。等 IMF 修好后再抓，或另找许可允许、robots 读得到的取数途径，待定。
2. **WTO**：S1 开始前开关是关着的（D1），很可能是第 97 代没有画像的原因；这次打开后解析和画像都正常。WTO 只有对世界合计，不能当 #003 的双边来源，缺口照实记。
3. **Comtrade 解析器漏升版本**：102、103 改了解析结果却没升版本，云端会复用旧的按年份解析结果。S1 前升到 `"2"`（随 #239）。升版本又暴露出“升版前停在 staged 的快照恢复不了”的问题，由 108 修复（#252）。
4. **#004 名单无法从摘要预先核对**：`産業分類`、`規模`、`就業形態` 不在摘要白名单里，S2 摘要里这两张表的候选显示 `omitted_dimensions=3`。这次按离线集成测试的写法写，S4 确认命中。以后可以考虑把这三个代码类维度加进白名单。
5. **106 的边角情况**：发布失败时，合并表和年度表的行会在观测库里暂时并存，直到下一次成功。本次没有发生。
6. **108 的遗留**：raw 已删的旧版本 staged 快照仍然恢复不了；旧版本独有的文档没人清理。
7. 交付包、通知文件、`raw_ok` 来源的数值外流都没有在真实代次上验证（4 个需求都被拒，没有交包）。
8. **摘要回显名单维度**（A1）：`bindings[].dimensions` 原样回显名单条目，不经过白名单。这次是 #004 的三个日文维度键，值是代码。要么把这三个键加进 `SUMMARY_DIMENSIONS`，要么回显时也按白名单过滤，待定。
9. **D2 的运行时证据没读**：IMF 失败原因按事后请求推断，manifest 里的 `error` 没核对。

本次不覆盖：`refresh` 模式和旧代次恢复（601）、评分（401）。
