# PJY 开发验收 v1480

本版源回执封存于北京时间 2026-12-03 11:14。2,450/3,367 个去重源组合完成开发小跑，其中 FlashRSI 原生组合 1,980/2,730。330 个待修、502 个待首次验收、2 个运行中、83 个结构性不适用。

26,866/44,313 行组件通过。519 个去重源组合的全部适用组件证据齐全。比 v1470 新增 3 个源组合和 32 行通过。

| 组合 | 独立留出题数 | 原生分（初始／选中／无更新） | 官方成功请求 |
|---|---:|---|---:|
| Arbor × OpenClaw × Terminal-Bench | 1 | 0、0／0、0／0 | 172 |
| Arbor × OpenCode × Terminal-Bench | 1 | 0、0／0、0／0 | 179 |
| DarwinX × Claude Code × Terminal-Bench | 1 | 0、0／0、0／0 | 135 |

三组均完成独立留出的初始、选中、无更新对照。每组的三个对照均为零分，初始和选中快照相同。工具链、原生判分和轨迹已验，Task 结果保留 0 分。三组各覆盖一题开发留出。

两组 Arbor 的 SAGE 已独立复算，旧版答对题数为零，退步率留空。两组的新增可用性证据来自封存回执。DarwinX 的 SAGE 待独立复核。REUSE 与 TRUST 仍需能对应到实际父子与独立审计的原生决策。

RRSI × OpenCode × BFCL 的零调用预检逐条对齐第四个源任务前 12 次官方回复，并复用三个完成的源任务。原工具限额保持，新的提示从第 13 次请求开始提醒及时交卷。续跑已排队。两版 FlashRSI 各 574 项离线检查，562 通过、12 跳过。

GEPA × Claude Code × WorkBench 另已独立复算六个封存源任务。原工具限额后的请求被拒绝，最后一个任务按限额内的实际模拟状态复算为 1 分。原停止原因与其余源任务的 0 分均保留，选版和留出待验。

封存时 ModularRSI × Claude Code × BrowseComp 和 AHE × Pi × WideSearch 仍在运行。HLE 独立开发切分、HarveyLab 原始双裁判和 SEABench 冻结标注仍受外部材料或模型约束。

开发小跑只用官方 DeepSeek deepseek-flash。原生分和评估链路分别汇总。正式实验尚未启动，五篇门控只算指标。 147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1480/public/`。已启用每半小时巡检。
