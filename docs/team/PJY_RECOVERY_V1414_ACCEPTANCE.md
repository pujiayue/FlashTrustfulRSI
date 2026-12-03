# PJY 开发验收 v1414

源回执封存于北京时间 2026-12-03 08:52。2,433/3,367 个去重源组合完成开发小跑，原生 1,966/2,730。339 个待修、510 个待首次验收、2 个源任务在运行、83 个结构性不适用。

26,708/44,313 行组件通过。518 个去重源组合的全部适用组件证据齐全。比 v1396 新增 41 行通过，未失去既有通过项。

| 组合 | 留出题 | 原生分，初始／选中／无更新 | 官方成功请求 |
|---|---:|---|---:|
| EvoHarness × MiniAgent × BrowseComp | 1 | 0、0／0、0／0 | 78 |
| EvoHarness × OpenClaw × BrowseComp | 1 | 0、0／0、0／1 | 113 |
| SkillOpt × Hermes × AppWorld | 1 | 0／0／0 | 183 |
| ADAS × OpenClaw × DeepSWE | 1 | 0、0／0、0／0 | 360 |

四组初始和选中快照相同。OpenClaw 的无更新臂单次得 1，保留该差异，不从同一快照的不同采样推断进化效果。证据 JSON 列出逐题原生得分、选版回执、完整轨迹 147 路径和校验值。

## 断点与阻塞

RRSI × OpenCode × BFCL 第四次源执行在工具预算处停止。三个此前已完成的源任务与 69 条已成功官方请求继续保留，第四次缺原生完整裁判，组合仍待修。

OPRO × Claude Code × EvoAgentBench 软件第二个选中留出曾返回未声明工具。固定只读并行回复的排序后，147 用零调用重新匹配六条原有回复，到达第七条边界。第一轮和无更新继续复用原回执，缺失回复在独立队列等待前一批终态。两版 FlashRSI 各 570 项离线检查，558 通过、12 跳过。深度学习服务的 Anthropic 接口支持禁用工具的原生字段。[DeepSeek 官方 Messages 文档](https://api-docs.deepseek.com/guides/anthropic_api/)

HLE 无已核实独立开发划分。HarveyLab 的原始双裁判与当前 DeepSeek-only 设置不兼容。SEABench 冻结标注仍缺。三个外部限制继续单列。

在线开发小跑只用官方 DeepSeek deepseek-flash。每个新增组合的留出集为一题，真实任务 0 分和有效评估链路分别记录。五篇门控只算指标。 正式实验尚未启动。

147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1414/public/`。每半小时只读巡检继续运行。
