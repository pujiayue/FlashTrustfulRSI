# PJY 开发验收 v1470

本版源回执封存于北京时间 2026-12-03 10:54。2,447/3,367 个去重源组合完成开发小跑，其中 FlashRSI 原生组合 1,977/2,730。333 个待修、502 个待首次验收、2 个运行中、83 个结构性不适用。

26,834/44,313 行组件通过。519 个去重源组合的全部适用组件证据齐全。比 v1456 新增 2 个源组合和 22 行通过。

| 组合 | 独立留出题数 | 原生分（初始／选中／无更新） | 官方成功请求 |
|---|---:|---|---:|
| MetaHarness × OpenCode × BrowseComp | 1 | 0、1／1、0／1 | 128 |
| DarwinX × Codex × Terminal-Bench | 1 | 0、0／0、0／0 | 337 |

两个组合的初始和选中快照相同。BrowseComp 的分数变化来自同一快照的重复执行。Terminal-Bench 三个对照均为零分，原生执行、资源回执、判分和轨迹完整，评估链路通过。每个新增组合只覆盖一题独立开发留出，开发源题另计。

两组 SAGE 已独立重算，旧版答对题数都是 0，退步率留空。REUSE 与 TRUST 各两项仍缺能对应到独立审计的原生候选决策。

ModularRSI × Hermes × τ³ Banking 曾在第二次目标请求被余额拒绝。147 的零调用预检复用了一个目标回复和两个用户模拟回复。ADAS × Hermes × τ³ Banking 曾返回未声明的工具，零调用预检复用了十四个目标回复和五个用户模拟回复。两组均已到达首个缺失请求并进入现有串行队列。两版 FlashRSI 各 574 项离线检查，562 通过、12 跳过。

RRSI × OpenCode × BFCL 已离线重现三个完成的源任务及官方传输回执，第四个仍因模拟器工具次数耗尽缺少完整判分。

封存报告同时核对了两个仍在运行的作业。ModularRSI × Claude Code × BrowseComp 和 Arbor × OpenClaw × Terminal-Bench 已有运行回执，尚无终态验收。HLE 独立开发切分、HarveyLab 原始双裁判和 SEABench 冻结标注仍受外部材料或模型约束。

开发小跑只用官方 DeepSeek deepseek-flash。原生分和评估链路分别汇总。正式实验尚未启动，五篇门控只算指标。 147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1470/public/`。已启用每半小时巡检。
