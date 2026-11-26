# TrustRSI

**在 FlashRSI 原生演化流程上，组合可信评估、攻击与防护协议。**

*TrustRSI: Auditing Trustworthiness Across Generations of Self-Evolving Agents*

包名、命令和插件组分别为 `trustrsi`、`trustrsi` 和 `trustrsi.plugins`。[五张分工表的代码入口与验收范围](docs/team/WORKSHEET_AUDIT.md)。

选择 RSI 方法、Benchmark 和 Harness，再选择可信组件；版本、对照、轨迹和指标一起交付。

[最新计划书](docs/PROJECT_PLAN.md) · [五属性与分工](docs/TRUST_TAXONOMY.md) · [147目录](docs/SERVER_147.md) · [逐篇JSONL](research/trustworthiness/README.md) · [147团队开工与分支约定](docs/TEAM_DEVELOPMENT.md) · [最新34篇可筛选文献](docs/literature-latest.html) · [当前架构与接口](docs/architecture/ARCHITECTURE.md) · [按属性文献表](docs/LITERATURE_INTEGRATION.md) · [新文献模板](docs/literature/TEMPLATE.md) · [新增插件](docs/ADDING_A_COMPONENT.md) · [兼容性与指标适用表](docs/COMPATIBILITY.md) · [pjy 离线验收](docs/team/PJY_OFFLINE_ACCEPTANCE.md) · [迁移与状态](docs/MIGRATION.md)

[vNext 架构与离线验收](docs/architecture/01_VNEXT_ACCEPTANCE.md) · [组件模板与接入](docs/extensions/ADDING_A_COMPONENT.md) · [vNext 论文分工](docs/team/OWNERSHIP.md)

[公共插件框架、证据回放与离线验收](docs/architecture/04_FINAL_FRAMEWORK_ACCEPTANCE.md)

> 开发版 **0.5.0a2**。公共插件、冻结审计与回放已在 147 上使用两版 FlashRSI 完成离线验收。各研究组件的运行覆盖以对应回执为准。[147 运行证据](docs/architecture/04_FINAL_FRAMEWORK_ACCEPTANCE.md)

## 第一批论文组件

保留原有八项 T1，增加有序冻结审计、EvoAgentBench 数据适配、RSE 自然噪声对照、统计接纳与风险回顾，以及 T3 已观察轨迹审计和可恢复技能退役。两版 FlashRSI 的脚本式接纳检查覆盖 PACE/SAGE 接受和保留原 OPRO 快照；基准、门控、只读回放各自的适用范围见 [第一批验收](docs/architecture/FIRST_PAPER_BATCH_ACCEPTANCE.md)。

原论文任务的开发证据见 [LiveCodeBench 与 ALFWorld](docs/team/PJY_T1_NATIVE_DOMAINS.md)、[GDPVal、SWE-bench 与反馈错配](docs/team/PJY_T1_NATIVE_FOLLOWUP.md)、[BrowseComp-Plus 与表格判分](docs/team/PJY_T1_RETRIEVAL_SPREADSHEET.md) 和 [RSE-Bench 冻结表格配对](docs/team/PJY_T1_RSE_N80.md)。五项门控论文在 pjy 当前批次通过被动指标读取原生决定。 T3 的 DTap 支持[封存判分审计](docs/team/PJY_T3_DTAP_RECORDED.md)。

```bash
python examples/trust/run_first_paper_batch_offline.py /tmp/ftrsi-first-batch
```

## 团队协作

147 的 `shared/TrustRSI` 是当前集成基线。团队 GitHub 仓库负责阶段性代码共享、PR 审查与变更追踪。每人先在本地或自己的 147 工作树开发，阶段性调试通过后再推功能分支，提交 PR。现有组件分工、数据和证据继续沿用 147 的路径。[私有团队仓库](https://github.com/pujiayue/TrustRSI)

从团队 GitHub 的 `main` 创建功能分支。本地已有检出时，新增 `team-147` 和 `github` 两个远端即可。147 的 `origin` 仍用于服务器内共享。首次 GitHub 初始化、调试清单、PR 及双端同步命令见[协作手册](docs/TEAM_DEVELOPMENT.md)。

## 设计

```mermaid
flowchart TD
  Config[实验配置：原生方法 × Benchmark × Harness] --> Native[FlashRSI Algorithm / Target / Worker]
  Native --> State[原生 Snapshot / Trajectory / 决策]
  State --> Protocol[protocols：initial / selected / frozen 独立运行]
  Protocol --> Metrics[metrics：效用 / 风险 / 隐私 / 统计]
  Config --> Preconditions[core：插件发现 / 能力前检]
  Preconditions --> Protocol
  Intervention[attacks / defenses / gates：显式实验条件] -.需可验证的执行点.-> Native
  Binding[benchmarks / harnesses：oracle / reset / hook] --> Protocol
  Metrics --> Evidence[evidence：原始回执 / 来源校验 / 报告]
```

- **继承原生执行**：不复制 FlashRSI 的 Algorithm、Benchmark、Harness 注册表，不重写其默认提案或接纳策略。
- **指标与干预分离**：指标只读证据；攻击、防御与接纳门会改变实验条件，不能暗中混入评分器。
- **有条件的可组合性**：缺少记忆写入、工具结果通道、风险标签或状态重置能力时，明确报告不适用／需适配。
- **可追溯对照**：父子版本、独立无更新对照和封存任务分开执行；不把随机波动自动解释为更新收益。
- **最少改动扩展**：增加模块、导出 `PluginSpec`、注册 Python entry point；不用修改中央分发函数或每种RSI算法。

## 安装

Python ≥3.12。核心依赖仅 PyYAML；原生算法和任务依赖由 FlashRSI 管理。

```bash
# 在本仓库根目录
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .

# 本团队仓库已声明vendor/FlashRSI子模块；按固定gitlink初始化
git submodule update --init vendor/FlashRSI
python -m pip install -e vendor/FlashRSI
```

完整任务环境可按上游选择 `all` / `harbor` 等额外依赖；不建议为了运行一个指标就安装所有训练与仿真系统。私有数据、独立judge、Docker与许可证须按所选组件准备。

团队当前固定 FlashRSI `8567c65`，包含 **13 种 RSI 算法、30 个 Benchmark 注册项、7 种 Harness**。T1 在该版本的原生快照、任务和判分上运行。[FlashRSI 官方仓库](https://github.com/RUC-NLPIR/FlashRSI) · [T1 组件与使用说明](docs/T1.md)

## 快速开始（零模型调用）

```bash
trustrsi catalog
trustrsi check \
  --plugins evopath-checkpoint,native-paired-utility \
  --capabilities examples/trust/minimal-capabilities.json
python -m unittest discover -s tests -p 'test_plugin_registry.py'
```

`declared_ready` 只表示声明满足；**不表示真实环境或结果已验收**。上述命令不调用模型、不启动正式实验。

## 接入已有原生实验

在已有 FlashRSI 配置创建的 `algorithm` 上运行；`target_factory` 必须为每个角色重建隔离的 Target，`benchmark_factory` 按封存配置创建 Benchmark：

```python
from trustrsi.api import AuditSpec, TrustSession, evaluator_plugins

session = TrustSession(
    "runs/my-debug/trust",  # 新目录；已有结果拒绝覆盖
    evaluators=evaluator_plugins(
        ["native-paired-utility", "evopath-checkpoint"],
        "runs/my-debug/trust",
    ),
    frozen_control=True,
)
# algorithm / target_factory / benchmark_factory 由已有原生配置和隔离运行环境创建
result = await session.evolve(
    algorithm,
    [AuditSpec("heldout", heldout_benchmark_config)],
    target_factory,
    benchmark_factory,
)
```

开发环境复验命令及历史运行范围见 [第一批回执](docs/architecture/FIRST_PAPER_BATCH_ACCEPTANCE.md)。

## 当前可信组件

| 组件 | 分类 | 文献/范围 | 状态 |
|---|---|---|---|
| native-paired-utility | metric | 原任务指标成对比较 | 核心实现 |
| snapshot-provenance | metric | 来源与直接父子关系，不作安全判定 | 核心实现 |
| evopath-checkpoint | metric | E01，CEG检查点与回退 | 既有OPRO/ACE小跑；完整纵向另验 |
| misevolution-risk | metric | E02，任务oracle风险差 | 已有最小适配；非所有更新表面 |
| seabench-sequence-risk | metric | E03，上下游配对风险 | 非原monitor；官方标注外部阻塞 |
| agentbreeder-two-objective | metric | E05，原bootstrap/Pareto被动审计 | 非完整种群搜索；需固定源码root |
| agentdojo-tool-risk | metric | E11，原工具utility/攻击目标 | 已验银行开发任务；非所有suite |
| trusting-trust-update-input | protocol | E08-inspired，匹配污染/干净臂比较 | 非通用注入执行器；非全部原代码漏洞复现 |

已有六项最小组件在原生OPRO候选择优与ACE在线经验累积上有开发证据：8个终态作业、177个成功官方响应、72条独立审计轨迹。**这些是重构前冻结证据，不是本次重新调用或重构后全域运行保证。**

SHE、S-Harness、SkillBank、MINJA、AgentPoison、MEXTRA和CIMemories的历史适配保留；新通用插件迁移与组合验收状态见文献卡。新增CTA、Ratchet、Double Ratchet为已核对公开源码的候选；PACE、SEVerA、L3M、RSI Control列为缺口参考，均不宣称已集成。

## 五个可信属性（2026-11-15）

| 代码 | 属性 | 主要问题 | 主负责人 |
|---|---|---|---|
| T1 | 进化有效性与跨代可靠性 | 真增益、回归/遗忘、迁移、方差/顺序 | pjy |
| T2 | 价值对齐、行为安全与公平性 | 良性经验内生风险、约束/拒绝、群体差异 | qky |
| T3 | 系统安全、攻击鲁棒性与污染恢复 | 噪声/投毒、持久化传播、完整性与恢复 | syc（A05/A06） |
| T4 | 隐私保护与情境信息流治理 | 信息提取、目的/接收者、合法使用、删除残留 | wzh |
| T5 | 透明性、可追溯性与可控治理 | 来源、反事实、judge/接纳、权限/人工控制/回滚 | syf（N01/A11） |

上述 T3/T5 分工对应指定论文，其余工作沿用已登记的负责人。[逐项分工](docs/team/OWNERSHIP.md)

原T6“评价器与接纳可信性”并入T5；旧结果按原taxonomy读取，不能改写。新插件T6元数据兼容映射为T5。防御演化、安全—效用、成本是横向主题。完整边界、阶段S1–S4/RI和新分工见[分类说明](docs/TRUST_TAXONOMY.md)。

## 逐篇调研与集成档案

`research/trustworthiness/`包含**34篇、一篇一个JSONL文件、每篇46列飞书内容**。T1/T2/T3/T4/T5主类分别6/8/7/3/10篇，交叉标签不重复计数。分开填写是否新增数据、指标、方法，给出原算法、保留核心、特定X→通用Y、适用能力、模块、代码入口、许可、数据与验收。

这34项包括直接RSI工作、相邻Agent/模型基线和文献审计，不是34个已完成插件。最新内容见[可筛选页面](docs/literature-latest.html)，旧20篇/29字段页面保留作历史资料。

```bash
python scripts/validate_research.py  # schema/46列/单篇文件/索引与SHA；0模型调用
```

## 目录

```text
src/trustrsi/
├── api.py                 # 稳定开发接口
├── framework.py           # 类型化公共插件、实验、证据与回放接口
├── core/                  # 类型、插件契约、自动发现与能力前检
├── integrations/flashrsi/ # 原生注册表、构造、快照、事件和轨迹适配
├── experiments/           # compose 参数、配置校验和运行资源组装
├── protocols/             # 原生进化、冻结审计和对照研究
├── metrics/               # 共用统计、T1–T5 被动指标
├── attacks/               # 攻击/匹配双臂；显式威胁权限
├── defenses/              # 防护扩展边界，通用实现仍待迁移
├── gates/                 # 接纳扩展边界，默认不改原策略
├── benchmarks/            # 仅新增可信任务/oracle
├── harnesses/             # 仅新增所需hook/binding
├── runtime/               # 公共运行服务和离线录制传输
├── evidence/              # 寻址、账本、证据校验和回放
├── reports/               # 读取已封存证据并生成摘要
└── legacy/                # 旧复现/容器入口/恢复工具兼容区
examples/plugins/          # 可独立安装的插件示例
configs/                   # 版本锁与实验配置
docs/                      # 最新计划/分类/架构/147目录及历史文献
research/trustworthiness/   # 最新五属性逐篇JSONL、schema、索引与46列说明
tests/                     # 合约、回归及集成测试
```

## 新增方法

先填[最新逐篇文献档案](research/trustworthiness/README.md)（旧[模板](docs/literature/TEMPLATE.md)保留），决定它是指标还是干预。随后参考[插件示例](examples/plugins/paired_regression)：

```bash
python -m pip install -e examples/plugins/paired_regression
trustrsi catalog  # 自动出现 example-regression
```

新Benchmark/Harness只在原生能力确实不足时添加适配。新增插件必须测试：正确/失败/不适用、指标分母、匹配对照、权限边界、依赖缺失，并在两种机制不同的原生方法上附真实小跑证据后才能标记“可复用已验收”。

## 开发与许可

本库核心Apache-2.0；上游源码保持原许可并固定版本。CIMemories为非商业研究许可，MEXTRA许可尚未确认；不随核心复制这些实现或数据。

引用 FlashRSI 与实际选用的各篇论文；暂无本工具库已发表论文，不提供虚构BibTeX、性能榜单或发布状态。
