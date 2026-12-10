# HANDOFF-DATUMOJ 完成说明

## 改动
- `CLAUDE.md`：orch 小节换成"代码任务交给交付机器人"；删掉 orch 的"不要做"条目；两处"调度器"措辞改掉。
- `docs/PLANNING.md`：任务格式指向 orch-gate 的 task-format.md；校验、同步、查看、议题等 orch 操作换成交给交付机器人。
- `docs/SETUP.md`：初始化里注册调度器、建骨架、验证、方向红线几步删掉。
- `docs/PLAN.md`：报告格式、任务同步、审查结果三处现行操作说明改为交付机器人（含 `bin/orch approve/reject`）。
- `docs/templates/task.md`：验收命令示例改为绝对路径占位。
- `AGENTS.md`、`README.md`、`docs/references/README.md`：相应措辞。
- `.gitignore`：只改了 `.orch/` 上方的注释。

## 删除
- `bin/orch.example`。未跟踪的 `bin/orch` 不在本分支，没有动。

## 保留的引用和理由
- `.gitignore` 的 `.orch/`、`/bin/orch`：目录要继续忽略；本机仍可能有未跟踪的 `bin/orch`。`.dockerignore`、`docs/deploy/nas.md`、`tests/test_deploy_nas.py` 里的 `.orch` 是部署排除项。
- `.gitignore` 评测输出注释、`Makefile`、`tests/integration/test_law_e2e.py`：代码或配置注释，不在本次范围。
- `docs/templates/task.md` 的 `.orch/**`：把本地状态目录列为禁改，仍然适用。
- `docs/PLAN.md` 第 3 行、119、232、7.3 节、275、363 行，`docs/TASKS.md`：0.1 IVY 时期的计划记录。
- `docs/plans/*`、`docs/tasks/*`、`docs/acceptance/*`、`results/*`、`docs/deploy/runners.md`、`docs/security/audit-2026-10-23.md`：历史计划、任务、验收和审计记录。
- `plan/index.html`、`plan/milestones.json`、`task/tasks.json`：发布页和数据文件，不在 scope 内。其中 `milestones.json` 的说明仍写"调度器派出的任务 agent"。

## 注意
- `CLAUDE.md` 和 `docs/PLANNING.md` 指向本机路径下的 task-format.md（任务要求），别的机器上不可用。
