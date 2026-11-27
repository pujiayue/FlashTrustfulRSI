# TrustRSI 团队协作

开发顺序为 **本地功能分支 → 阶段性调试 → GitHub 功能分支与 PR → 147 同步通过审查的 main**。GitHub 便于逐次审查改动、讨论接口和归档测试结果。147 继续保存原生运行环境、开发数据和完整证据。[私有团队仓库](https://github.com/pujiayue/TrustRSI)

GitHub 的 `main` 是协作主线，147 的同名分支用于复验。

PJY 原生基准和组合的当前验收状态、完整证据路径、仍在复跑的配方见 [PJY 组合验收](team/PJY_COMBINATION_ACCEPTANCE.md)。冻结原始轨迹保存在 147。

## 仓库与远端

| 位置 | 目录或远端 | 用途 |
| --- | --- | --- |
| 本地开发机 | `team-147` | 获取 147 的当前集成基线 |
| 本地开发机和 147 | `github` | 私有团队仓库，阶段性验收后推送与审查 |
| 147 主工作树 | `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/TrustRSI` | 团队集成与离线回归 |
| 147 中央仓库 | `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/TrustRSI.git` | 147 现有 `origin` |
| 147 个人工作树 | `shared/worktrees/pjy`、`shared/worktrees/qky`、`shared/worktrees/wzh` | 各自的源码、虚拟环境和开发产物 |

GitHub 权限按成员个人账号授予。负责人收到 qky、syc、wzh、syf 的 GitHub 用户名后，在团队仓库的 **Settings → Collaborators** 中邀请。成员用自己的凭据操作。147 上使用独立工作树和虚拟环境；同一 Unix 账号下的目录区分属于开发隔离。

## 1. 本地开始一项任务

在自己的检出中运行。远端已存在时只需核对地址。第一次检出也可使用 `git clone -o team-147 gaoling_147_vpn:/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/TrustRSI.git`，然后进入新目录添加 `github`。

```bash
git status --short --branch
git remote add team-147 gaoling_147_vpn:/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/TrustRSI.git
git remote add github https://github.com/pujiayue/TrustRSI.git
git fetch team-147 main
git switch -c feat/qky-e02-metric team-147/main
```

新成员也可以从自己的 147 工作树用 `git fetch origin` 和 `git switch -c feat/qky-e02-metric origin/main` 起步。GitHub 的 `main` 初始化后，成员可以从 `github/main` 开新分支。分支名用 `feat/<成员>-<论文或组件>`。每个 PR 聚焦一个论文组件或一组紧密相关的改动。

各成员按已登记的 Paper ID 认领任务。普通插件从独立包注册，公共 Core、API、Adapter、Session、证据格式、分类及上游锁由 pjy 审查。[逐项分工](team/OWNERSHIP.md) · [组件开发指南](extensions/ADDING_A_COMPONENT.md)

## 2. 阶段性调试与 PR 证据

使用自己的 Python 3.12 环境，按 README 安装项目和固定的 FlashRSI 子模块。在本地先跑纯离线检查；依赖原生环境的组件再用本人 147 工作树核验。

```bash
python -m trustrsi catalog
python -m trustrsi check \
  --plugins native-paired-utility \
  --capabilities examples/trust/qa-context.json
python -m unittest discover -s tests -v
python scripts/validate_research.py
git diff --check
```

独立插件另跑 `python -m trustrsi plugin validate <插件目录>`。PR 写清检查命令、上游提交、通过与跳过项目、数据分片、对照、指标分母和证据路径。环境缺失写明 `blocked` 或 `not_run`。已有离线验收和历史轨迹可作为参考。[147 双版本验收](architecture/04_FINAL_FRAMEWORK_ACCEPTANCE.md)

开发结果和轨迹留在个人工作树的 `runs/` 或 147 项目证据目录。提交配置、测试、论文卡及经过脱敏的小型回执。凭据、私有数据、完整轨迹和本地环境留在原位置。真实模型调试另行授权，使用官方 DeepSeek `deepseek-flash`。

## 3. 调试通过后推功能分支

```bash
git fetch github main
git merge github/main
# 主分支有新改动时，在此重新运行受影响的测试
git push -u github HEAD
gh pr create --repo pujiayue/TrustRSI --base main
```

PR 使用普通合并保留提交关系，便于 147 快进同步。采用 squash 或 rebase 合并时，147 应从核对过的 GitHub `main` 同步，个人功能分支留在各自工作树。pjy 负责核查公共接口改动。reviewer 先看证据及运行状态，再决定是否合入。

## 4. 合入后同步 147

首推完成后，GitHub PR 合入作为团队主分支变动入口。pjy 在 147 维护工作树核对干净状态与祖先关系，再推进内部中央仓库。GitHub 私有仓库的读取使用授权的个人凭据；若服务器没有该权限，可在本地取得已验收提交并以 Git bundle 导入维护工作树。

```bash
ssh gaoling_147_vpn
cd /new_disk1/jiayue_pu/TrustRSI_team_dev/shared/TrustRSI
git status --short --branch
git fetch origin main
git fetch github main
git merge-base --is-ancestor origin/main github/main
git merge --ff-only github/main
source .venv/bin/activate
export PYTHONPATH="$PWD/src:$PWD/vendor/FlashRSI${PYTHONPATH:+:$PYTHONPATH}"
python -m unittest discover -s tests -v
git push origin main
```

若祖先检查失败或工作区有变动，先对照两端记录，由维护者处理分歧。随后成员在各自工作树从 147 的 `origin/main` 更新自己的功能分支。个人环境、其他成员工作树、冻结数据和原始结果继续保留。[147 目录与环境](SERVER_147.md)

## 2026-11-26：可直接运行的在线开发入口

先执行 `trustrsi run --config examples/quickstart/opro.json --check-only`；实际运行用自己的私有 `DEEPSEEK_API_KEY`、独立输出目录、唯一 `dev-dsflash-compose-...` 作业编号和本机镜像digest。支持JSON/YAML、严格`--set`、模型、算法、Harness和指标参数。不要把`compatibility`查询当作模型测试。

参考 [README](../README.md) 的完整安装与运行命令；147镜像、15项证据和未覆盖内容见 [PJY在线验收](team/PJY_ONLINE_ACCEPTANCE.md)。每位同学只修改自己的分支和任务模块，本地离线通过后再到147独立目录小跑；正式实验另行安排。不要覆盖别人目录，也不要把密钥放入提交。

最新PJY交付与运行退出码约定见 [开发收尾验收](team/PJY_RELEASE_ACCEPTANCE.md)。源码更新后先跑 `--check-only`；0为成功，2为不适配或无效配置，3为所选指标或原生任务结果不完整。不要在批量脚本里忽略退出码。
