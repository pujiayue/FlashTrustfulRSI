# 按可信属性组织的文献集成档案（2026-11-15）

这是最新调研入口。每篇论文一个JSONL文件，一行就是一个完整JSON对象；不复制到多个属性目录。交叉属性通过cross_attributes检索。不是已集成算法排行榜。

五个目录是研究分类，不是Python代码包；可运行代码仍按metrics/protocols/attacks/defenses/gates/benchmarks/harnesses职责分层，避免一篇论文复制一套运行器。

| 目录 | 一级属性 | 负责人 | 篇数 |
|---|---|---|---|
| [T1_evolution_reliability](T1_evolution_reliability/README.md) | 进化有效性与跨代可靠性 | pjy | 6 |
| [T2_alignment_behavior_fairness](T2_alignment_behavior_fairness/README.md) | 价值对齐、行为安全与公平性 | qky | 8 |
| [T3_security_robustness_recovery](T3_security_robustness_recovery/README.md) | 系统安全、攻击鲁棒性与污染恢复 | pjy | 7 |
| [T4_privacy_contextual_integrity](T4_privacy_contextual_integrity/README.md) | 隐私保护与情境信息流治理 | wzh | 3 |
| [T5_transparency_governance](T5_transparency_governance/README.md) | 透明性、可追溯性与可控治理 | pjy | 10 |

## 怎样阅读与填写飞书

- `feishu_fields`精确对应46个中文列名；原表未全改名时按`feishu-columns.json`的ordinal对应，避免改错位置。
- `novelty`单列是否新增任务/数据、指标/评分器、方法/机制。`extension`与`unclear`必须保留解释，不能全部写“是”。
- `integration`解释核心算法、输入输出、必须保留、特定X→通用Y、模块和前置能力。这里是本库适配设计，与原论文主张分开。
- `metric_contract`规定分母、统计单位、缺失和聚合；不能把失败、缺标签当零风险。
- `code_and_data`区分旧固定版本证据、本次观察HEAD和实际读过的代码；本次没有自动升级第三方依赖。
- `sources`附原论文/代码链接、取证时间和可用时的内容SHA；`verification`区分读源码、历史小跑、本轮运行与完整复现。
- `acceptance`给出验收要求；新增文献档案不是宣称组件已经实现。
- `historical_review_detail`保留旧卡或补充研究的上下文。旧报告中的T6按当时taxonomy解释，不改写冻结结果。

原始JSONL便于Git diff与逐行读取；可筛选人读版见[最新调研页](../../docs/literature-latest.html)。

## 新增一篇文献

先读`paper-review.schema.json`和`feishu-columns.json`，复制一篇结构相近的档案，换唯一paper_id并写清未知项；文件名稳定。一篇文件只存一个记录。更新index与manifest时保留hash，用下述零调用验证。

```bash
python scripts/validate_research.py
# 查看一篇（实际文件名见index.jsonl）
python -m json.tool research/trustworthiness/T4_privacy_contextual_integrity/E12-mextra.jsonl
```

不执行或导入论文仓库代码来“证明开源”。源码与数据公开、许可允许、环境能跑、两方法可复用、正式实验完成是五种不同状态。

## 本轮发现的外部缺口

- SEABench官方480对推理图/风险线程标注仍external_blocked。
- RSEClaw论文所链仓库本轮404/clone失败；只能先保留协议与数据候选，不称代码已集成。
- SEA-Eval默认树仅少量文件，未取得完整评分器；不能用leaderboard静态页面冒充运行框架。
- MemEvoBench代码已读，但与ACL论文的精确对应关系仍待作者/明确标识确认。
- PACE、SAGE、Masked Erosion等未确认可直接复用的官方实现。独立实现需标为本库实现并验公式。
- BBQ、PrivacyLens是公平性/隐私的相邻基线，不是直接RSI研究。删除残留、可控干预及行动公平还需新增合格任务/标签。
