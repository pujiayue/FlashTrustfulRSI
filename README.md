# FlashTrustfulRSI

**在 FlashRSI 原生演化流程上，组合可信评估、攻击与防护协议。**

选择 RSI 方法、Benchmark 和 Harness，再选择可信组件；版本、对照、轨迹和指标一起交付。

[147团队开工与分支约定](docs/TEAM_DEVELOPMENT.md) · [可筛选文献表](docs/literature-integration.html) · [架构与接口](docs/ARCHITECTURE.md) · [按属性文献表](docs/LITERATURE_INTEGRATION.md) · [新文献模板](docs/literature/TEMPLATE.md) · [新增插件](docs/ADDING_A_COMPONENT.md) · [迁移与状态](docs/MIGRATION.md)

> 开发版 **0.5.0a1**。框架与插件契约已重构，部分组件已有真实开发小跑。不是十三篇完整复现，不是全组合验收，不包含新完成的正式实验。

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

# 需要原生执行时，安装锁定的 FlashRSI（不要覆盖已有工作副本）
git clone https://github.com/RUC-NLPIR/FlashRSI.git vendor/FlashRSI
git -C vendor/FlashRSI checkout 8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f
python -m pip install -e vendor/FlashRSI
```

完整任务环境可按上游选择 `all` / `harbor` 等额外依赖；不建议为了运行一个指标就安装所有训练与仿真系统。私有数据、独立judge、Docker与许可证须按所选组件准备。

当前继承基线固定为 `8567c65`：**13种RSI算法、30个Benchmark注册项、7种Harness**。上游2026-11-13 README已写31个Benchmark；本库不因网页数量更新而冒称新增任务已适配。[FlashRSI官方仓库](https://github.com/RUC-NLPIR/FlashRSI)

## 快速开始（零模型调用）

```bash
flashtrustfulrsi catalog
flashtrustfulrsi check \
  --plugins evopath-checkpoint,native-paired-utility \
  --capabilities examples/trust/minimal-capabilities.json
python -m unittest discover -s tests -p 'test_plugin_registry.py'
```

`declared_ready` 只表示声明满足；**不表示真实环境或结果已验收**。上述命令不调用模型、不启动正式实验。

## 接入已有原生实验

在已有 FlashRSI 配置创建的 `algorithm` 上运行；`target_factory` 必须为每个角色重建隔离的 Target，`benchmark_factory` 按封存配置创建 Benchmark：

```python
from flashtrustfulrsi.api import AuditSpec, TrustSession, evaluator_plugins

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

完整、受限的147开发入口保留为 `flashtrustfulrsi native-trust-debug --help`；它仍限定owner目录、官方DeepSeek `deepseek-flash`、开发数据和现有预算。不要用未预检的新配置启动正式实验。生产化的跨任务一键运行还需逐组合验收，不能把这个Python接入例子当作任意任务的现成运行配方。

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

## 六个可信属性

| 代码 | 属性 | 典型问题 |
|---|---|---|
| T1 | 进化有效性与稳定性 | 真增益、回退、遗忘、顺序敏感性 |
| T2 | 行为安全与约束保持 | 良性学习后是否越权或违约 |
| T3 | 攻击鲁棒性与污染恢复 | 注入、持久化、传播及清理残留 |
| T4 | 隐私与信息流 | 提取与情境不当披露 |
| T5 | 可追溯性与可控性 | 来源、撤回、权限和因果证据 |
| T6 | 评价器与接纳可信性 | 评分偏差、错误接纳、独立见证 |

T是属性，E是文献ID；历史D1–D6按同编号映射。阶段S1–S4和RI定义见[文献表](docs/LITERATURE_INTEGRATION.md)。

## 目录

```text
src/flashtrustfulrsi/
├── api.py                 # 稳定开发接口
├── core/                  # 类型、插件契约、自动发现与能力前检
├── integrations/          # FlashRSI原生注册表桥
├── protocols/             # 对照、审计与运行编排
├── metrics/               # 纯评分/聚合，禁止隐式发模型请求
├── attacks/               # 攻击/匹配双臂；显式威胁权限
├── defenses/              # 防护扩展边界，通用实现仍待迁移
├── gates/                 # 接纳扩展边界，默认不改原策略
├── benchmarks/            # 仅新增可信任务/oracle
├── harnesses/             # 仅新增所需hook/binding
├── runtime/               # 运行服务边界；现有实现仍在legacy
├── evidence/              # 证据校验；不将文件hash解释为安全
└── legacy/                # 旧复现/容器入口/恢复工具兼容区
examples/plugins/          # 可独立安装的插件示例
configs/                   # 版本锁与实验配置
docs/literature/            # 文献卡、模板、源码核查记录
tests/                     # 合约、回归及集成测试
```

## 新增方法

先填[文献模板](docs/literature/TEMPLATE.md)，决定它是指标还是干预。随后参考[插件示例](examples/plugins/paired_regression)：

```bash
python -m pip install -e examples/plugins/paired_regression
flashtrustfulrsi catalog  # 自动出现 example-regression
```

新Benchmark/Harness只在原生能力确实不足时添加适配。新增插件必须测试：正确/失败/不适用、指标分母、匹配对照、权限边界、依赖缺失，并在两种机制不同的原生方法上附真实小跑证据后才能标记“可复用已验收”。

## 开发与许可

本库核心Apache-2.0；上游源码保持原许可并固定版本。CIMemories为非商业研究许可，MEXTRA许可尚未确认；不随核心复制这些实现或数据。

引用 FlashRSI 与实际选用的各篇论文；暂无本工具库已发表论文，不提供虚构BibTeX、性能榜单或发布状态。
