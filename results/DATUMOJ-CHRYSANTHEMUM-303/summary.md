# DATUMOJ-CHRYSANTHEMUM-303 完成说明

## 逐条对应要求

| 要求 | 改了什么 | 对应测试 |
| --- | --- | --- |
| 1 `UN-Comtrade` | `eltiro/areas.py`：ISO 数字码为底，842→USA、251→FRA、757→CHE、699→IND、579→NOR；被替换的 840、250、756、356、578 不映射；只能显式声明，不自动识别 | `test_areas.py::test_un_comtrade_is_iso_numeric_with_its_own_codes_replacing_the_iso_ones`；`test_executor.py::test_source_declared_area_scheme_reads_only_its_own_country_code` |
| 2 `JP-estat-area` | 只有 `00000`→JPN；都道府県、市区町村码不映射成国家 | `test_areas.py::test_jp_estat_area_maps_only_the_nationwide_code`；同上执行器测试 |
| 3 来源声明 | `intl-comtrade.yaml`、`jp-estat-files.yaml` 的 `scope` 各加 `area_code_scheme`；执行器本来就读它，没改代码 | 303 回归测试用真实注册表；未声明的来源见下一行 |
| 4 伙伴码 | 不适用：执行器和打包都不把 `partner` 转成国家（只原样输出短代码）。伙伴码和报告方码写法相同，以后可直接用同一张表 | 无 |
| 5 回归 | 新增 `tests/regressions/test_audit_chrysanthemum_303.py` | 美国报告的进口行读到；去掉声明后仍是 `unknown_area_scheme`；1990-01 两个发布都读到 266896（JPN）；码混杂且未声明的来源仍是 `unknown_area_scheme` |
| 6 映射测试 | `test_areas.py` 新增两个测试 | 见上 |

实现细节：

- 现有离线样本没有日美这一对。303 回归测试用的是美国报告的 842←156 进口行和日本报告的 392→410 出口行；日美合成对（392↔842）由 `test_chrysanthemum_m1.py` 覆盖。
- `UN-Comtrade` 的键不带前导零（澳大利亚是 `36`），因为 Comtrade 解析器写的是 `str(int)`；照用 ISO 的 `036` 会一直对不上。
- #004 需求的时间窗是 2012–2018，样本里要读的是 1990-01，所以回归测试在内存副本里把起点提前到 1990-01，需求文件没改。

## 改过的旧断言

都在 `tests/integration/test_chrysanthemum_m1.py`。函数名保留，因为 `docs/acceptance/chrysanthemum-m1.md` 按名字引用（名字里的 “runs_empty”“loses” 已不符实际）。

| 测试 | 旧断言 | 新断言 | 原因 |
| --- | --- | --- | --- |
| `test_japan_monthly_earnings_runs_empty_…` | 零行；缺口含 `unknown_area_scheme`、`entity_unavailable`、`insufficient_sources`、`no_aligned_inputs`；交付空包 | 两个发布的合成月份全部读到，国家 JPN；缺口只剩 `insufficient_sources`；许可闸拒绝（`no_outflow`，e-Stat），不交包 | `00000` 现在读成 JPN，包里有数据，按许可拒绝 |
| `test_trade_mirror_loses_the_usa_import_side` | 只有日本出口；`imports_usd` 报 `unknown_area_scheme` | 日本出口和美国进口都在；没有 `unknown_area_scheme`；`mirror_gap` 仍为空、`alignment_missing`（304） | 842 现在读成 USA |
| `test_control_trade_mirror_columns_and_notice` | `imports_usd` 全空 | 有进口值的行是报告方 842、伙伴 392 | 同上 |

同文件另改了几处过时的注释和 docstring。`test_every_summary_passes_the_value_check` 的断言没动。`test_wisteria_m1.py`、`test_wisteria_m3.py` 没有锁定旧行为的断言，未改。

`test_areas.py` 原有的“每个体系都有 249 条”改为 `JP-estat-area` 例外（1 条）。

## 变更文件

- `src/datumoj/eltiro/areas.py`
- `sources/intl-comtrade.yaml`
- `sources/jp-estat-files.yaml`
- `tests/eltiro/test_areas.py`
- `tests/eltiro/test_executor.py`
- `tests/integration/test_chrysanthemum_m1.py`
- `tests/regressions/test_audit_chrysanthemum_303.py`（新增）
- `results/DATUMOJ-CHRYSANTHEMUM-303/summary.md`

## 测试输出

- 验收 1（`make check T="tests/eltiro/test_areas.py tests/eltiro/test_executor.py tests/regressions/test_audit_chrysanthemum_303.py"`）：38 passed
- 验收 2（`make lint`）：All checks passed
- 验收 3（全量）：**没在会话里跑**（按项目约定，由调度器验收时跑）
- 专项：三个集成测试文件和云端脚本、两个来源相关的测试一起跑（deselect 现存 xfail 的 `gdp_usd`）：432 passed, 1 deselected
- 专项：`tests/eltiro`、`tests/core/test_registry.py` 和读来源配置的回归（148、149、wisteria 102/301、chrysanthemum 102/103/301/402/501）：790 passed
- 专项：其余引用 eltiro 的测试（含 `test_wisteria_m2.py`、wisteria 和 chrysanthemum 的其他回归）：482 passed

## 没确认、没映射的码

- 仓库里没有 Comtrade 的参考表，离线无法对照 `Reporters.json`。842、251 有仓库文档佐证（`docs/plans/0.4-wisteria-sources.md` 2.4）；757、699、579 只取自任务原文。
- 底表里其余 ISO 数字码按任务要求沿用，没有逐个对照 Comtrade 参考表；可能还有别的例外。
- 仓库文档说 842 含波多黎各和美属维尔京群岛、251 含摩纳哥；但 `630`、`850`、`492` 仍按 ISO 底表分别映射成 PRI、VIR、MCO，没有对照参考表确认 Comtrade 是否还单独使用它们。
- 不映射：ISO 底表以外的码（组合区域、历史国家、`nes` 区域）。`490`（Other Asia, nes）常被当作台湾，这里不猜。

## 影响和遗留

- e-Stat 的声明作用于整个来源：人口推計、经济普查表以前整条丢弃，现在国家 JPN 只读 `00000`，都道府県要按地区（体系 `JP-estat-area`）请求。
- `docs/eltiro/executor.md` 的地区码说明、901 验收记录的 B1 没更新（`docs/**` 不在 scope）。
