# 147实际目录、环境与文件用途

最新全组合开发与DTap证据目录见 [PJY组合验收](team/PJY_COMBINATION_ACCEPTANCE.md)；主线与个人工作树不变。

> 2026-11-26 PJY开发收尾：[版本、实测命令和证据目录](team/PJY_RELEASE_ACCEPTANCE.md)。成员仍在自己的工作树开发，共享main仅供维护快进更新。

本轮已实际登录`gaoling_147_vpn`，账号`jiayue_pu`，主机`ruc-PowerEdge-R740`。以下为已有团队目录，不另起一套仓库。

```text
/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/
├── TrustRSI.git/          中央bare仓库；origin；不在这里编辑文件
├── TrustRSI/              main维护工作树；最新文档与文献放这里
├── FlashRSI-upstream.git/         官方上游本地镜像；解决网络问题；非我们的代码
└── worktrees/
    ├── pjy/                      dev/pjy，.venv，pjy个人开发
    ├── qky/                      dev/qky，.venv，qky个人开发
    └── wzh/                      dev/wzh，.venv，wzh个人开发
```

## 新增执行环境

### τ² Retail 与 τ³ Banking

依赖单独安装在 `shared/pjy-matrix.wWJfRm/tau2-deps-v3/`。使用原生 τ 1.0.1，源码固定至 `fc0055dc4e0a316c3f83133267fbd6faaa770992`。147 本轮可复现的完整运行包为同一根目录下的 `repo-v62/`。原生 FlashRSI 代码仍由团队 checkout 提供，审计代码和已发布的开发切分分开。

从个人工作树准备或检查配方，以下命令不调用模型：

```bash
s=/new_disk1/jiayue_pu/TrustRSI_team_dev/shared
r="$s/pjy-matrix.wWJfRm"
py="$s/pjy-release-closure.ideIkv/math-env/bin/python"
export PYTHONPATH="$PWD/src:$s/TrustRSI/vendor/FlashRSI:$r/test-deps:$r/tau2-deps-v3"
export LITELLM_LOCAL_MODEL_COST_MAP=True DO_NOT_TRACK=True
out=$(mktemp -d "$s/trustrsi-retail.XXXXXX")
"$py" scripts/pjy_freeze_tau2_retail.py \
  --assets "$r/tau2-retail-assets-v1" --output "$out/retail" \
  --base examples/quickstart/opro.json
"$py" -m trustrsi compose plan --config "$out/retail/recipe.json" --root "$out"
```

Banking 将上述准备脚本替换为 `scripts/pjy_freeze_tau3_banking.py`，资产为 `$r/tau3-banking-dev-assets`。选择低成本原生 `grep_only` 检索，裁判与模拟用户仍使用官方模型。运行入口要求新作业目录，并分别生成代理、用户模拟和独立裁判账本。公开归档只传输出与回执哈希。验收快照及终态见 [PJY 组合验收](team/PJY_COMBINATION_ACCEPTANCE.md)。

### 历史验收批次

本轮快照为 `shared/pjy-matrix.wWJfRm/report-v54/`。SpreadsheetBench2 固定角色的原生配方在 `spreadsheet-dev-runtime-v1/`，UNO 镜像在 `spreadsheet-image-v1/`，额外 Python 依赖在独立的 `spreadsheet-deps-v1/`。工作簿与真实 Harness 轨迹保存在各作业目录。GUARD 接入与 tau² retail 数据核验见 [PJY 组合验收](team/PJY_COMBINATION_ACCEPTANCE.md)。

最新验收见 `shared/pjy-matrix.wWJfRm/report-v51/`。BFCL Claude MCP 修复在 `bfcl-native-claude-mcp-v1/`，扩展在 `bfcl-native-claude-mcp-expansion-v2/`。LiveMathBench 的输出窗口复跑在 `livemath-native-wide-harness-retry-v1/`。TravelPlanner 数据和数据库在 `travelplanner-dev-v2/`，线上回执在 `travelplanner-native-pilots-v1/` 与 `travelplanner-native-expansion-v1/`。SpreadsheetBench2 冻结输入在 `spreadsheet-dev-v1/`，原生离线评分在 `spreadsheet-native-probe-v1/`。以上各批次位于同一证据根目录下。

147 原始证据根目录为 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm`。LiveMathBench 冻结配置在 `livemath-dev-v1/`，首批与修复批次为 `livemath-native-six-v1/`、`livemath-claude-read-notice-v1/`。BFCL 配置在 `bfcl-dev-v1/`，首批与交接配方运行在 `bfcl-native-four-v1/`、`bfcl-native-handoff-v1/`，原生镜像摘要在 `bfcl-image-v1/image-id.txt`。七格复算在 `replay-new-native-v3/`。组合证据与文件哈希在 `report-v47/`。

## WorkBench 开发验收

147 项目范围内的新数据和运行目录在 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/`。其中 `workbench-simulator-env/` 是独立的 NumPy 1.26.4 / pandas 2.2.3 环境，`workbench-dev-data-v1/recipe-pinned.json` 是冻结配置，`workbench-native-four-v1/` 包含首批作业，`workbench-regrade-v1/` 保存零 API 复算。`report-v44/` 提供覆盖、得分和逐组件指标。活动 WorkBench 批次使用各自固定的 `repo-v41/` 或 `repo-v42/`，团队开发可在 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/worktrees/pjy-combination-coverage` 查看实现。

## 最新仓库内部

```text
TrustRSI/
├── README.md                     最新入口/安装/状态
├── vendor/FlashRSI/               固定上游Git submodule；不重复开发13/30/7
├── src/trustrsi/           可信扩展代码；模块职责见ARCHITECTURE.md
├── configs/                      固定版本、能力和实验配置；不存凭据
├── examples/                     接入示例；示例不等同全组合可用
├── scripts/validate_research.py   逐篇JSONL/索引/hash的零模型调用核验
├── tests/                        契约、兼容与回归测试
├── docs/
│   ├── PROJECT_PLAN.md           最新计划书（实施状态单列）
│   ├── TRUST_TAXONOMY.md         五类/旧编号映射/团队分工
│   ├── ARCHITECTURE.md           原生与新增类的关系/真实限制
│   ├── SERVER_147.md             本文件
│   ├── TEAM_DEVELOPMENT.md       三人开工、同步、合并与权限边界
│   ├── ADDING_A_COMPONENT.md     最小插件开发和验收
│   ├── literature-latest.html    本次34篇可筛选人读版
│   ├── literature/              旧20篇/29字段档案；保留历史口径
│   ├── planning/                用户原始新版方案来源
│   └── evidence/                脱敏验收记录；正式实验原始数据不塞Git
├── research/trustworthiness/     本次新增的主文献目录
│   ├── README.md / manifest.json / index.jsonl
│   ├── paper-review.schema.json / feishu-columns.json
│   ├── T1_evolution_reliability/             6篇，每篇一文件
│   ├── T2_alignment_behavior_fairness/       8篇
│   ├── T3_security_robustness_recovery/       7篇
│   ├── T4_privacy_contextual_integrity/      3篇
│   └── T5_transparency_governance/          10篇
└── runs/                         各自开发产物，Git忽略；不相互覆盖
```

`/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/../owner`是历史负责人环境和证据目录。此前基础依赖由各工作树`.venv`的只读路径复用owner既有依赖层；个人源码仍指向各工作树。禁止在owner基础层安装/卸载包影响他人。旧owner/qky/wzh目录及原始冻结运行不迁移、不清理。

## 共享代码与离线检查

Phase 0–1 的正式开发位置是共享 `main` 工作树，中央仓库 `TrustRSI.git` 提供团队同步。原生适配层位于 `src/trustrsi/integrations/flashrsi/`。默认上游仍来自 `vendor/FlashRSI` 的固定签出。现有真实 T1 开发证据和验证用的较新上游继续沿用原路径。

```bash
ssh gaoling_147_vpn
cd /new_disk1/jiayue_pu/TrustRSI_team_dev/shared/TrustRSI
source .venv/bin/activate
git status --short --branch
export PYTHONPATH="$PWD/src:$PWD/vendor/FlashRSI${PYTHONPATH:+:$PYTHONPATH}"
python scripts/check_flashrsi_baseline.py
python scripts/validate_research.py
trustrsi catalog
python -m unittest discover -s tests -p 'test_taxonomy.py'
```

## 三人同步（只在自己的工作树）

```bash
cd /new_disk1/jiayue_pu/TrustRSI_team_dev/shared/worktrees/qky   # wzh/pjy替换姓名
source .venv/bin/activate
git status --short --branch
# 有自己的未提交改动先正常commit；不要reset/clean或替别人stash
git fetch origin
git merge origin/main
python scripts/validate_research.py
```

共享维护分支的更新由各成员在自己的工作树中同步。个人工作树继续使用各自原有的 `.venv`。后续真实调试使用官方 DeepSeek `deepseek-flash`，凭据由个人运行环境提供。此次架构验收使用离线测试与已有证据回放，详细结果见[重构验收](FLASHRSI_ADAPTER_PHASE01.md)。

同一Unix账号下，worktree是开发隔离而非安全隔离；不要声称具备用户级访问控制。中央bare仓库是147项目共享origin，不代表本次已经发布GitHub。


### 2026-11-26 全组合扩展

- 代码工作树：`/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/worktrees/pjy-combination-coverage`，分支`feat/pjy-combination-coverage`。
- 真实运行根目录：`/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm`。
- `repo-v*`是各批不可变源码副本，**不得为修复新问题直接改写仍在运行的旧副本**。
- 当前封存报告：`report-v21/coverage.html`、`coverage.json`、`scores.csv`；后续报告使用新编号。
- `livecode-source-dev-v2`：作者训练侧补dev的三个固定任务与评分器；`livecode-source-dev-native-2h`四格通过。
- `dtap-miniagent-13/ace`与`dtap-miniagent-remaining12`合计13方法、78场景执行；原作者Judge独立判分。
- `context-*-remaining-v2`为修正Arbor开发提示后的新队列；旧失败与STOP标记保留。
- MuSiQue、AIME和其他插件仍按实际回执区分运行中/通过/失败。共享main及其他成员工作树不受此批次改动影响。


2026-11-26组合扩展追加：`shared/pjy-matrix.wWJfRm/report-v24/`为262格完成时的封存快照，`replay-v25/`为16格零API复算证据。开发位置仍为`shared/worktrees/pjy-combination-coverage`，不是共享main。新队列分别为`searchqa-native-remaining`、`livecode-source-dev-remaining`、`omni-ace-dev-rest`、`musique-modular-schema-v2`和`finance-explicit-input-v3`，请先核对终态及pending回执，再决定是否补跑。不要重启整批已经运行的作业。


### 最新开发入口与正在验证的环境

本轮最新代码在 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/worktrees/pjy-combination-coverage`，GitHub分支为`feat/pjy-combination-coverage`，共享main不是本轮代码位置。

- `shared/pjy-matrix.wWJfRm/report-v32/`：307格时的中途覆盖报告，修正了旧工具错误与不完整DTap配对。
- `shared/pjy-matrix.wWJfRm/dtap-shell-seven-harnesses-v3/`：Claude Code及其他终端Harness的独立CRM开发回执；48步配方。
- `shared/pjy-matrix.wWJfRm/alfworld-native-six-cells-v2/`：原生ALFWorld首批6格；原v1是零模型调用的预检失败。
- `shared/pjy-matrix.wWJfRm/alfworld-native-source-v1-recipe.json`：固定源题、选版题、留出游戏、全部文件SHA和ALF独立Python环境入口。
- `shared/pjy-matrix.wWJfRm/prepared-v3-*`：其余已准备任务的逐格扩展；新Codex镜像带完整终端依赖。

以上相对`shared`的条目都位于`/new_disk1/jiayue_pu/TrustRSI_team_dev/`之下。旧报告按历史快照保留；最终状态请读取每格status与provider回执。


最新验收快照`shared/pjy-matrix.wWJfRm/report-v34/`：314格源任务完成，DTap25格单列。`replay-alfworld-v34/`六格完整复算，模型调用0。`alfworld-native-remaining-v3/`和`dtap-remaining-source-methods-v4/`是后续有限队列；`modular-json-suffix-dev-v1/`是保留原始JSON决定的显式格式适配复验。各目录下的STOP仅阻止后续提交，已在途请求先核对回执。
