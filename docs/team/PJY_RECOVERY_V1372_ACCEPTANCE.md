# PJY 开发验收 v1372

源覆盖封存于北京时间 2026-12-03 07:53。2,425/3,367 个去重源组合完成开发小跑，原生 1,959/2,730。344 个待修、514 个待首次验收、1 个源任务在运行、83 个结构性不适用。

26,620/44,313 行组件通过。511 个去重源组合的全部适用组件证据齐全。比 v1360 新增 16 行通过，原有通过项全部保留。

## 新增原生验证

BrowseComp × Arbor × Pi 的一题独立留出全部判分。初始版两次准确率为 1、1，选中版为 1、0，无更新版为 1。两版快照相同，分数差反映这题的重复执行波动。208 次官方 Chat 和 11 次独立判分请求均有终态回执。

五个 Elicitation 组合复用已有独立留出，每个版本两次、每组一题，新增模型请求 0 次。

| 组合 | 初始 pass@1 | 选中 pass@1 | 初始／选中 pass@2 |
|---|---:|---:|---:|
| AHE × Claude Code × AIME | 0.5 | 0.5 | 1／1 |
| AHE × Claude Code × BBEH | 0 | 0 | 0／0 |
| ADAS × Codex × EvoAgentBench BrowsePlus | 0 | 0 | 0／0 |
| SkillOpt × Claude Code × TravelPlanner | 0 | 0 | 0／0 |
| AHE × Claude Code × WorkBench | 1 | 1 | 1／1 |

## 剩余阻塞

WideSearch × EvoHarness × Codex 已完成原生选版，初始留出因官方输出上限中断。此前已结算的回复保留。Banking × OPRO × OpenCode 的初始版和选中版均得到独立裁判、原生分 0。无更新臂在第二次内部请求提出未声明工具，原生评估缺少这一臂。其余 Banking 补验及已通过零调用预检的五组单项组件对照排队执行。

HLE 的独立开发切分、HarveyLab 的原始双裁判和 SEABench 的官方冻结标注仍是外部限制。

在线验证只用官方 DeepSeek deepseek-flash，覆盖开发留出小样本。先前真实失败、0 分和完整轨迹继续保留。正式实验尚未启动，五篇门控仍只算指标。

147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1372/public/`。半小时巡检继续核对终态。
