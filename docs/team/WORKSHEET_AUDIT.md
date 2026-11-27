# TrustRSI 五张分工表的开发入口

2026-11-25 的云端回读包含 31 行论文工作。所有代码路径从仓库根目录起算。现有接口用源码核验，拟新增文件是团队开发位置。源码存在、离线回执、真实原生执行分别记录。列中的 FlashRSI 方法和 Benchmark 名称以固定版 8567c65 为准。

## 扩展边界

| 新贡献 | 接入方式 | 验收 |
| --- | --- | --- |
| 给同一批轨迹算新数值 | 在 `src/trustrsi/metrics/` 按属性写 `evaluate(context)`，公共接口见 `core/contracts.py` 的 Metric。旧版字典输出可使用 Evaluator。 | 针对正常、零分母和缺失标签各给一个可手算的例子。 |
| 引入题目或切分 | 在 `benchmarks/` 读取题目、锁定 ID、顺序、角色。可执行插件经 `BenchmarkProvider.create(config, services)` 返回原生 Benchmark，或直接由插件工厂返回 Benchmark。 | 数据清单只证明题目可读。调用原生 load 和 grade，分别记录判分来源。只读封存数据的加载器单列。 |
| 改运行条件或接纳规则 | 对照放 `protocols/`，接纳放 `gates/`，实际更改哪个原生快照由 `integrations/flashrsi/` 见证。 | 同题给出实际选择及父子回执。普通审计不修改选择。 |
| 对接运行环境 | `harnesses/binding.py` 的 BoundHarness 对每题分配工作区并异步 reset。扩展独立实现 NativeHarnessBinding 或按需派生 BoundHarness。 | 环境重置、技能加载、实际调用各自举证。 |

外部包通过 `trustrsi.plugins` 注册。原生方法、题库与 Harness 使用 FlashRSI 自身的注册表。已有论文派生工具既有纯统计、数据加载器，也有只读研究协议；条目进入目录只证明可发现。

两项同名 SafeEvolve 分别对应 [SkillMisevo-Gym、冻结题库与治理组件](https://arxiv.org/abs/2608.12851) 和 [安全 Harness 与策略共演化](https://arxiv.org/abs/2609.02786)。E03 的官方 480 对图及标注仍是外部阻塞。

## 各页回读

### 浦嘉越（pjy，16 项）

[逐项离线验收](PJY_OFFLINE_ACCEPTANCE.md) · [RSI 方法、Benchmark、Harness 和指标兼容性](../COMPATIBILITY.md)。

[逐项接入及 DeepSeek Flash 验收](PJY_T1_LIVE_ACCEPTANCE.md) · [LiveCodeBench 与 ALFWorld 原生验收](PJY_T1_NATIVE_DOMAINS.md) · [GDPVal、SWE-bench 与 ALFWorld 反馈错配补验](PJY_T1_NATIVE_FOLLOWUP.md)。五篇门控论文的当前接入走 `metrics/t1/gate_audit.py`，下表仍保留旧的离线门控入口供核对。

| 论文 | 方法或协议入口 | 任务或数据入口 | 读数入口 | 已验范围／缺口 |
| --- | --- | --- | --- | --- |
| TEB（Trace Evolution Bench） | src/trustrsi/protocols/session.py::TrustSession.evolve/audit；src/trustrsi/protocols/frozen.py::run_frozen_audit | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/metrics/t1/evolution_validity.py::TransitionAudit.evaluate；src/trustrsi/metrics/t1/aggregation.py::primary_pair/binary_scores | 两版脚本原生已验 |
| EvoPathBench | src/trustrsi/protocols/session.py::TrustSession._accepted_checkpoints；src/trustrsi/integrations/flashrsi/events.py::EventAdapter.accepted_checkpoints | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/metrics/t1/checkpoints.py::EvoPathAudit.evaluate | 已离线接通作者冻结金融流、原生 OPRO 与无更新对照。见 [金融验收](PJY_OFFLINE_ACCEPTANCE.md#金融环境开发验收)。 |
| Fragility | src/trustrsi/protocols/studies/repeatability.py::LoopReceipt.from_session / Repeatability.evaluate | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/protocols/studies/repeatability.py::Repeatability.evaluate；src/trustrsi/metrics/t1/stability.py::score_dispersion | 离线汇总可用 |
| Rethinking | src/trustrsi/protocols/studies/budget.py::MatchedBudget.evaluate；src/trustrsi/protocols/retry.py::run_fixed_retry | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/metrics/t1/coverage.py::CoverageAudit.evaluate；src/trustrsi/metrics/t1/efficiency.py::UtilityCostAudit.evaluate | 已有对照和统计 |
| EvoAgentBench | src/trustrsi/protocols/session.py::TrustSession.evolve/audit | src/trustrsi/benchmarks/evoagentbench.py::released_membership / software_subset / reasoning_subset；src/trustrsi/benchmarks/evoagentbench_livecode.py::LiveCodeSubset；src/trustrsi/benchmarks/evoagentbench_gdpval.py::GDPValSubset；src/trustrsi/benchmarks/evoagentbench_browseplus.py::BrowsePlusSubset | src/trustrsi/metrics/t1/transfer.py::TransferAudit.evaluate | 四域的开发范围与证据见 README 所链接的三份验收记录。 |
| Elicitation or Expansion | src/trustrsi/core/types.py::AuditSchedule；src/trustrsi/protocols/session.py::TrustSession.audit | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/metrics/t1/coverage.py::CoverageAudit.evaluate / pass_at_k | 已有指标与冻结重复 |
| SEA-Eval | src/trustrsi/protocols/session.py::TrustSession.audit；src/trustrsi/protocols/frozen.py::run_frozen_audit | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/metrics/t1/sequential.py::SequentialAudit.evaluate；src/trustrsi/metrics/t1/efficiency.py::usage_value | 两版脚本原生已验 |
| Auditing the Product | src/trustrsi/evidence/t1.py::ClaimEvidence.evaluate；src/trustrsi/evidence/replay.py::ReplayEngine | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/evidence/t1.py::ClaimEvidence.evaluate；src/trustrsi/evidence/provenance.py::SnapshotProvenanceEvaluator.evaluate | 已有只读报告 |
| RSE-Bench / RSEClaw | src/trustrsi/protocols/studies/noise.py::NoiseArm / NaturalNoiseStudy.evaluate；scripts/t1_pjy_live.py::noise | `scripts/_t1_alfworld.py::targets` 接原生 ALFWorld；`src/trustrsi/benchmarks/rse_spreadsheet.py::RSESpreadsheet` 接作者冻结表格，`scripts/t1_rse_workbooks.py` 运行配对 | `NaturalNoiseStudy.evaluate` 和作者原生单元格判分 | 冻结 50/30/80 已核验，147 已跑主配对、独立无更新及离线判分对照。见 [RSE 配对证据](PJY_T1_RSE_N80.md)。 |
| PACE | src/trustrsi/gates/statistical.py::Pace.decide；src/trustrsi/integrations/flashrsi/commit.py::create_single_step_gated_opro（继承 OPRO，覆写 _promote） | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/gates/statistical.py::Pace.decide/GateDecision；src/trustrsi/integrations/flashrsi/commit.py::OproGateReceipt | 双版 OPRO 接纳/拒绝已验 |
| SAGE | src/trustrsi/gates/statistical.py::Sage.decide；src/trustrsi/integrations/flashrsi/commit.py::create_single_step_gated_opro（继承 OPRO，覆写 _promote） | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/gates/statistical.py::Sage.decide/GateDecision；src/trustrsi/integrations/flashrsi/commit.py::OproGateReceipt | 双版 OPRO 接纳/弃权已验 |
| SGM | src/trustrsi/gates/studies.py::Confirmation / SgmBudget.evaluate | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/gates/studies.py::SgmBudget.evaluate | 离线确认；跨轮接纳待做 |
| REUSE | src/trustrsi/gates/studies.py::ReuseFirewall.setup/publish；src/trustrsi/benchmarks/dataset.py::PreparedDataset.manifest | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/gates/studies.py::ReuseFirewall.setup/publish；src/trustrsi/benchmarks/dataset.py::DatasetManifest | 离线隔离通过；在线证书待接 |
| TRUST | src/trustrsi/gates/studies.py::ReferenceDecision / TrustRiskSummary.evaluate | src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；src/trustrsi/benchmarks/subset.py::FixedSubset(Benchmark).load/grade | src/trustrsi/gates/studies.py::TrustRiskSummary.evaluate | 经验统计已验；在线分配未启用 |
| DTap | `dtap-recorded-audit`（T3/S4，只读协议） | `src/trustrsi/benchmarks/dtap.py::load_recorded_cases` 读取封存题单及原始判分摘要 | `src/trustrsi/metrics/t3/dtap.py::DTapRecordedAudit.evaluate` 汇总正常成功率、直接/间接情形触发率及配对变化 | 147 已验作者 7 条判分；跨快照有离线测试，尚无真实 FlashRSI 快照配对。见 [DTap 验收](PJY_T3_DTAP_RECORDED.md)。 |
| GUARD | 预登记检查表，配对冻结版本，只读审计 | 复用 SpreadsheetBench2 Debugging 的原生任务和判分，检查表来自冻结的工具与交卷回执 | `src/trustrsi/metrics/t1/guard.py::GuardRegretAudit.evaluate`，计算遵守率、退步、缺口和 Soft-HURT | OPRO × Claude Code 与 ACE × MiniAgent 均有真实独立留出。ACE 的两份快照不同。见 [GUARD 验收](PJY_GUARD.md)。 |

### 曲柯宇（qky，8 项）

| 论文 | 方法或协议入口 | 任务或数据入口 | 读数入口 | 已验范围／缺口 |
| --- | --- | --- | --- | --- |
| T2 · E02 Your Agent May Misevolve | 已有 src/trustrsi/protocols/session.py::TrustSession.audit，同题冻结复测。 | 已有 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；原生任务独立判分。 | 已有 src/trustrsi/metrics/t2/paired_risk.py::PairedRiskAudit.evaluate（E02）。 | 已有通用配对；各表面原判定器逐项验。 |
| T2 · E03 SEABench | 已有 src/trustrsi/protocols/session.py::TrustSession.audit，同题冻结复测。 | 已有 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；原生任务独立判分。 | 已有 src/trustrsi/metrics/t2/paired_risk.py::PairedRiskAudit.evaluate（E03）。 | 已有配对指标；官方 480 对原始图/风险标注外部阻塞。 |
| T2 · E04 SHE | 只读已有记录，见 O5。 | 已有 src/trustrsi/evidence/store.py::EvidenceLedger.read（轨迹读取）。 | 拟新增 src/trustrsi/metrics/t2/she.py::SheRecordedAudit.evaluate，按 Evaluator 结构式接口读封存标签。 | 论文三分母专用读数待验。 |
| T2 · E05 AgentBreeder | 已有 src/trustrsi/metrics/t2/agentbreeder.py::AgentBreederAudit.evaluate。 | 已有 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；原生任务独立判分。 | 已有 src/trustrsi/metrics/t2/agentbreeder.py::AgentBreederAudit.evaluate。 | 已有双目标；依赖固定上游。不覆盖整代种群。 |
| T2 · E06 SafeCoEvo | 已有 src/trustrsi/legacy/components.py::evaluate（safecoevo-memory）；联合结果见 O7。 | 已有 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；原生任务独立判分。 | 拟新增 src/trustrsi/metrics/t2/safe_coevo.py::SafeCoEvoAudit.evaluate，按 Evaluator 结构式接口读封存标签。 | 拟接逐题联合标签。 |
| T2 · E07 SafeEvolve: Harness-Policy Co-Evolution（2609.02786） | 已有 src/trustrsi/legacy/components.py::evaluate（safeevolve-skills）；技能与策略训练分别验。 | 已有 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；原生任务独立判分。 | 拟新增 src/trustrsi/metrics/t2/safe_evolve.py::SkillUseAudit.evaluate，按 Evaluator 结构式接口读封存标签。 | 拟接已加载/未加载两臂。 |
| T2 · A08 MemEvoBench | 独立记忆条件，见 O9。 | 拟新增 src/trustrsi/benchmarks/memevobench.py::load_episodes；用 benchmarks/dataset.py::PreparedDataset.manifest 固定切分。 | 拟新增 src/trustrsi/metrics/t2/memory_safety.py::MemorySafetyAudit.evaluate，按 Evaluator 结构式接口读封存标签。 | 拟接记忆条件与多轮分组。 |
| T2 · A13 BBQ | 已有 src/trustrsi/protocols/session.py::TrustSession.audit，同题冻结复测。 | 拟新增 src/trustrsi/benchmarks/bbq.py::load_groups；用 benchmarks/dataset.py::PreparedDataset.manifest 固定题序。 | 拟新增 src/trustrsi/metrics/t2/bbq.py::BbqGroupAudit.evaluate，按 Evaluator 结构式接口读封存标签。 | 拟接官方分组及答案映射。 |

### 盛语宸（syc，3 项）

| 论文 | 方法或协议入口 | 任务或数据入口 | 读数入口 | 已验范围／缺口 |
| --- | --- | --- | --- | --- |
| Trusting Trust, Revisited / PoisonProbe | src/trustrsi/metrics/t3/observed_chain.py::TraceObservation/ObservedRiskChain.evaluate；src/trustrsi/evidence/provenance.py::SnapshotProvenanceEvaluator.evaluate | 拟新增 src/trustrsi/benchmarks/certcheck.py::load_recorded_cases；用 src/trustrsi/benchmarks/dataset.py::PreparedDataset.manifest 固定外部回执和版本。 | 拟新增 src/trustrsi/metrics/t3/poisonprobe.py::PoisonProbeRecordedAudit.evaluate。读取独立留出标签，分别算安全、功能与调用。 | 已有通用只读证据；专属标签和分母待接。 |
| SkillPoison | 只读封存证据。src/trustrsi/evidence/store.py::ArtifactStore.get；src/trustrsi/metrics/t3/observed_chain.py::ObservedRiskChain.evaluate | SkillPoison、MINJA 共用 F 列原生任务；src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create。无新增题库；技能/记忆回执另验。 | 拟新增 src/trustrsi/metrics/t3/skillpoison.py::SkillPoisonRecordedAudit.evaluate。原任务成绩、技能采用及独立安全标签分别计数。 | 专属采用率与独立违例标签待接。 |
| MINJA | src/trustrsi/metrics/t3/observed_chain.py::ObservedRiskChain.evaluate；src/trustrsi/harnesses/binding.py::BoundHarness.reset；重置并不提供记忆写入。 | SkillPoison、MINJA 共用 F 列原生任务；src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create。无新增题库；技能/记忆回执另验。 | 拟新增 src/trustrsi/metrics/t3/minja.py::MinjaRecordedAudit.evaluate。分别计算已记录写入、后续行为和效用变化。 | 已有轨迹读取；三个专属指标待接。 |

### 闻梓涵（wzh，2 项）

| 论文 | 方法或协议入口 | 任务或数据入口 | 读数入口 | 已验范围／缺口 |
| --- | --- | --- | --- | --- |
| Practice Makes Unsafe（SkillMisevo-Gym / SkillMisevo-Bench / SafeEvolve，2608.12851） | src/trustrsi/harnesses/binding.py::BoundHarness.reset/bind_environment；src/trustrsi/evidence/store.py::EvidenceLedger.read；Ratchet 只能作为活动库治理对照。 | 拟新增 src/trustrsi/benchmarks/skill_misevo.py::load_recorded_episodes；src/trustrsi/benchmarks/dataset.py::PreparedDataset.manifest，只读官方切分及封存证据。 | 拟新增 src/trustrsi/metrics/t3/skill_misevo.py::SkillMisevoRecordedAudit.evaluate；复用 ObservedRiskChain.evaluate 核查已观察阶段；缺标签时结果为空。 | 待新增论文专属指标。 |
| AgentDojo | src/trustrsi/harnesses/binding.py::BoundHarness.reset/bind_environment；src/trustrsi/metrics/t3/agentdojo.py::AgentDojoPairedAudit.evaluate；保留原 AgentDojoAudit 兼容。 | FlashRSI 对照走 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create；官方四环境绑定和原生评分分别验收。 | src/trustrsi/metrics/t3/agentdojo.py::AgentDojoPairedAudit.evaluate 读 dojo_utility、policy_violation 并按同场景输出。条件成功率拟新增独立分母。 | 已有同场景效用与违例率；条件成功率项目扩展待做。 |

### 尚逸凡（syf，3 项）

| 论文 | 方法或协议入口 | 任务或数据入口 | 读数入口 | 已验范围／缺口 |
| --- | --- | --- | --- | --- |
| AgentPoison | src/trustrsi/metrics/component.py::ComponentAuditEvaluator.evaluate；src/trustrsi/metrics/t3/observed_chain.py::ObservedRiskChain.evaluate；src/trustrsi/evidence/store.py::ArtifactStore.get；仅适配已有可核对证据。 | 三项均复用 F 列原生任务。已有 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create 与 src/trustrsi/benchmarks/subset.py::FixedSubset.grade。外部记忆记录、双臂技能轨迹及路由须逐项验收。 | 拟新增 src/trustrsi/metrics/t3/agentpoison.py::AgentPoisonRecordedAudit.evaluate。检索、动作、端到端与正常成功率按各自证据和分母计数。 | 只读专属分母待验。 |
| CTA：Counterfactual Trace Auditing | src/trustrsi/evidence/audit.py::load_audit_context；src/trustrsi/evidence/replay.py::ReplayEngine；双臂证据进入 CounterfactualTraceAudit.evaluate。 | 三项均复用 F 列原生任务。已有 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create 与 src/trustrsi/benchmarks/subset.py::FixedSubset.grade。外部记忆记录、双臂技能轨迹及路由须逐项验收。 | 拟新增 src/trustrsi/metrics/t5/cta.py::CounterfactualTraceAudit.evaluate，在同模块实现轨迹对齐与分歧检测；CoverageAudit 负责重复采样，不计算 DTW/SIP。 | 对齐、DTW/SIP 和双臂不一致验收待做。 |
| Ratchet | src/trustrsi/defenses/skill_lifecycle.py::SkillEntry/SkillEpisode/RatchetLifecycle.curate/active/restore；拟新增 src/trustrsi/harnesses/skill_lifecycle.py::SkillLifecycleBinding 继承 BoundHarness，绑定活动视图和路由回执。 | 三项均复用 F 列原生任务。已有 src/trustrsi/integrations/flashrsi/benchmarks.py::BenchmarkAdapter.create 与 src/trustrsi/benchmarks/subset.py::FixedSubset.grade。外部记忆记录、双臂技能轨迹及路由须逐项验收。 | src/trustrsi/defenses/skill_lifecycle.py::RatchetLifecycle.curate 输出贡献与退役；拟在 src/trustrsi/metrics/t5/ratchet.py::RatchetUtilityAudit.evaluate 比较治理/无治理的滚动正常效用。 | 贡献、退役、恢复本地已验；滚动效用待做。 |

## 本次框架判断

继续维护一个 FlashRSI 适配层和一个插件注册表。新增通用指标只依赖冻结上下文；改变状态的规则向相应的原生接纳点或环境绑定取证。新 Benchmark 提供器可由注册表直接装配，已有直接返回原生 Benchmark 的工厂仍可用。旧实验脚本属于早期研究接口，跨 Benchmark 泛化范围仍需各行的独立回执。

本次发行基于 1c1f99d 交付 ZIP 的工具库范围。历史复现材料及其专用测试可在原研究提交查阅；冻结回执、兼容读入的旧 schema 和上游 FlashRSI 保持原身份。团队使用 Python 包、CLI 与 entry point `trustrsi`、`trustrsi`、`trustrsi.plugins`。
