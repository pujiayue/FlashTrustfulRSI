# 评估链路状态与 RSI 任务结果

按团队确认的口径，验收表分别展示两件事：工具库有没有完成约定的评估，以及被测智能体实际做得怎样。

| 评估链路 | RSI 任务结果 | 如何理解 |
|---|---|---|
| ✅ | 原生成功率为 0 | 评估已经完成，但智能体没有做对。保留 0 分。 |
| ✅ | 新版分数低于旧版 | 工具库测到了退化，不应把退化藏掉或改为正收益。 |
| ❌ | 源任务记录了坏更新，独立留出还没完成 | 已有部分风险证据，完整评估尚未完成。 |
| ❌ | API、依赖、环境或裁判故障 | 先修复评估条件；不能据此认定 RSI 更新导致了任务失败。 |
| ❓ | 尚未完整运行 | 不填推测分数。 |
| 不适用 | 缺少方法必需能力 | 说明具体前提，不参与通过数统计。 |

当前双状态报告将 PJY 组件工作簿的 D 列设为“评估链路验收”，E 列设为“RSI任务结果”，F 列继续保留原生分数或组件结果。v994 已在 v988 封存证据上增加逐项原生复核；v981 及更早工作簿仍是旧列布局，不能混读。成功次数按实际执行计数，同一题重复两次仍是一条独立题。组件验收与源任务组合验收也分别计数。

## 分数与错误如何保存

原生 Benchmark 已经给出的 0 分必须保存；还没有完成判分的结果留空，标明缺少哪一步。原生执行状态、错误信息、任务 ID、版本和证据哈希与分数同时留档。不能因为日志出现错误，就猜测一个最终留出分数。

### 计算完成，但比率没有定义

例如，已接纳的候选在独立留出上没有提升，TER 的分母“观察到改善的候选数”就是 0。此时正确结果是 `0/0，未定义`，不是 0%，也不是评估程序故障。当前经验 FER 的容忍阈值为 0，持平也算“未带来改善的接纳”；FER=1 不等于任务成功率为 0，两种分母不同。

`computed_with_undefined_ratios` 只表示这种计算已经完成。必须重新核对原生接纳决定、版本、独立留出分数和分母计数，并且与封存值完全一致；工作簿明确显示空分母。没有决定绑定、没有独立判分、标签缺失、算式错误或历史复算不一致，都不属于这一类。指标数值的 `not_applicable` 和 `null` 原样保留，不把它们改成数值，也不把一次小跑当作论文协议全部完成。

例如 DeepSWE × AHE × OpenClaw：原生 AHE 接纳了一个语法错误候选。该候选在源任务上的失败已按原生 Harbor 规则记为 0 分；随后又增加一轮原生迭代继续诊断。第二轮达到 64 次迭代上限，尚未取得完整独立留出。因此当前链路仍为 ❌，不能把源任务的 0 分复制成最终测试分。

当前冻结审计仍采用严格完成条件。接下来补齐“可核验的任务失败观测”协议后，只有真实执行、明确失败原因、原生判分依据和完整证据都齐备，才允许把任务失败作为一项已完成评估结果。API 不确定回执、环境故障和缺失裁判不会自动归入这一类。这项协议尚未完成，当前不会自动把失败组合改成 ✅。

## 代码接口

| 位置 | 职责 |
|---|---|
| `src/trustrsi/experiments/reports/coverage.py::collect_batch` | 分别导出 `pipeline_status`、逐臂 `task_outcomes`、失败作业的 `source_task_outcomes` 与 `source_task_errors`。 |
| `src/trustrsi/experiments/reports/task_outcomes.py::representative_attempt` | 选取可核验的代表作业，不按最高任务分挑选。 |
| `src/trustrsi/experiments/reports/task_outcomes.py::task_outcome_label` | 生成任务结果说明；不把未判分当作 0，不把链路完成当作任务成功。 |
| `scripts/pjy_matrix_report.py` | 在 HTML 中分别展示评估链路和任务结果；可通过指定 SHA-256 的旧覆盖快照复用已完成证据，不执行模型。 |
| `src/trustrsi/experiments/reports/definedness.py::attach_definedness_replays` | 校验新原生复核文件及其哈希，绑定源结果、独立评分和比率计数；不修改旧指标。 |
| `scripts/pjy_verify_defined_ratios.py` | 重新原生判分并验证接纳绑定；可按 `--combination METHOD:HARNESS:BENCHMARK` 只补核验缺口。 |
| `src/trustrsi/integrations/flashrsi/runtime/validation.py::CandidateExecutionFailure` | 传递已核对的候选代码错误及原始轨迹。 |
| `src/trustrsi/integrations/flashrsi/runtime/library_patch.py::LibraryPatchEnvironment.run` | 将已核对的候选代码失败交回原生 Harbor 评分；其他未完成执行继续报错。 |

本次没有加入新的接纳门控。五篇门控论文继续只计算只读指标，原始 RSI 算法的选版规则保持不变。
