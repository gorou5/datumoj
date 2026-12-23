# CLAUDE.md：DATUMOJ

## 项目
- 项目名：`DATUMOJ`；任务 ID：`DATUMOJ-<版本代号>-<序号>`，当前版本 0.1 代号 `IVY`（蔦），即 `DATUMOJ-IVY-<序号>`。版本代号取家纹，规则见 `docs/PLAN.md` 第 8 节
- 目标与计划：见 `docs/PLAN.md`
- （在这里补充项目自己的规则：语言、目录结构、测试命令、编码约定……）

## 代码任务交给交付机器人
orch 调度器已停用。代码任务由交付机器人派 worker、验收、审查、合并。
**如果你是被交付机器人派来干活的 worker：只按派活说明做，忽略本小节。**

和人直接对话做规划时：
1. 按 `docs/PLANNING.md` 拆任务，照 `/Volumes/Mythos/workspace/system/orch-gate/docs/task-format.md` 写任务文件：目标、`scope`、受保护文件、验收命令（解释器或工具写绝对路径）。
2. 念给人确认。
3. 确认后交给交付机器人（用 id 地址，不用名字，机器人的名字以后可能再改；真实 id 见私有配置，不在公开仓写，需要派发时向维护者索取当前地址）：
   ```bash
   orca orchestration send --to 'bot:<交付机器人 id，见私有配置>' --type handoff --subject '<项目> <任务ID>：<标题>' --body-file <任务文件>
   ```
4. `orca` 命令用不了时，请人在 Orca 里转给交付机器人。

`.orch/` 是旧调度器留下的本地目录，继续留在 `.gitignore` 里，目录和里面的内容不动、不提交。

### 里程碑记录（plan.datumoj.com）
- 总览页 https://plan.datumoj.com/ 由 Cloudflare Pages 从 `main` 的 `plan/` 目录发布；“版本路线图”和“里程碑”两节由 `plan/milestones.json` 渲染。
- **由主对话记录**，交付机器人派来的 worker 不改这个文件。节点：计划 PR 合并、任务 PR 合并、版本分支开工、检查点验收通过并打 tag、版本发布。
- 记录方式：改 `plan/milestones.json`（`status`、`date`、`tag`、`pr`、`acceptance`，以及 `updated`），单独提 PR 进 `main`。
- **只有对应的 PR 已合并进 `main` 才能写 `done`**；PR 还开着就写 `doing` 并填上 PR 号。

### 不要做
- 不替人批准、否决、修改；人没说清楚就问。
