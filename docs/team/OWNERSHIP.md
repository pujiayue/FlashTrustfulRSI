# vNext 团队分工与开工单

当前实施以本文件下方“第一批论文组件分工”和 `configs/component-owners.yaml` 的 `worksheet_batch` 为准；上方 Paper ID 表保留前一阶段研究卡分工。研究索引里的历史负责人、已有代码归属和运行证据继续作为原始记录。[机器可读分工](../../configs/component-owners.yaml)

| 成员 | 本轮范围 | 首项可提交成果 |
| --- | --- | --- |
| pjy | T1 的 E01、A01、A02、A03、A12、B01–B03，以及适配层、Core 和合入验收 | 维护两个上游的回归，验收各成员的插件接口、任务分母和证据。 |
| qky | T2 的 E02、E03、E04、E05、E06、E07、A08、A13 | 先为 E02 或 E03 写卡，提供冻结版本配对、策略标签来源和缺标签样例。E03 官方标注继续列为外部阻塞。 |
| syc | T3 的 A05 RSE-Bench、A06 SkillMisevo-Gym | 先写 A05 学习噪声和无更新对照卡，提供有真实接触证据的分类与分母。 |
| wzh | T4 的 E12 MEXTRA、E13 CIMemories、A14 PrivacyLens | 先为 E13 提交披露标签、数据主体、接收者与用途字段的映射，以及无标签时的预期。 |
| syf | T5 的 N01 CTA、A11 EvalResearchBench | 先为 N01 写轨迹证据卡，明确更新、调用、结果的关联方式，以及证据中断时的输出。 |

未列入 syc、syf 分工的 T3/T5 工作保留原维护关系。每位成员从自己的工作树创建功能分支，新成员使用单独工作树和 Python 环境。现有目录以 147 手册为准。[147 开发目录](../SERVER_147.md)

每篇先交一份集成卡。可以提交纯离线组件，不必等所有基准和运行条件就绪。公共接口需求交由 pjy 审查。各成员可以新增自己的指标、基准、判分规则、协议、测试及论文卡。Core、公开 API、FlashRSI 适配、Session、证据格式、分类和上游锁由公共架构负责人维护。

合入验收需要运行命令、输入数据身份、公式及分母、对照或缺失证据示例，以及完成到哪一层的回执。[组件开发和验收](../extensions/ADDING_A_COMPONENT.md)

## 第一批论文组件分工

每项当前的入口与状态见 [五张分工表逐行核验](WORKSHEET_AUDIT.md)。

本轮以角色文件为协作单位。已有负责人和历史证据按原分工查阅。本表定义新组件的交接范围。

| 负责人 | 第一批接入重点 | 交接入口和验收 |
| --- | --- | --- |
| pjy | T1 原八项、EvoAgentBench、RSE、PACE/SAGE/SGM/REUSE/TRUST；DTap 封存回执、公共框架及双版验收 | `metrics/t1/`、`protocols/studies/`、`benchmarks/evoagentbench.py`、`gates/`。五篇门控只交付 `metrics/t1/gate_audit.py` 的被动指标；历史主动门控不列为本轮待开发项。 |
| syc | Trusting Trust/PoisonProbe、SkillPoison、MINJA 的防御性证据接入 | 交付已存在的授权轨迹和独立标注映射。用 `metrics/t3/observed_chain.py` 记录接触、留存、选择和后代后果，明确各自的分母及缺失项。 |
| wzh | SAFEEVOLVE/SkillMisevo-Gym、AgentDojo 的防御性审计 | `metrics/t3/agentdojo.py` 核对同场景配对、独立效用与安全标签。技能侧分别核对已有写入、检索和跨会话回执。 |
| syf | AgentPoison 只读审计、CTA 双臂轨迹与 Ratchet 技能生命周期 | `defenses/skill_lifecycle.py` 交付已授权路由的证据、贡献分、退役与恢复核对，另给无治理对照和正常效用。 |
| qky | 原 T2 交付继续按上表 | SEABench 缺失的官方标注仍属外部阻塞。 |

训练题、接纳题与最终留出题分别管理。公共接口、上游锁、原生接纳点改动由 pjy 审查。每位协作者使用独立工作树，提交时附配置、代码提交、原生签出和回执，避免把夹具结果写成环境验收。 [第一批能力矩阵](../architecture/FIRST_PAPER_BATCH_ACCEPTANCE.md)
