# PJY 开发验收 v1440

源回执封存于北京时间 2026-12-03 09:51。2,442/3,367 个去重源组合完成开发小跑，原生 1,972/2,730。335 个待修、507 个待首次验收、83 个结构性不适用。

26,780/44,313 行组件通过。519 个去重源组合的全部适用组件证据齐全。比 v1430 新增 7 个去重源组合和 57 行组件通过。

| 组合 | 留出题数 | 原生主分，初始／选中／无更新 | 官方成功请求 |
|---|---:|---|---:|
| GEPA × Claude Code × BrowseComp | 1 | 0、0／0、0／0 | 158 |
| MetaHarness × Claude Code × BrowseComp | 1 | 0、0／0、0／0 | 102 |
| MetaHarness × Codex × BrowseComp | 1 | 1、1／1、1／1 | 129 |
| DarwinX × OpenClaw × EvoAgentBench BrowsePlus | 1 | 0、0／0、0／0 | 78 |
| DarwinX × MiniAgent × EvoAgentBench BrowsePlus | 1 | 0、0／0、0／0 | 58 |
| ADAS × OpenCode × DeepSWE | 1 | 0、0／0、0／0 | 315 |
| AHE × MiniAgent × DeepSWE | 1 | 0、0／0、0／0 | 234 |

这些组合的初始和选中快照相同。BrowsePlus 的选中重复尝试中检索召回率有 1/11 的记录，任务成功仍为 0。逐题证据保留原生分、轨迹哈希和选版回执。

## 断点和待继续项

- **JobBench × EvoPrompt × Hermes** 的原生裁判超时后已经发过同一请求，成功响应和原请求的哈希完全一致。复用 21 条已封存裁判回复，独立重放得到初始臂 **0.9505**，增加 0 次推理。原超时的结算状态仍留作未知。原生选版与初始臂已验证，续跑从初始第二次留出的第一条请求开始。
- **WorkBench × GEPA × MiniAgent** 的零调用断点验证已完成，五个源任务和两条优化回复可直接复用；待进入在线队列。
- HLE 的独立开发划分、HarveyLab 的原始双裁判、SEABench 的冻结标注仍属外部限制。DTap 待补部分沿用封存记录的只读验收，现有记录不足的组合保持原状态。

开发小跑只使用官方 DeepSeek deepseek-flash。各项采用冻结开发留出，原生分与评估链路分别记录。正式实验尚未启动，五篇门控只算指标。 两版 FlashRSI 各 571 项离线测试，559 通过、12 跳过。147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1440/public/`。半小时巡检继续核对终态。
