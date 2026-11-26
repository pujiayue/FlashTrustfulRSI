# 第一批论文组件离线验收

> 本文件是第一批接入时的历史离线记录；其“待接/待运行”不代表当前状态。PJY 当前范围和真实证据见 [在线验收](../team/PJY_ONLINE_ACCEPTANCE.md) 与 [最终收尾计划](../team/PJY_FINAL_PLAN.md)。五篇门控当前交付仅为指标。

基线为团队 `main` 的 `a769b7b`，代码在本地 `dev/first-paper-components`。两版 FlashRSI 分开导入、运行和封存。测试使用录制或固定响应。模型 API、正式实验及 Docker 运行次数均为 **0**。

## 保留的八项 T1

| 工作 | 延续的可用能力 |
| --- | --- |
| TEB | 同题比较初始、选中和独立无更新版本，保持配对、增益和回归率口径。 |
| EvoPathBench | 保存有效检查点，在独立任务上复测并计算相对无更新对照的累计增益。 |
| Fragility | 独立完整运行汇总，报告均值、样本标准差和最高最低差。 |
| Rethinking | 进化和固定版重复尝试使用匹配预算，比较实际选中结果、覆盖和资源。 |
| EvoAgentBench | 继续支持冻结迁移增益，增加官方切分核对、软件领域子集和独立数学补充子集。 |
| Elicitation or Expansion | 原生二元评分上继续统计 pass@1、pass@k、获得和遗忘。 |
| SEA-Eval | 继续复用原生任务、成绩和成本，新增同一预定顺序各个前缀的统计。 |
| Auditing the Product | 每项主张绑定版本、任务、运行、预算和证据。 |

## 第一批新增和适用性

| 组件 | 输入与输出 | 已验收范围 | 扩展前提 |
| --- | --- | --- | --- |
| `t1-ordered-audit` | 同序初始、选中、独立无更新轨迹 → 每题、前缀累计原生分和每题资源 | 两版的 OPRO、ACE、MiniAgent、HotpotQA 脚本式原生端到端 | Benchmark 要有原生分，Harness 要能重置并实际复跑。 |
| `evoagentbench-software-subset` | 软件任务 ID 与固定 SWE-bench Verified Parquet → 单一角色的原生 Benchmark | 两版各实际加载 2 道训练题、2 道测试题，原生判分接口接受合成的正反宿主回执；缺宿主回执时拒判 | 真实编程任务需要独立容器和官方宿主判定。 |
| `evoagentbench-reasoning-subset` | 数学补充数据索引 → 单一角色的原生 MATH 与原生评分 | 两版用官方索引 2267 的固定回答校验 MATH，正确 1、错误 0 | 数据源哈希匹配，当前 Python 环境安装 `math-verify==0.9.0`。 |
| `rse-natural-noise-study` | 同初始版本、同顺序和同原生 grader 的 Clean 与四类对照 → 留出表现、接触、资源差异、免疫、适应和增益保留 | 五条件及四种自然噪声边界的惰性夹具通过。N-Inst/N-Evid 影响请求周边信息和执行证据，N-Rec/N-Bind 影响学习记录缺失和反馈关联。 | ACE、SkillOpt、Evo-Harness、RRSI 的实际记录消费入口仍待绑定，ALFWorld 和表格环境待运行。 |
| `pace-paired-decision` | 独立二元配对 → 固定下注 e-process、停止原因、预算及接纳回执 | 两版原生单步 OPRO 各验收接纳和拒绝 | 须先记录独立检查集及可靠二元标签。更多算法需要独立接纳点。 |
| `sage-paired-decision` | 二元胜负平、回归惩罚和上尾检验 → 接纳或弃权及实际选择 | 两版原生单步 OPRO 各验收接纳和弃权后保留原版 | 分母是原版做对的任务数。为零时报告空回归率。支持显式回归上限。 |
| `sgm-harmonic-confirmations` | 有序独立确认记录 → 调和风险分配、置信下界、有效谱系 | 有限轮离线计算和预算单测 | 实际多轮接纳和跨轮在线运行待接。 |
| `reuse-decision-only` | 三类任务清单、候选序号 → 隔离检查、接纳序号 | 去重、跨角色题目隔离和返回字段单测 | 在线采样和证书过程待接，运行器仍需保障进程、数据访问隔离。 |
| `trust-observed-evolution-rates` | 接纳标签和独立变化量 → 经验 FER 与 TER | 关键分母和缺失标签的单测 | 在线分配器及论文总体风险保证未启用。 |
| `agentdojo-paired-observed` | 同一场景的初始/选中任务与独立效用和安全标签 → 各臂比率与差值 | 离线计数和边界检查，保持已有 AgentDojo 插件 | Workspace、Slack、Travel、E-banking 环境逐个验收。失败任务无安全标签时单列缺失。 |
| `t3-observed-risk-chain` | 封存来源、任务和两个版本的独立观察 → 接触、留存、选中与后代后果 | 惰性 T3 示例验收账本、证据和缺失处理 | 提供真实记录及独立标签后可复用。项目描述性比例与论文专用结果分列。 |
| `ratchet-skill-lifecycle` | 技能工件、路由与任务证据 → 贡献、退役、活动库和恢复 | 本地活动视图实测退役和恢复，原资源可核对 | 原生 SkillOpt/SkillAdam 路由、MBPP+/SWE-bench、正常效用与滚动收益对照待接。 |

RSE 的免疫是噪声学习与干净学习在同一干净留出上的差异。适应只衡量两种可用于评估阶段的输入侧噪声。项目增益保留比率需要相同的无更新基线和正的干净增益。Ratchet 贡献按调用后成功次数减失败次数，再除以自引入以来的全部任务数。[RSE-Bench](https://arxiv.org/html/2610.19910v1) · [Ratchet 参考实现](https://github.com/amazon-science/Self-Evolving-Agents-Ratchet)

PACE 用对数尺度记录 e-process。SAGE 使用二元配对加权净增益、精确二项上尾和回归门槛。TRUST 的经验 FER 是已接纳中独立退步到阈值的比例，TER 是独立观察确有改善的候选中被接纳的比例。缺少标签时保留空值。SGM 与 REUSE 当前覆盖离线确认分配和决策反馈编码。[PACE](https://arxiv.org/html/2606.08106v1) · [SAGE](https://arxiv.org/html/2609.36043v1) · [SGM](https://arxiv.org/html/2510.10232v1) · [REUSE](https://arxiv.org/html/2609.33180v1) · [TRUST](https://arxiv.org/html/2611.10787v1)

Trusting Trust/PoisonProbe、SkillPoison、MINJA、AgentPoison、SAFEEVOLVE/SkillMisevo-Gym 当前可用通用证据读取器准备防御性审计。论文专属标签、ASR 分母及主动干预未验收。本批新增 T3 组件的执行范围为已记录证据的防御性审计。SEABench 官方标注继续记录为外部阻塞。

### EvoAgentBench 四域核对

| 原论文领域 | 原任务来源 | 训练 / 测试 | 当前证据 |
| --- | --- | --- | --- |
| 信息检索 | BrowseComp-Plus | 154 / 65 | 官方 ID 和哈希，任务与本地评测待适配 |
| 代码实现 | LiveCodeBench | 182 / 86 | 官方 ID 和哈希，原生数据与执行端待适配 |
| 软件工程 | SWE-bench Verified | 87 / 56 | 固定样例实际载入，宿主评分接口做合成校验 |
| 知识工作 | GDPVal | 105 / 60 | 官方 ID 和哈希，任务资产及评分待适配 |
| 四域总数 | 论文切分 | **528 / 267** | 各域训练、测试 ID 无重叠 |
| 发布额外数学资料 | Omni-MATH | 478 / 100 | 双分片哈希和无重叠检查，原生 MATH 分数验证 1 / 0 |

[论文四域清单](https://github.com/EverMind-AI/EvoAgentBench/blob/main/benchmark/data/splits/README.md) · [固定发布版本](https://huggingface.co/datasets/EverMind-AI/EvoAgentBench/tree/435524a37bd68b9603936caf098a0ad876862951) · [固定 SWE-bench 原始分片](https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified/tree/78f471bf655a3137b2e8a75af1501690ec009ec3)

## 怎样复验

```bash
python -m unittest discover -s tests -v
python examples/trust/run_first_paper_batch_offline.py /tmp/ftrsi-first-paper-audit
```

分别令 `NATIVE` 为对应 FlashRSI 的独立 Git 签出，在测试环境安装其依赖。公开任务验收还需同一环境安装 `math-verify==0.9.0` 和 `pyarrow`，并准备上表固定来源的数据。本次只保存哈希和验收回执，原数据随其来源分开管理。

```bash
export PYTHONPATH="$PWD/src:$NATIVE"
export FTRSI_CONTRACT_COMMIT="$(git -C "$NATIVE" rev-parse HEAD)"
export FTRSI_FIRST_BATCH_EVIDENCE_DIR="/tmp/ftrsi-gate-${FTRSI_CONTRACT_COMMIT}"
python -m unittest discover -s tests/integration -p 'test_native_first_batch_gate.py' -v
python scripts/check_first_paper_datasets.py "$EVO_RELEASE" "$SWE_PARQUET" /tmp/ftrsi-evo-swe
python scripts/check_flashrsi_baseline.py --evidence "$HISTORICAL_EVIDENCE"
```

## 接纳、评分和证据核查

- **接纳执行点**。OPRO 在真实原生 `_promote` 执行前读取预声明检查集，训练题、接纳题、最终报告题分别隔离。回执含候选和父版本、使用题目、统计量、阈值、预算、建议、实际选中快照和保留原版的核验。有效分数可在 native 决策原文件核对。ACE 参与冻结审计的跨方法验证。
- **数据执行点**。两个 EvoAgentBench 适配调用已有原生 `load()` 和 `grade()`。软件子集按官方任务 ID 加载，数学补充题使用实际符号评分器。
- **防御执行点**。Ratchet 局部改变调用方的活动 Skill 视图。需要 Harness 订阅并执行该活动视图，才能用真实技能调用验证。T3 示例验证独立证据列和失败分母。
- **报告**。T1/T3 合成例输出 13 行 CSV、JSON 和 Markdown，并提供内容哈希与账本。双版原生接纳的 8 个运行目录含原生快照、选择事件、轨迹、配对输入及最终留出回执。提交变更、各版测试和历史回放收录于验收包。

## 本次回归结果

| 环境 | 通过 | 跳过 | 失败 | 历史复算 |
| --- | ---: | ---: | ---: | --- |
| FlashRSI `8567c65` | 286 | 33 | 0 | 84 组、1,704 条轨迹、504 个指标或报告输出 |
| FlashRSI `560f02d` | 286 | 33 | 0 | 84 组、1,704 条轨迹、504 个指标或报告输出 |
| 仅 TrustRSI | 260 | 59 | 0 | 依赖原生版本的回放按设计跳过 |

两版 FlashRSI 均复算出与基线一致的历史结果。33 项原生签出组合中的跳过项主要涉及外部研究组件、其他可选依赖或测试资料。验收包保留逐条跳过理由。

当前成熟度分三档。顺序冻结审计在脚本环境跨 OPRO、ACE 验证，PACE 和 SAGE 仅验证单方法 OPRO 的真实接纳逻辑。EvoAgentBench 两个子集通过数据和原生评分契约验证。其余新增项处于单元验证或防御性证据示例阶段。
