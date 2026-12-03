# PJY 开发验收 v1572

本版源回执封存于北京时间 2026-12-03 16:05。2,461/3,367 个去重源组合完成开发小跑，其中 FlashRSI 原生组合 1,991/2,730。326 个待修、496 个待首次验收、1 个运行中、83 个结构性不适用。

27,047/44,313 行组件通过。524 个去重源组合的全部适用组件证据齐全。比 v1564 新增 13 行组件通过。去重源组合数持平。

| 来源基准 | 完成同预算对照 | 新增官方请求 | 进化／固定版主留出分 |
|---|---:|---:|---|
| HotpotQA | 5 组 | 30 | 五组均为 1／1 |
| MuSiQue | 4 组 | 20 | 三组 0／0，一组 1／1 |
| MATH | 5 组 | 28 | 五组均为 1／1 |

14 组都复算了单题留出成绩。EvoHarness × Hermes × MuSiQue 已在此前的 HotpotQA 跨基准评估中通过。本轮补齐了直接用 MuSiQue 做源任务的同预算对照，工作簿通过数只增 13 行。下一批预检以最新工作簿的缺项为准。

报告从官方账本中识别出 BrowseComp 的两处输出截断，分别是 OpenCode 的第 13 次 Chat 请求、Codex 的第 31 次 Responses 请求。两条请求的上限均为 16,384 个输出 token。原生评分仍待完成。新诊断以两版 FlashRSI 离线验证，各检查 578 项，566 通过、12 跳过，团队分支 CI 已通过。

BrowseComp × RRSI × Claude Code 已选版，独立留出仍在执行。τ³ Banking × ModularRSI × Hermes 因未声明工具中断，三组 BFCL 缺完整原生判分。HLE 的独立开发切分、HarveyLab 的原始双裁判和 SEABench 标注仍有外部依赖。其余源组合与此前的真实得分、轨迹均可在工作簿中追溯。

开发小跑只用官方 DeepSeek deepseek-flash。原生分和评估链路分别汇总。正式实验尚未启动，五篇门控只算指标。 147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1572/public/`。已启用每半小时巡检。
