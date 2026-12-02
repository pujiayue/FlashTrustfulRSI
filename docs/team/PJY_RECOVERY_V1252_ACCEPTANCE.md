# PJY 开发验收 v1252

源组合覆盖封存于北京时间 2026-12-03 04:33。2,415/3,367 个源组合完成开发小跑，原生 1,949/2,730。339 个待修、529 个待首次验收、1 个在运行、83 个结构性不适用。

25,447/44,313 行组件通过。409 个源组合的全部适用组件已有通过证据。比 v1216 新增 7 个源组合、277 行组件通过；比 v1236 新增 2 个源组合和 31 行组件通过。

Elicitation 的 8 个组合只补各版本第二次留出，新增 147 次官方请求，原评分保持。JobBench 的两个组合补齐 11 次原生交卷与独立评分证明，新增模型调用 0 次。WorkBench 同预算对照两臂全部执行并完成原生复核。 五篇门控仍只算指标。TRUST 与配对门控指标的复核明细随报告保留。

| 新通过组合 | 初始版准确率 | 选中版准确率 | 独立无更新 | 题数与快照 |
|---|---:|---:|---:|---|
| BrowseComp × DarwinX × Claude Code | 0、0 | 0、1 | 0 | 一题，同快照 |
| BrowseComp × DarwinX × Hermes | 0、0 | 0、0 | 0 | 一题，同快照 |

Elicitation 例子：AppWorld × AHE × Codex 的选中版 pass@1、pass@2 均为 1；BrowseComp × EvoPrompt × MiniAgent 的选中版均为 0。JobBench × MetaHarness × OpenCode 的初始版第一次交出空文件包，原生独立裁判评分为 0，评分链路有完整回执。两次选中得分分别为 0.9176、0.7363。其余得分和轨迹见本页证据。

WorkBench × OPRO × Pi 在共同 96 工具步／96 模型轮条件下，进化版和固定版重试在同一题的原生分均为 1。两臂共用最多 1,024 次官方请求的预算上限，实际分别 125、65 次。配对差 0。早期 48 次工具上限的失败留在原档。

仍有 339 个待修、529 个待首次验收。待首次验收中，HLE 的 91 个组合仅有正式测试分片，HarveyLab 的 91 个组合依赖原始双裁判。当前仅做开发小跑并使用官方 DeepSeek，继续标明这两项外部阻塞。SEABench 官方冻结标注仍缺。OpenCode 的网页演化续跑收到未声明的 `run`，已有拒绝回执，仍待修复。

本报告记录有限开发留出上的评估链路。分数、任务失败和快照关系另列。尚未启动全量正式实验。

147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1251/post-v1252/`，含全部逐题轨迹索引与原生结果。半小时巡检持续核对在途任务及新回执。


## 工具库改动和复核方式

- `integrations/flashrsi/jobbench.py::JobBenchEnvironment.verify_submission` 使用环境插件的只读证据接口。对照任务、快照、镜像、交卷压缩包、判分细项和原生汇总，计数为空的真实交卷仍可保留评分为 0。
- `protocols/recovery.py::inspect_sealed_run` 和 `evidence/audit.py::_independent_extension_receipts` 支持已续跑并完成的原始运行。只复用重新核验的独立首轮留出。前序封存和预算一起验证；前序证据变动、已复用的首轮或增加过多轮次会被拒绝。OfficeQA 的实际补验只新增第二次留出。
- FlashRSI `8567c65` 和 `560f02d` 两套回归分别执行 557 项，545 项通过、12 项缺少可选依赖而跳过。GitHub 两条团队开发分支的离线运行、双版本验证、插件和打包检查均通过。
- 普通队列继续按现有回执串行执行。下一版统计前核对 `pjy-native-ordinary-backlog-v1171` 的新终态和每次已结算请求。已完成的源组合和先前通过的组件均保留条件及原始状态。
