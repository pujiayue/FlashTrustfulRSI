# 147三人共同开发入口

当前 vNext 论文分工和四位成员的开工任务见 [团队所有权](team/OWNERSHIP.md)。本页服务器路径沿用现有工作树安排。

统一根目录：`/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/shared`。

| 用途 | 目录/分支 |
|---|---|
| 中央Git仓库（origin，不直接编辑） | FlashTrustfulRSI.git |
| 主分支维护工作树 | FlashTrustfulRSI，main |
| pjy个人工作树 | worktrees/pjy，dev/pjy |
| qky个人工作树 | worktrees/qky，dev/qky |
| wzh个人工作树 | worktrees/wzh，dev/wzh |
| 每人环境 | 各工作树/.venv |
| FlashRSI基座 | 各工作树/vendor/FlashRSI，Git submodule固定8567c65 |
| 文献可筛选页面 | 各工作树/docs/literature-integration.html |

项目根是本工具库；`vendor/FlashRSI`保存真实上游代码，`src/flashtrustfulrsi`是我们新增的可信扩展。无需把每个上游Benchmark/Harness重写一次。基座升级由pjy单独提交gitlink变更并验收，不在个人开发中随手pull最新main。

## 登录与开工

三人目前按用户授权使用同一服务器账号；工作树和分支避免通常的互相覆盖，并不构成Unix用户级权限隔离。各自只编辑自己的工作树，不对别人的目录运行reset/clean、环境安装或实验。

```bash
ssh gaoling_147_vpn
cd /new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/shared/worktrees/qky
# wzh换为worktrees/wzh；pjy换为worktrees/pjy
source .venv/bin/activate
git status --short --branch
flashtrustfulrsi catalog
flashtrustfulrsi check --plugins evopath-checkpoint \
  --capabilities examples/trust/minimal-capabilities.json
```

每人默认分支dev/姓名。环境中本库与本工作树的FlashRSI分别editable安装；Python基础依赖只读复用owner既有基础层，个人安装只写自己的.venv。公共底层若需升级，先由pjy审查，不能改owner已有环境。模型凭据不放Git，不写手册，不复制到三人目录。本次验收不调用API；后续调试仍限官方DeepSeek/deepseek-flash，正式实验需另行启动。

## 同步、提交与合并

```bash
# 在自己的工作树；先确认git status无未处理改动
git fetch origin
git merge origin/main
# 开发、运行相关测试后
git add 指定改动文件
git commit -m "Add the selected trust component"
git push origin HEAD
```

origin是147本地中央仓库，因此push只在项目内共享，不发布GitHub。不要push --force；不要直接在别人的dev分支开发。需要并行子任务时，从自己的分支再创建feature分支。

pjy审查对应分支的代码、测试、文献卡和真实轨迹后，在维护工作树合并：

```bash
cd /new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/shared/FlashTrustfulRSI
git fetch origin
git merge --no-ff origin/dev/qky  # 仅在验收该分支后执行
git push origin main
```

本次只建立基线，没有自动合并两名实习生旧工作。旧owner/qky/wzh目录及未提交改动都保留；需要迁移旧提交时先diff/cherry-pick审核，不能覆盖新目录。

## 分工与扩展规则（2026-11-15更新）

以[五属性与分工](TRUST_TAXONOMY.md)为准，替代旧的13篇逐项初分工：qky主T2，wzh主T4，pjy主T1/T3/T5和公共框架。E02/E03/E05后续由qky接管，E09/E10攻击主线由pjy统筹；历史作者/已完成证据不改写。旧代码迁移需正常提交与审查，不直接覆盖工作树。

新增文献放`research/trustworthiness/T*/`一篇一JSONL，填全46列并写原事实与本库改造边界。运行`python scripts/validate_research.py`。新代码仍按metrics/protocols/attacks等身份分包，不按T目录复制软件。公共接口由pjy维护，外部组件优先entry point，无须改中央分发。

本轮只更新main维护工作树和中央origin/main；个人分支在各自工作树中`git fetch origin`后正常`git merge origin/main`，不自动改三人的未提交工作或环境。完整目录见[SERVER_147.md](SERVER_147.md)。

## 数据、日志与产物

个人开发数据与结果写各工作树/runs或个人外部目录；runs、环境和密钥不提交Git。提交的是配置、数据版本/任务ID、评分代码、脱敏小型验收摘要及完整证据的路径/hash。既有冻结运行和原始轨迹继续留在owner原目录，不移动或重写。

## 基线检查

```bash
python -m unittest discover -s tests -p test_plugin_registry.py
python -c 'from flashtrustfulrsi.integrations.flashrsi import native_inventory; print({k: len(v) for k,v in native_inventory().items()})'
git -C vendor/FlashRSI rev-parse HEAD
```

期望上游commit为8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f，注册表13/30/7。声明前检不是运行验收；SEABench官方标注仍为外部阻塞。
