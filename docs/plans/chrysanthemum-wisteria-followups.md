# CHRYSANTHEMUM（菊）：0.4 遗留收尾

> 草案 v1（2026-12-06）。并行小版本之一，规则见 `docs/plans/parallel-versions.md`。任务编号 `DATUMOJ-CHRYSANTHEMUM-<序号>`，分支 `feature/chrysanthemum`。认领：aaronjin2023。
> 依据：`docs/acceptance/v0.4.0-wisteria.md` 第 5 节的遗留表，以及 `v0.4.0-wisteria-m3.md` 第 3 节。0.4 发布时这些问题原定"排进 0.5"，0.5 后来按并行规则给了 KATABAMI，所以单独立这个版本。下文的代码位置是 2026-12-06 在 `main`（6554516）上核对的。

## 1. 一句话

先堵住 Eltiro 摘要带出 no_outflow 数值的口子，再补齐 0.4 试点需求卡住的输出、单位、运算和数据缺口，让 4 个试点需求（#002、#003、#004、V07）在真实运行里都能走到"有结论"：交包，或者按许可明确拒绝。

## 2. 现状（main 上核对）

| 遗留 | 现状 | 位置 |
|---|---|---|
| 摘要带出数值（优先） | Comtrade 解析器把 `cifvalue`、`fobvalue`、`datasetChecksum` 写进维度，`year` 也在身份维度里；`series_dimensions()` 不过滤；云端摘要原样写 `fixed_dimensions`；现有"摘要不含数值"检查只比对 parquet 里的值，拦不住没进包的 no_outflow 候选 | `parsers/un_comtrade.py:144-161`、`eltiro/models.py:344-347`、`scripts/eltiro_cloud.py:118-123` |
| 产物公开 | `eltiro-run` 把输出整个上传为 Actions 产物（公开仓库，登录即可下载）；没有挡住 #003 | `.github/workflows/eltiro-run.yml:77-83` |
| 打包字段 | 输出只认标识、数值、单位、原文和 `year`；reporter、partner、flow、valuation、month 都报 `unsupported output field` | `eltiro/package.py:252-266` |
| 署名 | 没有署名或许可通知的载体；WTO（ODbL）、IMF 的条款要求随数据附带 | `sources/intl-wto.yaml`、`intl-imf-weo.yaml` |
| 闸门 | 碰到第一个违规就报错，只点名一个来源 | `eltiro/license_gate.py:62-73` |
| 单位 | OECD 本币币种码不映射成 `XDC`，没有 `EUR` | `eltiro/units.py:5,13-24` |
| 修订链 | `revision_diff` 按单个 `(source_id, table_key)` 取发布列表，代码一变就断链 | `eltiro/executor.py:195-196,328-331` |
| 匹配 | 关键词匹配分不出流向、伙伴、主题；eu-data-europa、fr-data-gouv 噪声多 | `eltiro/matching.py`、`eval/eltiro/consumers-cloud.yaml` |
| 评分 | 所有未拒绝的候选都算预测，precision 远低于门槛 | `eltiro/eval.py:154-155` |
| refresh | raw 只保护每个来源 URL 的最新快照，旧代次的 raw 被清掉后 refresh 恢复不了 | `rikolto/core/state.py:495-531`、`scripts/eltiro_cloud.py:408-423` |
| 数据 | 第 97 代没有 WTO 画像（原因没查）；IMF 当前版 GDP 缺（scope 看起来已覆盖，原因没查）；e-Stat 没有毎月勤労統計（`00450071` 不在 `stats_codes`；数据库表停在 2016 年，现行数据只在文件区，见 `chrysanthemum-sources.md`） | `sources/intl-wto.yaml`、`intl-imf-weo.yaml`、`jp-estat-api.yaml`、`jp-estat-files.yaml` |

## 3. 完成标准

1. **不外流**：
   - 摘要只写白名单里的维度键，并且整份摘要（json 和 md）不含任何来自观测值的数字。测试用 no_outflow 候选构造，确认旧代码会失败。
   - Comtrade 的值和发布标记移出维度，`year` 移出身份。身份规则升版（`series-identity/3`），会触发重新画像。
   - `eltiro-run` 的产物只在闸门通过时带包；摘要另走一道"不含数值"的检查，检查不过就不上传，运行标记失败。
2. **输出**：
   - 打包支持 reporter、partner、flow、valuation、month；
   - 包里带署名和许可通知文件，内容来自注册表，WTO、IMF 的要求能落到文件里；
   - 闸门一次列出全部违规来源。
3. **单位与运算**：
   - OECD 币种码等于该国本币时映射成 `XDC`，按国家判断；`EUR` 进对照表；
   - `revision_diff` 能跨代码成链：链的身份由需求里声明的序列对应关系决定，不靠单个 `table_key`。
4. **匹配与评分**：
   - 评分：预测集合按执行器实际会绑定的候选算，即全部已确认候选加上实际自动绑定（`auto_bind`）的候选，不论是否在 gold 里；某个指标两者都没有时才回退为排名第一的未拒绝候选；自动绑定反例按全部候选统计（不受预测集合影响），数量仍必须为零；评分报告里的候选身份只写白名单维度；
   - 匹配时跳过 eu-data-europa、fr-data-gouv 的噪声：在消费方配置里另加排除列表，`allowed_sources` 仍与注册表一致；
   - 需求里声明流向、伙伴时，匹配按维度过滤。
5. **数据**：
   - WTO、IMF 当前版 GDP 查清原因并修好，在新一代上有画像；
   - 毎月勤労統計走 `jp-estat-files` 的累积 CSV 入库，先做来源核实（第 7 节 H1，`docs/plans/chrysanthemum-sources.md`）。
6. **refresh**：保留期内的每个代次，恢复所需的 raw 都不被清理删掉；给出 R2 增量估算。
7. **真实验收**：从 `main` 跑 4 个试点需求，每个都要么交包、要么按许可拒绝并说明是哪些来源；任何产物里都没有 no_outflow 的数值。

## 4. 不做

- 不接新的国际来源（那是 AOI）；不接遥感、栅格。
- 不改模型档位和路由；不训练模型。
- 不重新定义许可等级；许可核实只做毎月勤労統計这一项。
- 不追删已经外流的旧产物，它们已于 2026-12-03 删除。

## 5. 拥有的目录

- `src/datumoj/eltiro/`（本版本拥有）；
- `scripts/eltiro_cloud.py`、`.github/workflows/eltiro-run.yml`；
- `src/datumoj/rikolto/parsers/un_comtrade.py`、`crawlers/wto_bulk.py`、`sources/intl-wto.yaml`、`intl-imf-weo.yaml`、`jp-estat-files.yaml`，`crawlers/estat_files.py`、`parsers/estat_tables.py`；
- `eval/eltiro/`；
- 和其他版本交叉的地方：`rikolto/core/state.py` 的 raw 保护（KATABAMI 已发布，本版本改动只加不改，在 `parallel-versions.md` 第 4 节登记）。

## 6. 任务草稿

| 号 | 线 | 内容 | 依赖 | 审查 |
| --- | --- | --- | --- | --- |
| 101 | A | 摘要维度白名单加"摘要不含数值"检查；`eltiro-run` 在检查不过时不上传 | — | human |
| 102 | A | Comtrade 的值、发布标记移出维度，`year` 移出身份；身份规则升到 `series-identity/3`；改锁定旧行为的测试 | 101 | other_family |
| 103 | A | Comtrade 按报告方-伙伴建表，年份不进表名，画像里跨年合成一条序列（102 审查时发现表名仍含年份；2026-12-07 由项目负责人决定另开）。连续抓取不同年份后各年数据都要保留，单年抓取不能覆盖共用表里的其他年份，用测试验证；不改 `write_table` 契约。表名变了会影响确认名单、gold 和绑定：`eval/eltiro/` 现在没有用旧表名的条目（2026-12-07 核对，trade-mirror 的 gold 是占位表名），H2b 的确认名单在 103 之后按新表名建；如果实现时发现有，就按旧→新表名对应表改写、人工复核，对应不上的列出来 | 102 | other_family |
| 104 | A | 103 合表后退役带年份的旧表，画像里不让旧年度候选与合并表并存；发布历史不丢；真实代次上的清理仍在 H2（检查点 PR #236 的 CodeRabbit 评论，2026-12-10 由项目负责人决定另开） | — | other_family |
| 105 | A | 身份迁移脚本：`year` 只在等于观测时间时删；绑定迁移后相同要记为碰撞并保留原记录；gold 碰撞检测把指标算进去（同上） | — | other_family |
| 106 | A | 104 的年度投影改为在合并投影发布并索引之后才撤下，撤下中途失败下次能补完（检查点后续 PR #239 的 CodeRabbit 评论，2026-12-11 核实属实） | — | other_family |
| 107 | A | 身份迁移脚本：gold 条目的 id、`indicator_key`、`series` 按同一条目取，支持不加引号和单引号 id（同上） | — | other_family |
| 108 | A | 解析器升版后，停在 staged 的旧版本快照能恢复或按新版本重解析，不再永久卡住（PR #239 的 CodeRabbit 评论，2026-12-11 核实属实；Comtrade 升版 2941715 触发，对任何解析器升版都成立） | — | other_family |
| 109 | A | 发布后补：按新版本重解析后，撤下旧版本独有、仍指向本快照的文档，撤完才记 published（108 的遗留，#252 评论与验收记录第 5 节第 6 条；2026-12-12 由项目负责人决定做） | — | other_family |
| 110 | A | 发布后补：109 撤下前核对写入方（同 sha256 的另一资源最后写入的不动），撤下后能被同快照的后续解析（升版或版本回退）恢复，104/106 的年度表除外（109 推送前本地 CodeRabbit 两条 Major，2026-12-12 核实属实；109 与 110 一起进 main） | — | other_family |
| 111 | A | 发布后补：来源健康记录给 `http_error` 加按状态码的类别（如 `http_403`），让 `[source-broken]` issue 看得到状态码；用于查 jp-abr 在 Actions 上连续失败（#142）。只改诊断，不修 jp-abr 本身（2026-12-14 由项目负责人决定做） | — | other_family |
| 112 | A | 发布后补：清理不删回滚后保留代次恢复所需的 raw（#131，2026-12-31 核实仍成立并已复现） | — | other_family |
| 113 | A | 发布后补：租约接管后旧持有者在途的删除请求不破坏新代次（#130，2026-12-31 核实仍成立并已复现） | — | other_family |
| 114 | A | 发布后补：run 模式补嵌达到失败上限时写进 `source_health`（#109） | 111 | other_family |
| 115 | A | 发布后补：e-Stat 目录跳过缺 `@id` 的记录，保留其他记录（#132） | — | other_family |
| 116 | A | 发布后补：JMA feed 的 `updated` 为空时按没有截止点处理（#133）。#134 暂缓，等重新启用 cloud-embed 时再定 | — | other_family |
| 201 | B | 打包支持 reporter、partner、flow、valuation、month | 102 | other_family |
| 202 | B | 署名与许可通知文件，从注册表生成 | — | other_family |
| 203 | B | 闸门收集全部违规后一次报出 | — | other_family |
| 301 | C | 单位：按国家把本币码映射成 `XDC`；加 `EUR` | — | other_family |
| 302 | C | `revision_diff` 跨代码成链 | — | other_family |
| 303 | C | 地区码体系：Comtrade（`842` 等与 ISO 不同的码）和 e-Stat（`00000`→日本）各自声明体系，执行器不再丢弃整条序列（901 发现 B1，2026-12-09 由项目负责人决定另开） | — | other_family |
| 304 | C | `mirror_diff` 按报告方-伙伴互换对齐，伙伴码按来源声明的体系换算，换不了记缺口（901 发现 B2） | 303 | other_family |
| 401 | D | 评分口径：确认加实际自动绑定的候选算预测，两者都没有的指标回退第一名；报告只写白名单维度 | 102 | other_family |
| 402 | D | 匹配按需求声明的流向、伙伴过滤；消费方配置加排除列表跳过噪声源 | 102 | other_family |
| 403 | D | 确认名单允许 `indicator_code: null`，只匹配没有指标代码的序列（901 发现 B3；#004 毎月勤労統計没有代码） | — | other_family |
| 404 | D | 匹配评分：原文单位与需求相同的美元候选不被本币映射（`XDC`）扣分（同上） | — | other_family |
| 405 | D | 增量重匹配与全量匹配用相同的候选资格规则（排除来源、维度冲突）（同上） | — | other_family |
| 501 | E | 查 WTO 第 97 代没有画像的原因并修 | — | other_family |
| 502 | E | 查 IMF 当前版 GDP 缺失的原因并修 | — | other_family |
| 503 | E | `jp-estat-files` 加长表 layout，流式筛选（两份全文各约 400 万单元格，超过表格读取的 100 万上限），接毎月勤労統計现行与従来累积 CSV | H1 | other_family |
| 601 | F | refresh：保留代次所需 raw 不被清理；R2 增量估算 | — | other_family |
| 602 | F | 云端离线测试 `seed()` 偶发少三分之一待嵌入（201、302 各白耗一次尝试）：复现、定根因，只改测试让结果确定；根因在产品代码时只报告（2026-12-07 由项目负责人决定另开） | — | other_family |
| 901 | 集成 | 离线检查点：全量测试，4 个需求离线回放全部有结论，摘要检查覆盖 | 全部（含 103、503） | human |
| 902 | 集成 | 真实验收：从 `main` 跑 4 个需求（含 #003），核对摘要不含观测值、任何产物不含 no_outflow 来源的数值（闸门通过的包里允许有可外流来源的数值） | 901、303、304、403、H2、H2b | human |

101 优先，修好之前不对 #003 跑 `eltiro-run`。不同线的任务可以并行；同一线按依赖顺序。

## 7. 人工步骤

| 步骤 | 内容 | 谁 |
| --- | --- | --- |
| H1 | 毎月勤労統計来源核实，见 `docs/plans/chrysanthemum-sources.md`（2026-12-06 已确认，503 已放行） | 认领人起草，项目负责人确认 |
| H2 | 离线验收通过后合进 `main`，按需要授权一次 `cloud-run`（产生新画像）和 `eltiro-run` | 项目负责人 |
| H2b | #003、#004 现在没有确认名单，确认后运行和闸门不会执行。新画像出来后核实候选、建确认名单（#004 要等 403），PR 合进 `main` 后才做 902 | 认领人起草，项目负责人确认 |
| H3 | 902 验收，抽查产物 | 认领人 |

## 8. 风险

| 风险 | 应对 |
|---|---|
| 身份规则升版让已有确认名单和 gold 失效 | 102 里写迁移：生成旧身份到新身份的对应表，`eval/eltiro/` 下的确认名单、gold 和绑定文件都按这张表改写，人工复核后才合并；对应不上的条目列出来，不静默丢弃 |
| 摘要检查误判正常的年份、代码为数值 | 白名单维度的取值按类型判断（年份、ISO 码、分类码），检查只针对观测值和来自值字段的数字 |
| refresh 保护更多 raw，R2 用量上升 | 601 先给估算。保留期内的代次一律保护，不留下"保留着却恢复不了"的代次；估算会越过 KATABAMI 的报告线时，由项目负责人决定缩短旧代次保留期或扩容，定下来之前 601 不合并 |
| WTO、IMF 的原因是来源侧变化 | 501、502 先出排查结论；来源侧问题提 issue，不在本版硬修 |
