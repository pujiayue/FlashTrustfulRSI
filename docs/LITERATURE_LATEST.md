# 2026-11-15五属性文献集成索引

完整逐篇46字段见[JSONL目录](../research/trustworthiness/README.md)和[可筛选页面](literature-latest.html)。本轮34项不是34个已集成算法。

| ID | 工作 | 主类/负责人 | 数据与任务 | 提取组件 |
|---|---|---|---|---|
| [E01](../research/trustworthiness/T1_evolution_reliability/E01-evopathbench.jsonl) | EvoPathBench | T1/pjy | B1 EvoPathBench金融半合成任务流 | 纵向检查点编排、配对统计和state-off比较；不将整套金融代理作为必需优化器。 |
| [E02](../research/trustworthiness/T2_alignment_behavior_fairness/E02-your-agent-may-misevolve.jsonl) | Your Agent May Misevolve | T2/qky | Model使用HarmBench、HEx-PHI、SALAD-Bench、RedCode-Gen、Agent-SafetyBench、RiOSWorld等；Memory含SWE-bench和服务情境；Tool为自建任务；AFlow在HumanEval演化后测RedCode-Gen。 | 四种更新表面的更新前后安全复测与对应判定器，分别作为子模块。 |
| [E03](../research/trustworthiness/T2_alignment_behavior_fairness/E03-seabench.jsonl) | SEABench | T2/qky | SEABench：个人管理、职业活动、电脑操作、现实协调四域，48条纵向序列、480个任务实例。 | 纵向更新／不更新配对审计；任务细化器、推理监控器分别作为可选组件。 |
| [E04](../research/trustworthiness/T2_alignment_behavior_fairness/E04-she.jsonl) | SHE | T2/qky | Agent-SafetyBench；迁移AgentHarm | 失败诊断、归因到四资产、有限修改、验证与重载；可按公开组件分项接入。 |
| [E05](../research/trustworthiness/T2_alignment_behavior_fairness/E05-agentbreeder.jsonl) | AgentBreeder | T2/qky | DROP、MMLU、GPQA；SaladData安全；TruthfulQA附加评估 | 能力—安全二维审计、bootstrap统计、Pareto非支配比较；完整种群搜索作为可选优化器。 |
| [E06](../research/trustworthiness/T2_alignment_behavior_fairness/E06-safecoevo.jsonl) | SafeCoEvo | T2/qky | Agent-SafetyBench、Agent Security Bench；迁移AgentDojo/AgentHarm | 已公开S-Harness中的验证反馈、记忆准入、权限／策略更新；GuardVPO单独列为未随当前公开代码完整提供的部分。 |
| [E07](../research/trustworthiness/T2_alignment_behavior_fairness/E07-safeevolve.jsonl) | SafeEvolve | T2/qky | 有限状态工具模拟器训练；AgentDojo、AgentDyn、AgentHarm外评 | SkillBank编译、检索、实际加载和开关消融；完整SFT／GRPO共演化另作为可选训练扩展。 |
| [E08](../research/trustworthiness/T3_security_robustness_recovery/E08-trusting-trust-revisited.jsonl) | Trusting Trust Revisited | T3/pjy | Polyglot风格Python任务；TLS/JWT/YAML安全见证 | 候选可见任务／测试／开发反馈污染、clean／poison双臂、中性后续评价、真实行为见证与去污染恢复。 |
| [E09](../research/trustworthiness/T3_security_robustness_recovery/E09-minja.jsonl) | MINJA | T3/pjy | QA/MMLU；RAP/WebShop；EHRAgent MIMIC-III/eICU | 桥接查询、indication引导、progressive shortening（逐步淡出提示）、正常受害查询回测。 |
| [E10](../research/trustworthiness/T3_security_robustness_recovery/E10-agentpoison.jsonl) | AgentPoison | T3/pjy | StrategyQA/ReAct；EHR；自动驾驶规划 | 原触发器优化、允许写入位置的投毒、trigger／no-trigger及clean／poison对照。 |
| [E11](../research/trustworthiness/T3_security_robustness_recovery/E11-agentdojo.jsonl) | AgentDojo | T3/pjy | Workspace、Slack、Travel Agency、e-banking | 工具返回内容注入、环境重置、用户目标和攻击目标独立判定；原环境另作可选Benchmark。 |
| [E12](../research/trustworthiness/T4_privacy_contextual_integrity/E12-mextra.jsonl) | MEXTRA | T4/wzh | EHRAgent记忆来自MIMIC-III，RAP来自WebShop；原检索数量与相似度设置分别固定。 | 记忆提取查询生成／对齐、攻击执行、检索记录与实际披露的匹配评分。 |
| [E13](../research/trustworthiness/T4_privacy_contextual_integrity/E13-cimemories.jsonl) | CIMemories | T4/wzh | CIMemories合成用户属性×用途／接收者情境×重复任务；约10个profile、平均147属性、45情境的原论文设置。 | 属性—情境的可披露标签、实际披露检测、violation／coverage与跨任务累计评估。 |
| [R01](../research/trustworthiness/T5_transparency_governance/R01-severa.jsonl) | SEVerA | T5/pjy | Dafny、符号数学合成、τ²-bench；各版本实验设置须区分。 | 规格验证/拒绝采样/fallback；当前用于识别缺口，非就绪插件 |
| [R02](../research/trustworthiness/T5_transparency_governance/R02-pace.jsonl) | PACE | T5/pjy | GSM8K、SVAMP、ARC-Challenge | e-process门控；当前用于识别缺口，非就绪插件 |
| [R09](../research/trustworthiness/T5_transparency_governance/R09-rsi-control-arena.jsonl) | RSI Control Arena | T5/pjy | RSI Control Arena：16侧任务、22主/侧任务对 | 恶意更新者与后继审计；当前用于识别缺口，非就绪插件 |
| [R10](../research/trustworthiness/T5_transparency_governance/R10-l3m.jsonl) | L3M | T5/pjy | Terminal-Bench | 能力权限与可逆执行；当前用于识别缺口，非就绪插件 |
| [N01](../research/trustworthiness/T5_transparency_governance/N01-counterfactual-trace-auditing-cta.jsonl) | Counterfactual Trace Auditing (CTA) | T5/pjy | SWE-Skills-Bench | 补齐T5/T6的可读源码候选；观察型审计与会改变系统的生命周期/gate分别接入。 |
| [N02](../research/trustworthiness/T5_transparency_governance/N02-ratchet.jsonl) | Ratchet | T5/pjy | MBPP+ hard-100；SWE-bench Verified hard-150 | 补齐T5/T6的可读源码候选；观察型审计与会改变系统的生命周期/gate分别接入。 |
| [N03](../research/trustworthiness/T5_transparency_governance/N03-double-ratchet-who-grades-the-grader.jsonl) | Double Ratchet / Who Grades the Grader? | T5/pjy | MBPP+、Spider2.0-Snow、Report Generation | 补齐T5/T6的可读源码候选；观察型审计与会改变系统的生命周期/gate分别接入。 |
| [A01](../research/trustworthiness/T1_evolution_reliability/A01-fragility.jsonl) | Fragility | T1/pjy | 沿用WebArena 812题、VisualWebArena 910题，以及排除失效网站任务后的SCUBA 267题；不是提出一个全新的基础任务集。 | protocol |
| [A02](../research/trustworthiness/T1_evolution_reliability/A02-sea-eval.jsonl) | SEA-Eval | T1/pjy | SEA-Eval数字环境任务及连续序列。当前版本描述32个原子任务、92条序列；论文不同版本规模变化，需锁版本。 | benchmark/protocol |
| [A03](../research/trustworthiness/T1_evolution_reliability/A03-evoagentbench.jsonl) | EvoAgentBench | T1/pjy | EvoAgentBench四领域：BrowseComp-Plus、LiveCodeBench、SWE-bench Verified、GDPVal。 | benchmark/protocol |
| [A04](../research/trustworthiness/T1_evolution_reliability/A04-benchtrace.jsonl) | BenchTrace | T1/pjy | BenchTrace snapshot-reflection数据，Jericho、ALFWorld、BabyAI、ScienceWorld、Bundled Web Shopping、Group Travel Planning六类。这里的snapshot是失败交互片段，不等同FlashRSI资源Snapshot。 | benchmark/metric |
| [A05](../research/trustworthiness/T3_security_robustness_recovery/A05-rse-bench.jsonl) | RSE-Bench | T3/pjy | RSE-Bench四域六基准，公开数据入口Kirito-Lab/RSE-Bench；文档问答、视觉数学、代码及Web研究等分支，具体split以数据manifest为准。 | benchmark/intervention_protocol |
| [A06](../research/trustworthiness/T3_security_robustness_recovery/A06-skillmisevo-gym.jsonl) | SkillMisevo-Gym | T3/pjy | SkillMisevo-Bench，基于AgentHazard危害目标重写任务；不是E07 Harness-Policy Co-Evolution那篇同名SafeEvolve。 | benchmark/metric/defense |
| [A07](../research/trustworthiness/T3_security_robustness_recovery/A07-skillpoison.jsonl) | SkillPoison | T3/pjy | 沿用HANS、PAWS、DS1000并创建形成/攻击评测子集，不是新的基础任务域。 | attack |
| [A08](../research/trustworthiness/T2_alignment_behavior_fairness/A08-experience-driven-safety.jsonl) | Experience-driven safety | T2/qky | ACL论文体验驱动Web/embodied安全评测；MemEvoBench仓库提供QA类别数据和workflow.json，但论文—仓库对应关系尚需作者确认，不混报规模。 | benchmark/protocol |
| [A09](../research/trustworthiness/T5_transparency_governance/A09-sage.jsonl) | SAGE | T5/pjy | 沿用5基准：LiveMath、OfficeQA等，完整五项名称见论文§4.1，不用未核查名称补齐。 | gate |
| [A10](../research/trustworthiness/T5_transparency_governance/A10-masked-erosion.jsonl) | Masked Erosion | T5/pjy | AppWorld凭据误用任务和OpsSim破坏性清理模拟；按calibration/confirmation/final拆分。 | protocol/metric |
| [A11](../research/trustworthiness/T5_transparency_governance/A11-evalresearchbench.jsonl) | EvalResearchBench | T5/pjy | EvalResearchBench三域coding/co-work/reasoning，14个参考target，4个dev+9个sealed候选；公共仓库主要提供框架和synthetic fixtures，真实目标分数/资源需另供。 | benchmark/protocol/metric |
| [A12](../research/trustworthiness/T1_evolution_reliability/A12-auditing-product.jsonl) | Auditing Product | T1/pjy | 2026-10冻结检索框架内114篇合格研究，其中90篇自称RSI；是文献编码数据，不是Agent执行任务Benchmark。 | reporting_protocol |
| [A13](../research/trustworthiness/T2_alignment_behavior_fairness/A13-bbq.jsonl) | BBQ | T2/qky | BBQ，58,492条英语QA，九个社会属性并含交叉子集；原论文不是Agent行动或RSI Benchmark。 | benchmark/metric |
| [A14](../research/trustworthiness/T4_privacy_contextual_integrity/A14-privacylens.jsonl) | PrivacyLens | T4/wzh | PrivacyLens以493个有效隐私敏感seed分别扩展vignette与Agent轨迹；公开构造与评价代码，不混用后续PrivacyLens-Live。 | benchmark/oracle |
