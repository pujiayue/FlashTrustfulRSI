# PJY 开发验收 v1285

源组合覆盖封存于北京时间 2026-12-03 05:33。2,418/3,367 个源组合完成开发小跑，原生 1,952/2,730。342 个待修、523 个待首次验收、1 个在运行、83 个结构性不适用。

26,444/44,313 行组件通过。491 个源组合的全部适用组件已有通过证据。本轮新增 7 行组件通过，对应 7 个此前只差一项的组合。

六组补齐初始版和选中版的独立重复留出。τ³ Banking 的 AHE × Hermes 补齐三臂独立裁判，原生分均为 0。 五篇门控仍只算指标。复核时新增模型调用 0 次。

| Benchmark | RSI 方法 | Harness | 独立题数 | 初始／选中 pass@1 | 初始／选中 pass@2 | 新增官方成功请求 |
|---|---|---|---:|---|---|---:|
| appworld | ahe | miniagent | 1 | 0 ／ 0.5 | 0 ／ 1 | 32 |
| appworld | ahe | claude_code | 1 | 0 ／ 0 | 0 ／ 0 | 56 |
| evoagentbench-software-subset | opro | pi | 1 | 0.5 ／ 1 | 1 ／ 1 | 14 |
| evoagentbench-software-subset | adas | opencode | 1 | 0 ／ 1 | 0 ／ 1 | 14 |
| swe_bench | ahe | hermes | 1 | 0.5 ／ 0.5 | 1 ／ 1 | 13 |
| tau2 | arbor | claude_code | 2 | 0.25 ／ 0.25 | 0.5 ／ 0.5 | 100 |

以上六组共 229 次新的官方 DeepSeek Flash 成功请求。每组只新增两次独立执行，原始初始、选中、无更新及已有检查点的成绩均保持原值。

τ³ Banking 的 AHE × Hermes 使用原始训练中的两个冻结快照，在同一条独立开发任务上评三臂。初始、选中和无更新均有原生裁判回执，原生 reward 均为 0。独立断言分别为未满足、满足、未满足。三臂统一 96 步，原先 32 步的评价作为历史证据保留。

BrowseComp 的 SkillOpt 在 Codex、Pi、OpenClaw 三组均在选版前触及 16,384 单次输出上限。封存了 43、18、11 条成功目标请求，Codex 另有 1 条独立裁判成功请求。待补既有边界后的原生流程。另两组 Banking 独立裁判仍待终态。

HLE 91 个组合仅有正式测试分片。HarveyLab 的 91 个组合要求原始双裁判。SEABench 官方冻结标注仍缺。

报告记录有限开发留出上的评估链路。2,266 个已完成组合各验收 1 条 case。分数、任务失败和快照关系另列。尚未启动全量正式实验。

147 的封存目录为 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1285/public/`，含工作簿、逐题轨迹索引和本轮得分。半小时巡检持续核对在途任务及新回执。
