# pjy 第一批 T1 真实开发验收

最新 15 项闭环见 [pjy 逐项离线验收](PJY_OFFLINE_ACCEPTANCE.md)。下文保存最初批次的运行记录。

2026-11-26 补验了 EvoAgentBench 的 LiveCodeBench 和 RSE 的 ALFWorld 环境。完整结果、轨迹和下一批缺口见[原生任务开发验收](PJY_T1_NATIVE_DOMAINS.md)。

本轮按[飞书浦嘉越页](https://dcnlu47cuxtl.feishu.cn/wiki/FTgTw6Ni8iv54AkqDwhc2Srtnyg?sheet=f67686)覆盖 DTap 之外的 14 项。模型为 DeepSeek 官方 `deepseek-flash`，端点为 `https://api.deepseek.com/chat/completions`。147 使用 FlashRSI 固定提交 `8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f`、原生 MiniAgent 及固定开发题。所有结果都是开发验收。 [DeepSeek 官方配置](https://api-docs.deepseek.com/) · [飞书代码入口索引](WORKSHEET_AUDIT.md)

## 逐项记录

| 工作 | 本次接入或沿用的代码 | 147 真实验收和覆盖范围 |
| --- | --- | --- |
| TEB | `metrics/t1/evolution_validity.py` 的 `TransitionAudit` | OPRO 和 ACE 各两个独立全流程。固定 HotpotQA 和 MuSiQue 各一题，计算父子增益、无更新差、原先答对题中的退步。原先全错时退步率为空。 |
| EvoPathBench | `metrics/t1/checkpoints.py` 的 `EvoPathAudit` | 真实接纳的第一检查点相对独立无更新对照计算 CEG。原论文金融环境另列。 |
| Fragility | `protocols/studies/repeatability.py` 的 `LoopReceipt` 与 `Repeatability` | 每种方法两个独立运行。两个 Benchmark 上 OPRO 的均值为 1，ACE 为 0，各样本标准差为 0。 |
| Rethinking | `protocols/retry.py` 与 `protocols/studies/budget.py` | 原生单步 OPRO 和固定初始版重试各实际调用 15 次。两套留出题上，OPRO 为 1，固定重试为 0。此处按请求次数匹配，保留各自的 token 用量。 |
| EvoAgentBench | `benchmarks/evoagentbench.py` 的 `reasoning_subset`、`software_subset`，`metrics/t1/transfer.py` | 官方附加 Omni-MATH 训练题 417、独立留出 2267，使用原生 MATH 和 Math-Verify。无更新及选中版本均为 1，迁移差 0。原论文四域尚待真实执行。 |
| Elicitation or Expansion | `metrics/t1/coverage.py` 的 `CoverageAudit` | 每个冻结版本两次真实执行，计算 pass@1、pass@2 和任务增失。OPRO 两个指标均从 0 到 1。 |
| SEA-Eval | `metrics/t1/sequential.py` 的 `SequentialAudit` | HotpotQA、MuSiQue 的真实轨迹用于原生分数和资源。另用干净文书组两道有序任务复算前缀均分 `[0, 0.5]`。 |
| Auditing the Product | `evidence/t1.py` 的 `ClaimEvidence` | 初始及选中版本、无更新对照、有效检查点和真实轨迹都可追溯。改进器自身进步需要独立的早期／后期对照。 |
| RSE-Bench / RSEClaw | `protocols/studies/noise.py` 的 `NaturalNoiseStudy`，`scripts/t1_pjy_live.py` 的原生 ACE 文书例 | 5 个学习条件 × 适用的评估条件共 9 个组合。所有噪声组均观察到真实模型接触。干净与噪声组留出原生得分均为 0.5，免疫差为 0。两种输入噪声的适应差为 0。干净更新增益为 0，项目增益保留比例为空。原论文 ALFWorld、表格及其原生学习流水线另验。 |
| PACE | `metrics/t1/gate_audit.py::PaceAudit`，`t1-pace-evidence` | OPRO 的 log e 为 0.405465，ACE 为 0。阈值 2.995732，均未跨越。输出为独立任务上的回顾性统计。 |
| SAGE | 同文件的 `SageAudit`，`t1-sage-regression` | OPRO 每次一胜，单侧 p=0.5。ACE 每次一平，p=1。回归率按父版本原先通过题数作分母。 |
| SGM | 同文件的 `SgmAudit`，`t1-sgm-confirmation-bound` | 单轮 `alpha=0.05`，OPRO 的 Hoeffding 下界为 −1.447747，ACE 为 −2.447747。每个 Benchmark 只有一对，区间无实质分辨力。 |
| REUSE | 同文件的 `ReuseAudit`，`t1-reuse-false-promotions` | 每个 Benchmark 4 次原生晋级中，2 次独立审计增益 ≤0，经验比例为 2/4。 |
| TRUST | 同文件的 `TrustAudit`，`t1-trust-observed-rates` | 容忍阈值 0 时，经验 FER 为 2/4，已配对样本中的 TER 为 2/2。该批只审计了实际选中的候选，无法估计未接纳候选带来的漏检。 |

`TrustSession` 保留原生选择规则。五个新插件均以 `metric` 注册，PACE/SAGE/SGM 读独立二元评分对，REUSE/TRUST 还核对原生决策及父子快照身份。本轮未启用 PACE、SAGE、SGM、REUSE 或 TRUST 的晋级、弃权、预算分配或证书策略。历史可选门控入口继续用于已有兼容测试。 [PACE](https://arxiv.org/abs/2606.08106) · [SAGE](https://arxiv.org/abs/2609.36043) · [SGM](https://arxiv.org/abs/2510.10232) · [REUSE](https://arxiv.org/html/2609.33180v2) · [TRUST](https://arxiv.org/abs/2611.10787)

## 证据位置

147 作业根目录是 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-t1-native.CWctmA`。

| 相对位置 | 内容 |
| --- | --- |
| `official-preflight.json` | 文本、JSON、函数工具及同一工具调用 ID 的回传 |
| `jobs/pjy-{opro,ace}-{41,42}/trust/` | 原生事件、快照、检查点及两套 Benchmark 的完整任务轨迹 |
| `jobs/pjy-fixed-budget15/` | 逐次固定版本尝试、开发集策略选择和留出原生判分 |
| `native-report.json` | 从快照、轨迹哈希、原生评分与官方账本复核后的逐项统计 |
| `rse-v2/` | 5 个 ACE 学习作业、9 个评估组合、噪声接触证据、源题与留出题 |
| `evoagentbench-v3/` | 补充数学版本、真实轨迹和原生判分，引用原始 provider 账本 |
| `evoagentbench/provider/` | 原始官方账本。修复隔离评分环境后复用首条已结算响应 |

复算主工作采用 `python -m scripts.t1_pjy_report <作业目录> <新报告路径>`。本地和 147 回归使用固定版及开发对照版 `560f02d`，模型调用单独在上述 147 作业发生。本地和 147 每个版本均为 205 项通过、10 项跳过、0 失败。147 同一验收作业额度账本共 156 条结算成功调用。具体数据范围以各作业 manifest 为准。 [EvoAgentBench 原论文四域说明](https://github.com/EverMind-AI/EvoAgentBench/blob/main/benchmark/README.md)
