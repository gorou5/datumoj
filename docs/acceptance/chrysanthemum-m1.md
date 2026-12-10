# CHRYSANTHEMUM 检查点 m1（901，离线）

> 日期 2026-12-08。测试：`tests/integration/test_chrysanthemum_m1.py`（21 项通过）；`make lint` 通过。
> 全量测试由调度器在验收时跑，本记录里没有它的结果。没有访问真实 R2、GitHub 或任何来源。

> **后续（2026-12-09）**：B1–B3 已由 303、304、403 修好（同一检查点 PR）。下面第 1–3 节记的是 901 合并（64633d3）时的结论；
> 之后锁定这些现状的 `Finding:` 测试已改为断言修好后的行为，部分测试也改了名，用当前测试复核不出这里的旧结果。

## 1. 结论

4 个试点需求都能从注入走到闸门并得到结论，摘要里没有发现观测值。**但 #003 和 #004 的结论还不能用**：
#003 缺美国进口一侧、镜像差算不出来；#004 交出的是一个零行的包。建议修掉第 3 节的 B1–B3 之后再做 902。

| 需求 | 离线结论（需求原文、真实注册表和许可） | 是否达到需求目的 | 测试 |
|---|---|---|---|
| #002 三个 GDP | 按许可拒绝：`eu-eurostat`、`intl-oecd`、`intl-wdi` | 有数据，被许可拦下 | `test_demand_as_written_is_refused_naming_every_no_outflow_source[gdp…]` |
| V07 希腊赤字 | 按许可拒绝：`eu-eurostat`（IMF 为 `raw_ok`，不点名） | 有数据，被许可拦下；修订链在代码变更处断开（N1） | 同上 `[v07…]` |
| #003 贸易镜像 | 按许可拒绝：`intl-comtrade` | **否**：只有日本出口，没有美国进口，镜像差全空（B1、B2） | 同上 `[mirror…]`、`test_trade_mirror_loses_the_usa_import_side` |
| #004 每月勤劳统计 | 交包，但零行（缺口 `unknown_area_scheme`） | **否**：数据在代次里，执行器整条丢弃（B1）；云端名单也确认不了它（B3） | `test_japan_monthly_earnings_runs_empty_and_delivers_an_empty_package` |

前三个和 #004 的候选摘要都由真实的 `scripts/eltiro_cloud.py` 生成（只替换了 R2 恢复）。#004 因 B3 无法走云端确认名单，
确认、运行、打包是直接调用匹配库、执行器和打包步骤做的。

## 2. 要求逐项

| 项 | 结果 | 测试 |
|---|---|---|
| 闸门来源集合（203） | 见上表，一次列出全部 `no_outflow` 来源 | `…naming_every_no_outflow_source` |
| 包里的列（201） | #003 的 `reporter`、`partner`、`valuation` 和 #004 的 `month` 都在；`valuation` 恒为空（N2） | `test_control_trade_mirror_columns_and_notice`、`test_control_japan_monthly_earnings_columns_and_notice`（对照） |
| 通知文件（202） | IMF、WTO 在真实许可下交包，通知文件含署名、许可名、链接、条款 | `test_control_raw_ok_sources_are_delivered_with_their_real_notice`（对照） |
| 单位（301） | #002 离线无 `unit_mismatch`，日、美本币差能算出；EUR 没有端到端走到（N3） | `test_gdp_units_spread_local_currency_and_dollars` |
| 修订链（302） | 需求原文没有声明链；测试内声明后，V07 从 2009-04 连到最新发布，#004 两次发布能相减（后者还需绕开 B1） | `test_v07_as_written_…`、`test_v07_with_a_declared_chain_…`、`test_control_japan_monthly_earnings_with_the_area_readable` |
| 摘要检查（101） | 4 份摘要都通过（#004 的是未确认运行的摘要，见 B3）；另外核对 5 位以上的数值没有出现在摘要里 | `test_every_summary_passes_the_value_check` |
| #003 摘要无 Comtrade 金额 | 确认：按样本字节逐个金额比对；检查本身认得这些金额，塞进去会报错 | `test_trade_mirror_summary_holds_no_comtrade_amount` |

## 3. 发现（本任务不能改 `src/`、`scripts/`、`eval/`，只记录，测试断言现状）

修好后，对应的 `Finding:` 断言会失败，需要一起改。

### 阻塞 902

- **B1 认不出国家的序列整条丢弃。** Comtrade 用 842 表示美国（ISO 数字码是 840），毎月勤労統計的地区码是 `00000`，
  两个来源都没有声明地区码体系，执行器记 `unknown_area_scheme` 后丢掉整条序列（`eltiro/areas.py` 的 `detect_scheme`、
  `eltiro/executor.py` 的 `_fetch`）。#003 缺进口一侧，#004 全空。503 入库成功，但 Eltiro 还用不上。
- **B2 `mirror_diff` 按观测的国家对齐。** 出口是日本的行、进口是对方的行，永远配不上（`alignment_missing`）。
  与 B1 无关：用样本里两边都是 ISO 码的日韩数据同样为空
  （`test_mirror_difference_does_not_align_two_reporters_even_when_both_are_read`）。位置：`eltiro/executor.py` 的 `_join_key`。
- **B3 云端确认名单无法指向 #004 的序列。** 名单条目要求非空的 `indicator_code`，毎月勤労統計没有代码：写空报
  `invalid_bindings`，写别的报 `bindings_unmatched`（`scripts/eltiro_cloud.py` 的 `load_bindings`、`hit`）。
  H2b 因此建不出 #004 的确认名单。测试：`test_japan_monthly_earnings_cannot_be_confirmed_through_the_cloud_list`。

### 不阻塞，但真实验收前应知道

- **N1** V07、#004 的需求文件没有声明 `revision_chains`：V07 的修订差在 `GGB_NGDP`→`GGXCNL_NGDP` 处重新起算；
  #004 的现行与従来是两张表，不声明则修订差全是 0。
- **N2** Comtrade 序列身份里没有估价口径，#003 的 `valuation` 列恒空，需求要求的 CIF/FOB 区别没有写出来。
- **N3** Eurostat 的单位 `CP_MEUR` 不在单位表里。真实名单给德、法同时绑了 OECD 和 Eurostat，本币差预计仍是
  `unit_mismatch`。这是从单位表推出的，离线样本没有 OECD 德、法数据，未端到端验证。
- **N4** 摘要检查只找 7 位以上的数。V07 的百分比和 #004 的六位日元它看不见，这些只靠维度白名单。

## 4. 合成与对照

合成数据（都在测试里内存生成，没有新增样本文件）：

- Comtrade 的日→美出口、美←日进口：用已有合成样本改伙伴和金额。
- 毎月勤労統計 2017-12、2018-01、2018-12 三个月：追加在两份真实裁剪 CSV 后面。真实样本不含需求期间（2012–2018）。
- #003、#004 的确认条目是测试用的（gold 仍是 `pending_h2`），不是 H2b 的人工名单。
  #002、V07 用 WISTERIA 的真实名单，去掉样本里没有的 OECD 德、法、英。

对照（只证明某个环节的行为，不是需求结论）：

- 假许可：把 Comtrade、e-Stat 当作 `raw_ok` 打包，只为看列和通知文件。
- 只确认 `raw_ok` 来源：V07 只确认 IMF；#003 只确认 WTO 全球合计（这是需求列的反例，不能当答案）。
- 改过的需求副本：声明修订链；#003 改成日韩；#004 把地区写成 `00000` 并让来源声明一个测试用的地区码体系。

## 5. 未覆盖

- 真实 R2 代次、真实数值、模型和向量召回（留给 902）。
- 评分（401）、噪声来源排除（402，离线代次里没有这两个来源）、WTO 与 IMF 缺数排查（501、502）、raw 保护（601）：
  靠各自的 `tests/regressions/test_audit_chrysanthemum_*.py`，本检查点没有另行回放。
- 4 个需求文件都没有使用 402 新增的 `dimensions` 过滤，#003 的候选里仍有其他国家对，靠确认名单挑选。
