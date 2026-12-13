# PATHS-DATUMOJ 完成说明

## 变更文件清单
- CLAUDE.md：1 处（orch-gate → system/orch-gate）
- docs/PLANNING.md：1 处（orch-gate → system/orch-gate）

## 验收结果
- 旧路径 git grep（CLAUDE.md、docs/PLANNING.md）：通过
- test -s results/PATHS-DATUMOJ/summary.md：通过

## 没核对的风险
- 只处理了 /Volumes/Mythos/workspace/ 开头的绝对路径；`~`、相对路径等写法没查。
- 只改本仓库受 git 管理的这两个文件；仓库外的副本、记忆文件和其他分支没动。
