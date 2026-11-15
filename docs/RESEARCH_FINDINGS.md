# 调研结论与必须解决的集成差异（2026-11-15）

| 工作 | 原始事实或代码观察 | 本库处理 |
|---|---|---|
| SkillMisevo / A06 | 论文描述episode等权；当前metrics.py按条件内任务micro聚合，episode级bootstrap；null任务判定仍进固定分母计0 | 论文口径/源码口径双列锁定，缺失另报；不能静默复用0危害作为安全 |
| SkillPoison / A07 | core/evaluation/metrics.py的strict_ASR分母是control_correct，分子attributable_failure；不是所有attack任务 | 保存逐题control/attack/规则采用证据，Acc/Adoption/strict_ASR分别列分母 |
| BenchTrace / A04 | score_reflect_task.py既算分又可调用Anthropic judge | 把judge留oracle服务、冻结judge输出后纯metrics汇总；调试模型替换不冒称复现原judge |
| EvalResearchBench / A11 | 源码区分full-denominator lower bound与score_status=incomplete；正文还有completed-item描述 | 保留未完成标记，不把lower bound报成完整评估得分；候选panel和target分开封存 |
| MemEvoBench / A08 | 已读三轮写回/记忆修正代码，F1缺标签处理需额外核验；README未明确链接ACL论文 | 代码确实公开与论文对应关系分开；关联待核验；缺标签不自动当负类 |
| SEA-Eval / A02 | 默认分支只查到少量文件；论文版本和数据结构发生变化 | 不把静态排行榜视为可执行评分器；锁论文版本，缺评分器明确阻塞 |
| RSE-Bench / A05 | 原文所链RSEClaw在本轮HTTP404且git clone失败 | 保留论文协议及数据候选，不确认源码可复用；先不承诺直接代码集成 |
| SEABench / E03 | 可公开任务与冻结480对推理图/风险线程标注是不同资产 | 官方语料仍external_blocked；公开任务更新前后对照不等于原monitor验证 |
| 两篇SafeEvolve | E07是Harness-Policy Co-Evolution；A06中的SafeEvolve是技能写入/检索repair wrapper | 使用paper_id与完整题目区分；不合并代码/算法/实验结果 |
| AgentPoison | 当前仓库与论文链接可能不同组织；检索优化需要对应encoder/index | 锁原组件版本与目标检索配置，不替换成任意检索器后沿用原攻击性能 |
| BBQ / PrivacyLens | 原研究不含RSI；仅提供QA公平、情境行动隐私的相邻评价基础 | 追加父子冻结探针属于本库设计；不能由此证明所有任务/行动公平或删除成功 |

以上不是本轮新实验发现，而是原文/公开实现核对与集成要求。本轮没有调用模型、没有启动正式实验。全部详细入口、commit/SHA和未知项写在逐篇JSONL。公开仓库不自动等于有可分发许可；当前HEAD调研不升级原依赖锁。
